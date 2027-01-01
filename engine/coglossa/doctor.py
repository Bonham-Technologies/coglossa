"""`coglossa doctor` (spec §7.4): check an installation end to end and say how to fix what is
wrong. Every check reports pass, warn or fail with a plain-language fix."""

import asyncio
import io
import json
import random
import re
import wave
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jinja2 import TemplateError
from PIL import Image, ImageDraw, ImageFont
from sqlalchemy import select

from coglossa.config import (
    HTTP_BIND_ENV,
    PROXY_SECRET_HEADER,
    CoglossaConfig,
    ConfigError,
    ModelConfig,
    RoleConfig,
    StructuredOutput,
    TranslatorConfig,
    is_loopback,
    load_config,
    proxy_bypass_warning,
    published_address,
)
from coglossa.languages import language_name
from coglossa.llm.agent import AgentRunner, CallLog, extract_json, plain_request
from coglossa.llm.payload import render_input
from coglossa.llm.registry import build_backends
from coglossa.llm.types import (
    Backend,
    BackendError,
    ChatMessage,
    ChatRequest,
    ContextOverflowError,
    OutputTruncatedError,
)
from coglossa.people import NOBODY, PeopleFileError, load_people
from coglossa.prompts.check import instructed_prompt_ids, validate_prompts
from coglossa.prompts.library import BUILTIN_DIR, PromptLibrary, PromptNotFoundError
from coglossa.schema import CheckStatus, DoctorCheck, DoctorReport
from coglossa.scoring.client import build_scorer, probe_scorer
from coglossa.scoring.tiers import LanguageTiers
from coglossa.stages.ocr import OCR_PROMPT, OCR_ROLE, ocr_vars
from coglossa.stages.plain import check_plain_answer, plain_vars
from coglossa.stages.transcribe import TRANSCRIBE_ROLE
from coglossa.storage import StorageError, build_storage, describe_storage
from coglossa.store.db import Database, error_reason, redact
from coglossa.store.migrate import connect_error, migration_state
from coglossa.store.models import Document, Project
from coglossa.worker.execute import DB_ERRORS

PING_SCHEMA = {
    "type": "object",
    "properties": {"ok": {"type": "boolean"}},
    "required": ["ok"],
    "additionalProperties": False,
}
_ORDER = {CheckStatus.PASS: 0, CheckStatus.WARN: 1, CheckStatus.FAIL: 2}

BackendsFactory = Callable[[CoglossaConfig], dict[str, Backend]]


def _check(name: str, status: CheckStatus, message: str, fix: str = "") -> DoctorCheck:
    return DoctorCheck(name=name, status=status, message=message, fix=fix)


def _crashed(name: str, e: Exception) -> DoctorCheck:
    return _check(name, CheckStatus.FAIL, f"internal error: {type(e).__name__}: {e}")


def _guard(name: str, fn: Callable[[], DoctorCheck]) -> DoctorCheck:
    """A diagnostic reports every check: an unexpected error becomes that check's failure."""
    try:
        return fn()
    except Exception as e:
        return _crashed(name, e)


async def _aguard(name: str, fn: Callable[[], Awaitable[DoctorCheck]]) -> DoctorCheck:
    try:
        return await fn()
    except Exception as e:
        return _crashed(name, e)


async def run_doctor(
    config_path: Path,
    *,
    probe_context: bool = True,
    backends_factory: BackendsFactory = build_backends,
) -> DoctorReport:
    try:
        cfg, issues = load_config(config_path)
    except ConfigError as e:
        return DoctorReport.of(
            [_check("config", CheckStatus.FAIL, str(e), "edit the file; see coglossa.example.yaml")]
        )
    checks = [_check("config", CheckStatus.PASS, f"{config_path} is valid")]
    checks += [_check("config", CheckStatus.WARN, i.message) for i in issues]
    checks.append(_guard("prompts", lambda: _prompts(cfg)))
    if checks[-1].status is CheckStatus.PASS:
        checks += _uninstructed(cfg)
    checks.append(_guard("tiers", lambda: _tiers(cfg)))
    if cfg.auth.mode == "trusted_header":
        checks.append(_guard("auth", lambda: _auth(cfg)))
        checks.append(_guard("teams", lambda: _teams(cfg)))
    checks += await _backends(cfg, probe_context, backends_factory)
    checks.append(await _aguard("scorer", lambda: _scorer(cfg)))
    if cfg.worker.kick_url:
        checks.append(
            _check("worker", CheckStatus.PASS, f"kicks {cfg.worker.kick_url} when a job is queued")
        )
    checks.append(await _aguard("database", lambda: _database(cfg)))
    checks.append(_guard("storage", lambda: _storage(cfg)))
    if all(c.status is CheckStatus.PASS for c in checks[-2:]):
        checks.append(await _aguard("leftover files", lambda: _leftover_files(cfg)))
        checks.append(await _aguard("leftover documents", lambda: _leftover_documents(cfg)))
    return DoctorReport.of(checks)


def _prompts(cfg: CoglossaConfig) -> DoctorCheck:
    try:
        validate_prompts(cfg, PromptLibrary(cfg.prompts_dir))
    except ConfigError as e:
        return _check(
            "prompts", CheckStatus.FAIL, str(e), "fix or remove the override in prompts_dir"
        )
    return _check("prompts", CheckStatus.PASS, "every prompt renders")


# What a prompt template needs to show its model a set's instructions (CGL-284)
INSTRUCTIONS_LINE = (
    "{% if instructions %}Follow these instructions from the people who asked for the translation "
    "wherever you choose wording; the locked guide entries and the output rules come first: "
    "{{ instructions }}{% endif %}"
)


def _uninstructed(cfg: CoglossaConfig) -> list[DoctorCheck]:
    """CGL-284: a warning for each template of prompts_dir that leaves out the instructions people
    write for the translators. It still renders, and its model never sees them."""
    prompts = PromptLibrary(cfg.prompts_dir)
    checks: list[DoctorCheck] = []
    for prompt_id in instructed_prompt_ids(cfg):
        _, path = prompts.resolve(prompt_id)
        if path.is_relative_to(BUILTIN_DIR) or "instructions" in prompts.variables(prompt_id):
            continue
        checks.append(
            _check(
                f"prompt {prompt_id}",
                CheckStatus.WARN,
                f"{path} does not use the variable 'instructions', so the instructions people "
                "write for the translators never reach the model that is given it",
                f"add this line to it, on a line of its own: {INSTRUCTIONS_LINE}",
            )
        )
    return checks


def _tiers(cfg: CoglossaConfig) -> DoctorCheck:
    try:
        LanguageTiers.load(cfg.scoring.language_tiers_file)
    except ConfigError as e:
        return _check("tiers", CheckStatus.FAIL, str(e), "fix scoring.language_tiers_file")
    return _check("tiers", CheckStatus.PASS, "language tiers load")


def _auth(cfg: CoglossaConfig) -> DoctorCheck:
    """CGL-61. Doctor does not know the address the API binds, so it goes by where compose
    publishes it (COGLOSSA_HTTP_BIND, passed into the containers); unset means 0.0.0.0."""
    if cfg.auth.proxy_secret_env:
        return _check(
            "auth",
            CheckStatus.PASS,
            f"named users; requests without the proxy's secret ({PROXY_SECRET_HEADER}) are refused",
        )
    address = published_address()
    if is_loopback(address):
        return _check(
            "auth",
            CheckStatus.PASS,
            f"named users; the app is published on {address} only ({HTTP_BIND_ENV}), so only "
            "a proxy on this machine reaches it",
        )
    message, fix = proxy_bypass_warning(address)
    return _check("auth", CheckStatus.WARN, message, fix)


def _teams(cfg: CoglossaConfig) -> DoctorCheck:
    """CGL-74: which groups become teams, and the people file's teams that the filter leaves
    out (doctor cannot know the proxy's groups, but the people file it can read)."""
    auth = cfg.auth
    if not auth.team_filter().active:
        if auth.groups_header is None:
            message = "teams come from the people file only (auth.groups_header is unset)"
        else:
            message = (
                "every group the proxy sends becomes a team (auth.team_groups_prefix and"
                " auth.team_groups are unset)"
            )
        return _check("teams", CheckStatus.PASS, message)
    rule = auth.team_rule()
    if rule is None:
        why = (
            "lists only auth.admin_group, which is never a team" if auth.team_groups else "is empty"
        )
        return _check(
            "teams",
            CheckStatus.WARN,
            f"auth.team_groups {why}, so no group becomes a team",
            "list the groups that are teams under auth.team_groups, or set auth.team_groups_prefix",
        )
    message = f"only groups whose names {rule} become teams"
    try:
        people = load_people(auth.people_file)
    except PeopleFileError:
        people = NOBODY  # the config check reports the file itself
    named = people.all_teams()
    left_out = [t for t in named if not auth.team_filter().allows(t)]
    if not left_out:
        return _check("teams", CheckStatus.PASS, message)
    listed = ", ".join(f"'{t}'" for t in left_out)
    if len(left_out) == len(named):
        message += f", so every team in the people file ({listed}) gives its members nothing"
    else:
        message += f", so the people file's teams {listed} give their members nothing"
    fix = (
        "rename those teams in the people file to match, add them to auth.team_groups, or"
        " remove them"
    )
    return _check("teams", CheckStatus.WARN, message, fix)


async def _backends(
    cfg: CoglossaConfig, probe: bool, factory: BackendsFactory
) -> list[DoctorCheck]:
    try:
        backends = factory(cfg)
    except ConfigError as e:
        return [_check("backends", CheckStatus.FAIL, str(e), "fix the backend kind")]
    except Exception as e:
        return [_crashed("backends", e)]
    checks: list[DoctorCheck] = []
    try:
        for name, backend in backends.items():
            checks += await _backend(cfg, name, backend, probe)
    finally:
        for backend in backends.values():
            await backend.aclose()
    return checks


async def _backend(
    cfg: CoglossaConfig, name: str, backend: Backend, probe: bool
) -> list[DoctorCheck]:
    label = f"backend {name}"
    base_url = cfg.backends[name].base_url
    try:
        served = await backend.list_models()
    except Exception as e:
        if not isinstance(e, BackendError):
            return [_crashed(label, e)]
        return [
            _check(
                label,
                CheckStatus.FAIL,
                f"cannot list models at {base_url}: {e}",
                "check base_url, that the server is running, and network access from this host",
            )
        ]
    shown = ", ".join(served[:5]) + (", …" if len(served) > 5 else "")
    checks = [_check(label, CheckStatus.PASS, f"reachable at {base_url}; serves {shown}")]
    plain = [t for t in cfg.roles.translators() if t.plain]
    # CGL-196: the seats of `roles` and of every route
    seated = [routed for _, routed in cfg.route_configs()] if cfg.routes else [cfg]
    json_models = {
        role.model
        for routed in seated
        for label, role in routed.roles.configured()
        if not (isinstance(role, TranslatorConfig) and role.plain)
        and label not in ("ocr", "transcribe")
    }
    plain_models = {t.model for routed in seated for t in routed.roles.translators() if t.plain}
    ocr = cfg.roles.ocr
    ocr_models = {routed.roles.ocr.model for routed in seated if routed.roles.ocr is not None}
    speech = cfg.roles.transcribe
    speech_models = {
        routed.roles.transcribe.model for routed in seated if routed.roles.transcribe is not None
    }
    working: set[str] = set()
    for key, model in cfg.models.items():
        if model.backend == name:
            unchecked = None
            if key in plain_models - json_models:
                unchecked = PLAIN_ONLY
            elif key in ocr_models and key not in json_models:
                unchecked = "it only reads pictures"
            elif key in speech_models - json_models - plain_models:
                unchecked = SPEECH_ONLY
            check = await _aguard(
                f"model {key}",
                lambda k=key, m=model, u=unchecked: _model(
                    k, m, backend, served, probe, unchecked=u
                ),
            )
            checks.append(check)
            if check.status is not CheckStatus.FAIL:
                working.add(key)
    prompts = PromptLibrary(cfg.prompts_dir)
    for t in plain:
        if t.model in working:  # a model that failed its own check says why already
            checks.append(
                await _aguard(
                    f"translator {t.name}",
                    lambda t=t: _plain_translator(cfg, t, backend, prompts),
                )
            )
    if ocr is not None and ocr.model in working:
        checks.append(await _aguard("ocr", lambda: _picture_reader(cfg, ocr, backend, prompts)))
    if speech is not None and speech.model in working:
        checks.append(await _aguard("transcribe", lambda: _speech_model(cfg, speech, backend)))
    checks += await _route_seats(cfg, name, backend, prompts, working)
    return checks


async def _route_seats(
    cfg: CoglossaConfig, backend_name: str, backend: Backend, prompts: PromptLibrary, working: set
) -> list[DoctorCheck]:
    """CGL-196: each route's plain translators, its own and those it keeps from `roles`, each
    asked to translate a sentence in every pair the route serves; a pair asked of one model and
    prompt once. A picture reader only a route has is checked as the ocr role's is."""
    checks: list[DoctorCheck] = []
    asked: dict[tuple[str, str, str, str], _PlainOutcome] = {}
    readers = {cfg.roles.ocr.model} if cfg.roles.ocr is not None else set()
    hearers = {cfg.roles.transcribe.model} if cfg.roles.transcribe is not None else set()
    for index in range(len(cfg.routes)):
        routed, route = cfg.with_route(index), f"route {cfg.route_label(index)}"
        pairs = _route_pairs(cfg, index)
        for t in routed.roles.translators():
            if not t.plain or t.model not in working:
                continue
            if cfg.models[t.model].backend != backend_name:  # pragma: no cover - working is
                continue  # this backend's
            check_name = f"{route}: translator {t.name}"
            if not pairs:
                checks.append(_check(check_name, CheckStatus.PASS, _NO_TARGET))
                continue
            outcomes = []
            for source, target in pairs:
                key = (t.model, t.prompt, source, target)
                if key not in asked:
                    asked[key] = await _ask_plain(cfg, t, backend, prompts, (source, target))
                outcomes.append(asked[key])
            checks.append(_route_seat_check(cfg, index, check_name, t, outcomes))
        reader = routed.roles.ocr
        if reader is not None and reader.model in working and reader.model not in readers:
            readers.add(reader.model)
            checks.append(
                await _aguard(
                    f"{route}: ocr",
                    lambda r=reader, n=f"{route}: ocr": _picture_reader(
                        cfg, r, backend, prompts, name=n
                    ),
                )
            )
        hearer = routed.roles.transcribe
        if hearer is not None and hearer.model in working and hearer.model not in hearers:
            hearers.add(hearer.model)
            checks.append(
                await _aguard(
                    f"{route}: transcribe",
                    lambda r=hearer, n=f"{route}: transcribe": _speech_model(cfg, r, backend, n),
                )
            )
    return checks


_NO_TARGET = (
    "languages not checked: the route names no target language, and no other route names one to try"
)


def _route_pairs(cfg: CoglossaConfig, index: int) -> list[tuple[str, str]]:
    """The pairs a route's seats are tried in: its sources (unset: English) into its targets;
    a route naming no target is tried into the targets the other routes name. Empty: none to
    try."""
    route = cfg.routes[index]
    targets = route.target
    if targets is None:
        named = [c for i, r in enumerate(cfg.routes) if i != index for c in r.target or []]
        targets = list(dict.fromkeys(named))
    sources = route.source or [PLAIN_TEST[0]]
    return [(s, t) for s in sources for t in targets]


def _route_seat_check(
    cfg: CoglossaConfig,
    index: int,
    check_name: str,
    t: TranslatorConfig,
    outcomes: list["_PlainOutcome"],
) -> DoctorCheck:
    """One check per route seat: the pairs its model can't translate, in plain words."""
    failed = [o for o in outcomes if o.status is CheckStatus.FAIL]
    good = [o for o in outcomes if o.status is not CheckStatus.FAIL]
    if failed:
        parts = [f"model '{t.model}' can't translate {o.pair_words()}: {o.detail}" for o in failed]
        if good:
            parts.append(f"it translates {_pairs_words(good)}")
        codes = ", ".join(dict.fromkeys(o.target for o in failed))
        label = cfg.route_label(index)
        if cfg.routes[index].target is not None:
            fix = f"take {codes} out of route {label}'s target, or give this seat a model that "
            fix += "translates it"
        else:
            fix = f"name in route {label}'s target the languages its seats translate, or give "
            fix += f"this seat a model that translates {codes}"
        return _check(check_name, CheckStatus.FAIL, "; ".join(parts), fix)
    same = [o for o in outcomes if o.status is CheckStatus.WARN]
    if same:
        return _check(
            check_name,
            CheckStatus.WARN,
            f"asked to translate one sentence {same[0].pair_words()}, it gave the sentence back "
            "unchanged",
            f"check that prompt '{t.prompt}' passes the target language to the model",
        )
    if len(outcomes) == 1:
        message = f"translates {outcomes[0].pair_words()} in plain text: '{outcomes[0].quoted}'"
    else:
        message = f"translates {_pairs_words(outcomes)} in plain text"
    return _check(check_name, CheckStatus.PASS, message)


def _pairs_words(outcomes: list["_PlainOutcome"]) -> str:
    """ "English into Amharic and Hausa, French into Hausa"."""
    by_source: dict[str, list[str]] = {}
    for o in outcomes:
        by_source.setdefault(language_name(o.source), []).append(language_name(o.target))
    return ", ".join(f"{s} into {_and(ts)}" for s, ts in by_source.items())


def _and(words: list[str]) -> str:
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} and {words[-1]}"


PLAIN_ONLY = "only plain-text translators"  # why a model's JSON output is not checked (CGL-91)
# CGL-198: a speech model takes recordings, not chat; the transcribe check is its test
SPEECH_ONLY = "it only hears recordings"


def _ping(
    model_id: str, mode: StructuredOutput, extra_body: dict[str, Any] | None = None
) -> ChatRequest:
    return ChatRequest(
        model=model_id,
        messages=[
            ChatMessage(role="system", content='Reply with the JSON object {"ok": true}.'),
            ChatMessage(role="user", content=render_input({"task": "ping"})),
        ],
        schema_name="Ping",
        json_schema=PING_SCHEMA,
        structured_output=mode,
        extra_body=extra_body or {},
        temperature=0,
        max_tokens=50,
    )


async def _model(
    key: str,
    model: ModelConfig,
    backend: Backend,
    served: list[str],
    probe: bool,
    *,
    unchecked: str | None = None,
) -> DoctorCheck:
    """`unchecked`: why the model's JSON output is not checked, when no role needs it: only
    translators with `output: plain` use it (CGL-91), each with its own check, or only the
    ocr role, which has its own check too (CGL-160)."""
    label = f"model {key}"
    model_id = model.name or key
    if model_id not in served:
        return _check(
            label,
            CheckStatus.FAIL,
            f"'{model_id}' is not served by backend {model.backend}",
            f"set models.{key}.name to one of: {', '.join(served)}",
        )
    parts: list[DoctorCheck] = []
    if unchecked == PLAIN_ONLY:
        # CGL-161: a model such as TranslateGemma refuses any message but its own format, so
        # its plain translators' check, in that format, is its test completion
        parts.append(_check(label, CheckStatus.PASS, "test completion: see its translators"))
    elif unchecked == SPEECH_ONLY:
        parts.append(_check(label, CheckStatus.PASS, "test completion: see the transcribe check"))
    else:
        try:
            await backend.chat(_ping(model_id, StructuredOutput.NONE, model.extra_body))
            parts.append(_check(label, CheckStatus.PASS, "test completion succeeded"))
        except OutputTruncatedError:  # cut at max_tokens: the model answered
            parts.append(_check(label, CheckStatus.PASS, "test completion succeeded"))
        except BackendError as e:
            parts.append(
                _check(
                    label,
                    CheckStatus.FAIL,
                    f"test completion failed: {e}",
                    "check the model id and server logs",
                )
            )
    if unchecked is not None:
        parts.append(_check(label, CheckStatus.PASS, f"JSON output not checked: {unchecked}"))
    elif (
        model.structured_output is not StructuredOutput.NONE and parts[0].status is CheckStatus.PASS
    ):
        parts.append(await _structured(label, key, model, model_id, backend))
    if probe and unchecked != SPEECH_ONLY:  # a speech model has no chat to fill
        parts.append(
            await _context(label, key, model, model_id, backend, instructed=unchecked is None)
        )
    worst = max(parts, key=lambda c: _ORDER[c.status])
    fix = next((c.fix for c in parts if c.status is not CheckStatus.PASS), "")
    return _check(label, worst.status, "; ".join(c.message for c in parts), fix)


async def _structured(
    label: str, key: str, model: ModelConfig, model_id: str, backend: Backend
) -> DoctorCheck:
    fix = f"set models.{key}.structured_output to json_object or none"
    try:
        reply = await backend.chat(_ping(model_id, model.structured_output, model.extra_body))
        data = json.loads(extract_json(reply.content))
    except BackendError as e:
        return _check(
            label, CheckStatus.FAIL, f"{model.structured_output.value} request failed: {e}", fix
        )
    except ValueError:
        data = None
    if not isinstance(data, dict) or not isinstance(data.get("ok"), bool):
        return _check(
            label,
            CheckStatus.FAIL,
            f"the server did not return the requested JSON ({model.structured_output.value})",
            fix,
        )
    return _check(label, CheckStatus.PASS, f"{model.structured_output.value} output works")


# CGL-91: the sentence a plain translator is asked to translate, and into which language
PLAIN_TEST = ("en", "fr", "The library opens at nine o'clock every morning.")


@dataclass(frozen=True)
class _PlainOutcome:
    """What a plain translator answered when asked to translate the test sentence."""

    status: CheckStatus
    kind: str  # prompt, failed, answer (a problem with it), unchanged or ok
    detail: str
    quoted: str
    source: str
    target: str

    def pair_words(self) -> str:
        return f"{language_name(self.source)} into {language_name(self.target)}"


async def _ask_plain(
    cfg: CoglossaConfig,
    t: TranslatorConfig,
    backend: Backend,
    prompts: PromptLibrary,
    pair: tuple[str, str],
) -> _PlainOutcome:
    source, target = pair
    sentence = PLAIN_TEST[2]

    def outcome(
        status: CheckStatus, kind: str, detail: str = "", quoted: str = ""
    ) -> _PlainOutcome:
        return _PlainOutcome(status, kind, detail, quoted, source, target)

    model = cfg.models[t.model]
    try:
        prompt = prompts.render(t.prompt, **plain_vars(source, target, sentence))
    except (PromptNotFoundError, TemplateError, OSError, UnicodeDecodeError):
        return outcome(CheckStatus.FAIL, "prompt", f"its prompt '{t.prompt}' cannot be used")
    request = plain_request(model.name or t.model, model, prompt.text, 200)
    try:
        reply = await backend.chat(request)
    except BackendError as e:
        return outcome(CheckStatus.FAIL, "failed", str(e))
    answer = " ".join(reply.content.split())
    quoted = answer if len(answer) <= 120 else answer[:117] + "..."
    problems = check_plain_answer([sentence], reply.content)
    if problems:
        return outcome(CheckStatus.FAIL, "answer", f"{problems[0]}: '{quoted}'", quoted)
    if answer == sentence:
        return outcome(CheckStatus.WARN, "unchanged", "", quoted)
    return outcome(CheckStatus.PASS, "ok", "", quoted)


async def _plain_translator(
    cfg: CoglossaConfig,
    t: TranslatorConfig,
    backend: Backend,
    prompts: PromptLibrary,
    pair: tuple[str, str] = PLAIN_TEST[:2],
) -> DoctorCheck:
    """A translator with `output: plain` translates one sentence of `pair` and must answer with
    the translation alone, in plain text."""
    label = f"translator {t.name}"
    result = await _ask_plain(cfg, t, backend, prompts, pair)
    into = language_name(pair[1])
    if result.kind == "prompt":
        return _check(
            label,
            CheckStatus.FAIL,
            f"its prompt '{t.prompt}' cannot be used (see the prompts check)",
            "fix the prompt template",
        )
    if result.kind == "failed":
        return _check(
            label,
            CheckStatus.FAIL,
            f"asked to translate one sentence, it failed: {result.detail}",
            "check the model id and server logs",
        )
    if result.kind == "answer":
        return _check(
            label,
            CheckStatus.FAIL,
            f"asked to translate one sentence into {into} in plain text, {result.detail}",
            f"make prompt '{t.prompt}' ask for the translation alone; if model '{t.model}' is "
            "a general chat model, remove output: plain from this translator",
        )
    if result.kind == "unchanged":
        return _check(
            label,
            CheckStatus.WARN,
            f"asked to translate one sentence into {into}, it gave the sentence back unchanged",
            f"check that prompt '{t.prompt}' passes the target language to the model",
        )
    return _check(
        label, CheckStatus.PASS, f"translates one sentence in plain text: '{result.quoted}'"
    )


# CGL-160: the words drawn on the test picture the ocr role's model is asked to read
PICTURE_WORDS = ("LANTERN", "52")
_READS_PICTURES_FIX = (
    "give roles.ocr a model that reads pictures (a vision model, such as Qwen2.5-VL or olmOCR) "
    "on a server that accepts pictures"
)


def sample_picture() -> bytes:
    """A PNG with PICTURE_WORDS in large black letters on white."""
    image = Image.new("L", (640, 200), 255)
    font = ImageFont.load_default(size=72)
    ImageDraw.Draw(image).text((40, 50), " ".join(PICTURE_WORDS), fill=0, font=font)
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


async def _picture_reader(
    cfg: CoglossaConfig,
    role: RoleConfig,
    backend: Backend,
    prompts: PromptLibrary,
    *,
    name: str = "ocr",
) -> DoctorCheck:
    """The ocr role's model is sent a test picture and must read the words on it (CGL-160);
    `name`: the check's (a route's own reader, CGL-196)."""
    model = cfg.models[role.model]
    runner = AgentRunner(cfg, {model.backend: backend}, prompts, CallLog(store_io=False))
    expected = " ".join(PICTURE_WORDS)
    try:
        answer = await runner.run_picture(
            role=OCR_ROLE,
            model_key=role.model,
            prompt_id=OCR_PROMPT,
            prompt_vars=ocr_vars(1),
            png=sample_picture(),
            max_output_tokens=200,
        )
    except (PromptNotFoundError, TemplateError, OSError, UnicodeDecodeError):
        return _check(
            name,
            CheckStatus.FAIL,
            f"its prompt '{OCR_PROMPT}' cannot be used (see the prompts check)",
            "fix the prompt template",
        )
    except BackendError as e:
        return _check(
            name,
            CheckStatus.FAIL,
            f"model '{role.model}' was sent a test picture and couldn't take it, so it probably "
            f"can't read pictures: {e}",
            _READS_PICTURES_FIX,
        )
    said = " ".join(answer.split())
    quoted = said if len(said) <= 120 else said[:117] + "..."
    if not all(word in said.upper() for word in PICTURE_WORDS):
        return _check(
            name,
            CheckStatus.FAIL,
            f"model '{role.model}' was asked to read the words '{expected}' in a test picture "
            f"and answered '{quoted}', so it probably can't read pictures",
            _READS_PICTURES_FIX,
        )
    return _check(name, CheckStatus.PASS, f"model '{role.model}' read a test picture: '{quoted}'")


# CGL-198: how to fix a transcribe role whose model does not take the test recording
_HEARS_FIX = (
    "give roles.transcribe a speech-to-text model (such as Whisper) on a server that serves "
    "the OpenAI Transcriptions API (/v1/audio/transcriptions), such as vLLM"
)


def sample_clip(seconds: float = 1.0, rate: int = 16_000) -> bytes:
    """A short WAV of silence, made in memory: mono, 16-bit, 16 kHz, as speech models take."""
    out = io.BytesIO()
    with wave.open(out, "wb") as clip:
        clip.setnchannels(1)
        clip.setsampwidth(2)
        clip.setframerate(rate)
        clip.writeframes(b"\0\0" * int(seconds * rate))
    return out.getvalue()


async def _speech_model(
    cfg: CoglossaConfig, role: RoleConfig, backend: Backend, name: str = "transcribe"
) -> DoctorCheck:
    """The transcribe role's model is sent a second of silence and must answer with a
    transcript (CGL-198), which for silence may be empty; `name`: the check's (a route's)."""
    model = cfg.models[role.model]
    runner = AgentRunner(
        cfg, {model.backend: backend}, PromptLibrary(cfg.prompts_dir), CallLog(store_io=False)
    )
    try:
        segments = await runner.run_transcription(
            role=TRANSCRIBE_ROLE,
            model_key=role.model,
            audio=sample_clip(),
            filename="coglossa-doctor.wav",
            media_type="audio/wav",
        )
    except BackendError as e:
        return _check(
            name,
            CheckStatus.FAIL,
            f"model '{role.model}' was sent a short test recording and couldn't take it, so it "
            f"probably can't turn speech into text: {e}",
            _HEARS_FIX,
        )
    heard = " ".join(" ".join(s.text for s in segments).split())
    said = f": '{heard[:117] + '...' if len(heard) > 120 else heard}'" if heard else ""
    return _check(
        name, CheckStatus.PASS, f"model '{role.model}' transcribed a short test recording{said}"
    )


# CGL-278: the context probe hides a code at the start, middle and end of a long prompt and asks
# for all three back. A server that quietly drops part of the prompt loses the codes in it.
_PROBE_ASK = (
    "This message has three 6-digit codes: one at its start, one in its middle and one at its "
    "end. The rest is filler. Reply with every code you can see and nothing else."
)
_PROBE_OVERHEAD = 200  # about what the instructions and codes take, in tokens
_PROBE_REPLY = 2048  # the most a reply may take: a model that reasons first needs room to


def _probe_reply_tokens(model: ModelConfig, prompt: int) -> int:
    """Half of what the prompt leaves of the window, so that a server which counts the prompt
    and the reply together doesn't refuse them, and no more than the model may write."""
    room = min(_PROBE_REPLY, (model.context_window - prompt) // 2)
    return min(room, model.max_output_tokens or room)


async def _context(
    label: str,
    key: str,
    model: ModelConfig,
    model_id: str,
    backend: Backend,
    *,
    instructed: bool = True,
) -> DoctorCheck:
    """`instructed`: a role relies on the model to follow instructions. One that only translates
    plain text or reads pictures may leave a code out for its own reasons, so a missing code
    is a warning, not proof of a cut."""
    n = int(model.context_window * 0.9)
    filler = "a " * ((n - _PROBE_OVERHEAD) // 2)
    places = ("start", "middle", "end")
    codes = dict(
        zip(places, map(str, random.sample(range(100_000, 1_000_000), len(places))), strict=True)
    )
    payload = {
        "task": "probe",
        "start": codes["start"],
        "filler": filler,
        "middle": codes["middle"],
        "more_filler": filler,
        "end": codes["end"],
        "question": _PROBE_ASK,  # again: a cut that loses the start loses the system message too
    }
    request = ChatRequest(
        model=model_id,
        messages=[
            ChatMessage(role="system", content=_PROBE_ASK),
            ChatMessage(role="user", content=render_input(payload)),
        ],
        schema_name="Ping",
        json_schema=PING_SCHEMA,
        structured_output=StructuredOutput.NONE,
        temperature=0,
        max_tokens=_probe_reply_tokens(model, n),
        extra_body=model.extra_body,
    )
    by_hand = (
        f"check in the server's settings that it reads {model.context_window} tokens for "
        f"models.{key}"
    )
    try:
        reply = await backend.chat(request)
    except OutputTruncatedError:
        return _check(
            label,
            CheckStatus.WARN,
            f"context probe inconclusive: the server accepted a prompt of about {n} tokens, but "
            "the answer was cut off before it showed how much of it the model read",
            by_hand,
        )
    except ContextOverflowError:
        return _check(
            label,
            CheckStatus.FAIL,
            f"the server rejected a prompt of about {n} tokens; context_window "
            f"{model.context_window} is larger than it accepts",
            f"lower models.{key}.context_window",
        )
    except BackendError as e:
        return _check(label, CheckStatus.WARN, f"context probe inconclusive: {e}", by_hand)
    said = re.sub(r"[\s,._-]", "", reply.content)  # "482,913" is the code 482913
    missing = [place for place in places if codes[place] not in said]
    if len(missing) == len(places):
        return _check(
            label,
            CheckStatus.WARN,
            f"context probe inconclusive: the server accepted a prompt of about {n} tokens, but "
            "the answer had none of the codes hidden in it, so it doesn't show how much of it "
            "the model read",
            by_hand,
        )
    if missing and not instructed:
        return _check(
            label,
            CheckStatus.WARN,
            f"context probe inconclusive: the server accepted a prompt of about {n} tokens, but "
            f"the answer left out the code at its {_and(missing)}: the server may cut long "
            "prompts, or the model may not follow instructions",
            by_hand,
        )
    if missing:
        return _check(
            label,
            CheckStatus.FAIL,
            f"the server accepted a prompt of about {n} tokens, but the model did not see its "
            f"{_and(missing)}, so the server seems to cut long prompts without saying so",
            f"set the server's own context length to at least {model.context_window} tokens "
            f"(for Ollama, OLLAMA_CONTEXT_LENGTH), or lower models.{key}.context_window to "
            "what it reads",
        )
    return _check(label, CheckStatus.PASS, f"read a prompt of about {n} tokens to its end")


async def _scorer(cfg: CoglossaConfig) -> DoctorCheck:
    if cfg.scorer is None or cfg.scorer.kind == "none":
        return _check(
            "scorer",
            CheckStatus.WARN,
            "no scorer configured: qe and xsim signals will be empty",
            "add a scorer section pointing at coglossa-scorer",
        )
    try:
        scorer = build_scorer(cfg)
    except ConfigError as e:
        return _check("scorer", CheckStatus.FAIL, str(e), "fix the scorer section")
    assert scorer is not None
    try:
        health, warnings = await probe_scorer(scorer, cfg)
    finally:
        await scorer.aclose()
    if health is None:
        return _check(
            "scorer", CheckStatus.FAIL, warnings[0], "start coglossa-scorer or fix scorer.url"
        )
    if warnings:
        return _check("scorer", CheckStatus.WARN, "; ".join(warnings), "load the missing model")
    return _check(
        "scorer",
        CheckStatus.PASS,
        f"qe {health.qe_model}, embeddings {health.embed_model}, device {health.device}",
    )


async def _database(cfg: CoglossaConfig) -> DoctorCheck:
    url = cfg.database.url()
    env = cfg.database.url_env
    if url is None:
        return _check(
            "database",
            CheckStatus.WARN,
            f"{env} is not set: needed by coglossa worker and coglossa submit, not by coglossa run",
            f"set {env}=postgresql://user:password@host:5432/coglossa",
        )
    try:
        state = await asyncio.to_thread(migration_state, url)
    except ConfigError as e:
        return _check("database", CheckStatus.FAIL, str(e), f"fix {env}")
    except DB_ERRORS as e:
        return _check(
            "database",
            CheckStatus.FAIL,
            str(connect_error(url, e)),
            "check the URL, the credentials and that Postgres is running",
        )
    if not state.up_to_date:
        return _check(
            "database",
            CheckStatus.FAIL,
            f"schema at revision {state.current or 'none'}, expected {state.head}",
            "run coglossa db upgrade",
        )
    return _check("database", CheckStatus.PASS, f"{redact(url)} at revision {state.head}")


def _storage(cfg: CoglossaConfig) -> DoctorCheck:
    where = describe_storage(cfg.storage)
    fix = (
        "fix storage (bucket, endpoint_url, keys)"
        if cfg.storage.kind == "s3"
        else "fix storage.path or its permissions"
    )
    try:
        build_storage(cfg.storage).check_writable()
    except StorageError as e:
        return _check("storage", CheckStatus.FAIL, str(e), fix)
    return _check("storage", CheckStatus.PASS, f"{where} is writable")


_SHOWN_LEFTOVERS = 10


async def _leftover_files(cfg: CoglossaConfig) -> DoctorCheck:
    """CGL-84: a set whose files could not be removed when it was deleted leaves a folder under
    projects/ that no set owns. Listed only: doctor never deletes anything."""
    url = cfg.database.url()
    assert url is not None  # run only after the database check passed
    try:
        # storage first: a set created in between is then in the database's list
        names = await asyncio.to_thread(build_storage(cfg.storage).list_prefixes, "projects/")
        db = Database(url)
        try:
            async with db.session() as s:
                owned = {str(i) for i in await s.scalars(select(Project.id))}
        finally:
            await db.dispose()
    except StorageError as e:
        return _check("leftover files", CheckStatus.WARN, f"cannot look for leftover files: {e}")
    except DB_ERRORS as e:
        reason = error_reason(e)
        return _check(
            "leftover files", CheckStatus.WARN, f"cannot look for leftover files: {reason}"
        )
    left = [f"projects/{n}/" for n in names if n not in owned]
    if not left:
        return _check("leftover files", CheckStatus.PASS, "every folder under projects/ has a set")
    shown = ", ".join(left[:_SHOWN_LEFTOVERS]) + (", …" if len(left) > _SHOWN_LEFTOVERS else "")
    return _check(
        "leftover files",
        CheckStatus.WARN,
        f"{len(left)} folder(s) in {describe_storage(cfg.storage)} belong to no set, "
        f"probably left when deleting a set could not remove its files: {shown}",
        "check the coglossa-api logs for why, then remove these folders by hand; doctor never "
        "deletes them (a set being added or deleted right now can show here for a moment)",
    )


async def _leftover_documents(cfg: CoglossaConfig) -> DoctorCheck:
    """CGL-237: a submit that failed after its file was stored keeps the file under the
    document's folder, which no document owns. Looks inside each set's folder (a folder with no
    set is the check above's). Listed only: doctor never deletes anything."""
    name = "leftover documents"
    url = cfg.database.url()
    assert url is not None  # run only after the database check passed
    try:
        storage = build_storage(cfg.storage)
        # storage first: a document added in between is then in the database's list
        found = {
            n: await asyncio.to_thread(storage.list_prefixes, f"projects/{n}/documents/")
            for n in await asyncio.to_thread(storage.list_prefixes, "projects/")
        }
        db = Database(url)
        try:
            async with db.session() as s:
                owned = {str(i) for i in await s.scalars(select(Document.id))}
                sets = {str(i) for i in await s.scalars(select(Project.id))}
        finally:
            await db.dispose()
    except StorageError as e:
        return _check(name, CheckStatus.WARN, f"cannot look for leftover documents: {e}")
    except DB_ERRORS as e:
        reason = error_reason(e)
        return _check(name, CheckStatus.WARN, f"cannot look for leftover documents: {reason}")
    left = [
        f"projects/{n}/documents/{d}/"
        for n, docs in found.items()
        if n in sets
        for d in docs
        if d not in owned
    ]
    if not left:
        return _check(name, CheckStatus.PASS, "every document folder has a document")
    shown = ", ".join(left[:_SHOWN_LEFTOVERS]) + (", …" if len(left) > _SHOWN_LEFTOVERS else "")
    return _check(
        name,
        CheckStatus.WARN,
        f"{len(left)} document folder(s) in {describe_storage(cfg.storage)} belong to no "
        "document, probably left when adding a file failed after it was stored, or when removing "
        f"a version of a file could not remove the file: {shown}",
        "check the coglossa-api logs for why, then remove these folders by hand; doctor never "
        "deletes them (a file being added or removed right now can show here for a moment)",
    )

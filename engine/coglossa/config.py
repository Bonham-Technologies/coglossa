"""coglossa.yaml: the single file that adapts Coglossa to a deployment (spec §3)."""

import hashlib
import ipaddress
import math
import os
import re
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Discriminator,
    Field,
    Tag,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

from coglossa.people import (
    TEAM_NAME_PATTERN,
    PeopleFileError,
    TeamFilter,
    load_people,
    strip_name,
    team_key,
)
from coglossa.schema import ErrorSeverity, PipelineProfile

CONFIG_ENV = "COGLOSSA_CONFIG"


def default_config_path() -> Path:
    """`--config`'s default: $COGLOSSA_CONFIG (the container images set it), else
    ./coglossa.yaml."""
    return Path(os.environ.get(CONFIG_ENV) or "coglossa.yaml")


class ConfigError(Exception):
    """Configuration is invalid; the message is safe to show to an operator."""


class StructuredOutput(StrEnum):
    JSON_SCHEMA = "json_schema"  # server enforces the schema (vLLM/Ollama/TGI guided decoding)
    JSON_OBJECT = "json_object"  # server guarantees JSON; schema is described in the prompt
    NONE = "none"  # plain text; schema described in the prompt and JSON extracted


# Request keys Coglossa sets itself: a model's extra_body may not carry them.
_EXTRA_BODY_OWN = frozenset({"model", "temperature", "max_tokens"})
_EXTRA_BODY_BARRED = frozenset({"messages", "stream", "response_format"})
RESERVED_BODY_KEYS = _EXTRA_BODY_OWN | _EXTRA_BODY_BARRED


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BackendConfig(_Strict):
    kind: str = "openai_compat"
    base_url: str
    api_key_env: str | None = None
    max_concurrency: int = Field(4, ge=1)
    timeout_s: float = Field(120.0, gt=0)
    # Stream answers, so a model stuck repeating itself is stopped early (CGL-71). A server that
    # cannot stream is detected and asked without streaming; false always asks without it.
    stream: bool = True


class ModelConfig(_Strict):
    backend: str
    name: str | None = None  # model id sent to the server; defaults to the config key
    context_window: int = Field(ge=2048)
    structured_output: StructuredOutput = StructuredOutput.JSON_SCHEMA
    bytes_per_token: float = Field(2.5, gt=0)  # conservative UTF-8 bytes per token estimate
    max_output_tokens: int | None = Field(None, ge=1)
    temperature: float = Field(0.2, ge=0)
    # Server options added to every request body, e.g. chat_template_kwargs to turn thinking off.
    extra_body: dict[str, Any] = Field(default_factory=dict)

    @field_validator("extra_body")
    @classmethod
    def _extra_body_keys(cls, value: dict[str, Any]) -> dict[str, Any]:
        for key in value:
            if key in _EXTRA_BODY_OWN:
                raise ValueError(f"'{key}' is set by Coglossa; use the model's own setting")
            if key in _EXTRA_BODY_BARRED:
                raise ValueError(f"'{key}' cannot be set")
        return value


# The judge's output limit when its role sets none (CGL-57): a batch's errors fit in far less,
# so a judge that loops stops here, not at the model's limit.
JUDGE_MAX_OUTPUT_TOKENS = 8192


def _role_output_limit() -> Any:
    # Left out of dumps when unset, so a config without it keeps its hash and snapshot.
    return Field(None, ge=1, exclude_if=lambda v: v is None)


class TranslatorOutput(StrEnum):
    """How a translator answers (CGL-91)."""

    JSON = "json"  # spans keyed by segment id, the guide in the prompt
    # plain text, one segment (or a few, one per line) per call with a one-line prompt; for
    # dedicated translation models, which do not see the guide (the reviewer and sweep apply it)
    PLAIN = "plain"


PLAIN_PROMPT = "plain"  # the built-in prompt of a plain translator that names none
MAX_SEGMENTS_PER_CALL = 50


def _translator_output() -> Any:
    # Left out of dumps at its default, so a config without it keeps its hash and snapshot.
    return Field(TranslatorOutput.JSON, exclude_if=lambda v: v == TranslatorOutput.JSON)


def _segments_per_call() -> Any:
    # unset: one segment per call
    return Field(None, ge=1, le=MAX_SEGMENTS_PER_CALL, exclude_if=lambda v: v is None)


class RoleConfig(_Strict):
    model: str
    max_output_tokens: int | None = _role_output_limit()  # unset: the model's (judge: lower)
    # CGL-91: literal_translator and contextual_translator only (validate_config refuses them on
    # other roles); `prompt` and `segments_per_call` only with `output: plain`
    output: TranslatorOutput = _translator_output()
    prompt: str | None = Field(None, exclude_if=lambda v: v is None)  # unset: PLAIN_PROMPT
    segments_per_call: int | None = _segments_per_call()


class TranslatorConfig(_Strict):
    name: str
    prompt: str  # prompt template id, e.g. "literal", "contextual", or a custom one
    model: str
    max_output_tokens: int | None = _role_output_limit()
    output: TranslatorOutput = _translator_output()
    segments_per_call: int | None = _segments_per_call()  # output: plain only

    @property
    def plain(self) -> bool:
        return self.output == TranslatorOutput.PLAIN


# The roles that are not translators: they always answer in JSON.
_JSON_ROLES = ("reviewer", "profiler_guide", "judge", "roundtrip", "refine")


class RolesConfig(_Strict):
    literal_translator: RoleConfig
    contextual_translator: RoleConfig
    extra_translators: list[TranslatorConfig] = Field(default_factory=list)
    reviewer: RoleConfig
    profiler_guide: RoleConfig
    judge: RoleConfig | None = None  # used from M2
    roundtrip: RoleConfig | None = None  # used from M2
    # CGL-160: a model that reads pictures (a vision model): pictures of text and the scanned
    # pages of a PDF are read by it. Unset: those files are refused as needing OCR. Left out of
    # dumps when unset, so a config without it keeps its hash and snapshot.
    ocr: RoleConfig | None = Field(None, exclude_if=lambda v: v is None)
    # CGL-198: a speech-to-text model (such as Whisper) on a server with the OpenAI
    # Transcriptions API: WAV, MP3 and M4A recordings are heard by it as timed subtitle cues.
    # Unset: those files are refused as needing a speech model. Left out of dumps when unset, so
    # a config without it keeps its hash and snapshot.
    transcribe: RoleConfig | None = Field(None, exclude_if=lambda v: v is None)
    # CGL-159: corrects what the judge found when profiles.refine is on; unset: the reviewer's
    # model. Left out of dumps when unset, so a config without it keeps its hash and snapshot.
    refine: RoleConfig | None = Field(None, exclude_if=lambda v: v is None)

    def translators(self) -> list[TranslatorConfig]:
        seats = [
            TranslatorConfig(
                name=name,
                prompt=role.prompt
                or (PLAIN_PROMPT if role.output == TranslatorOutput.PLAIN else name),
                model=role.model,
                max_output_tokens=role.max_output_tokens,
                output=role.output,
                segments_per_call=role.segments_per_call,
            )
            for name, role in (
                ("literal", self.literal_translator),
                ("contextual", self.contextual_translator),
            )
        ]
        return seats + self.extra_translators

    def configured(self) -> list[tuple[str, RoleConfig | TranslatorConfig]]:
        """Each role in use, by its label (e.g. "translator:literal", "judge")."""
        roles: list[tuple[str, RoleConfig | TranslatorConfig]] = [
            (f"translator:{t.name}", t) for t in self.translators()
        ]
        roles += [("reviewer", self.reviewer), ("profiler_guide", self.profiler_guide)]
        if self.judge is not None:
            roles.append(("judge", self.judge))
        if self.roundtrip is not None:
            roles.append(("roundtrip", self.roundtrip))
        if self.ocr is not None:
            roles.append(("ocr", self.ocr))
        if self.transcribe is not None:
            roles.append(("transcribe", self.transcribe))
        if self.refine is not None:
            roles.append(("refine", self.refine))
        return roles

    def all_roles(self) -> list[tuple[str, str]]:
        return [(label, role.model) for label, role in self.configured()]


def language_key(code: str) -> str:
    """A language code as routes compare it (CGL-196): case and - or _ alike, spaces dropped."""
    return code.strip().casefold().replace("_", "-")


def language_matches(route_code: str, lang: str) -> bool:
    """Whether a route's language code covers a run's language: the same tag in any spelling,
    or a bare language (`pt`) covering each of its variants (`pt-BR`). A variant covers only
    itself."""
    route, run = language_key(route_code), language_key(lang)
    return route == run or ("-" not in route and run.split("-", 1)[0] == route)


def _unset() -> Any:
    # Left out of dumps when unset: a route names only the seats it changes.
    return Field(None, exclude_if=lambda v: v is None)


class RouteRoles(_Strict):
    """The seats a route gives other models (CGL-196): each one set replaces that seat of
    `roles`; one left out keeps it. `extra_translators` replaces the whole list ([] clears it).
    A route can't remove a seat `roles` sets (judge, roundtrip, ocr, transcribe, refine)."""

    literal_translator: RoleConfig | None = _unset()
    contextual_translator: RoleConfig | None = _unset()
    extra_translators: list[TranslatorConfig] | None = _unset()
    reviewer: RoleConfig | None = _unset()
    profiler_guide: RoleConfig | None = _unset()
    judge: RoleConfig | None = _unset()
    roundtrip: RoleConfig | None = _unset()
    ocr: RoleConfig | None = _unset()
    transcribe: RoleConfig | None = _unset()
    refine: RoleConfig | None = _unset()

    def overrides(self) -> dict[str, Any]:
        return {
            name: getattr(self, name)
            for name in type(self).model_fields
            if getattr(self, name) is not None
        }


ROUTE_NONE = "none"  # in a bench system: ignore the config's routes (CGL-196)
_ROUTE_NAME = re.compile(r"[A-Za-z0-9._-]+")


class RouteConfig(_Strict):
    """CGL-196: other models for some language pairs. A route matches a run whose source is one
    of `source` (unset: any) and whose target is one of `target` (unset: any); the first route
    that matches gives the run its seats."""

    name: str | None = _unset()
    source: list[str] | None = Field(None, min_length=1, exclude_if=lambda v: v is None)
    target: list[str] | None = Field(None, min_length=1, exclude_if=lambda v: v is None)
    roles: RouteRoles

    @field_validator("source", "target", mode="before")
    @classmethod
    def _codes(cls, value: Any) -> Any:
        for code in value if isinstance(value, list) else []:
            if not isinstance(code, str):  # e.g. unquoted `no` (Norwegian) loads as False
                raise ValueError(f'language code {code!r} is not a string; quote it (e.g. "no")')
            if not code.strip():
                raise ValueError("an empty language code; write a code such as am or pt-BR")
        return value

    @model_validator(mode="after")
    def _check(self) -> "RouteConfig":
        if self.name is not None:
            if not _ROUTE_NAME.fullmatch(self.name):
                raise ValueError(
                    f"route name '{self.name}' must use only letters, digits, '.', '_' and '-'"
                )
            if self.name == ROUTE_NONE:
                raise ValueError(
                    f"route name '{ROUTE_NONE}' is kept for a bench system that ignores routes"
                )
        if self.source is None and self.target is None:
            raise ValueError("this route names no source or target language; name at least one")
        if not self.roles.overrides():
            raise ValueError("this route changes no role; give it at least one under roles")
        return self

    def matches(self, source: str | None, target: str) -> bool:
        """`source` None: not known yet, so a route that names sources does not match."""
        if self.source is not None and (
            source is None or not any(language_matches(c, source) for c in self.source)
        ):
            return False
        return self.matches_target(target)

    def matches_target(self, target: str) -> bool:
        return self.target is None or any(language_matches(c, target) for c in self.target)


class RetryConfig(_Strict):
    max_attempts: int = Field(4, ge=1)
    base_delay_s: float = Field(2.0, ge=0)
    max_delay_s: float = Field(60.0, ge=0)


class ChunkingConfig(_Strict):
    target_words: int = Field(1500, ge=100)
    max_words: int = Field(2000, ge=200)
    reserve_tokens: int = Field(3000, ge=0)  # prompt + guide + safety margin per call


class DatabaseConfig(_Strict):
    url_env: str = "COGLOSSA_DATABASE_URL"  # env var holding postgresql://user:pass@host:port/db

    def url(self) -> str | None:
        return os.environ.get(self.url_env) or None


class StorageConfig(_Strict):
    kind: Literal["local"] = "local"  # or "s3": S3StorageConfig
    path: Path = Path("/data/files")


class S3StorageConfig(_Strict):
    """Files in an S3-compatible bucket (AWS S3, Supabase Storage, MinIO). The keys are read
    from the environment variables named here; they never go in the config file."""

    kind: Literal["s3"]
    endpoint_url: str | None = None  # None: AWS S3 itself
    region: str = "us-east-1"
    bucket: str = Field(min_length=3, max_length=63)
    prefix: str = ""  # keys go under this prefix, e.g. one bucket shared by several sites
    access_key_id_env: str = "COGLOSSA_S3_ACCESS_KEY_ID"
    secret_access_key_env: str = "COGLOSSA_S3_SECRET_ACCESS_KEY"


def _storage_kind(value: Any) -> str:
    if isinstance(value, dict):
        return value.get("kind", "local")
    return getattr(value, "kind", "local")


AnyStorageConfig = Annotated[
    Annotated[StorageConfig, Tag("local")] | Annotated[S3StorageConfig, Tag("s3")],
    Discriminator(_storage_kind),
]


class WorkerConfig(_Strict):
    concurrency: int = Field(8, ge=1)  # chunk jobs one worker process runs at the same time
    # re-queue jobs of a worker silent this long; well above procrastinate's 10 s heartbeat
    stalled_after_s: float = Field(60.0, ge=30)
    # at startup, wait this long for a configured scorer to answer its health check (it loads
    # its models first, e.g. after a reboot); then start anyway, unscored. 0: do not wait
    scorer_wait_s: float = Field(900.0, ge=0)
    # the same wait for a one-off drain (`coglossa worker --burst`), which should not sit out a
    # stopped scorer; the hosted preview's on-demand worker sets it to cover the scorer's cold
    # start. 0: check once and start at once
    burst_scorer_wait_s: float = Field(0.0, ge=0)
    # POSTed after each queued job, so an on-demand worker starts (hosted preview); unset: an
    # always-on worker polls the queue
    kick_url: str | None = None
    kick_token_env: str | None = None  # sent as "Authorization: Bearer <value>"
    # more headers for the kick, each {header name: name of the variable holding its value},
    # e.g. a hosting platform's own access token
    extra_headers_env: dict[str, str] = Field(default_factory=dict)

    @field_validator("kick_url")
    @classmethod
    def _http_url(cls, value: str | None) -> str | None:
        if value is not None and not value.startswith(("http://", "https://")):
            raise ValueError("must be an http:// or https:// URL")
        return value

    @field_validator("extra_headers_env")
    @classmethod
    def _header_names(cls, value: dict[str, str]) -> dict[str, str]:
        return _check_header_names(value)


class ApiConfig(_Strict):
    max_upload_mb: int = Field(200, ge=1)  # larger uploads are refused (HTTP 413)
    progress_poll_s: float = Field(1.0, gt=0, le=60)  # how often the progress stream looks
    web_dir: Path | None = None  # the built web app (web/dist); the API serves it at /


_HTTP_TOKEN = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_TEAM_NAME = re.compile(TEAM_NAME_PATTERN)
_TEAM_PREFIX = re.compile(r"[A-Za-z0-9._-][A-Za-z0-9._ -]{0,63}")
_HEADER_NAME_HELP = "letters, digits and !#$%&'*+-.^_`|~, without spaces (e.g. X-Remote-User)"


def env_headers(names: dict[str, str]) -> dict[str, str]:
    """{header: variable name} to {header: the variable's value}; validate_config has made
    sure each variable is set."""
    return {header: os.environ.get(var, "") for header, var in names.items()}


def _check_header_names(value: dict[str, str]) -> dict[str, str]:
    for name in value:
        if not _HTTP_TOKEN.fullmatch(name):
            raise ValueError(f"{name!r} is not an HTTP header name: {_HEADER_NAME_HELP}")
    return value


class AuthConfig(_Strict):
    """Spec §3. `none`: anyone who reaches the API may use it. `trusted_header`: a reverse
    proxy authenticates people and passes the user name in `header`; requests without it are
    refused. v1 has no user management (spec §1.3)."""

    mode: Literal["none", "trusted_header"] = "none"
    header: str = "X-Remote-User"
    # A header in which the proxy passes the person's groups, comma-separated (CGL-26). Unset:
    # never read, even when a client sends it, so a proxy that does not set it is not bypassed.
    groups_header: str | None = None
    admin_group: str = "coglossa-admins"  # members of this group are admins (it is no team)
    # CGL-74: which groups become teams. Unset (both): every group. Otherwise a group (or a
    # people file team) is a team if its name starts with the prefix or is on the list,
    # compared as team names are (A-Z in any case). The admin group is never a team.
    team_groups_prefix: str | None = None
    team_groups: list[str] | None = None
    people_file: Path | None = None  # teams and admins (coglossa.people), relative to the config
    # A secret the authenticating proxy adds to every request (header X-Coglossa-Proxy-Secret);
    # requests without it are refused. For an API whose address is reachable without the proxy;
    # without it, coglossa-api and doctor warn when the API is (CGL-61, proxy_bypass_address).
    proxy_secret_env: str | None = None
    logout_url: str | None = None  # the web app links "Sign out" here (the proxy's own page)

    @field_validator("header", "groups_header")
    @classmethod
    def _http_token(cls, value: str | None) -> str | None:
        if value is not None and not _HTTP_TOKEN.fullmatch(value):
            raise ValueError(f"must be an HTTP header name: {_HEADER_NAME_HELP}")
        return value

    @field_validator("team_groups_prefix")
    @classmethod
    def _team_prefix(cls, value: str | None) -> str | None:
        """A prefix no team name could start with would silently leave every group out."""
        if value is not None and not _TEAM_PREFIX.fullmatch(value):
            raise ValueError(
                "must be the start of a team name: 1-64 letters, digits, spaces, '.', '_' or"
                " '-', not starting with a space (e.g. coglossa-)"
            )
        return value

    @field_validator("team_groups")
    @classmethod
    def _team_list(cls, value: list[str] | None) -> list[str] | None:
        for name in value or []:
            if not _TEAM_NAME.fullmatch(strip_name(name)):
                raise ValueError(
                    f"'{name}' is not a team name: use 1-64 letters, digits, spaces, '.', '_'"
                    " or '-'"
                )
        return value

    def team_filter(self) -> TeamFilter:
        """The groups that become teams (coglossa.people.TeamFilter); never the admin group."""
        return TeamFilter.of(self.team_groups_prefix, self.team_groups, self.admin_group)

    def team_rule(self) -> str | None:
        """What a team's name must do, to finish "groups whose names ...", as configured; None
        when no name can be a team (no prefix, and an allowlist that is empty or names only
        the admin group, which is never a team)."""
        parts = []
        if self.team_groups_prefix is not None:
            parts.append(f"start with '{self.team_groups_prefix}'")
        admin_key = team_key(self.admin_group)
        listed = [strip_name(n) for n in self.team_groups or [] if team_key(n) != admin_key]
        if listed:
            parts.append("are " + ", ".join(f"'{n}'" for n in listed))
        return " or ".join(parts) or None


PROXY_SECRET_HEADER = "X-Coglossa-Proxy-Secret"  # coglossa_api.proxy checks it
HTTP_BIND_ENV = "COGLOSSA_HTTP_BIND"  # where compose publishes the app (deploy/compose.yaml)


def is_loopback(host: str) -> bool:
    """127.0.0.0/8, ::1 or localhost (brackets allowed): only this machine can connect."""
    name = host.strip().removeprefix("[").removesuffix("]")
    if name.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


_WILDCARDS = frozenset({"", "0.0.0.0", "::", "[::]"})


def published_address(listen_host: str | None = None) -> str:
    """CGL-61: the address other machines would reach the app on. `listen_host` is the address
    the API binds, None when unknown (doctor). In a container the API binds 0.0.0.0 and what
    counts is where compose publishes the port, COGLOSSA_HTTP_BIND, which compose passes in.
    A loopback `listen_host` wins (nothing else can connect), and so does any other specific
    address (it is reachable there, whatever COGLOSSA_HTTP_BIND says); for every interface,
    COGLOSSA_HTTP_BIND, then `listen_host`, then 0.0.0.0, compose's own default."""
    if listen_host is not None and listen_host.strip() not in _WILDCARDS:
        return listen_host
    return os.environ.get(HTTP_BIND_ENV) or listen_host or "0.0.0.0"


def proxy_bypass_address(auth: AuthConfig, listen_host: str | None = None) -> str | None:
    """CGL-61: with named users and no proxy secret, anyone who reaches the app without the
    sign-in proxy can send any user name. The address they could reach it on, or None when
    they cannot: named users are off, a proxy secret is set, or it is on loopback only."""
    if auth.mode != "trusted_header" or auth.proxy_secret_env:
        return None
    address = published_address(listen_host)
    return None if is_loopback(address) else address


def proxy_bypass_warning(address: str) -> tuple[str, str]:
    """What `proxy_bypass_address` found, and the fix, for coglossa-api and doctor."""
    return (
        "named users (auth.mode: trusted_header) without auth.proxy_secret_env, and the app is "
        f"reachable on {address}: anyone who can reach it there without the sign-in proxy can "
        "claim any user name",
        f"set auth.proxy_secret_env and have the proxy send that secret in {PROXY_SECRET_HEADER}, "
        f"or set {HTTP_BIND_ENV}=127.0.0.1 in .env if the proxy runs on this machine",
    )


def _default_sweep() -> dict[PipelineProfile, bool]:
    return {
        PipelineProfile.SHORT: False,
        PipelineProfile.STANDARD: True,
        PipelineProfile.LONG_FORM: True,
    }


def _default_checkpoints() -> dict[PipelineProfile, bool]:
    return {
        PipelineProfile.SHORT: False,
        PipelineProfile.STANDARD: False,
        PipelineProfile.LONG_FORM: True,
    }


def _default_refine() -> dict[PipelineProfile, bool]:
    return dict.fromkeys(PipelineProfile, False)


MAX_REFINE_ATTEMPTS = 5


class ProfilesConfig(_Strict):
    short_max_words: int = Field(1500, ge=1)
    standard_max_words: int = Field(20000, ge=1)
    checkpoint: dict[PipelineProfile, bool] = Field(default_factory=_default_checkpoints)
    sweep: dict[PipelineProfile, bool] = Field(default_factory=_default_sweep)
    # CGL-159: correct the passages the judge found a major or critical error in, or that score
    # low on meaning, and keep a fix only when it checks out better. Off for every profile by
    # default; both settings are left out of dumps while off, so a config keeps its hash.
    refine: dict[PipelineProfile, bool] = Field(
        default_factory=_default_refine, exclude_if=lambda v: not any(v.values())
    )
    # at most this many refine attempts per passage
    refine_attempts: int = Field(1, ge=1, le=MAX_REFINE_ATTEMPTS, exclude_if=lambda v: v == 1)

    @field_validator("sweep")
    @classmethod
    def _merge_sweep(cls, value: dict[PipelineProfile, bool]) -> dict[PipelineProfile, bool]:
        return {**_default_sweep(), **value}

    @field_validator("refine")
    @classmethod
    def _merge_refine(cls, value: dict[PipelineProfile, bool]) -> dict[PipelineProfile, bool]:
        return {**_default_refine(), **value}

    def refines(self, profile: PipelineProfile) -> bool:
        return self.refine.get(profile, False)

    def refine_on(self) -> bool:
        """Whether any pipeline profile refines."""
        return any(self.refine.values())


class AuditConfig(_Strict):
    store_llm_io: bool = True


_TIER_NAMES = ("A", "B", "C")


class ScorerConfig(_Strict):
    kind: str = "http"  # "http", "none", or a plugin kind from the coglossa.scorers group
    url: str | None = None
    timeout_s: float = Field(300.0, gt=0)
    connect_timeout_s: float = Field(10.0, gt=0)
    max_batch: int = Field(64, ge=1, le=256)
    max_concurrency: int = Field(2, ge=1)  # simultaneous requests to the scorer service
    api_key_env: str | None = None  # sent as "Authorization: Bearer <value>"
    # more headers, each {header name: name of the variable holding its value}, e.g. a
    # hosting platform's own access token in front of the scorer
    extra_headers_env: dict[str, str] = Field(default_factory=dict)

    @field_validator("extra_headers_env")
    @classmethod
    def _header_names(cls, value: dict[str, str]) -> dict[str, str]:
        return _check_header_names(value)


class SignalWeights(_Strict):
    qe: float = Field(ge=0)
    xsim: float = Field(ge=0)
    roundtrip: float = Field(ge=0)
    judge: float = Field(ge=0)
    agreement: float = Field(ge=0)

    def total(self) -> float:
        return self.qe + self.xsim + self.roundtrip + self.judge + self.agreement


def _default_weights() -> dict[str, SignalWeights]:
    return {
        "A": SignalWeights(qe=0.35, xsim=0.10, roundtrip=0.20, judge=0.30, agreement=0.05),
        "B": SignalWeights(qe=0.30, xsim=0.10, roundtrip=0.20, judge=0.30, agreement=0.10),
        "C": SignalWeights(qe=0.10, xsim=0.05, roundtrip=0.30, judge=0.40, agreement=0.15),
    }


def _default_meaning_thresholds() -> dict[str, float]:
    # Calibrated in October 2026 (docs/bench-results-2026-10.md): each flags about one clean
    # passage in ten. The numbers differ by tier because each tier weighs the signals differently.
    return {"A": 86.0, "B": 84.0, "C": 70.0}


def _default_mqm() -> dict[ErrorSeverity, float]:
    return {ErrorSeverity.MINOR: 1.0, ErrorSeverity.MAJOR: 5.0, ErrorSeverity.CRITICAL: 10.0}


class ThresholdsConfig(_Strict):
    # a number applies to every tier; a map ({A: 70, C: 75}) overrides tiers individually
    meaning: dict[str, float] = Field(default_factory=_default_meaning_thresholds)
    style: float = Field(100.0, ge=0, le=100)  # any style error the judge finds (calibrated)

    @field_validator("meaning", mode="before")
    @classmethod
    def _uniform_meaning(cls, value: Any) -> Any:
        if isinstance(value, int | float) and not isinstance(value, bool):
            return dict.fromkeys(_TIER_NAMES, value)
        return value

    @field_validator("meaning")
    @classmethod
    def _merge_meaning(cls, value: dict[str, float]) -> dict[str, float]:
        return {**_default_meaning_thresholds(), **value}


class ScoringConfig(_Strict):
    thresholds: ThresholdsConfig = Field(default_factory=ThresholdsConfig)
    weights_by_tier: dict[str, SignalWeights] = Field(default_factory=_default_weights)
    literary_roundtrip_factor: float = Field(0.5, ge=0, le=1)
    xsim_floor: float = Field(0.5, ge=-1, lt=1)
    mqm_penalties: dict[ErrorSeverity, float] = Field(default_factory=_default_mqm)
    judge_penalty_scale: float = Field(10.0, gt=0)
    length_ratio_band: tuple[float, float] = (0.5, 2.0)
    language_tiers_file: Path | None = None
    # Longer inputs are not sent (MetricX reads 1536 tokens, LaBSE 256); their signal stays null.
    qe_max_chars: int = Field(1500, ge=1)  # source + hypothesis + reference of one QE item
    sim_max_chars: int = Field(800, ge=1)  # each side of one similarity pair
    # CGL-285: a pair of an original and its translation, uploaded as two files, less similar
    # than this (LaBSE cosine) is flagged and not scored. Left out of the config, and so of its
    # hash, at the default.
    alignment_floor: float = Field(0.5, ge=0, le=1, exclude_if=lambda v: v == 0.5)

    @field_validator("weights_by_tier")
    @classmethod
    def _merge_weights(cls, value: dict[str, SignalWeights]) -> dict[str, SignalWeights]:
        return {**_default_weights(), **value}

    @field_validator("mqm_penalties")
    @classmethod
    def _merge_mqm(cls, value: dict[ErrorSeverity, float]) -> dict[ErrorSeverity, float]:
        return {**_default_mqm(), **value}


_OFF = "or false to turn this check off"


def _limit(
    value: Any, what: str, *, whole: bool, off: bool = True, low: float = 0, top: float = math.inf
) -> Any:
    """A subtitle setting checked in plain words (CGL-148): false or null turns a limit off
    (unless not `off`); anything else must be a number above 0 (a whole one for `whole`), from
    `low` (when above 0) to `top`."""
    if value is None or value is False:
        if off:
            return None
        raise PydanticCustomError("subtitle_setting", f"must be {what}; it can't be turned off")
    number = isinstance(value, int | float) and not isinstance(value, bool)
    fine = number and math.isfinite(value) and value > 0 and low <= value <= top
    if fine and whole and value != int(value):
        fine = False
    if not fine:
        raise PydanticCustomError(
            "subtitle_setting",
            f"must be {what}{', ' + _OFF if off else ''}; it is {{value}}",
            {"value": repr(value)},
        )
    return int(value) if whole else float(value)


class MemoryConfig(_Strict):
    """CGL-92: how a set's past approved translations (an imported TMX memory) reach the
    translators and the reviewer. A run of a set with a memory for its languages gives each
    contextual, literal and reconcile prompt up to `examples` of them: those whose original
    is exactly a passage's first, then the closest in meaning, at `min_similarity` or above
    (LaBSE cosine, from the scorer). 0 examples turns the memory off."""

    examples: int = Field(5, ge=0, le=20)
    min_similarity: float = Field(0.8, ge=0.0, le=1.0)


class SubtitlesConfig(_Strict):
    """CGL-148: when a subtitle cue's translation may be too long to read. A limit set to false
    (or null) is not checked. Wide characters (Chinese, Japanese, Korean) count as
    `wide_char_width` characters each."""

    max_chars_per_line: int | None = 42
    max_lines: int | None = 2
    max_chars_per_second: float | None = 20.0
    wide_char_width: float = 2.0

    @field_validator("max_chars_per_line", mode="before")
    @classmethod
    def _chars_per_line(cls, value: Any) -> Any:
        return _limit(value, "a whole number of characters, 1 or more", whole=True)

    @field_validator("max_lines", mode="before")
    @classmethod
    def _lines(cls, value: Any) -> Any:
        return _limit(value, "a whole number of lines, 1 or more", whole=True)

    @field_validator("max_chars_per_second", mode="before")
    @classmethod
    def _chars_per_second(cls, value: Any) -> Any:
        return _limit(
            value, "a number of characters a second above 0, such as 17 or 20", whole=False
        )

    @field_validator("wide_char_width", mode="before")
    @classmethod
    def _wide(cls, value: Any) -> Any:
        return _limit(
            value,
            "how many characters one wide character counts as, from 1 to 4, such as 2",
            whole=False,
            off=False,
            low=1,
            top=4,
        )


class CoglossaConfig(_Strict):
    backends: dict[str, BackendConfig]
    models: dict[str, ModelConfig]
    roles: RolesConfig
    retry: RetryConfig = Field(default_factory=RetryConfig)
    chunking: ChunkingConfig = Field(default_factory=ChunkingConfig)
    profiles: ProfilesConfig = Field(default_factory=ProfilesConfig)
    audit: AuditConfig = Field(default_factory=AuditConfig)
    prompts_dir: Path | None = None
    scorer: ScorerConfig | None = None
    scoring: ScoringConfig = Field(default_factory=ScoringConfig)
    database: DatabaseConfig = Field(default_factory=DatabaseConfig)
    storage: AnyStorageConfig = Field(default_factory=StorageConfig)
    worker: WorkerConfig = Field(default_factory=WorkerConfig)
    api: ApiConfig = Field(default_factory=ApiConfig)
    auth: AuthConfig = Field(default_factory=AuthConfig)
    # CGL-148: left out of dumps at its defaults, so a config without it keeps its hash
    subtitles: SubtitlesConfig = Field(
        default_factory=SubtitlesConfig, exclude_if=lambda v: v == SubtitlesConfig()
    )
    # CGL-92: likewise, so a config that leaves it at its defaults keeps its hash
    memory: MemoryConfig = Field(
        default_factory=MemoryConfig, exclude_if=lambda v: v == MemoryConfig()
    )
    # CGL-196: other models for some language pairs; likewise left out of dumps while empty
    routes: list[RouteConfig] = Field(default_factory=list, exclude_if=lambda v: not v)

    @field_validator(
        "scoring",
        "database",
        "storage",
        "worker",
        "api",
        "auth",
        "subtitles",
        "memory",
        mode="before",
    )
    @classmethod
    def _null_section(cls, value: Any) -> Any:
        return {} if value is None else value

    @field_validator("routes", mode="before")
    @classmethod
    def _null_routes(cls, value: Any) -> Any:
        return [] if value is None else value

    @model_validator(mode="after")
    def _unique_route_names(self) -> "CoglossaConfig":
        seen: set[str] = set()
        for route in self.routes:
            if route.name is not None:
                if route.name in seen:
                    raise ValueError(f"route name '{route.name}' is used twice")
                seen.add(route.name)
        return self

    def route_label(self, index: int) -> str:
        """How messages and reports name a route: its name, else its place (routes[0])."""
        return self.routes[index].name or f"routes[{index}]"

    def route_for(self, source: str | None, target: str) -> int | None:
        """The index of the first route matching the pair; None: `roles` serve it."""
        return next((i for i, r in enumerate(self.routes) if r.matches(source, target)), None)

    def with_route(self, index: int | None) -> "CoglossaConfig":
        """This config with route `index`'s seats in `roles` (None: as `roles` are), and no
        routes, so it resolves to itself."""
        roles = self.roles
        if index is not None:
            roles = roles.model_copy(update=self.routes[index].roles.overrides())
        return self.model_copy(update={"roles": roles, "routes": []})

    def for_pair(self, source: str | None, target: str) -> "CoglossaConfig":
        """The config a run of this pair uses (CGL-196). `source` None: not known yet."""
        if not self.routes:
            return self
        return self.with_route(self.route_for(source, target))

    def route_configs(self) -> list[tuple[str | None, "CoglossaConfig"]]:
        """`roles` (labelled None), then each route applied, by its label."""
        return [(None, self.with_route(None))] + [
            (self.route_label(i), self.with_route(i)) for i in range(len(self.routes))
        ]

    def reads_pictures(self) -> bool:
        """Some seat reads pictures of text: `roles`' ocr or a route's (CGL-160, CGL-196)."""
        return self.roles.ocr is not None or any(r.roles.ocr is not None for r in self.routes)

    def reads_audio(self) -> bool:
        """Some seat hears recordings: `roles`' transcribe or a route's (CGL-198)."""
        return self.roles.transcribe is not None or any(
            r.roles.transcribe is not None for r in self.routes
        )

    def target_configs(self, target: str) -> list["CoglossaConfig"]:
        """`roles` and every route a run into `target` may take, whatever its source."""
        return [self.with_route(None)] + [
            self.with_route(i) for i, r in enumerate(self.routes) if r.matches_target(target)
        ]

    def pre_source_configs(self, source: str | None, target: str) -> list["CoglossaConfig"]:
        """The configs a run may use once its source is known: the one for the pair when the
        source is given; else the one for the target alone and every route naming sources
        that may match after profiling. The chunks, made before profiling, fit them all."""
        if source is not None or not self.routes:
            return [self.for_pair(source, target)]
        return [self.for_pair(None, target)] + [
            self.with_route(i)
            for i, r in enumerate(self.routes)
            if r.source is not None and r.matches_target(target)
        ]

    def picture_reader(self, pairs: list[tuple[str | None, str]]) -> "CoglossaConfig | None":
        """The config whose ocr seat reads the pictures of a file whose runs have `pairs`,
        oldest first (CGL-196, CGL-214); None: no run of it can read pictures. The runs share
        one reading, and any of them may start first, so each must find the same reader: the
        oldest pair's own seats when they read pictures, else the first route that pair may
        take once profiling finds its source. A language added to the set later never changes
        it."""
        return self._file_reader(pairs, "ocr")

    def audio_reader(self, pairs: list[tuple[str | None, str]]) -> "CoglossaConfig | None":
        """The config whose transcribe seat hears a recording whose runs have `pairs`, found
        as picture_reader finds the ocr seat (CGL-252); None: no run of it can hear it."""
        return self._file_reader(pairs, "transcribe")

    def _file_reader(
        self, pairs: list[tuple[str | None, str]], seat: Literal["ocr", "transcribe"]
    ) -> "CoglossaConfig | None":
        for source, target in pairs:
            cfg = self.for_pair(source, target)
            if getattr(cfg.roles, seat) is not None:
                return cfg
            for i in self._reachable_routes(source, target):
                if getattr(self.routes[i].roles, seat) is not None:
                    return self.with_route(i)
        return None

    def _reachable_routes(self, source: str | None, target: str) -> list[int]:
        """The routes naming sources that a run with no source given may take once profiling
        finds one: the first route to match some source the route names. With a source given,
        none: the run's route is known."""
        if source is not None:
            return []
        return [
            i
            for i, r in enumerate(self.routes)
            if r.source is not None and any(self.route_for(code, target) == i for code in r.source)
        ]

    def output_limit(
        self, role: RoleConfig | TranslatorConfig, default: int | None = None
    ) -> int | None:
        """The output token limit for a role's calls: its own max_output_tokens, else `default`
        (the judge's is JUDGE_MAX_OUTPUT_TOKENS), never above its model's; with neither, the
        model's. None: no limit is sent."""
        model = self.models[role.model]
        own = role.max_output_tokens
        if own is None and default is not None and model.max_output_tokens is None:
            # A model without a limit leaves the server to fill what the prompt leaves of the
            # context; a fixed default must leave the prompt room too, or a small context
            # window refuses every call.
            own = min(default, model.context_window // 2)
        limits = [n for n in (own or default, model.max_output_tokens) if n]
        return min(limits) if limits else None


def refine_role(cfg: CoglossaConfig) -> RoleConfig:
    """The role that refines (CGL-159): roles.refine, else the reviewer, as the sweep."""
    return cfg.roles.refine or cfg.roles.reviewer


def report_roles(
    cfg: CoglossaConfig,
    *,
    ocr: str | None = None,
    transcribe: str | None = None,
    profiler: str | None = None,
) -> dict[str, str]:
    """The model of each role a run's report names, by label. Refine (CGL-159) is named only when
    a pipeline profile refines, with the model it uses, so a run without it names what it did
    before. `cfg`: the config the run's pair resolved to (CGL-196); `ocr`, `transcribe` (CGL-198)
    and `profiler`: the models that read its file and profiled it, recorded when a route may
    have changed them (they ran before the source was known); the profiler is named apart from
    profiler_guide only when it differed."""
    roles = {label: model for label, model in cfg.roles.all_roles() if label != "refine"}
    if cfg.profiles.refine_on():
        roles["refine"] = refine_role(cfg).model
    if ocr is not None:
        roles["ocr"] = ocr
    if transcribe is not None:
        roles["transcribe"] = transcribe
    if profiler is not None and profiler != roles["profiler_guide"]:
        roles["profiler"] = profiler
    return roles


def route_names(
    cfg: CoglossaConfig, given_source: str | None, source: str, target: str
) -> tuple[str | None, str | None]:
    """A report's route and profile_route (CGL-196): the route the run's pair took, and the one
    the steps before profiling took with the source it was given, when that was another."""
    if not cfg.routes:
        return None, None
    after, before = cfg.route_for(source, target), cfg.route_for(given_source, target)
    route = cfg.route_label(after) if after is not None else None
    if before == after:
        return route, None
    return route, cfg.route_label(before) if before is not None else ROUTE_NONE


def read_by_ocr(cfg: CoglossaConfig, blocks: list[Any]) -> str | None:
    """The ocr model to record for a file read with `cfg` (CGL-196): its model when the file's
    text came from pictures and routes may have chosen it; None otherwise."""
    if cfg.roles.ocr is None or not any(b.provenance.from_picture for b in blocks):
        return None
    return cfg.roles.ocr.model


def read_by_transcribe(cfg: CoglossaConfig, blocks: list[Any]) -> str | None:
    """The speech model to record for a file read with `cfg` (CGL-198), as read_by_ocr: its
    model when the file's text was heard in a recording; None otherwise."""
    if cfg.roles.transcribe is None or not any(b.provenance.from_audio for b in blocks):
        return None
    return cfg.roles.transcribe.model


# The name of the earlier, reviewed text a kept refine fix leaves as a version to pick
# (CGL-159); no translator may have it while refine is on.
REFINE_ALTERNATIVE = "reviewer"
# The name of the translation a passage had before a person corrected its original (CGL-286),
# left as a version to pick; no translator may have it.
CORRECTION_ALTERNATIVE = "before-correction"


class ConfigIssue(BaseModel):
    level: Literal["error", "warning"]
    message: str


def validate_config(cfg: CoglossaConfig) -> list[ConfigIssue]:
    issues: list[ConfigIssue] = []

    def add(level: Literal["error", "warning"], message: str) -> None:
        issues.append(ConfigIssue(level=level, message=message))

    def add_all(level: Literal["error", "warning"], messages: list[str]) -> None:
        for message in messages:
            add(level, message)

    for name, model in cfg.models.items():
        if model.backend not in cfg.backends:
            add("error", f"model '{name}' references unknown backend '{model.backend}'")
    base_roles = _role_issues(cfg)
    issues += base_roles
    issues += _route_issues(cfg, base_roles)

    for name, backend in cfg.backends.items():
        if backend.api_key_env and os.environ.get(backend.api_key_env) is None:
            add(
                "error",
                f"backend '{name}': environment variable {backend.api_key_env} is not set",
            )

    if isinstance(cfg.storage, S3StorageConfig):
        for var in (cfg.storage.access_key_id_env, cfg.storage.secret_access_key_env):
            if not os.environ.get(var):
                add("error", f"storage: environment variable {var} is not set")

    if cfg.auth.proxy_secret_env and not os.environ.get(cfg.auth.proxy_secret_env):
        add("error", f"auth: environment variable {cfg.auth.proxy_secret_env} is not set")

    worker_vars = [cfg.worker.kick_token_env, *cfg.worker.extra_headers_env.values()]
    for var in worker_vars:
        if var and not os.environ.get(var):
            add("error", f"worker: environment variable {var} is not set")

    if cfg.scorer is not None:
        for var in [cfg.scorer.api_key_env, *cfg.scorer.extra_headers_env.values()]:
            if var and not os.environ.get(var):
                add("error", f"scorer: environment variable {var} is not set")

    if cfg.chunking.target_words > cfg.chunking.max_words:
        add("error", "chunking.target_words must not exceed chunking.max_words")

    if cfg.profiles.short_max_words > cfg.profiles.standard_max_words:
        add("error", "profiles.short_max_words must not exceed profiles.standard_max_words")

    if cfg.scorer is not None and cfg.scorer.kind == "http" and not cfg.scorer.url:
        add("error", "scorer.url is required when scorer.kind is http")
    scoring = cfg.scoring
    for tier, weights in scoring.weights_by_tier.items():
        if tier not in _TIER_NAMES:
            add("error", f"scoring.weights_by_tier: unknown tier '{tier}' (use A, B or C)")
        elif weights.total() <= 0:
            add("error", f"scoring.weights_by_tier: weights for tier {tier} sum to 0")
    for tier, threshold in scoring.thresholds.meaning.items():
        if tier not in _TIER_NAMES:
            add("error", f"scoring.thresholds.meaning: unknown tier '{tier}' (use A, B or C)")
        elif not 0 <= threshold <= 100:
            add("error", f"scoring.thresholds.meaning.{tier} must be between 0 and 100")
    low, high = scoring.length_ratio_band
    if not 0 < low < high:
        add("error", "scoring.length_ratio_band must be [low, high] with 0 < low < high")
    if any(p < 0 for p in scoring.mqm_penalties.values()):
        add("error", "scoring.mqm_penalties must not be negative")
    admin_key = team_key(cfg.auth.admin_group)
    for name in cfg.auth.team_groups or []:
        if team_key(name) == admin_key:  # access.viewer_for leaves it out (CGL-31, CGL-74)
            add(
                "warning",
                f"auth.team_groups lists '{name}', the name of auth.admin_group: that group"
                " makes its members admins and is never a team",
            )
    if cfg.auth.people_file is not None:
        try:
            people = load_people(cfg.auth.people_file)
        except PeopleFileError as e:
            add("error", str(e))
        else:
            for team in people.all_teams():
                if team_key(team) == admin_key:  # access.viewer_for leaves it out (CGL-31)
                    add(
                        "warning",
                        f"people file: team '{team}' has the name of auth.admin_group, so it"
                        " gives its members nothing: list admins under 'admins'",
                    )
    if scoring.language_tiers_file is not None and not scoring.language_tiers_file.is_file():
        add("error", f"language tiers file not found: {scoring.language_tiers_file}")
    return issues


def _role_issues(cfg: CoglossaConfig) -> list[ConfigIssue]:
    """What is wrong with the roles' seats: their models, limits, names, plain-text settings
    and the reliability rules (spec §6.4)."""
    issues: list[ConfigIssue] = []

    def add(level: Literal["error", "warning"], message: str) -> None:
        issues.append(ConfigIssue(level=level, message=message))

    def add_all(level: Literal["error", "warning"], messages: list[str]) -> None:
        for message in messages:
            add(level, message)

    for label, role in cfg.roles.configured():
        model = cfg.models.get(role.model)
        if model is None:
            add("error", f"role '{label}' references unknown model '{role.model}'")
        elif (role.max_output_tokens or 0) > (model.max_output_tokens or float("inf")):
            add(
                "error",
                f"role '{label}': max_output_tokens {role.max_output_tokens} is above model "
                f"'{role.model}''s {model.max_output_tokens}; raise "
                f"models.{role.model}.max_output_tokens or lower the role's",
            )

    seen: set[str] = set()
    for t in cfg.roles.translators():
        if t.name in seen:
            add("error", f"duplicate translator name '{t.name}'")
        seen.add(t.name)
    add_all("error", _plain_issues(cfg.roles))

    diversity_level: Literal["error", "warning"] = "warning" if len(cfg.models) == 1 else "error"
    if cfg.roles.judge is not None and cfg.roles.judge.model == cfg.roles.reviewer.model:
        add(
            diversity_level,
            "judge must use a different model from reviewer (scores are less reliable otherwise)",
        )
    translator_models = {t.model for t in cfg.roles.translators()}
    if cfg.roles.roundtrip is not None and cfg.roles.roundtrip.model in translator_models:
        add(
            diversity_level,
            "roundtrip must use a model that no translator uses "
            "(scores are less reliable otherwise)",
        )
    if any(t.name == CORRECTION_ALTERNATIVE for t in cfg.roles.translators()):
        add(
            "error",
            f"translator name '{CORRECTION_ALTERNATIVE}' is kept for the translation a passage "
            "had before its original was corrected; rename the translator",
        )
    add_all("error", _refine_errors(cfg))
    add_all("warning", _refine_warnings(cfg))
    return issues


def _route_issues(cfg: CoglossaConfig, base: list[ConfigIssue]) -> list[ConfigIssue]:
    """CGL-196: each route's seats checked as `roles` are, naming the route; a problem `roles`
    already has is not repeated for each route. A route whose models leave a chunk no room is
    named here, not when a run of its pair starts."""
    from coglossa.segment.chunking import compute_budget  # it imports this module

    known = {(i.level, i.message) for i in base}
    try:  # a window `roles` already leaves too small is reported when a run starts, as before
        compute_budget(cfg.with_route(None))
        base_budget = None
    except (ConfigError, KeyError) as e:
        base_budget = str(e)
    issues: list[ConfigIssue] = []
    for index in range(len(cfg.routes)):
        routed = cfg.with_route(index)
        label = cfg.route_label(index)
        found = _role_issues(routed)
        issues += [
            ConfigIssue(level=i.level, message=f"route {label}: {i.message}")
            for i in found
            if (i.level, i.message) not in known
        ]
        if any(i.level == "error" for i in found):
            continue
        try:
            compute_budget(routed)
        except ConfigError as e:
            if str(e) != base_budget:
                issues.append(ConfigIssue(level="error", message=f"route {label}: {e}"))
    return issues


def _refine_errors(cfg: CoglossaConfig) -> list[str]:
    """CGL-159: a fix is kept only when the judge finds it better, so refine needs a judge."""
    if not cfg.profiles.refine_on():
        return []
    problems = []
    if cfg.roles.judge is None:
        problems.append(
            "profiles.refine needs roles.judge: a fix is kept only when the judge finds fewer "
            "or milder errors in it; set roles.judge or turn refine off"
        )
    if any(t.name == REFINE_ALTERNATIVE for t in cfg.roles.translators()):
        problems.append(
            f"translator name '{REFINE_ALTERNATIVE}' is kept for the earlier version of a "
            "refined passage while profiles.refine is on; rename the translator"
        )
    return problems


def _refine_warnings(cfg: CoglossaConfig) -> list[str]:
    """CGL-159: `coglossa doctor` warns when the judge would check its own model's fixes."""
    judge = cfg.roles.judge
    if judge is None or not (cfg.profiles.refine_on() or cfg.roles.refine is not None):
        return []
    model = refine_role(cfg).model
    if model != judge.model:
        return []
    return [
        f"refine uses the judge's model '{model}': the judge would check fixes its own model "
        "made, so it may keep fixes it should not; give roles.refine another model"
    ]


def _plain_issues(roles: RolesConfig) -> list[str]:
    """CGL-91: only translators may answer in plain text, and the plain-text settings apply only
    to a translator that does."""
    problems = []
    for name in _JSON_ROLES:
        role = getattr(roles, name)
        if role is None:
            continue
        if role.output == TranslatorOutput.PLAIN:
            problems.append(
                f"roles.{name}: output: plain is for translators only; the {name} must answer "
                "in JSON, so give it a model that can"
            )
        elif role.prompt is not None or role.segments_per_call is not None:
            problems.append(
                f"roles.{name}: prompt and segments_per_call are settings of a translator with "
                "output: plain; remove them"
            )
    ocr = roles.ocr
    if ocr is not None and (
        ocr.output != TranslatorOutput.JSON
        or ocr.prompt is not None
        or ocr.segments_per_call is not None
    ):
        problems.append(
            "roles.ocr: output, prompt and segments_per_call are settings of a translator; the "
            "ocr role takes only model and max_output_tokens"
        )
    transcribe = roles.transcribe
    if transcribe is not None and (
        transcribe.output != TranslatorOutput.JSON
        or transcribe.prompt is not None
        or transcribe.segments_per_call is not None
        or transcribe.max_output_tokens is not None
    ):
        problems.append(
            "roles.transcribe: output, prompt, segments_per_call and max_output_tokens are "
            "settings of a model that writes; the transcribe role takes only model"
        )
    for name in ("literal_translator", "contextual_translator"):
        role = getattr(roles, name)
        if role.output == TranslatorOutput.JSON and role.prompt is not None:
            problems.append(
                f"roles.{name}: prompt applies only with output: plain; a translator with a "
                "JSON prompt of your own goes under extra_translators"
            )
    for t in roles.translators():
        if not t.plain and t.segments_per_call is not None:
            problems.append(
                f"translator '{t.name}': segments_per_call applies only with output: plain"
            )
    return problems


def _first_error(e: ValidationError) -> str:
    """One line for an operator (spec: every message is one line): the first problem with its
    location, and how many more there are."""
    errors = e.errors()
    first = errors[0]
    where = ".".join(str(part) for part in first["loc"]) or "(top level)"
    return f"{where}: {first['msg']}{_more(len(errors) - 1)}"


def _more(count: int) -> str:
    return f" (and {count} more problem{'s' if count > 1 else ''})" if count else ""


def _resolve(cfg: CoglossaConfig, base: Path, *keys: str) -> CoglossaConfig:
    """Return cfg with the path at the nested field `keys` resolved against `base`.
    A field that is not set (None) is left alone."""
    head, *rest = keys
    value = getattr(cfg, head)
    if rest:
        return cfg.model_copy(update={head: _resolve(value, base, *rest)})
    if value is None:
        return cfg
    return cfg.model_copy(update={head: (base / value).resolve()})


def load_config(path: Path) -> tuple[CoglossaConfig, list[ConfigIssue]]:
    if not path.is_file():
        raise ConfigError(f"config file not found: {path}")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise ConfigError(f"{path}: invalid YAML: {' '.join(str(e).split())}") from e
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError(f"cannot read config file {path}: {e}") from e
    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: top level must be a mapping of sections")
    try:
        cfg = CoglossaConfig.model_validate(raw)
    except ValidationError as e:
        raise ConfigError(f"{path}: {_first_error(e)}") from e
    # Relative paths are relative to the config file. Resolving them makes the config hash
    # independent of how the config path was spelled (relative, absolute, via a symlink).
    base = path.resolve().parent
    cfg = _resolve(cfg, base, "prompts_dir")
    cfg = _resolve(cfg, base, "api", "web_dir")
    cfg = _resolve(cfg, base, "scoring", "language_tiers_file")
    cfg = _resolve(cfg, base, "auth", "people_file")
    if isinstance(cfg.storage, StorageConfig):
        cfg = _resolve(cfg, base, "storage", "path")
    issues = validate_config(cfg)
    errors = [i.message for i in issues if i.level == "error"]
    if errors:
        raise ConfigError(f"{path}: {errors[0]}{_more(len(errors) - 1)}")
    return cfg, issues


# Operational sections: tuning the deployment never reads as a config change.
_OPERATIONAL_SECTIONS = {"database", "storage", "worker", "api", "auth"}
# credentials for reaching the scorer: they do not shape output, and leaving them out keeps the
# hash of a config without them what it was before they existed
_SCORER_CREDENTIALS = {"api_key_env", "extra_headers_env"}


def config_hash(cfg: CoglossaConfig) -> str:
    """Identifies the settings that shape output; operational sections are excluded."""
    exclude: dict[str, Any] = dict.fromkeys(_OPERATIONAL_SECTIONS, True)
    exclude["scorer"] = _SCORER_CREDENTIALS
    # `stream` counts only when turned off, so a config that leaves it at its default keeps the
    # hash it had before the setting existed
    exclude["backends"] = {name: {"stream"} for name, b in cfg.backends.items() if b.stream}
    dump = cfg.model_dump_json(exclude=exclude)
    digest = hashlib.sha256(dump.encode("utf-8"))
    # The tiers file's path is in the dump; its content shapes the scores too. With no file set
    # nothing is added, so such a config keeps the hash it had before. A file that cannot be read
    # adds nothing either: loading it fails with its own message.
    tiers_file = cfg.scoring.language_tiers_file
    if tiers_file is not None:
        try:
            tiers_content = tiers_file.read_bytes()
        except OSError:
            tiers_content = None
        if tiers_content is not None:
            digest.update(b"\0language_tiers_file\0" + tiers_content)
    return digest.hexdigest()[:16]

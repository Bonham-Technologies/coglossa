"""CGL-161: a plain translator's template can name the languages by their bare codes, so a
model that expects codes in a fixed format, such as TranslateGemma, can take a seat."""

import pytest

from coglossa.config import validate_config
from coglossa.languages import base_code
from coglossa.prompts.check import validate_prompts
from coglossa.prompts.library import PromptLibrary
from coglossa.stages.plain import plain_vars
from coglossa.stages.translate import translate_chunk
from tests.conftest import BASE_CONFIG, build_config
from tests.stages.test_plain import GUIDE, PROFILE, _ci, _ctx, _plain_requests

GEMMA = {"name": "gemma", "prompt": "translategemma", "model": "model-b", "output": "plain"}


@pytest.mark.parametrize(
    ("tag", "base"),
    [
        ("zh-Hans", "zh"),
        ("pt-BR", "pt"),
        ("en", "en"),
        ("sr-Latn-RS", "sr"),
        ("FIL", "fil"),
        ("pt_BR", "pt"),  # the API takes either separator (LANGUAGE_CODE_PATTERN)
        ("zh_Hant_TW", "zh"),
    ],
)
def test_the_base_code_is_the_language_subtag(tag, base):
    assert base_code(tag) == base


def test_a_plain_template_sees_the_codes_as_configured_and_their_base():
    variables = plain_vars("de-AT", "zh-Hans", "Grüß Gott.")
    assert {k: variables[k] for k in variables if k.endswith("_code")} == {
        "source_code": "de-AT",
        "target_code": "zh-Hans",
        "source_base_code": "de",
        "target_base_code": "zh",
    }


def test_the_codes_reach_a_template_bare_while_lang_variables_stay_labels(tmp_path):
    template = tmp_path / "codes" / "v1.j2"
    template.parent.mkdir()
    template.write_text(
        "{{ source_code }}|{{ target_code }}|{{ source_base_code }}|{{ target_base_code }}|"
        "{{ source_lang }}|{{ target_lang }}",
        encoding="utf-8",
    )
    text = PromptLibrary(tmp_path).render("codes", **plain_vars("ha", "zh-Hans", "x")).text
    assert text == (
        "ha|zh-Hans|ha|zh|Hausa (ha)|Chinese, in Simplified Chinese characters (zh-Hans)"
    )


# AC3: a template written for CGL-91's variables renders byte for byte as it did before.
HUNYUAN = "Translate into {{ target_language }} only ({{ source_lang }} source).\n\n{{ text }}\n"


def test_an_existing_custom_template_renders_as_before(tmp_path):
    template = tmp_path / "hunyuan_mt" / "v1.j2"
    template.parent.mkdir()
    template.write_text(HUNYUAN, encoding="utf-8")
    library = PromptLibrary(tmp_path)
    text = library.render("hunyuan_mt", **plain_vars("de", "zh-Hans", "Guten Tag.")).text
    assert text == (
        "Translate into Chinese, in Simplified Chinese characters only (German (de) source)."
        "\n\nGuten Tag."
    )
    builtin = library.render("plain", **plain_vars("de", "zh-Hans", "Guten Tag.\nWie geht es?"))
    assert builtin.text == (
        "Translate the following segment into Chinese, in Simplified Chinese characters, "
        "without additional explanation.\n\nGuten Tag.\nWie geht es?"
    )


def test_the_builtin_translategemma_template_uses_the_delimiter_format():
    rendered = PromptLibrary().render("translategemma", **plain_vars("en", "zh-Hans", "Hello."))
    assert (rendered.version, rendered.text) == (
        1,
        "<<<source>>>en<<<target>>>zh<<<text>>>Hello.",
    )


async def test_a_translategemma_seat_sends_the_delimiter_format(
    make_config, make_runner, fake_backend
):
    roles = {**BASE_CONFIG["roles"], "extra_translators": [GEMMA]}
    runner = make_runner(make_config(roles=roles))
    candidates, errors = await translate_chunk(
        _ctx(runner), PROFILE, GUIDE, _ci("Guten Tag.", "Wie geht es?")
    )
    assert errors == []
    assert [c.text for c in candidates if c.translator == "gemma"] == [
        "[plain] Guten Tag.",
        "[plain] Wie geht es?",
    ]
    assert [r.messages[0].content for r in _plain_requests(fake_backend)] == [
        "<<<source>>>de<<<target>>>zh<<<text>>>Guten Tag.",
        "<<<source>>>de<<<target>>>zh<<<text>>>Wie geht es?",
    ]


def test_a_config_with_a_translategemma_seat_is_valid_and_its_prompt_renders():
    cfg = build_config(roles={**BASE_CONFIG["roles"], "extra_translators": [GEMMA]})
    assert [i for i in validate_config(cfg) if i.level == "error"] == []
    validate_prompts(cfg, PromptLibrary(cfg.prompts_dir))  # raises if it cannot render

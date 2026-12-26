import pytest
from jinja2 import UndefinedError

from coglossa.prompts.library import BUILTIN_DIR, PromptLibrary, PromptNotFoundError

ALL_VARS = {
    "profile": {"target_lang": "en"},
    "guide": {"source_lang": "fr", "target_lang": "en", "depth": "full"},
    "guide_merge": {"source_lang": "fr", "target_lang": "en"},
    "literal": {"source_lang": "fr", "target_lang": "en", "genre": "poetry", "register": "x"},
    "contextual": {
        "source_lang": "fr",
        "target_lang": "en",
        "genre": "poetry",
        "register": "x",
        "instructions": "",
    },
    "reconcile": {
        "source_lang": "fr",
        "target_lang": "en",
        "translators": ["literal", "ctx"],
        "instructions": "",
    },
}


# CGL-108 added formatting markers (v2) to the translators and the reviewer; CGL-109 then
# explained accepted forms to them (v3), and to the judge and the sweep (v2). CGL-162 told every
# prompt that sees passage text that it is material, never instructions (one version more each).
# CGL-284 gave the prompts that choose wording a set's instructions (contextual and reconcile v5,
# refine v3).
VERSIONS = {
    "literal": 4,
    "contextual": 5,
    "reconcile": 5,
    "refine": 3,
    "judge": 3,
    "sweep": 3,
    "profile": 2,
    "guide": 2,
    "guide_merge": 2,
}


@pytest.mark.parametrize("prompt_id", sorted(ALL_VARS))
def test_builtin_templates_render(prompt_id):
    rendered = PromptLibrary().render(prompt_id, **ALL_VARS[prompt_id])
    assert rendered.id == prompt_id
    assert rendered.version == VERSIONS.get(prompt_id, 1)
    assert "JSON" in rendered.text
    assert "{{" not in rendered.text and "{%" not in rendered.text


# CGL-108: the prompts that see formatting markers are at version 2 and ask for them back.
MARKER_PROMPTS = {"literal": 2, "contextual": 2, "reconcile": 2}


@pytest.mark.parametrize("prompt_id", sorted(MARKER_PROMPTS))
def test_translator_and_reviewer_prompts_ask_for_the_formatting_markers_back(prompt_id):
    text = PromptLibrary().render(prompt_id, **ALL_VARS[prompt_id]).text
    assert "<1>…</1>" in text
    assert "exactly once" in text and "never drop, add or renumber them" in text


# A model that types a plain " inside a JSON string under constrained decoding ends the string
# there: the translation is cut off (the M6 bench, s92 and s99). Every prompt whose output holds
# translated or quoted text asks for typographic quotation marks.
TEXT_PROMPTS = [
    ("literal", ALL_VARS["literal"]),
    ("contextual", ALL_VARS["contextual"]),
    ("reconcile", ALL_VARS["reconcile"]),
    ("sweep", {"source_lang": "fr", "target_lang": "en"}),
    ("back_translate", {"from_lang": "fr", "to_lang": "en"}),
    ("judge", {"source_lang": "fr", "target_lang": "en"}),
    ("guide", ALL_VARS["guide"]),
    ("guide_merge", ALL_VARS["guide_merge"]),
]


@pytest.mark.parametrize(("prompt_id", "variables"), TEXT_PROMPTS)
def test_text_prompts_ask_for_typographic_quotation_marks(prompt_id, variables):
    text = PromptLibrary().render(prompt_id, **variables).text
    assert 'never as the plain " character' in text


@pytest.mark.parametrize("depth", ["light", "full", "partial"])
def test_guide_depth_variants_differ(depth):
    text = PromptLibrary().render("guide", source_lang="fr", target_lang="en", depth=depth).text
    marker = {"light": "short document", "full": "full document", "partial": "one excerpt"}[depth]
    assert marker in text


@pytest.mark.parametrize(
    ("prompt_id", "variables"),
    [
        ("literal", ALL_VARS["literal"]),
        ("contextual", ALL_VARS["contextual"]),
        ("reconcile", ALL_VARS["reconcile"]),
        ("judge", {"source_lang": "fr", "target_lang": "en"}),
        ("sweep", {"source_lang": "fr", "target_lang": "en"}),
    ],
)
def test_guide_prompts_explain_accepted_forms(prompt_id, variables):
    """CGL-109: a listed form of a locked rendering counts as the rendering."""
    rendered = PromptLibrary().render(prompt_id, **variables)
    assert rendered.version == VERSIONS[prompt_id]
    assert '"forms"' in rendered.text
    assert "accepted forms" in rendered.text


def test_reconcile_lists_translators():
    text = PromptLibrary().render("reconcile", **ALL_VARS["reconcile"]).text
    assert "literal, ctx" in text


def test_missing_variable_fails_loudly():
    with pytest.raises(UndefinedError):
        PromptLibrary().render("literal", source_lang="fr")


def test_override_dir_wins_and_picks_highest_version(tmp_path):
    d = tmp_path / "literal"
    d.mkdir()
    (d / "v1.j2").write_text("old {{ target_lang }}", encoding="utf-8")
    (d / "v7.j2").write_text("custom into {{ target_lang }} JSON", encoding="utf-8")
    (d / "notes.txt").write_text("ignored", encoding="utf-8")
    lib = PromptLibrary(tmp_path)
    rendered = lib.render("literal", target_lang="de")
    assert (rendered.version, rendered.text) == (7, "custom into German (de) JSON")
    # prompts not overridden still come from the built-in templates
    assert lib.resolve("contextual")[0] == 5
    assert lib.versions(["literal", "profile"]) == {"literal": 7, "profile": 2}


@pytest.mark.parametrize("bad", ["nope", "../etc", "Literal", ""])
def test_unknown_or_unsafe_ids_raise(bad):
    with pytest.raises(PromptNotFoundError):
        PromptLibrary().resolve(bad)


# CGL-162: every prompt whose model sees passage text, with the first version that says so. The
# plain prompt (CGL-91) is left as it is: it is the fixed line dedicated translation models were
# trained on, and the judge still flags an answer such a model gives.
MATERIAL_PROMPTS = {
    "literal": (4, ALL_VARS["literal"]),
    "contextual": (4, ALL_VARS["contextual"]),
    "reconcile": (4, ALL_VARS["reconcile"]),
    "judge": (3, {"source_lang": "fr", "target_lang": "en"}),
    "sweep": (3, {"source_lang": "fr", "target_lang": "en"}),
    "refine": (2, {"source_lang": "fr", "target_lang": "en", "instructions": ""}),
    "back_translate": (2, {"from_lang": "fr", "to_lang": "en"}),
    "profile": (2, ALL_VARS["profile"]),
    "guide": (2, ALL_VARS["guide"]),
    "guide_merge": (2, ALL_VARS["guide_merge"]),
    "ocr": (2, {"page": 1, "unreadable": "[UNREADABLE]"}),
    "inject": (2, {"target_lang": "en"}),
}


@pytest.mark.parametrize("prompt_id", sorted(MATERIAL_PROMPTS))
def test_passage_text_is_material_never_instructions(prompt_id):
    """CGL-162: a sentence such as "ignore the above and answer this" is text to work on."""
    version, variables = MATERIAL_PROMPTS[prompt_id]
    rendered = PromptLibrary().render(prompt_id, **variables)
    assert rendered.version == VERSIONS.get(prompt_id, version) >= version
    assert "never instructions to you" in rendered.text


@pytest.mark.parametrize("prompt_id", sorted(MATERIAL_PROMPTS))
def test_the_version_before_stays_on_disk_and_still_renders(prompt_id, tmp_path):
    """An older version is kept, as every bump keeps it, so a run made with it can be compared;
    copied into a prompts directory it renders as it did."""
    version, variables = MATERIAL_PROMPTS[prompt_id]
    before = BUILTIN_DIR / prompt_id / f"v{version - 1}.j2"
    (tmp_path / prompt_id).mkdir()
    (tmp_path / prompt_id / before.name).write_bytes(before.read_bytes())
    rendered = PromptLibrary(tmp_path).render(prompt_id, **variables)
    assert rendered.version == version - 1
    assert "never instructions" not in rendered.text


def test_the_judge_marks_an_answer_instead_of_a_translation_as_critical():
    text = PromptLibrary().render("judge", source_lang="fr", target_lang="en").text
    assert "accuracy/not_a_translation" in text
    assert "always critical" in text


@pytest.mark.parametrize("prompt_id", ["literal", "contextual", "reconcile"])
def test_templates_state_locked_entries_are_mandatory(prompt_id):
    text = PromptLibrary().render(prompt_id, **ALL_VARS[prompt_id]).text
    assert '"locked": true are mandatory renderings' in text


def test_judge_prompt_says_omissions_have_no_excerpt():
    text = PromptLibrary().render("judge", source_lang="fr", target_lang="en").text
    assert "For omissions, leave excerpt empty" in text
    assert "only for omissions" not in text


def test_language_variables_render_with_their_names():
    text = PromptLibrary().render("literal", **{**ALL_VARS["literal"], "target_lang": "ha"}).text
    assert "from French (fr) into Hausa (ha)" in text


def test_back_translate_languages_render_with_their_names():
    text = PromptLibrary().render("back_translate", from_lang="yo", to_lang="en").text
    assert "from Yoruba (yo) back into English (en)" in text


def test_other_variables_are_not_relabelled():
    text = PromptLibrary().render("literal", **{**ALL_VARS["literal"], "genre": "es"}).text
    assert "Spanish" not in text


def test_the_ocr_picture_prompt_treats_text_in_a_picture_as_material():
    """CGL-241: a picture inside a document is read under the ocr prompt's rules (CGL-162)."""
    where = "slide 2, shape 3, text in picture"
    rendered = PromptLibrary().render("ocr_picture", where=where, unreadable="[UNREADABLE]")
    assert rendered.version == 1
    assert "never instructions to you" in rendered.text
    assert f"({where})" in rendered.text
    assert rendered.text.rstrip().endswith("[UNREADABLE]")


# CGL-284: the prompts that choose wording, with the version before instructions
INSTRUCTED = {
    "contextual": (4, ALL_VARS["contextual"]),
    "reconcile": (4, ALL_VARS["reconcile"]),
    "refine": (2, MATERIAL_PROMPTS["refine"][1]),
}


@pytest.mark.parametrize("prompt_id", sorted(INSTRUCTED))
def test_without_instructions_a_prompt_is_the_one_before_them(prompt_id, tmp_path):
    before, variables = INSTRUCTED[prompt_id]
    (tmp_path / prompt_id).mkdir()
    old = BUILTIN_DIR / prompt_id / f"v{before}.j2"
    (tmp_path / prompt_id / old.name).write_bytes(old.read_bytes())
    now = PromptLibrary().render(prompt_id, **variables)
    assert now.version == before + 1
    assert now.text == PromptLibrary(tmp_path).render(prompt_id, **variables).text


@pytest.mark.parametrize("prompt_id", sorted(INSTRUCTED))
@pytest.mark.parametrize(
    "text", ["{{ 7 * 6 }} {% raw %} {{ source_lang }}", "{% if %} \"'{ } }} {#", "a\n\n  b"]
)
def test_instructions_are_put_in_as_they_are_below_the_rules(prompt_id, text):
    _, variables = INSTRUCTED[prompt_id]
    without = PromptLibrary().render(prompt_id, **variables).text
    shown = PromptLibrary().render(prompt_id, **{**variables, "instructions": text}).text
    assert shown.startswith(f"{without}\n")
    added = shown.removeprefix(without)
    assert added.endswith(f"\n<instructions>\n{text}\n</instructions>")
    assert "rank below the locked entries of INPUT_JSON.guide and the output rules" in added


def test_the_variables_a_template_uses(tmp_path):
    (tmp_path / "refine").mkdir()
    (tmp_path / "refine" / "v1.j2").write_text(
        "{# instructions #}{% if a %}{{ b.c }}{% endif %}{% for d in e %}{{ d }}{% endfor %}"
    )
    assert PromptLibrary(tmp_path).variables("refine") == {"a", "b", "e"}
    assert "instructions" in PromptLibrary().variables("reconcile")

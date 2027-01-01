import pytest

from coglossa.config import ConfigError
from coglossa.prompts.check import validate_prompts
from coglossa.prompts.library import PromptLibrary
from tests.conftest import BASE_CONFIG, build_config


def test_builtin_prompts_are_valid():
    cfg = build_config()
    validate_prompts(cfg, PromptLibrary())


def test_unknown_translator_prompt():
    cfg = build_config(
        roles={
            **build_config().roles.model_dump(mode="json"),
            "extra_translators": [{"name": "x", "prompt": "nope", "model": "model-b"}],
        }
    )
    with pytest.raises(ConfigError, match="prompt 'nope'"):
        validate_prompts(cfg, PromptLibrary())


def test_override_template_with_undefined_variable(tmp_path):
    (tmp_path / "reconcile").mkdir()
    (tmp_path / "reconcile" / "v2.j2").write_text("Hello {{ nonsense }}", encoding="utf-8")
    with pytest.raises(ConfigError, match="prompt 'reconcile'.*nonsense"):
        validate_prompts(build_config(), PromptLibrary(tmp_path))


def test_override_template_with_syntax_error(tmp_path):
    (tmp_path / "profile").mkdir()
    (tmp_path / "profile" / "v2.j2").write_text("{% if %}", encoding="utf-8")
    with pytest.raises(ConfigError, match="prompt 'profile'"):
        validate_prompts(build_config(), PromptLibrary(tmp_path))


def test_judge_prompt_checked_only_when_role_set(make_config, tmp_path):
    cfg = make_config(roles={**BASE_CONFIG["roles"], "judge": {"model": "model-b"}})
    validate_prompts(cfg, PromptLibrary())  # the built-in judge template renders
    broken = tmp_path / "judge"
    broken.mkdir()
    (broken / "v2.j2").write_text("{{ nope }}", encoding="utf-8")
    with pytest.raises(ConfigError, match="prompt 'judge'"):
        validate_prompts(cfg, PromptLibrary(tmp_path))
    validate_prompts(make_config(), PromptLibrary(tmp_path))  # no judge role -> not checked


def test_back_translate_prompt_checked_only_when_role_set(make_config, tmp_path):
    models = {**BASE_CONFIG["models"], "model-c": {"backend": "fake", "context_window": 32768}}
    cfg = make_config(
        models=models, roles={**BASE_CONFIG["roles"], "roundtrip": {"model": "model-c"}}
    )
    validate_prompts(cfg, PromptLibrary())  # the built-in back_translate template renders
    broken = tmp_path / "back_translate"
    broken.mkdir()
    (broken / "v2.j2").write_text("{{ nope }}", encoding="utf-8")
    with pytest.raises(ConfigError, match="prompt 'back_translate'"):
        validate_prompts(cfg, PromptLibrary(tmp_path))
    validate_prompts(make_config(), PromptLibrary(tmp_path))  # no roundtrip role -> not checked


def test_run_prompt_ids_lists_optional_roles_when_set(make_config):
    from coglossa.prompts.check import run_prompt_ids

    cfg = make_config()
    assert run_prompt_ids(cfg) == [
        "profile",
        "guide",
        "guide_merge",
        "reconcile",
        "sweep",
        "literal",
        "contextual",
    ]
    roles = {
        **cfg.roles.model_dump(),
        "judge": {"model": "model-b"},
        "roundtrip": {"model": "model-b"},
    }
    with_roles = make_config(roles=roles)
    assert run_prompt_ids(with_roles)[-2:] == ["judge", "back_translate"]


def test_validate_prompts_renders_sweep(make_config, tmp_path):
    import pytest

    from coglossa.config import ConfigError
    from coglossa.prompts.check import validate_prompts
    from coglossa.prompts.library import PromptLibrary

    (tmp_path / "sweep").mkdir()
    (tmp_path / "sweep" / "v9.j2").write_text("{{ missing_variable }}", encoding="utf-8")
    with pytest.raises(ConfigError, match="sweep"):
        validate_prompts(make_config(), PromptLibrary(tmp_path))


def test_the_refine_prompt_is_checked_and_named_only_when_refine_is_on(make_config):
    """CGL-159: a run without refine names the prompts it did before."""
    from coglossa.prompts.check import run_prompt_ids, validate_prompts
    from coglossa.prompts.library import PromptLibrary

    off = make_config()
    on = make_config(profiles={"refine": {"long-form": True}})
    assert "refine" not in run_prompt_ids(off)
    assert run_prompt_ids(on)[-1] == "refine"
    rendered: list[str] = []

    class Recording(PromptLibrary):
        def render(self, prompt_id, **variables):
            rendered.append(prompt_id)
            return super().render(prompt_id, **variables)

    validate_prompts(off, Recording())
    assert "refine" not in rendered
    validate_prompts(on, Recording())
    assert rendered.count("refine") == 2  # with instructions and without (CGL-284)


def _plain_seat(tmp_path, body):
    (tmp_path / "mine").mkdir()
    (tmp_path / "mine" / "v1.j2").write_text(body, encoding="utf-8")
    seat = {"name": "mt", "prompt": "mine", "model": "model-b", "output": "plain"}
    return build_config(
        prompts_dir=str(tmp_path), roles={**BASE_CONFIG["roles"], "extra_translators": [seat]}
    )


def test_a_plain_template_with_an_unknown_variable_names_it_and_what_it_can_use(tmp_path):
    # CGL-243
    cfg = _plain_seat(tmp_path, "{{ glossary }}\n\n{{ text }}")
    with pytest.raises(ConfigError) as caught:
        validate_prompts(cfg, PromptLibrary(cfg.prompts_dir))
    assert str(caught.value) == (
        "prompt 'mine' is unusable: it uses an unknown variable ('glossary' is undefined); a "
        "plain translator's template can use source_lang, target_lang, source_language, "
        "target_language, source_code, target_code, source_base_code, target_base_code, text, "
        "terms, context_before, style"
    )


def test_a_plain_template_using_terms_context_and_style_renders(tmp_path):
    cfg = _plain_seat(
        tmp_path,
        "{% if terms %}{% for t in terms %}{{ t.source }}: {{ t.target }}"
        "{% if t.locked %}!{% endif %}\n{% endfor %}{% endif %}"
        "{{ context_before }} {{ style }}\n\n{{ text }}",
    )
    validate_prompts(cfg, PromptLibrary(cfg.prompts_dir))


def test_a_plain_template_is_also_rendered_without_terms(tmp_path):
    cfg = _plain_seat(tmp_path, "{{ terms[0].source }}\n\n{{ text }}")
    with pytest.raises(ConfigError, match="prompt 'mine' is unusable: it uses an unknown"):
        validate_prompts(cfg, PromptLibrary(cfg.prompts_dir))


def test_a_plain_template_with_a_syntax_error_is_unusable(tmp_path):
    cfg = _plain_seat(tmp_path, "{% if terms %}")
    with pytest.raises(ConfigError, match="prompt 'mine' is unusable: Unexpected end"):
        validate_prompts(cfg, PromptLibrary(cfg.prompts_dir))


@pytest.mark.parametrize("body", ["{% if instructions %}{{ x }}{% endif %}", "{{ x }}"])
@pytest.mark.parametrize("prompt_id", ["contextual", "reconcile", "refine"])
def test_the_prompts_that_choose_wording_render_with_and_without_instructions(
    prompt_id, body, make_config, tmp_path
):
    """CGL-284: a template broken only when a set has instructions is found before a run."""
    cfg = make_config(profiles={"refine": {"short": True}})
    (tmp_path / prompt_id).mkdir()
    template = tmp_path / prompt_id / "v1.j2"
    template.write_text(body, encoding="utf-8")
    with pytest.raises(ConfigError, match=f"prompt '{prompt_id}' is unusable.*'x' is undefined"):
        validate_prompts(cfg, PromptLibrary(tmp_path))
    template.write_text("A customer's own, without them.", encoding="utf-8")
    validate_prompts(cfg, PromptLibrary(tmp_path))


def test_the_literal_prompt_has_no_instructions_to_use(make_config, tmp_path):
    (tmp_path / "literal").mkdir()
    (tmp_path / "literal" / "v1.j2").write_text("{{ instructions }}", encoding="utf-8")
    with pytest.raises(ConfigError, match="prompt 'literal' is unusable"):
        validate_prompts(make_config(), PromptLibrary(tmp_path))


@pytest.mark.parametrize("prompt", ["memory", "guide_memory"])
def test_the_prompts_about_past_translations_are_tried_when_a_run_may_use_them(tmp_path, prompt):
    (tmp_path / prompt).mkdir()
    (tmp_path / prompt / "v1.j2").write_text("{{ x }}", encoding="utf-8")
    cfg = build_config(prompts_dir=str(tmp_path))
    with pytest.raises(ConfigError, match=f"prompt '{prompt}' is unusable"):
        validate_prompts(cfg, PromptLibrary(cfg.prompts_dir))
    off = build_config(prompts_dir=str(tmp_path), memory={"examples": 0})
    validate_prompts(off, PromptLibrary(off.prompts_dir))

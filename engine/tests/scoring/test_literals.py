import re

import pytest

from coglossa.scoring.literals import (
    CODE,
    Changed,
    LiteralMismatch,
    Missing,
    find_literals,
    literal_check,
)

# --- web addresses ----------------------------------------------------------------------------


def test_a_changed_web_address_is_flagged_with_both_values():
    found = literal_check(
        "See https://example.com/docs/setup for details.",
        "Voir https://example.com/fr/docs/setup pour plus de détails.",
    )
    assert found == LiteralMismatch(
        changed=(
            Changed("link", "https://example.com/docs/setup", "https://example.com/fr/docs/setup"),
        )
    )
    assert found.as_evidence() == {
        "changed": [
            {
                "kind": "link",
                "source": "https://example.com/docs/setup",
                "translation": "https://example.com/fr/docs/setup",
            }
        ],
        "missing": [],
    }
    assert "https://example.com/docs/setup" in found.explanation()
    assert "https://example.com/fr/docs/setup" in found.explanation()


def test_a_missing_web_address_is_flagged():
    found = literal_check("Read www.example.org/guide first.", "Lisez d'abord le guide.")
    assert found == LiteralMismatch(missing=(Missing("link", "www.example.org/guide"),))
    assert "www.example.org/guide" in found.explanation()


def test_an_identical_web_address_is_not_flagged():
    assert (
        literal_check(
            "Go to https://example.com/a?b=1&c=2#top now.",
            "Allez sur https://example.com/a?b=1&c=2#top maintenant.",
        )
        is None
    )


@pytest.mark.parametrize(
    ("source", "translation"),
    [
        # trailing sentence punctuation is not part of the address
        ("Visit https://example.com/page.", "Besuchen Sie https://example.com/page!"),
        ("Visit https://example.com/page, then log in.", "Visitez https://example.com/page puis"),
        ("(see https://example.com/a_(b))", "(voir https://example.com/a_(b))"),
        ("(see https://example.com/page)", "voir https://example.com/page"),
        ("Visit https://example.com/page.", "请访问https://example.com/page。"),
        ("Visit www.example.com today.", "今天访问www.example.com。"),
        ('He said "https://example.com/x".', "Er sagte „https://example.com/x“."),
        ("[the docs](https://example.com/d)", "[la doc](https://example.com/d)"),
        ("<https://example.com/x>", "«https://example.com/x»"),
    ],
)
def test_addresses_next_to_punctuation_or_other_scripts_are_read_the_same(source, translation):
    assert literal_check(source, translation) is None


@pytest.mark.parametrize(
    ("source", "translation"),
    [
        (r"$v = \text{speed}$", r"$v = \text{vitesse}$"),
        (r"\section*{Introduction}", r"\section*{Einleitung}"),
        (r"\href{https://example.com}{docs}", r"\href{https://example.com}{la doc}"),
        (r"\textbf[x]{bold}", r"\textbf[x]{gras}"),
    ],
)
def test_the_arguments_of_a_latex_command_are_not_placeholders(source, translation):
    assert literal_check(source, translation) is None


@pytest.mark.parametrize(
    ("text", "placeholder"),
    [
        ("Hello {name}", "{name}"),
        ("x{0}", "{0}"),  # a word right before the brace: still a placeholder
        ("file{0}.txt", "{0}"),
        (r"Line\n{name}", "{name}"),  # a one-letter escape is not a LaTeX command
        (r"\x{{var}}", "{{var}}"),  # double braces are template placeholders anywhere
    ],
)
def test_braces_after_a_word_or_an_escape_are_still_placeholders(text, placeholder):
    assert [lit.text for lit in find_literals(text)] == [placeholder]


def test_a_long_run_of_closing_brackets_is_trimmed_in_linear_time():
    """Trimming recounted the brackets for every character it took off the end."""
    text = "https://example.com/a(b)" + ")" * 200_000 + "]" * 200_000
    assert [lit.text for lit in find_literals(text)] == ["https://example.com/a(b)"]


# --- email addresses --------------------------------------------------------------------------


def test_a_changed_email_address_is_flagged():
    found = literal_check(
        "Write to support@example.com.", "Écrivez à support@exemple.com pour toute question."
    )
    assert found == LiteralMismatch(
        changed=(Changed("email", "support@example.com", "support@exemple.com"),)
    )


def test_text_around_an_email_address_may_be_localised():
    assert (
        literal_check(
            "Questions? Email jane.doe+news@mail.example.co.uk.",
            "¿Preguntas? Escribe a jane.doe+news@mail.example.co.uk, te responderemos.",
        )
        is None
    )
    assert literal_check("Mail: a@example.com", "メール：a@example.comまで") is None


def test_an_email_address_inside_a_web_address_is_part_of_the_address():
    assert [(x.kind, x.text) for x in find_literals("ftp://user@host.example.com/f")] == [
        ("link", "ftp://user@host.example.com/f")
    ]


# --- placeholders -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "placeholder",
    ["{name}", "{0}", "{}", "{user.name}", "{0:.2f}", "{{var}}", "{{ count }}", "${total}"]
    + ["%s", "%d", "%(name)s", "%1$s", "%.2f", "%@", "%-5d", "%02d"],
)
def test_placeholders_are_found(placeholder):
    assert [(x.kind, x.text) for x in find_literals(f"Hello {placeholder} there")] == [
        ("placeholder", placeholder)
    ]


@pytest.mark.parametrize(
    "text",
    [
        "Prices rose 50% of the time.",
        "It was 100%done.",
        "Use 50%s",  # a number before % is a percentage
        "{count, plural, one {# item} other {# items}}",
        "a%2Fb and %E2%80%99",
        "Mix 100% d'eau.",
    ],
)
def test_percent_signs_and_message_syntax_are_not_placeholders(text):
    assert [x for x in find_literals(text) if x.kind == "placeholder"] == []


def test_placeholders_are_compared_as_a_multiset():
    # a duplicated placeholder dropped once
    found = literal_check("{name} and {name} left.", "{name} est parti.")
    assert found == LiteralMismatch(missing=(Missing("placeholder", "{name}"),))
    # a dropped %s
    found = literal_check("Saved %s of %s files.", "%s Dateien gespeichert.")
    assert found == LiteralMismatch(missing=(Missing("placeholder", "%s"),))
    # a translated {{var}}
    found = literal_check("Hi {{user}}!", "Salut {{utilisateur}} !")
    assert found == LiteralMismatch(
        changed=(Changed("placeholder", "{{user}}", "{{utilisateur}}"),)
    )
    # moved, not changed
    assert literal_check("{a} sent {b} to {a}", "{a} a envoyé à {a} : {b}") is None


def test_only_what_the_source_has_is_required():
    # an added address or placeholder is not this check's business
    assert literal_check("Hello.", "Bonjour, voir https://example.com.") is None
    assert literal_check("No placeholders here.", "Aucun {x} ici.") is None


def test_changes_are_paired_by_kind_in_order():
    found = literal_check(
        "Mail a@example.com or see https://example.com/a and {name}.",
        "Écrire à b@example.com ou https://example.com/b.",
    )
    assert found == LiteralMismatch(
        changed=(
            Changed("email", "a@example.com", "b@example.com"),
            Changed("link", "https://example.com/a", "https://example.com/b"),
        ),
        missing=(Missing("placeholder", "{name}"),),
    )
    text = found.explanation()
    assert "a@example.com" in text and "{name}" in text and "https://example.com/b" in text


# --- protected text from the file (inline code, translate="no") -------------------------------


def test_protected_text_must_appear_as_written():
    assert literal_check("Run make test now.", "Lancez make test.", ("make test",)) is None
    found = literal_check("Run make test now.", "Lancez faire test.", ("make test",))
    assert found == LiteralMismatch(missing=(Missing("code", "make test"),))


def test_protected_text_counts_whole_words_only_next_to_latin_letters():
    # "if" inside "different" is not the protected word "if"
    found = literal_check("Use if differently.", "Benutze es anders, different.", ("if",))
    assert found == LiteralMismatch(missing=(Missing("code", "if"),))
    assert literal_check("Use if here.", "这里使用if语句。", ("if",)) is None


def test_protected_text_is_a_multiset_and_not_counted_twice_as_an_address():
    found = literal_check("x and x", "x", ("x", "x"))
    assert found == LiteralMismatch(missing=(Missing("code", "x"),))
    found = literal_check(
        "See https://example.com/a", "Voir https://example.com/b", ("https://example.com/a",)
    )
    assert found == LiteralMismatch(
        changed=(Changed("link", "https://example.com/a", "https://example.com/b"),)
    )


def test_nothing_to_check():
    assert literal_check("Il pleut.", "It rains.") is None
    assert literal_check("", "") is None


def test_the_explanation_is_plain_words():
    one = LiteralMismatch(missing=(Missing("placeholder", "{name}"),)).explanation()
    assert one.startswith("A placeholder is missing")
    assert "{name}" in one and "copied exactly" in one
    two = LiteralMismatch(
        changed=(Changed("link", "https://a.example/x", "https://a.example/y"),),
        missing=(Missing("email", "a@example.com"),),
    ).explanation()
    assert "https://a.example/x" in two and "a@example.com" in two and "kind" not in two


# --- a translation tool's inline codes as tokens (CGL-195) -----------------------------------

CODES = ("⟦1⟧", "⟦/1⟧", "⟦2⟧", "⟦/2⟧", "⟦3⟧")
SOURCE = "⟦1⟧Save⟦/1⟧ or ⟦2⟧close⟦/2⟧ ⟦3⟧"


def test_codes_in_another_order_are_fine():
    assert literal_check(SOURCE, "⟦3⟧ ⟦2⟧schließen⟦/2⟧ oder ⟦1⟧speichern⟦/1⟧", CODES) is None


@pytest.mark.parametrize(
    "translation",
    [
        "⟦1⟧speichern⟦/1⟧ ⟦1⟧oder⟦/1⟧ ⟦2⟧schließen⟦/2⟧ ⟦3⟧",  # a pair written twice
        "⟦1⟧speichern⟦/1⟧ oder ⟦2⟧schließen⟦/2⟧ ⟦3⟧ ⟦9⟧",  # a code the original doesn't have
        "⟦/1⟧speichern⟦1⟧ oder ⟦2⟧schließen⟦/2⟧ ⟦3⟧",  # closed before it opens
        "⟦1⟧speichern ⟦2⟧oder⟦/1⟧ schließen⟦/2⟧ ⟦3⟧",  # two pairs crossing
    ],
)
def test_codes_out_of_shape_are_flagged_as_changed(translation):
    found = literal_check(SOURCE, translation, CODES)
    assert found is not None and found.missing == ()
    tokens = " ".join(re.findall(r"⟦/?\d+⟧", translation))
    assert [(c.kind, c.source, c.translation) for c in found.changed] == [
        (CODE, "⟦1⟧ ⟦/1⟧ ⟦2⟧ ⟦/2⟧ ⟦3⟧", tokens)
    ]
    assert "piece of code" in found.explanation()


def test_a_lost_code_is_missing_and_not_also_changed():
    found = literal_check(SOURCE, "⟦1⟧speichern⟦/1⟧ oder schließen ⟦3⟧", CODES)
    assert found is not None and found.changed == ()
    assert [m.source for m in found.missing] == ["⟦2⟧", "⟦/2⟧"]

"""ICU plural and select messages in the literals check (CGL-211): the names, keywords and `#` of
a message must come through the translation as written; only the text inside the choices is
translated."""

import pytest

from coglossa.scoring.literals import MESSAGE, Changed, LiteralMismatch, Missing, literal_check

ITEMS = "{count, plural, one {# item} other {# items}}"


# --- kept keywords ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("source", "translation"),
    [
        (ITEMS, "{count, plural, one {# élément} other {# éléments}}"),
        # the text around the message and inside its choices is translated; choices may move
        (
            "You have {count, plural, one {# new message} other {# new messages}}.",
            "Vous avez {count, plural, other {# nouveaux messages} one {# nouveau message}}.",
        ),
        # nested select and plural, simple and typed arguments, offset and exact values
        (
            "{gender, select, female {She sent {n, plural, =0 {nothing} one {# photo to {name}} "
            "other {# photos}}} other {They sent {n, number} photos}}",
            "{gender, select, female {Elle a envoyé {n, plural, =0 {rien} one {# photo à {name}} "
            "other {# photos}}} other {Ils ont envoyé {n, number} photos}}",
        ),
        (
            "{guests, plural, offset:1 =0 {nobody} =1 {{host}} other {{host} and # others}}",
            "{guests, plural, offset:1 =0 {personne} =1 {{host}} other {{host} et # autres}}",
        ),
        (
            "{place, selectordinal, one {#st} two {#nd} few {#rd} other {#th}}",
            "{place, selectordinal, one {#er} two {#e} few {#e} other {#e}}",
        ),
        # apostrophes: a French elision is text; '{' and '#' quote a brace or a hash sign
        (
            "{count, plural, one {# file in the item} other {# files in the item}}",
            "{count, plural, one {# fichier dans l'élément} other {# fichiers dans l'élément}}",
        ),
        (
            "{count, plural, one {'{'# item'}' tagged '#'1} other {# items}}",
            "{count, plural, one {'{'# élément'}' marqué '#'1} other {# éléments}}",
        ),
        ("{count, plural, one {Don''t delete # item} other {# items}}", ITEMS),
        (
            "{count, plural, one {'{it''s}' #} other {#}}",
            "{count, plural, one {'{c''est}' #} other {#}}",
        ),
        # a date with its style, a positional argument
        (
            "Sent {d, date, short}: {0, plural, one {# file} other {# files}}",
            "Envoyé le {d, date, short} : {0, plural, one {# fichier} other {# fichiers}}",
        ),
    ],
)
def test_a_message_whose_keywords_are_kept_is_not_flagged(source, translation):
    assert literal_check(source, translation) is None


def test_a_translation_may_add_the_plural_forms_its_language_needs():
    polish = "{count, plural, one {# plik} few {# pliki} many {# plików} other {# pliku}}"
    assert literal_check(ITEMS, polish) is None
    arabic = (
        "{count, plural, zero {لا عناصر} one {عنصر واحد} two {عنصران} few {# عناصر} "
        "many {# عنصرًا} other {# عنصر}}"
    )
    assert (
        literal_check("{count, plural, zero {no items} one {an item} other {# items}}", arabic)
        is None
    )


def test_a_translation_may_leave_out_the_plural_forms_its_language_does_not_use():
    # Japanese and Chinese have only `other`; French ordinals have only `one` and `other`
    assert literal_check(ITEMS, "{count, plural, other {# 件}}") is None
    assert literal_check(ITEMS, "{count, plural, other {# 个项目}}") is None
    assert (
        literal_check(
            "{place, selectordinal, one {#st} two {#nd} few {#rd} other {#th}}",
            "{place, selectordinal, one {#er} other {#e}}",
        )
        is None
    )
    # exact values may be added, and an exact value's choice may drop its #
    assert literal_check(ITEMS, "{count, plural, =0 {aucun élément} other {# éléments}}") is None
    assert (
        literal_check(
            "{n, plural, =1 {# item} other {# items}}",
            "{n, plural, =1 {un élément} other {# éléments}}",
        )
        is None
    )


def test_the_placeholders_of_a_left_out_plural_form_are_not_looked_for():
    source = "{count, plural, one {{name} has # item} other {{name} has # items}}"
    assert literal_check(source, "{count, plural, other {{name}は#件}}") is None
    found = literal_check(source, "{count, plural, other {{nom}は#件}}")
    assert found == LiteralMismatch(changed=(Changed("placeholder", "{name}", "{nom}"),))


def test_a_left_out_plural_form_is_still_flagged_without_other_or_beside_a_translated_one():
    found = literal_check(ITEMS, "{count, plural, one {# 件}}")
    assert found == LiteralMismatch(missing=(Missing(MESSAGE, "{count, plural, other {…}}"),))
    found = literal_check(ITEMS, "{count, plural, uno {# elemento} other {# elementi}}")
    assert found is not None and found.changed[0].translation == "{count, plural, uno {…}}"


def test_select_keywords_and_exact_values_may_not_be_left_out():
    found = literal_check(
        "{gender, select, female {She replied} male {He replied} other {They replied}}",
        "{gender, select, female {Elle a répondu} other {Ils ont répondu}}",
    )
    assert found == LiteralMismatch(missing=(Missing(MESSAGE, "{gender, select, male {…}}"),))
    found = literal_check(
        "{n, plural, =0 {nothing} other {# items}}", "{n, plural, other {# éléments}}"
    )
    assert found == LiteralMismatch(missing=(Missing(MESSAGE, "{n, plural, =0 {…}}"),))


# --- differences ------------------------------------------------------------------------------


def test_a_translated_keyword_is_flagged_as_changed():
    found = literal_check(ITEMS, "{count, plural, uno {# elemento} other {# elementi}}")
    assert found == LiteralMismatch(
        changed=(Changed(MESSAGE, "{count, plural, one {…}}", "{count, plural, uno {…}}"),)
    )
    text = found.explanation()
    assert "{count, plural, one {…}}" in text and "{count, plural, uno {…}}" in text
    assert "few or many" in text


def test_a_translated_other_is_flagged():
    found = literal_check(ITEMS, "{count, plural, one {# élément} autre {# éléments}}")
    assert found == LiteralMismatch(
        changed=(Changed(MESSAGE, "{count, plural, other {…}}", "{count, plural, autre {…}}"),)
    )


def test_a_missing_other_is_flagged_even_when_a_plural_form_was_added():
    found = literal_check(ITEMS, "{count, plural, one {# plik} few {# pliki} many {# plików}}")
    assert found == LiteralMismatch(missing=(Missing(MESSAGE, "{count, plural, other {…}}"),))


def test_a_translated_select_keyword_is_flagged():
    found = literal_check(
        "{gender, select, female {She replied} male {He replied} other {They replied}}",
        "{gender, select, femme {Elle a répondu} male {Il a répondu} other {Ils ont répondu}}",
    )
    assert found == LiteralMismatch(
        changed=(Changed(MESSAGE, "{gender, select, female {…}}", "{gender, select, femme {…}}"),)
    )


def test_a_renamed_argument_is_flagged():
    found = literal_check(ITEMS, "{compte, plural, one {# élément} other {# éléments}}")
    assert found == LiteralMismatch(
        changed=(Changed(MESSAGE, "{count, plural, …}", "{compte, plural, …}"),)
    )


def test_a_changed_type_keyword_is_flagged():
    found = literal_check(ITEMS, "{count, pluriel, one {# élément} other {# éléments}}")
    assert found == LiteralMismatch(
        changed=(Changed(MESSAGE, "{count, plural, …}", "{count, pluriel, …}"),)
    )
    found = literal_check(ITEMS, "{count, selectordinal, one {# élément} other {# éléments}}")
    assert found is not None
    assert found.changed == (Changed(MESSAGE, "{count, plural, …}", "{count, selectordinal, …}"),)


def test_a_changed_style_is_flagged():
    found = literal_check(
        "{count, plural, one {# item on {d, date, short}} other {# items on {d, date, short}}}",
        "{count, plural, one {# élément le {d, date, court}} "
        "other {# éléments le {d, date, short}}}",
    )
    assert found == LiteralMismatch(
        changed=(Changed(MESSAGE, "{d, date, short}", "{d, date, court}"),)
    )


def test_a_changed_offset_is_flagged():
    found = literal_check(
        "{n, plural, offset:1 =0 {nobody} other {you and # others}}",
        "{n, plural, offset:2 =0 {personne} other {vous et # autres}}",
    )
    assert found == LiteralMismatch(
        changed=(Changed(MESSAGE, "{n, plural, offset:1 …}", "{n, plural, offset:2 …}"),)
    )


def test_a_lost_hash_sign_is_flagged():
    found = literal_check(ITEMS, "{count, plural, one {1 élément} other {# éléments}}")
    assert found == LiteralMismatch(missing=(Missing(MESSAGE, "# in {count, plural, one {…}}"),))
    assert "# in {count, plural, one {…}}" in found.explanation()


def test_a_typed_argument_inside_a_choice_is_compared():
    found = literal_check(
        "{count, plural, one {# item, {total, number} left} other {# items, {total, number} left}}",
        "{count, plural, one {# élément, {total, nombre} restant} "
        "other {# éléments, {total, number} restants}}",
    )
    assert found == LiteralMismatch(
        changed=(Changed(MESSAGE, "{total, number}", "{total, nombre}"),)
    )


def test_a_nested_message_is_compared_inside_its_choice():
    found = literal_check(
        "{g, select, female {{n, plural, one {# cat} other {# cats}}} other {{n, number}}}",
        "{g, select, female {{n, plural, one {# chat} autre {# chats}}} other {{n, number}}}",
    )
    assert found == LiteralMismatch(
        changed=(Changed(MESSAGE, "{n, plural, other {…}}", "{n, plural, autre {…}}"),)
    )


def test_a_lost_message_is_flagged_as_missing():
    found = literal_check("Delete {count, plural, one {# file} other {# files}}?", "Supprimer ?")
    assert found == LiteralMismatch(missing=(Missing(MESSAGE, "{count, plural, …}"),))


def test_a_translation_that_no_longer_parses_is_flagged():
    found = literal_check(ITEMS, "{count, plural, one {# élément} other {# éléments}")
    assert found == LiteralMismatch(
        changed=(Changed(MESSAGE, "{count, plural, …}", "braces or quotes that no longer match"),)
    )
    # a quote opened before a brace runs to the end of the message
    found = literal_check(ITEMS, "{count, plural, one {# élément} other {'{# éléments}}")
    assert found is not None and found.changed[0].translation.startswith("braces")


def test_message_and_placeholder_differences_are_reported_together_once():
    found = literal_check(
        "{count, plural, one {{name} has # item} other {{name} has # items}}",
        "{count, plural, uno {{nom} a # élément} other {{name} a # éléments}}",
    )
    assert found == LiteralMismatch(
        changed=(
            Changed("placeholder", "{name}", "{nom}"),
            Changed(MESSAGE, "{count, plural, one {…}}", "{count, plural, uno {…}}"),
        )
    )
    text = found.explanation()
    assert text.startswith("Some placeholders or parts of plural or choice messages were changed")


def test_the_explanation_is_plain_words():
    text = literal_check(
        ITEMS, "{compte, plural, one {# élément} other {# éléments}}"
    ).explanation()
    assert text.startswith("A part of a plural or choice message was changed")
    for jargon in ("ICU", "selector", "argument", "kind"):
        assert jargon not in text


# --- strings that are not such messages behave as before -------------------------------------


@pytest.mark.parametrize(
    ("source", "translation"),
    [
        # no plural, select or selectordinal: simple and typed arguments only
        ("{n, number} files", "{n, nombre} fichiers"),
        ("Hello {name}", "Bonjour {name}"),
        # not a message: unbalanced, an unknown type, a missing other, prose braces
        ("{count, plural, one {# item}", "{compte, plural, uno {# élément}"),
        ("{count, plural, one {# item}}", "{count, plural, uno {# élément}}"),
        ("{count, plurals, one {# item} other {# items}}", "{count, pluriel, one {#} autre {#}}"),
        ("Use {curly, braces} for sets: {a, b, c}", "Utilisez {accolades} : {a, b}"),
        ("{{count}} items, plural or select", "{{count}} éléments"),
        ("Pick one {plural} or {select}", "Choisissez {pluriel} ou {select}"),
        ("a } b {n, plural, other {#}}", "a } b {m, plural, other {#}}"),
        ("{n, plural}", "{m, plural}"),
        ("{n plural, one {#} other {#}}", "{m plural, one {#} other {#}}"),
        ("{n, select, }", "{m, select, }"),
        ("{n, plural, one {#} one {#} other {#}}", "{m, plural, one {#} other {#}}"),
        ("{n, select, =1 {a} other {b}}", "{m, select, =1 {a} other {b}}"),
        ("{n, plural, other {{d, date, {x}}}}", "{m, plural, other {{d, date, {x}}}}"),
        ("{n, plural, other {{d, date, short}", "{m, plural, other {{d, date, short}}"),
        ("{n, plural, other {" * 40 + "#" + "}}" * 40, "{m, plural, other {#}}"),
    ],
)
def test_strings_that_are_not_plural_or_select_messages_get_only_the_placeholder_check(
    source, translation
):
    found = literal_check(source, translation)
    assert found is None or all(c.kind != MESSAGE for c in found.changed + found.missing)


def test_a_non_message_keeps_its_placeholder_result():
    assert literal_check("Pick one {plural} or {select}", "Choisissez {pluriel} ou {select}") == (
        LiteralMismatch(changed=(Changed("placeholder", "{plural}", "{pluriel}"),))
    )
    assert literal_check("{n, number} files", "{n, nombre} fichiers") is None

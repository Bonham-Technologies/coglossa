"""CGL-280: the parts of a Markdown text that a translation is never written over, and where each
block stands in it."""

from itertools import pairwise

import pytest

from coglossa.ingest.markdown import MarkdownIngestor, front_matter, pieces
from coglossa.ingest.markdown_shape import inline, outline
from coglossa.schema import KeepReason
from tests._timing import assert_scales_linearly


def held(text: str) -> list[str]:
    return [p.text for p in pieces(text) if p.held]


def test_each_block_knows_its_place():
    text = "# Un ##\n- a\n- b\n\n  Deux  \ntrois\n\n> ~~~py\n> x = 1\n> ~~~\n\n***\n\n#  Q  \n R"
    found = pieces(text)
    assert [(p.kind.value, p.text) for p in found] == [
        ("heading", "Un"),
        ("list_item", "a"),
        ("list_item", "b"),
        ("paragraph", "Deux  \ntrois"),
        ("paragraph", "x = 1"),
        ("break", "***"),
        ("heading", "Q"),
        ("paragraph", "R"),
    ]
    code = found[4]
    assert code.keep is KeepReason.CODE
    assert text[code.start : code.end] == "> ~~~py\n> x = 1\n> ~~~"
    assert all(text[p.start : p.end] == p.text for p in found if p is not code)
    assert all(a.end <= b.start for a, b in pairwise(found))


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("<div>\nun\n</div>\n\ndeux", ["<div>\nun\n</div>"]),
        ("un\n<div>", ["un\n<div>"]),  # such a tag also starts one inside a paragraph
        ("un\n<b>\ndeux", []),  # and another doesn't
        ("<b>\nun\n</b>", ["<b>\nun\n</b>"]),
        ("<b>un</b> deux", []),  # text with a tag in it
        ("<!-- un\n\ndeux -->\n\ntrois", ["<!-- un", "deux -->"]),
        ("<!-->\n\nun", ["<!-->"]),
        ("<pre>\nun\n\ndeux</pre>\n\ntrois", ["<pre>\nun", "deux</pre>"]),
        ("<?php\n\nun ?>\n\ndeux", ["<?php", "un ?>"]),
        ("<!DOCTYPE html>\n\nun", ["<!DOCTYPE html>"]),
        ("<![CDATA[\n\nun]]>\n\ndeux", ["<![CDATA[", "un]]>"]),
        ("> <!-- un\n\ndeux", ["> <!-- un"]),  # the end of a quote ends it
        ("> <div>\n> un\n>\n> deux", ["> <div>\n> un\n>\n> deux"]),
        ("- <div>\n  un", ["- <div>\n  un"]),
        ("```\n<!--\n```\n\nun", []),  # code is no HTML
        ("2 < 3\n\n<3\n\n<une@x.fr>", []),
        ("[a]: b\n\n[^1]: un\n\n[a] un : [b]", ["[a]: b", "[^1]: un"]),
        ("> [a]: b", ["> [a]: b"]),
        ("un\n\n    deux", ["deux"]),
        ("un\n\n\tdeux", ["deux"]),
        ("un\n    deux", []),  # it goes on with the paragraph
        ("- un\n\n    deux", []),
        ("- un\n\n      deux", ["deux"]),
        ("1. un\n\n   - deux\n\n     trois\n\n         quatre", ["quatre"]),
        ("-     un\n\nx", ["un"]),
        ("> un\n>\n>     deux", ["> un\n>\n>     deux"]),
        ("- un\n\n> deux\n>\n>       trois", ["> deux\n>\n>       trois"]),
        ("```\nun\n```\n    deux", ["deux"]),
        ("- ```sh\n  un\n  ```\n\ndeux", ["- ```sh\n  un\n  ```"]),  # fenced in a list item
        ("1. ```\n   un\n\n   <b>\n   ```\n\ndeux", ["1. ```\n   un", "<b>\n   ```"]),
        ("- ```\n  un\n\ndeux\n\n> 1. ~~~\n\ntrois", ["- ```\n  un", "> 1. ~~~"]),
        ("- ```un``` deux", []),
        ("---\ntitle: x\n---\n\nun", ["---\ntitle: x\n---"]),
        ("+++\nx = 1\n+++\n\nun", ["+++\nx = 1\n+++"]),
        ("[a]: <b c> 'd'\n\n[e]:\nf", ["[a]: <b c> 'd'", "[e]:\nf"]),
        ("[^a]: une note", ["[^a]: une note"]),
        ("- [Corrigé]: deux erreurs", []),  # words in brackets, and more words
        ("---\n\nUn chat\n\n---\n\ndeux", []),  # two rules, not settings
        ("---\ntitle: x\n\nun", []),  # never closed
    ],
)
def test_what_a_translation_is_never_written_over(text, expected):
    assert held(text) == expected


@pytest.mark.parametrize(
    ("text", "count"),
    [("---\na: b\n---\nx", 3), ("---\n---\nx", 2), ("---\n# a\n...\n", 3), ("x", 0), ("---", 0)],
)
def test_the_front_matter(text, count):
    assert front_matter(text.split("\n")) == count


def test_the_ingestor_marks_them(tmp_path):
    path = tmp_path / "a.md"
    path.write_text("[a]: b\n\nUn.\n\n<b>\n`x`\n\n```\nx\n```\n", encoding="utf-8")
    blocks = MarkdownIngestor().ingest(path).blocks
    assert [b.provenance.word_kept for b in blocks] == [True, False, True, False]


def test_a_thousand_headings_in_a_row():
    """Each used to be read inside the one before, until Python gave up."""
    assert len(pieces("# a\n" * 5000)) == 5000


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("un\ndeux trois", "un deux\ntrois"),
        ("> un\n> deux", "> un\ndeux"),
        ("> un\n>", "> un"),
        ("- un\n  deux", "- un deux"),
    ],
)
def test_lines_may_be_wrapped_otherwise(one, other):
    assert outline(one) == outline(other)


def test_what_stands_inside_a_text():
    text = (
        "`a  b` ``c`d`` <b x='1'> <!-- e --> <https://f.example> [g](h(i).html 'j') [k](<l m>) "
        "![n](o) [p][q] [q] [r] [^s] [[t|u]] {{ v }} \\[q] [w] (x) [y]( z )"
    )
    assert inline(text, frozenset({"q"})) == {
        ("code", "a b"): 1,
        ("code", "c`d"): 1,
        ("tag", "<b x='1'>"): 1,
        ("comment", "<!-- e "): 1,
        ("tag", "<https://f.example>"): 1,
        ("target", "h(i).html", True): 1,
        ("tag", "<l m>"): 1,
        ("target", "\x00", True): 1,
        ("target", "o", True): 1,
        ("pictures",): 1,
        ("label", "q"): 2,
        ("mark", "^s"): 1,
        ("page", "t"): 1,
        ("tag", "{{ v }}"): 1,
        ("target", "z", True): 1,
    }


HOSTILE = [
    "<a ",
    "<a b=",
    "<",
    "[",
    "](",
    "](a",
    "](((",
    "\\",
    "`",
    "``x",
    "<!--",
    "{{",
    "{%",
    "- ",
]
HOSTILE += [
    "> ",
    " >",
    "|-",
    "| ",
    "|---\n",
    "# ",
    "#",
    " ",
    "\t",
    "[a]:",
    "1. ",
    "* ",
    "_ ",
    "<b\n",
]
HOSTILE += ["<a@", "<a:b", "[a", "a]", "![", "[^", "- \n", ">\n", "    a\n\n", "- a\n\n", "---\n"]
HOSTILE += ["](a '", '](a "', "](a (", "[a]: b ", "[a]: <b ", "- ```\n", "- ~~~~\n  ```\n"]


@pytest.mark.parametrize("part", HOSTILE)
def test_time_grows_with_the_text(part):
    def make(size):
        text = "a " + part * size

        def work():
            pieces(text)
            pieces("# " + part.replace("\n", " ") * size + "x")
            outline(text)
            inline(text, frozenset({"a"}))

        return work

    assert_scales_linearly(make, 800, repeats=4)


@pytest.mark.parametrize(
    "page",
    [
        # the reader takes the end of the first code block for the start of another
        "1. ```sh\n   k5\n   ```\n\nPuis lancez:\n\n```\nchat = noir\n```\n\nFin.",
        "- ```\n  k5\n  ```\n\nPuis lancez:\n\n```\nchat = noir\n```\n\nFin.",
        "> - ```\n>   k5\n>   ```\n>\n> ```\n> chat = noir\n> ```\n\nFin.",
        "1. ````md\n   ```\n   k5\n   ```\n   ````\n\n```\nchat = noir\n```\n\nFin.",
        3 * "- ```\n  k5\n  ```\n" + "\n```\nchat = noir\n```\n\nFin.",
        # never closed in its list item or its quote, which ends it
        "- Le chat\n\n  ```\n  k5\n\nPuis:\n\n```\nchat = noir\n```\n\nFin.",
        "- <div>\n\n  ```\n  k5\n\nPuis:\n\n```\nchat = noir\n```\n\nFin.",
        # a line that looks like a fence in other code or HTML
        "<pre>\n```\n</pre>\n\nPuis:\n\n```\nchat = noir\n```\n\nFin.",
        "<!--\n```\n-->\n\nPuis:\n\n```\nchat = noir\n```\n\nFin.",
        "Le chat:\n\n    ```\n\nPuis:\n\n```\nchat = noir\n```\n\nFin.",
    ],
)
def test_fenced_code_after_a_fence_the_reader_misses_is_never_text(page):
    """It is held, or read as code. Which words are translated is the reader's to say, so what
    comes between the two may keep its words."""
    found = pieces(page)
    assert all(p.held or p.keep for p in found if "chat = noir" in p.text)
    assert not found[-1].held and found[-1].text.endswith("Fin.")


@pytest.mark.parametrize(
    ("page", "expected"),
    [
        ("```\nLe chat\n\nIl dort.", []),  # never closed: text, as the reader has it
        ("~~~\nLe chat\n~~~\n\nIl dort.", []),  # so is what stands under a bare ~~~
        ("- <div>\nLe chat\n\nIl dort.", ["- <div>\nLe chat"]),
        ("- <!--\n\nIl dort.", ["<!--"]),  # the end of a list item ends a comment
        ("    <!--\n\nIl dort.", ["<!--"]),  # code, in which no comment starts
        ("# Le chat\n<b>\nIl dort.\n\nFin.", ["<b>\nIl dort."]),
        ("##\n    chat noir\n\nFin.", ["##\n    chat noir"]),  # code under a heading of no words
    ],
)
def test_where_code_and_html_start_and_end(page, expected):
    assert held(page) == expected


CODE = "    chat = noir"


@pytest.mark.parametrize(
    "before",
    [
        "Le chat.\n\n* * *\n\n",  # a rule, not three list items
        "Le chat.\n\n- - -\n\n",
        "- Le chat\n\n1. un\n\n- * * *\n\n***\n\n",
        "- Le chat\n- Il dort\n\n```sh\nk5\n```\n\n",  # what stands left of an item ends it
        "- Le chat\n\n<!-- x -->\n\n",
        "> - Le chat\n\n```sh\nk5\n```\n\n",
        "- Le chat\n\n> cité\n\n",
        "- Le chat\n> \n",
        "Le chat\n---\n",  # the line above is a heading
        "Le chat\n===\n",
        "Le chat\n\n-\n\n",  # an item can't start with a blank line
        "Le chat\n10. dix\n\n",  # goes on with the text: only a list from 1 starts there
        "Le chat\n-\n",
        "Le chat\n# Le chien\n",
        "```k5``` puis\n2. deux\n\n",  # a code span is no fence: the text goes on
        "Le chat\n    - Le chien\n\n",  # too far in to be a list: no item is open after it
    ],
)
def test_code_by_its_indent_is_held_after_what_ends_a_list_or_a_text(before):
    assert CODE.strip() in held(before + CODE)[-1]


@pytest.mark.parametrize(
    "page",
    [
        "Le chat:\n\n    >>> print(chat)\n    noir\n\nFin.",
        "Le chat:\n\n    > chat noir\n\nFin.",
        "- Le chat:\n\n      >>> print(chat)\n      noir\n\nFin.",
        "    > chat\n    < noir\n\nFin.",
        "> Le chat:\n>\n>     > chat noir\n\nFin.",
        "- Le chat\n\n  > cité\n  >\n  >     > chat noir\n\nFin.",
        "> cité\n\n    > chat noir\n\nFin.",
    ],
)
def test_code_by_its_indent_can_start_like_a_quote(page):
    code = [line.strip("> ") for line in page.split("\n") if "chat)" in line or "noir" in line]
    kept = "\n".join(held(page))
    assert code and all(line in kept for line in code)
    assert "Fin." not in kept


@pytest.mark.parametrize(
    "page",
    [
        "- Le chat\n\n    Il dort.",
        "-   Le chat\n\n    ```sh\n    k5\n    ```\n\n    Il dort.",
        "1. un\n\n   ```sh\n   k5\n   ```\n\n   Il dort.",
        "10. dix\n\n    <!-- x -->\n\n    Il dort.",
        "-   ```sh\n    k5\n    ```\n\n    Il dort.",
        "Le chat\n    Il dort.",
        "```k5``` puis\n    Il dort.",
        "- Le chat\n  - Il ronfle\n\n    Il dort.",
        "- Le chat\n=\n    Il dort.",
        "Le chat\n    # Le chien\n    Il dort.",  # too far in to be a heading, a rule or a list
        "Le chat\n\t# Le chien\n\tIl dort.",
        "Le chat\n    ---\n    Il dort.",
        "- Le chat\n      # Le chien\n      Il dort.",
        "> Le chat\n    - Le chien\n>     Il dort.",
        "-\tLe chat\n\n\tIl dort.",  # a tab goes to the next column of the line, not of the item
        "1.\tun\n\n    Il dort.",
        "- Le chat\n  - Il ronfle\n\n    > cité\n    > Il dort.",  # a quote in a list item
        "- Le chat\n  - Il ronfle\n\n    > cité\n\n    Il dort.",
        "- > -\n\n  Il dort.",
        "Le chat\n    > Il dort.",
        ">\tIl dort.",
    ],
)
def test_text_that_goes_on_in_a_list_item_is_not_code(page):
    assert not any("Il dort." in text for text in held(page))


def test_time_grows_with_lines_deep_in_quotes():
    """Every line stands in 200 quotes, one inside another, and a list item."""

    def make(size):
        text = "\n".join(">" * 200 + " - un" for _ in range(size))
        return lambda: pieces(text)

    assert_scales_linearly(make, 200, repeats=3)


@pytest.mark.parametrize("marker", ["1. ", "- ", "-\t", "* ", "1. - ", "> - ", "_ "])
@pytest.mark.parametrize("end", ["", "x"])
def test_time_grows_with_a_line_of_markers(marker, end):
    """One line can be one list marker after another."""

    def make(size):
        text = marker * size + end
        return lambda: pieces(text)

    assert_scales_linearly(make, 20_000, repeats=3)

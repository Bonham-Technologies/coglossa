"""CGL-280: a Markdown file downloaded as the same file, translated."""

import random
import re

import pytest

from coglossa.export import md_file
from coglossa.export.kept import kept_notices
from coglossa.export.md_file import translated_markdown
from coglossa.export.office import ExportError
from coglossa.ingest.markdown import MarkdownIngestor
from coglossa.schema import BlockKind, Report, Segment
from tests._timing import assert_scales_linearly
from tests.export.conftest import halved, make_span, translated_report

PAGE = """\
---
title: Le chat
lang: fr  # la langue
---

# Le chat *noir* ##

Il dort   \nsur le **tapis**, voir [les prix](prix.html "Prix") et `chat --dort`.

* un [chat][c]
* [ ] deux chats[^1]
    1) trois

> Il mange
> du poisson.

| Nom | Prix |
|:----|-----:|
| Riz | 2 |
| Pain |  |

![Un chat](chat.png)

```sh
echo "Bonjour"  # rien
```

***

<div class="note">
Une note.
</div>

    du code

[c]: https://example.org/chat "Chat"
[^1]: Une remarque.
"""


def ingest(tmp_path, page: str | bytes):
    data = page.encode() if isinstance(page, str) else page
    path = tmp_path / "source.md"
    path.write_bytes(data)
    return data, MarkdownIngestor().ingest(path).blocks


def run_of(tmp_path, page, change=str, *, lang="en", joined=()) -> tuple[bytes, Report]:
    """A run of `page` in which each sentence was "translated" by `change`; the sentences whose
    numbers are in `joined` were translated together with the next."""
    data, blocks = ingest(tmp_path, page)
    segments = [
        Segment(id=f"b{b.id}-{m.start()}", block_id=b.id, start=m.start(), end=m.end(), text=m[0])
        for b in blocks
        if b.kind is not BlockKind.BREAK
        for m in re.finditer(r"\S.*?(?:[.!?](?=\s|$)|$)", b.text, re.DOTALL)
    ]
    code = {b.id for b in blocks if b.provenance.keep}
    spans, n = [], 0
    while n < len(segments):
        last = n
        while last in joined and last + 1 < len(segments):
            last += 1
        source = " ".join(s.text for s in segments[n : last + 1])
        text = source if segments[n].block_id in code else change(source)
        spans.append(make_span(f"p{n}", segments[n].id, segments[last].id, text))
        n = last + 1
    report = translated_report(blocks, data, fmt="md", target_lang=lang)
    return data, report.model_copy(update={"segments": segments, "spans": spans})


def words(pairs: dict[str, str]):
    def change(text: str) -> str:
        for a, b in pairs.items():
            text = text.replace(a, b)
        return text

    return change


def downloaded(tmp_path, page, change=str, **how) -> str:
    data, report = run_of(tmp_path, page, change, **how)
    return translated_markdown(report, data).decode()


def named(report: Report) -> list[str]:
    """The texts of the blocks the run's notice names."""
    lang = report.profile.target_lang
    notices = kept_notices("md", report.blocks, report.segments, report.spans, lang)
    ids = [i for n in notices for i in n.evidence["blocks"]]
    return [next(b.text for b in report.blocks if b.id == i) for i in ids]


def test_only_the_words_and_the_language_change(tmp_path):
    said = {"Le chat": "The cat", "noir": "black", "Il dort": "It sleeps", "sur le": "on the"}
    said |= {"tapis": "rug", "voir": "see", "les prix": "the prices", "un [chat]": "a [cat]"}
    said |= {"deux chats": "two cats", "trois": "three", "Il mange": "It eats", " et ": " and "}
    said |= {"du poisson": "fish", "Nom | Prix": "Name | Price", "Riz": "Rice", "Pain": "Bread"}
    said |= {"Un chat": "A cat"}
    data, report = run_of(tmp_path, PAGE, words(said))
    expected = PAGE.replace("lang: fr", "lang: en")
    top, rest = expected.split("\n\n", 1)
    for a, b in said.items():
        rest = rest.replace(a, b)
    assert translated_markdown(report, data).decode() == f"{top}\n\n{rest}"
    # the other kept blocks are not named: their translation here is the original
    assert named(report) == ["---\ntitle: Le chat\nlang: fr  # la langue\n---"]


def test_the_notice_names_what_keeps_its_words_and_says_why(tmp_path):
    data, report = run_of(tmp_path, PAGE, lambda t: t.replace("e", "é"))
    got = translated_markdown(report, data).decode()
    assert "title: Le chat" in got and "Une note." in got and "mangé" in got
    [notice] = kept_notices("md", report.blocks, report.segments, report.spans, "en")
    assert notice.explanation.startswith(
        "In the Same file (Markdown) download, 4 paragraphs keep their original words: "
        '"--- title: Le chat lang: fr # la langue ---"; '
    )
    assert notice.explanation.endswith(
        '"[c]: https://example.org/chat "Chat" [^1]: Une remarque.". Each holds the settings at '
        "the top of the file, a block of HTML, a link's or a footnote's definition, or code "
        "that is indented or in a list, or shares a sentence with one like that. "
        "The other downloads have their translation."
    )


@pytest.mark.parametrize(
    ("source", "translation"),
    [
        ("Voir [ici](a.html).", "See [here](b.html)."),  # another address
        ("Voir [ici](a.html).", "See here."),
        ("Voir ici.", "See [here](a.html)."),
        ("Voir [ici](a.html).", "See here](a.html)."),  # the same address, but no link
        ("Voir [ici](a.html).", "See \\[here](a.html)."),
        ('Voir [ici](a.html "Un prix").', 'See [here](a.html "A "price" tag").'),
        ("Voir [ici][a].\n\n[a]: b.html", "See [here][b]."),  # another label
        ("Voir [a].\n\n[a]: b.html", "See [the a]."),
        ("Voir [[Page|ici]].", "See [[Side|here]]."),
        ("Une note[^1].", "A note."),
        ("Un `code`.", "A code."),
        ("Un `code`.", "A `cod`."),
        ("Un <b>gros</b> chat.", "A <b>big<b> cat."),
        ("Un {{ nom }} chat.", "A {{ name }} cat."),
        ("Un <!-- vrai --> chat.", "A cat."),
        ("Voir <https://a.example/>.", "See <https://b.example/>."),
        ("![Un chat](a.png)", "[A cat](a.png)"),
        ("Un chat.", "# A cat."),  # another kind of block
        ("Un chat.", "- A cat."),
        ("Un chat.", "> A cat."),
        ("Un chat.", "\x00"),  # nothing that can be written
        ("Un chat.", "A cat\n>"),
        ("Un chat.", "A\n\ncat."),
        ("Un chat.", "A cat\n==="),
        ("Un chat.", "A cat:\n```"),
        ("Un chat.", "<div>A cat.</div>"),
        ("Un chat.", "[a]: cat."),
        ("Un chat.", "***"),
        ("# Un chat", "A\ncat"),
        ("# Un chat", "A cat #"),
        ("- Un chat", "A\ncat"),
        ("- Un chat", "- A cat"),
        ("- [ ] Un chat", "A cat"),
        ("- [ ] Un chat", "[x] A cat"),
        ("| a | b |\n|---|---|\n| c | d |", "| a | b |\n|---|---|\n| c d |"),
        ("| a | b |\n|---|---|\n| c | d |", "| a | b |\n|:--|---|\n| c | d |"),
        ("| a | b |\n|---|---|\n| c | d |", "| a | b |\n|---|---|\n| c | |"),
        ("> un\n>\n> deux", "> one\n> two"),
        ("> [!NOTE]\n> un", "> [!NOTIZ]\n> one"),
        ("un\n- deux\n- trois", "one\n- two three"),
    ],
)
def test_a_translation_that_would_break_the_file_is_not_written(tmp_path, source, translation):
    first = source.split("\n\n[")[0].lstrip("# ")
    first = first.removeprefix("- ")
    change = {first: translation}
    data, report = run_of(tmp_path, source, words(change))
    assert any(s.text == translation for s in report.spans)
    assert translated_markdown(report, data) == data
    assert named(report)[0] == first


@pytest.mark.parametrize(
    ("source", "translation"),
    [
        ("Voir [ici](a.html) et [là](b.html).", "See [there](b.html) and [here](a.html)."),
        ('Voir [ici](a.html "Un prix").', 'See [here](a.html "A price").'),
        ("[Corrigé]: deux erreurs.", "[Fixed]: two errors."),
        ("Voir [ici][A b].\n\n[a  B]: b.html", "See [here][a B]."),
        ("Un [sic] chat.", "A cat [so]."),  # only words in brackets
        ("Un\nchat noir.", "A black cat."),  # lines wrapped otherwise
        ("Un chat noir.", "A black\ncat."),
        ("> Un chat\n> noir", "> A black cat"),
        ("> Un chat\n> noir", "> A black\ncat"),
        ("<b>Un</b> chat.", "<b>A</b> cat."),
        ("Un prix de 2 < 3.", "A price of 2 < 3."),
        ("| a | b |\n|---|---|\n| c | |", "| x | y |\n|---|---|\n| z | |"),
        ("un\n- deux\n  suite\n- trois", "one\n- two more\n- three"),
        ("# Un chat", "A cat"),
        ("- Un chat", "A cat"),
        ("- [ ] Un chat", "[ ] A cat"),
    ],
)
def test_a_translation_with_the_same_shape_is_written(tmp_path, source, translation):
    first = source.split("\n\n[")[0].lstrip("# ")
    first = first.removeprefix("- ")
    data, report = run_of(tmp_path, source, words({first: translation}))
    assert translated_markdown(report, data).decode() == source.replace(first, translation)
    assert named(report) == []


def test_text_under_a_list_item_is_translated_and_code_by_its_indent_is_not(tmp_path):
    page = "1. un\n\n    deux\n\n        trois\n\nfin\n\n    quatre\n"
    data, report = run_of(tmp_path, page, str.upper)
    got = translated_markdown(report, data).decode()
    assert got == "1. UN\n\n    DEUX\n\n        trois\n\nFIN\n\n    quatre\n"
    assert named(report) == ["trois", "quatre"]


def test_code_after_code_in_a_list_item_comes_back_as_written(tmp_path):
    page = (
        '1. ```sh\n   pip install chat\n   ```\n\n```\nprint("Bonjour")  # le salut\n```\n\nFin.\n'
    )
    assert downloaded(tmp_path, page, str.upper) == page.replace("Fin.", "FIN.")
    assert 'print("Bonjour")' in " ".join(named(run_of(tmp_path, page, str.upper)[1]))


def test_sentences_of_two_paragraphs_translated_together(tmp_path):
    page = "Un chat.\n\nUn chien. Il dort.\n\nFin.\n"
    got = downloaded(tmp_path, page, str.upper, joined={0})
    assert got == "UN CHAT. UN CHIEN.\n\nIL DORT.\n\nFIN.\n"
    page = "Un chat,\n\nun chien.\n\nFin.\n"
    data, report = run_of(tmp_path, page, str.upper, joined={0})
    assert translated_markdown(report, data) == b"UN CHAT, UN CHIEN.\n\n\n\nFIN.\n"
    assert named(report) == []


def test_a_passage_over_a_heading_or_a_list_leaves_both_as_they_were(tmp_path):
    """Their markers would stay behind with nothing after them."""
    page = "# Un chat\n\nIl dort.\n\n- un\n- deux\n\nFin.\n"
    data, report = run_of(tmp_path, page, str.upper, joined={0, 2})
    assert translated_markdown(report, data) == page.replace("Fin", "FIN").encode()
    assert named(report) == ["Un chat", "Il dort.", "un", "deux"]


def test_a_chain_of_joined_paragraphs_stays_whole_when_a_link_is_lost(tmp_path):
    page = "Un.\n\nDeux. Trois [ici](a.html).\n\nQuatre. Cinq.\n\nSix.\n"
    keep = run_of(tmp_path, page, str.lower, joined={0, 2})
    assert translated_markdown(keep[1], keep[0]).decode() == (
        "un. deux.\n\ntrois [ici](a.html). quatre.\n\ncinq.\n\nsix.\n"
    )
    lost = words({"[ici](a.html)": "ici", "Six": "six"})
    data, report = run_of(tmp_path, page, lost, joined={0, 2})
    assert translated_markdown(report, data) == page.replace("Six", "six").encode()
    assert named(report) == ["Un.", "Deux. Trois [ici](a.html).", "Quatre. Cinq."]


def test_a_paragraph_with_a_part_not_translated_keeps_its_words(tmp_path):
    data, blocks = ingest(tmp_path, "Un chat. Un chien.\n\nFin.\n")
    report = translated_report(blocks, data, fmt="md")
    report = halved(report, "Un chat. Un chien.", "Un chat.")
    assert translated_markdown(report, data) == b"Un chat. Un chien.\n\n[en] Fin.\n"
    [notice] = kept_notices("md", report.blocks, report.segments, report.spans, "en")
    assert " It has a part that was not translated. " in notice.explanation


@pytest.mark.parametrize("end", ["\n", "\r\n", "\r"])
def test_line_ends_and_the_byte_order_mark_stay(tmp_path, end):
    page = "\ufeff---\nlang: fr\n---\n\nUn chat\nnoir.\n\n- deux\n".replace("\n", end)
    got = downloaded(tmp_path, page, words({"Un chat\nnoir": "A\nblack\ncat", "deux": "two"}))
    wanted = "\ufeff---\nlang: en\n---\n\nA\nblack\ncat.\n\n- two\n".replace("\n", end)
    assert got == wanted


def test_mixed_line_ends_and_nul_characters_stay(tmp_path):
    page = "\x00Un\r\x00\nchat\nnoir\rici.\n\nFi\x00n.\x00\r\n"
    got = downloaded(tmp_path, page, words({"Un": "A", "Fin": "End"}))
    assert got == "\x00A\r\nchat\nnoir\rici.\n\nEnd.\x00\r\n"


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("---\nlang: fr\n---", "---\nlang: pt-BR\n---"),
        ("---\nlanguage: 'fr'\n---", "---\nlanguage: 'pt-BR'\n---"),
        ('---\nlocale: "fr_FR" # ici\n---', '---\nlocale: "pt_BR" # ici\n---'),
        ("---\nlangue: fr\nlang: français\n---", None),
        ("---\nsite:\n  lang: fr\n---", None),  # not the page's own
        ("---\nlang:\n---", None),
        ("---\nlanguage: sql\n---", None),  # of the code the page is about
        ('+++\nlang = "fr"\n[x]\nlang = "fr"\n+++', '+++\nlang = "pt-BR"\n[x]\nlang = "fr"\n+++'),
    ],
)
def test_the_language_in_the_front_matter(tmp_path, before, after):
    got = downloaded(tmp_path, f"{before}\n\nUn chat.\n", words({"Un chat": "A"}), lang="pt-BR")
    assert got == f"{after or before}\n\nA.\n"


def test_a_language_yaml_would_read_as_false_is_quoted(tmp_path):
    page = "---\nlang: fr\nlanguage: 'fr'\n---\n\nUn.\n"
    got = downloaded(tmp_path, page, str.upper, lang="no")
    assert got == "---\nlang: \"no\"\nlanguage: 'no'\n---\n\nUN.\n"


def test_a_file_in_which_nothing_was_written_is_the_original(tmp_path):
    assert downloaded(tmp_path, PAGE) == PAGE  # its language included
    assert downloaded(tmp_path, "---\nlang: fr\n---\n\n<p>Un</p>\n", str.upper).endswith("Un</p>\n")


def test_a_run_from_before_blocks_were_marked(tmp_path):
    data, report = run_of(tmp_path, "[a]: b.html\n\nUn.\n", str.upper)
    for block in report.blocks:
        block.provenance.word_kept = False
    assert translated_markdown(report, data) == b"[a]: b.html\n\nUN.\n"


def test_a_run_of_a_markdown_file_by_its_longer_name(tmp_path):
    """A queued run's format is its file's extension."""
    data, report = run_of(tmp_path, "[a]: b.html\n\nUn.\n", str.upper)
    report.document.format = "markdown"
    assert translated_markdown(report, data) == b"[a]: b.html\n\nUN.\n"
    notices = [
        kept_notices(fmt, report.blocks, report.segments, report.spans, "en")
        for fmt in ("md", "markdown")
    ]
    assert len(notices[0]) == 1 and notices[0] == notices[1]


def test_a_file_that_is_not_the_one_translated_is_refused(tmp_path):
    data, report = run_of(tmp_path, "Un chat.\n")
    with pytest.raises(ExportError, match="is not the file that was translated"):
        translated_markdown(report, data + b"\n")
    report.blocks[0].text = "Un chien."
    with pytest.raises(ExportError, match="does not match the text that was translated"):
        translated_markdown(report, data)
    report.document.format = "txt"
    with pytest.raises(ExportError, match="only a translation of a Markdown file"):
        translated_markdown(report, data)


def test_a_file_that_reads_wrong_when_written_is_never_given(tmp_path, monkeypatch):
    """The last line of defence: with the check of each block turned off, the blocks where the
    written file reads otherwise keep their words, and if it still does, the file is refused."""
    monkeypatch.setattr(md_file, "unsafe_blocks", lambda *_: set())
    page = "Un.\n\nDeux.\n\nTrois.\n"
    data, report = run_of(tmp_path, page, words({"Un": "One", "Deux.": "- a\n- b", "Trois": "3!"}))
    # also the one before, whose words might be why
    assert translated_markdown(report, data) == b"Un.\n\nDeux.\n\n3!.\n"
    monkeypatch.setattr(md_file, "_differing", lambda *_: {0})
    with pytest.raises(ExportError, match="could not be written back as a Markdown file"):
        translated_markdown(report, data)


PARTS = [
    "# ",
    " ",
    "  ",
    "    ",
    "\t",
    "- ",
    "1. ",
    "> ",
    "```\n",
    "***",
    "---",
    "a",
    "word",
    "Bob. ",
]
PARTS += ["`x`", "`", "\n", "\n", "\n\n", "\r\n", "\r", "<div>", "</div>", "<b>", "<!--", "-->"]
PARTS += [
    "[a]: b",
    "[^1]",
    "[a]",
    "| a | b |",
    "|---|---|",
    "[x] ",
    "\\",
    "**",
    "\u00a0",
    "lang: fr",
]
PARTS += ["[t](http://a.b/c)", "![p](q.png)", "\x00", "{{ a }}"]


@pytest.mark.parametrize("seed", range(4))
def test_random_files_come_back_the_same_but_for_their_words(tmp_path, monkeypatch, seed):
    """Whatever the file, a translation that changes only letters' case changes nothing else, and
    one that breaks things is never written: each file reads as it was meant to at once."""
    second = []
    differing = md_file._differing

    def watched(*args):
        second.append(differing(*args))
        return second[-1]

    monkeypatch.setattr(md_file, "_differing", watched)
    rng = random.Random(seed)

    def broken(text: str) -> str:
        at = rng.randint(0, len(text))
        return text[:at] + rng.choice(PARTS) + text[at:]

    for _ in range(300):
        page = "".join(rng.choice(PARTS) for _ in range(rng.randint(1, 30)))
        page = re.sub(r"([.])[ \t\u00a0\x00]+", r"\1 ", page)  # sentences come back a space apart
        if not re.search(r"\w", page):
            continue
        data, report = run_of(tmp_path, page, str.upper, lang="fr")
        got = translated_markdown(report, data)
        assert got.replace(b"\0", b"").lower() == data.replace(b"\0", b"").lower()
        data, report = run_of(tmp_path, page, broken, lang="fr", joined={rng.randint(0, 9)})
        translated_markdown(report, data)
    assert not any(second)


@pytest.mark.parametrize(
    "part",
    [
        "Un [chat](a.html) `x`.\n\n",
        "[",
        "](",
        "<a ",
        "`" * 3 + "`x",
        "<!--",
        "- ",
        "> ",
        "| a ",
        "\\[",
    ],
)
def test_time_grows_with_the_file(tmp_path, part):
    def make(size):
        data, blocks = ingest(tmp_path, "a " + part * size + " z")
        report = translated_report(blocks, data, fmt="md")

        def work():
            translated_markdown(report, data)
            kept_notices("md", report.blocks, report.segments, report.spans, "en")

        return work

    assert_scales_linearly(make, 3000 // len(part) + 200)

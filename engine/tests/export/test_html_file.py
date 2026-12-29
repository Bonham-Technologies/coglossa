"""CGL-270: a web page downloaded as the same file, translated."""

import hashlib
import random
import re

import pytest

from coglossa.export.html import render_html
from coglossa.export.html_file import translated_html
from coglossa.export.kept import kept_blocks, kept_notices
from coglossa.export.office import ExportError
from coglossa.ingest import html_source
from coglossa.ingest.html import HtmlIngestor
from coglossa.schema import (
    BlockKind,
    InlineMark,
    MarkKind,
    Report,
    Segment,
    SpanFormatting,
)
from coglossa.segment.markup import char_keys
from tests.export.conftest import make_span, translated_report

BOLD, ITALIC, LINK = MarkKind.BOLD, MarkKind.ITALIC, MarkKind.LINK
PAGE = """<!DOCTYPE html>
<!-- made by hand -->
<html lang="fr"  class=no-js>
<head><meta charset="utf-8"><title>Le chat &amp; le chien</title>
<style>p > b { color: red }</style>
<script>if (a < b && c > "d") { document.write("<p>Non</p>") }</script></head>
<body onload='go("x")'>
<h1 id=top>Bonjour&nbsp;!</h1>
<nav><ul><li><a href="deux.html">Page deux</a><li><a href=#top>Haut</a></ul></nav>
<p  class="a b">Un <b class='x'>gros</b> chat <!-- un vrai --><em>noir</em>.</p>
<table><tr><td>Un<td><img src="c.png" alt='Un chat'> Deux</table>
<pre><code>print("&lt;b&gt;")</code></pre>
<hr/>
<p>D&eacute;j&agrave; vu<br>
et revu, <a href="https://example.org/?a=1&amp;b=2" target=_blank>ici</a>.</p>
</body>
</html>
"""


def ingest(tmp_path, page: str | bytes):
    data = page.encode() if isinstance(page, str) else page
    path = tmp_path / "source.html"
    path.write_bytes(data)
    return data, HtmlIngestor().ingest(path).blocks


def passage(n, segment, last=None, text=None, marks=()):
    span = make_span(f"p{n}", segment.id, (last or segment).id, segment.text)
    text = segment.text if text is None else text
    formatting = SpanFormatting(text=text, marks=list(marks))
    return span.model_copy(update={"text": text, "formatting": formatting})


def spread(marks, start, end):
    """The marks of a block over one of its sentences."""
    return [
        m.model_copy(update={"start": max(m.start, start) - start, "end": min(m.end, end) - start})
        for m in marks
        if m.start < end and m.end > start
    ]


def as_is(tmp_path, page, *, lang="fr", change=str) -> tuple[bytes, Report]:
    """A run of `page` in which each sentence was "translated" by `change`, which keeps lengths,
    with its formatting."""
    data, blocks = ingest(tmp_path, page)
    segments, spans = [], []
    for block in blocks:
        for m in re.finditer(r"\S.*?(?:[.!?](?=\s|$)|$)", block.text, re.DOTALL):
            segment = Segment(
                id=f"s{len(segments) + 1}",
                block_id=block.id,
                start=m.start(),
                end=m.end(),
                text=m[0],
            )
            segments.append(segment)
            text = m[0] if block.provenance.keep else change(m[0])
            marks = spread(block.provenance.marks, *m.span())
            spans.append(passage(len(spans) + 1, segment, text=text, marks=marks))
    report = translated_report(blocks, data, fmt="html", target_lang=lang)
    return data, report.model_copy(update={"segments": segments, "spans": spans})


def translate(tmp_path, page, *said, lang="fr") -> str:
    """`page` with its passages, in order, translated as `said`: a text, or a text and its
    formatting as {words: kind or (LINK, address)}. The last passages keep their words."""
    data, report = as_is(tmp_path, page, lang=lang)
    spans = list(report.spans)
    segments = {s.id: s for s in report.segments}
    for n, item in enumerate(said):
        text, formats = item if isinstance(item, tuple) else (item, {})
        marks = []
        for words, kind in formats.items():
            kind, href = kind if isinstance(kind, tuple) else (kind, None)
            at = text.index(words)
            marks.append(InlineMark(start=at, end=at + len(words), kind=kind, href=href))
        spans[n] = passage(n + 1, segments[spans[n].start], text=text, marks=marks)
    return translated_html(report.model_copy(update={"spans": spans}), data).decode()


def body(page: str) -> str:
    """What is inside the <html> a download adds to a page that has none."""
    return re.sub(r"^<html[^>]*>|</html>$", "", page)


# ---------------------------------------------------------------- everything else stays


def test_a_page_translated_as_itself_keeps_every_byte(tmp_path):
    data, report = as_is(tmp_path, PAGE)
    out = translated_html(report, data).decode()
    expected = PAGE.replace("Bonjour&nbsp;!", "Bonjour !")
    # its own words are written with the characters themselves; a thing comes after its passage
    expected = expected.replace("D&eacute;j&agrave;", "Déjà")
    expected = expected.replace(
        "chat <!-- un vrai --><em>noir</em>.", "chat <em>noir</em>.<!-- un vrai -->"
    )
    assert out == expected


def test_only_the_words_the_alt_text_and_the_language_change(tmp_path):
    data, report = as_is(tmp_path, PAGE, lang="de", change=str.upper)
    out = translated_html(report, data).decode()
    head = PAGE[: PAGE.index("<body")].replace('lang="fr"', 'lang="de"')
    assert out.startswith(head)
    assert '<li><a href="deux.html">PAGE DEUX</a><li><a href=#top>HAUT</a></ul>' in out
    assert "<td>UN<td><img src=\"c.png\" alt='UN CHAT'> DEUX</table>" in out
    big = "<b class='x'>GROS</b>"
    assert f'<p  class="a b">UN {big} CHAT <em>NOIR</em>.<!-- un vrai --></p>' in out
    assert '<pre><code>print("&lt;b&gt;")</code></pre>\n<hr/>' in out
    link = '<a href="https://example.org/?a=1&amp;b=2" target=_blank>ICI</a>'
    assert f"<p>DÉJÀ VU<br>\nET REVU, {link}.</p>\n</body>\n</html>\n" in out


def test_line_ends_are_kept(tmp_path):
    page = "<html lang='en'>\r\n<p>One.\r\n</p>\r\n</html>\r\n"
    assert translate(tmp_path, page, "Un.") == page.replace("One", "Un").replace("en", "fr")


# ------------------------------------------------------------------------- formatting


@pytest.mark.parametrize(
    ("page", "said", "expected"),
    [
        # the original's tags, wherever the words went
        ('<p>A <b class="k">big</b> cat', ("Un chat gros", {"gros": BOLD}),
         '<p>Un chat <b class="k">gros</b>'),
        # nested as in the original
        ("<p>A <i><b>big</b> cat</i>.", ("Un gros chat.", {"gros": BOLD, "gros chat": ITALIC}),
         "<p>Un <i><b>gros</b> chat</i>."),
        # the second word in bold takes the second tag
        ("<p><b>A</b> or <strong>B</strong>", ("X ou Y", {"X": BOLD, "Y": BOLD}),
         "<p><b>X</b> ou <strong>Y</strong>"),
        # a tag written twice gives its id once
        ("<p>So <b class=k id = 'i'>big</b> it is", ("Si X et Y", {"X": BOLD, "Y": BOLD}),
         "<p>Si <b class=k id = 'i'>X</b> et <b class=k>Y</b>"),
        ("<p>So <b ID=i lang=en>big</b> it is", ("Si X et Y", {"X": BOLD, "Y": BOLD}),
         '<p>Si <b ID=i lang="fr">X</b> et <b lang="fr">Y</b>'),
        # formatting a reviewer added, and formatting the translation lost
        ("<p>A big cat", ("Un gros chat", {"gros": BOLD}), "<p>Un <b>gros</b> chat"),
        ("<p>A cat", ("Un chat", {"chat": (LINK, 'http://a.b/?q="&c')}),
         '<p>Un <a href="http://a.b/?q=&quot;&amp;c">chat</a>'),
        ('<p>A <b>big</b> <i id="n">cat</i>', "Un gros chat", '<p>Un gros chat<i id="n"></i>'),
        # what is around the whole block is not touched, whatever the passage kept
        ("<p><b>All</b></p>", ("Tout", {"Tout": BOLD}), "<p><b>Tout</b></p>"),
        ('<li><a href="2.html"> Next </a>', "Suite", '<li><a href="2.html"> Suite </a>'),
        ("<p><i>A <b>b</b> c</i>", ("X Y", {"X Y": ITALIC, "Y": BOLD}), "<p><i>X <b>Y</b></i>"),
        # what the page would read as markup
        ("<p>A", "a < b & c > d", "<p>a &lt; b &amp; c &gt; d"),
        ("<p>A", "<script>x</script>", "<p>&lt;script&gt;x&lt;/script&gt;"),
    ],
)  # fmt: skip
def test_formatting(tmp_path, page, said, expected):
    assert body(translate(tmp_path, page, said)) == expected


# --------------------------------------------- links to a place on the site (CGL-282)


@pytest.mark.parametrize(
    ("page", "said", "expected"),
    [
        ('<p>See <a class=k href="two.html" title="Two">page two</a> now',
         ("Voir la page deux", {"page deux": (LINK, "two.html")}),
         '<p>Voir la <a class=k href="two.html" title="Two">page deux</a>'),
        ('<p>See <a href="#two">below</a>', ("Voir plus bas", {"plus bas": (LINK, "#two")}),
         '<p>Voir <a href="#two">plus bas</a>'),
        ("<p>Or <A HREF='javascript:go(1)' id=g>go</a>",
         ("Ou allez", {"allez": (LINK, "javascript:go(1)")}),
         "<p>Ou <A HREF='javascript:go(1)' id=g>allez</a>"),
        ('<p>A <a href="">b</a>', ("Un b", {"b": (LINK, "")}), '<p>Un <a href="">b</a>'),
        # each on its own words, in the order the translation has them, beside a web link
        ('<p>The <a href="/a">red</a> <a rel=x href="b.html#c">house</a> <a href="http://x.y">is</a>',
         ("La maison rouge est", {"maison": (LINK, "b.html#c"), "rouge": (LINK, "/a"),
                                  "est": (LINK, "http://x.y")}),
         '<p>La <a rel=x href="b.html#c">maison</a> <a href="/a">rouge</a> <a href="http://x.y">est</a>'),
        # one address twice: the first words take the first tag
        ('<p><a href="t" id=1>One</a> or <a href="t" id=2>two</a>',
         ("Un ou deux", {"Un": (LINK, "t"), "deux": (LINK, "t")}),
         '<p><a href="t" id=1>Un</a> ou <a href="t" id=2>deux</a>'),
        # an address the parser and `html.unescape` read differently
        ('<p>A <a href="p?a=1&region=2&copy=3">b</a>',
         ("Un b", {"b": (LINK, "p?a=1&region=2&copy=3")}),
         '<p>Un <a href="p?a=1&region=2&copy=3">b</a>'),
        ('<p>A <a class=k href="http://x.y/?a=1&region=2">b</a>',
         ("Un b", {"b": (LINK, "http://x.y/?a=1&region=2")}),
         '<p>Un <a class=k href="http://x.y/?a=1&region=2">b</a>'),
        # around the whole block it is not touched
        ('<p><a href="two.html">All</a>', ("Tout", {"Tout": (LINK, "two.html")}),
         '<p><a href="two.html">Tout</a>'),
        # in code that goes back as it was
        ("<p>A <code>x <a href=y.html>y</a></code>", ("Un x y", {"y": (LINK, "y.html")}),
         "<p>Un <code>x <a href=y.html>y</a></code>"),
        # one the original doesn't have, or the page doesn't, is not made
        ("<p>A cat", ("Un chat", {"chat": (LINK, "two.html")}), "<p>Un chat"),
        ("<p>A cat", ("Un chat", {"chat": (LINK, "javascript:go(1)")}), "<p>Un chat"),
        # nor written in the words that only link text around the block has
        ('<p>A <a href="t">b</a>', "Un b", "<p>Un b"),
    ],
)  # fmt: skip
def test_a_link_to_a_place_on_the_site_comes_back(tmp_path, page, said, expected):
    data, report = as_is(tmp_path, page)
    assert not any(b.provenance.word_kept for b in report.blocks)
    assert kept_notices("html", report.blocks, report.segments, report.spans) == []
    assert body(translate(tmp_path, page, said)) == expected


def test_a_link_of_the_next_paragraph_is_written_where_its_words_went(tmp_path):
    """A passage over two paragraphs is written in the first, with the second's link; not inside
    another link."""
    long = "data:," + "x" * 2_000
    for first, expected in [
        ("<p>One", '<p>Un <a href="t.html">deux</a></p>'),
        ('<p><a href="s.html">One</a>', '<p><a href="s.html">Un deux</a></p>'),
        ('<a href="s.html">Zero <p>One', '<a href="s.html">Zero <p>Un deux</p>'),
        # also one that no passage records
        (f'<a href="{long}">Zero <p>One</p></a>', f'<a href="{long}">Zero <p>Un deux</p></a>'),
    ]:
        end = "" if first.endswith("</a>") and "<p>One</p>" in first else "</p>"
        page = f'<html lang="fr"><h1>H</h1>{first}{end}<p><a href="t.html">two</a> x</p>'
        data, report = as_is(tmp_path, page)
        *before, one, two = report.segments
        mark = InlineMark(start=3, end=7, kind=LINK, href="t.html")
        joined = passage(9, one, two, text="Un deux", marks=[mark])
        spans = [*report.spans[: len(before)], joined]
        out = translated_html(report.model_copy(update={"spans": spans}), data).decode()
        assert out == f'<html lang="fr"><h1>H</h1>{expected}<p></p>'


def test_a_page_in_links_that_are_not_closed(tmp_path):
    """One is around the paragraphs after it, as it was. With too many to tell, those with a link
    on the site keep their words, and the others are translated."""
    many = "".join(f'<a href="p{n}.html">w ' for n in range(70))
    for opened, here in [
        ('<a href="menu.html">Menu ', '<p>TO <a href="t.html">HERE</a> NOW</p>'),
        (many, '<p>To <a href="t.html">here</a> now</p>'),
    ]:
        page = (
            f'<html lang="de"><div>{opened}<p>Plain <b>one</b></p>'
            '<p>To <a href="http://x.y">the web</a> now</p><p>To <a href="t.html">here</a> now</p>'
        )
        data, report = as_is(tmp_path, page, lang="de", change=str.upper)
        assert report.blocks[-1].provenance.word_kept is (opened == many)
        out = translated_html(report, data).decode()
        assert out.endswith(
            f'<p>PLAIN <b>ONE</b></p><p>TO <a href="http://x.y">THE WEB</a> NOW</p>{here}'
        )


@pytest.mark.parametrize(
    ("page", "expected"),
    [
        ('<p>See <a href="two.html">two</a> now</p><p>Plain</p>',
         '<p>See <a href="two.html">two</a> now</p><p>PLAIN</p>'),
        ("<p>Go <a href=#a>up</a></p><p>Or <a href='javascript:go()'>go</a></p>", None),
        ("<p>See <code>x <a href=y.html>y</a></code> now</p>", None),
        ("<p>A <a href=t.html><br></a> b</p>", None),
        ("<p>A <a href='p?a=1&region=2'>b</a> c</p>", None),
        ("<p><a href=two.html>All</a></p>", "<p><a href=two.html>ALL</a></p>"),
        ("<p>A <a href=t.html><img src=i></a> b</p>", "<p>A B<a href=t.html><img src=i></a></p>"),
        ('<a href=/m>Menu <p>To <a href="http://x.y">x</a> now</p>',
         '<a href=/m>MENU <p>TO <a href="http://x.y">X</a> NOW</p>'),
        ("<a href=/m>Menu <p>To <a href=t>x</a> now</p><p>One</p>",
         "<a href=/m>MENU <p>To <a href=t>x</a> now</p><p>ONE</p>"),
    ],
)  # fmt: skip
@pytest.mark.parametrize("marked", [True, False])
def test_a_page_read_before_these_links_were_recorded(
    tmp_path, monkeypatch, page, expected, marked
):
    """It downloads as it did then: a paragraph with one keeps its words, also when it was read
    before blocks were marked."""
    page = f'<html lang="de">{page}'
    with monkeypatch.context() as then:
        then.setattr("coglossa.ingest.html.page_link", lambda href: None)
        data, report = as_is(tmp_path, page, lang="de", change=str.upper)
    if not marked:
        for block in report.blocks:
            block.provenance.word_kept = False
    assert not any(m.href in ("two.html", "t", "t.html") for b in report.blocks
                   for m in b.provenance.marks)  # fmt: skip
    out = translated_html(report, data).decode()
    assert out == (page if expected is None else f'<html lang="de">{expected}')


@pytest.mark.parametrize(
    ("link", "kept"),
    [
        ("<a href=t.html>&#1;&#65535;</a>", True),  # characters no passage can hold
        ("<a href=t.html>x&#1;</a>", True),
        ("<a href=http://x.y>&#1;</a>", True),
        ("<a href=t.html> </a>", False),
        ("<a href=t.html></a>", False),
        ("<a href='t&#65535;.html'>x</a>", False),
        ("<a href='http://x\x01.y'>x</a>", True),  # a web address only without it
    ],
)
def test_reading_and_downloading_agree_on_a_link_whose_characters_are_dropped(tmp_path, link, kept):
    page = f'<html lang="de"><p>One {link} two</p>'
    data, report = as_is(tmp_path, page, lang="de", change=str.upper)
    assert report.blocks[0].provenance.word_kept is kept
    out = translated_html(report, data).decode()
    assert (out == page) is kept
    assert link[: link.index(">") + 1] in out


def test_the_reason_a_link_was_kept_stays_in_an_older_run_s_notice(tmp_path, monkeypatch):
    monkeypatch.setattr("coglossa.ingest.html.page_link", lambda href: None)
    _, report = as_is(tmp_path, '<p>See <a href="two.html">two</a> now</p>')
    [notice] = kept_notices("html", report.blocks, report.segments, report.spans)
    assert "a link that was not recorded when the file was read" in notice.explanation


@pytest.mark.parametrize(
    "page",
    [
        # a link in what is skipped, and one that the parser ends when the next starts
        '<p>A <button><a href="s.html">s</a></button> <a href="t.html">b</a> c</p>',
        '<p>A <a href="s.html">b <i>c</i> <a href="t.html">d</a> e</p><p>f</p>',
        '<table><a href="s.html"><tr><td>A <b>b</b></a></table><p>f <a href="t">g</a></p>',
    ],
)
def test_a_link_the_parser_reads_elsewhere_is_never_lost(tmp_path, page):
    data, report = as_is(tmp_path, f'<html lang="de">{page}', lang="de", change=str.upper)
    out = translated_html(report, data).decode()
    links = re.findall(r"<a href=[^>]*>", page)
    # what is skipped comes after the words it stood in
    assert sorted(re.findall(r"<a href=[^>]*>", out)) == sorted(links)


@pytest.mark.parametrize(
    ("page", "said", "expected"),
    [
        # around whole passages a plain wrapper stays; around part of one it goes
        ('<p><span class="a">One.</span> <span class="b">Two.</span>', ["Un.", "Deux."],
         '<p><span class="a">Un.</span> <span class="b">Deux.</span>'),
        ("<p><small>One. Two.</small> Three.", ["Un.", "Deux.", "Trois."],
         "<p><small>Un. Deux.</small> Trois."),
        ('<p>A <span class="a">big</span> cat.', ["Un gros chat."], "<p>Un gros chat."),
        ("<p>A <span>big <b>red</b></span> cat.", [("Un X.", {"X": BOLD})], "<p>Un <b>X</b>."),
        # a name that a link can point to stays
        ('<p>A <span id="s">big</span> cat. <a name="t">Two</a>.', ["Un gros chat.", "Deux."],
         '<p>Un gros chat.<span id="s"></span><a name="t"></a> Deux.'),
        ('<p><font id="s">One.</font> Two.', ["Un.", "Deux."],
         '<p><font id="s">Un.</font> Deux.'),
        # images, notes and the like come after their passage; before the first word, first
        ('<p>One <img src=i> dog.<sup role="doc-noteref">1</sup> Two.', ["Un chien.", "Deux."],
         '<p>Un chien.<img src=i><sup role="doc-noteref">1</sup> Deux.'),
        ("<p><b><i class=icon></i> One</b> two.", [("Un deux.", {"Un": BOLD})],
         "<p><i class=icon></i><b>Un</b> deux."),
        ("<p>One<wbr>two <button>Go <b>on</b></button> three", ["Un"],
         "<p>Un<wbr><button>Go <b>on</b></button>"),
        ('<p>One <a href="#x"><img src=i></a> two', ["Un"],
         '<p>Un<a href="#x"><img src=i></a>'),
    ],
)  # fmt: skip
def test_what_else_a_block_holds(tmp_path, page, said, expected):
    assert body(translate(tmp_path, page, *said)) == expected


@pytest.mark.parametrize(
    ("page", "said", "expected"),
    [
        ("<p>Run <code class=c>f(<i>x</i>)</code> now", "Lancez f(x) ici",
         "<p>Lancez <code class=c>f(<i>x</i>)</code> ici"),
        ('<p>Buy <span translate="no">Acme</span> now', ("Achetez Acme", {"Achetez Acme": BOLD}),
         '<p><b>Achetez <span translate="no">Acme</span></b>'),
        # two of the same, in order, and one inside another
        ("<p><code id=1>x</code> or <code id=2>x</code> in <code>f(x)</code>", "f(x) : x, x",
         "<p><code>f(x)</code> : <code id=1>x</code>, <code id=2>x</code>"),
        # which "a" is the code can't be told; a missing one leaves its name
        ("<p>Press <code>a</code> to add", "Pulse a para a", "<p>Pulse a para a"),
        ("<p>Press <code>a</code> to add", "Pulse para", "<p>Pulse para"),
        ("<p>Press <code id=k>a</code> to add", "Pulse", "<p>Pulse<code id=k></code>"),
        # whole words only
        ("<p>Press <code>a</code> to add", "La a es", "<p>La <code>a</code> es"),
        ("<p>按 <code>a</code> 键", "按a键", "<p>按<code>a</code>键"),
        # a link not to translate is one link
        ('<p>See <a href="http://a.b" class="notranslate">Acme</a> now',
         ("Voir Acme", {"Acme": (LINK, "http://a.b")}),
         '<p>Voir <a href="http://a.b" class="notranslate">Acme</a>'),
        ("<p>Do <code>a<br>b</code> now<br/>or not", "Do a\nb\nnon",
         "<p>Do <code>a<br>b</code><br/>non"),
    ],
)  # fmt: skip
def test_code_and_text_not_to_translate(tmp_path, page, said, expected):
    assert body(translate(tmp_path, page, said)) == expected


def test_line_breaks_come_back_as_they_were_written(tmp_path):
    page = "<p>One<br />\n two.<BR><br>\nThree"
    assert body(translate(tmp_path, page, "Un\ndeux.", "Trois")) == (
        "<p>Un<br />\n deux.<BR><br>\nTrois"
    )
    assert body(translate(tmp_path, page, "Un", "A\nB")) == "<p>Un<BR><br>\nA<BR><br>\nB"
    assert body(translate(tmp_path, "<p>One", "Un\ndeux")) == "<p>Un<br/>deux"


@pytest.mark.parametrize(
    ("page", "said", "expected"),
    [
        # a link around a heading and a paragraph is not written again inside them
        ('<a href="http://x.y" class=k><h3>One</h3><p>A <b>b</b>.</p></a>',
         [("Un", {"Un": (LINK, "http://x.y")}),
          ("Le b.", {"b": BOLD, "Le b.": (LINK, "http://x.y")})],
         '<a href="http://x.y" class=k><h3>Un</h3><p>Le <b>b</b>.</p></a>'),
        # the slash is part of the address
        ("<p><a href=http://x.y/>One</a>", [("Un", {"Un": (LINK, "http://x.y/")})],
         "<p><a href=http://x.y/>Un</a>"),
        # formatting over two of a block's three sentences keeps its own tag in each
        ("<p>A. <b class=k id=q>B. C.</b>", ["X.", ("Y.", {"Y.": BOLD}), ("Z.", {"Z.": BOLD})],
         "<p>X. <b class=k id=q>Y.</b> <b class=k>Z.</b>"),
        # a line break before all the words
        ("<p><b><br>One</b><br class=x>two", ["Un\ndeux"], "<p><br>Un<br class=x>deux"),
        # white space written as a reference is no code
        ("<p>Run <code>&ensp;</code> now", ["Lancez"], "<p>Lancez<code>&ensp;</code>"),
        # letters whose lower case is longer
        ('<p>\u0130\u0130\u0130 <b class=k id="i">big</b> it',
         [("Si X et Y", {"X": BOLD, "Y": BOLD})],
         '<p>Si <b class=k id="i">X</b> et <b class=k>Y</b>'),
        ("<xmp>a</xmp><p>One</p><title>t", ["a", "Un"], "<xmp>a</xmp><p>Un</p><title>t"),
    ],
)  # fmt: skip
def test_the_page_around_the_words(tmp_path, page, said, expected):
    assert body(translate(tmp_path, page, *said)) == expected


# ---------------------------------------------------------------- what keeps its words


@pytest.mark.parametrize(
    "page",
    [
        f'<p>See <a href="data:,{"x" * 2000}">this</a> now',  # no passage records this link
        "<p>See <a href=two.html>page <a href=three.html>two</a> now",
        "<p>It <b>never closes",
        "<p>One <b>two <i>three</b> four</i>",
        "<p>One</b> two",
        "<p>It was <del>red</del> blue",
        "<p>A <q>said</q> B",
        "<p>A <my-word>said</my-word> B",
        "<p>A <b>b<p>B</p>c</b>",
        '<pre translate="yes">The rose\n  is red</pre>',
        "<p>A <code>x <img src=i></code> B",
        "<p>A <code><br>x</code> B",
        # what the parser reads as text and a tag's end alike
        "<p>One<title>T<b>x</b></title>two",
        "<div><xmp>a <b></xmp></div>",
    ],
)
def test_a_block_that_cannot_be_written_back_keeps_its_words(tmp_path, page):
    page = f"<html lang=en><p>First.</p>{page}"
    data, report = as_is(tmp_path, page, lang="de", change=str.upper)
    marked = [b for b in report.blocks if b.provenance.word_kept]
    assert marked
    out = translated_html(report, data).decode()
    start = '<html lang="de"><p>FIRST.</p>'
    assert out.startswith(start)
    tail = page.split("</p>", 1)[1]
    if len(marked) == len(report.blocks) - 1:
        assert out == start + tail
    [notice] = kept_notices("htm", report.blocks, report.segments, report.spans)
    assert "Same file (web page) download" in notice.explanation
    assert "such as a tag that is not closed, or a link that was not recorded" in notice.explanation
    assert notice.evidence == {"blocks": [b.id for b in marked]}


@pytest.mark.parametrize(
    ("page", "expected"),
    [
        ('<p>a<?php echo "<b>"; ?>z</p>', '<p>A"; ?&gt;Z<?php echo "<b></p>'.replace("<b>", "<b>")),
        ("<p>a<![CDATA[b<i>c]]>d</p>", "<p>AC]]&gt;D<![CDATA[b<i></p>"),
        ('<p title=a>b">x</p>', '<p title=a>B"&gt;X</p>'),
        ("<p>a<!-->b--> c</p>", "<p>AB--&gt; C<!--></p>"),
    ],
)
def test_odd_markup_is_read_as_the_parser_reads_it(tmp_path, page, expected):
    data, report = as_is(tmp_path, page, change=str.upper)
    assert body(translated_html(report, data).decode()) == expected


def test_a_loose_sign_is_text(tmp_path):
    page = "<html lang=en><textarea></textarea><p>1 < 2 and 3 <4"
    data, report = as_is(tmp_path, page, lang="fr", change=str.upper)
    assert translated_html(report, data).decode() == (
        '<html lang="fr"><textarea></textarea><p>1 &lt; 2 AND 3 &lt;4'
    )


@pytest.mark.parametrize("page", ["", " \n", "<!-- c -->", "<html lang=en><p></p></html>"])
def test_a_page_without_words_stays_as_it_is(tmp_path, page):
    data, report = as_is(tmp_path, page)
    assert (report.blocks, translated_html(report, data)) == ([], data)


def test_a_block_that_shares_a_passage_with_a_kept_one_keeps_its_words(tmp_path):
    page = "<html lang=en><p>One and</p><p>two <q>or</q> three</p><p>Four</p>"
    data, report = as_is(tmp_path, page, lang="de", change=str.upper)
    s = report.segments
    spans = [passage(1, s[0], s[1], "EINS ZWEI"), passage(2, s[2], text="VIER")]
    out = translated_html(report.model_copy(update={"spans": spans}), data).decode()
    assert out == page.replace("en", '"de"', 1).replace("Four", "VIER")


def test_a_passage_over_two_blocks_is_written_in_the_first(tmp_path):
    page = "<html lang=en><p>One and</p><p id=x><img src=i>two</p>"
    data, report = as_is(tmp_path, page)
    s = report.segments
    spans = [passage(1, s[0], s[1], "Un et deux")]
    out = translated_html(report.model_copy(update={"spans": spans}), data).decode()
    assert out == '<html lang="fr"><p>Un et deux</p><p id=x><img src=i></p>'


def test_a_passage_without_a_translation_keeps_its_block(tmp_path):
    page = "<html lang=en><p>One. Two.</p><p>Three.</p><img src=i alt='Four'>"
    data, report = as_is(tmp_path, page, change=str.upper)
    spans = [
        s.model_copy(update={"text": "" if n in (1, 3) else s.text})
        for n, s in enumerate(report.spans)
    ]
    report = report.model_copy(update={"spans": spans})
    assert translated_html(report, data).decode() == (
        "<html lang=\"fr\"><p>One. Two.</p><p>THREE.</p><img src=i alt='Four'>"
    )
    [notice] = kept_notices("html", report.blocks, report.segments, report.spans)
    assert 'keeps its original words: "One. Two.". It has a part that was not' in notice.explanation


def test_nothing_translated_leaves_the_file_alone(tmp_path):
    data, report = as_is(tmp_path, "<html lang=en><p>One</p>", change=lambda _: "")
    assert translated_html(report, data) == data


def test_a_file_read_before_blocks_were_marked(tmp_path):
    page = "<html lang=en><p>See <q>b</q> now</p><p>Two</p><img alt='A cat'>"
    data, report = as_is(tmp_path, page, lang="de", change=str.upper)
    older = [
        b.model_copy(update={"provenance": b.provenance.model_copy(update={"word_kept": False})})
        for b in report.blocks
        if b.kind is not BlockKind.ALT_TEXT  # nor alt text read (CGL-197)
    ]
    older_report = report.model_copy(
        update={"blocks": older, "segments": report.segments[:2], "spans": report.spans[:2]}
    )
    assert translated_html(older_report, data).decode() == (
        page.replace("lang=en", 'lang="de"').replace("Two", "TWO")
    )


# ------------------------------------------------------------- language and direction


@pytest.mark.parametrize(
    ("page", "lang", "expected"),
    [
        ("<html><p>A", "ar", '<html lang="ar" dir="rtl"><p>A'),
        ("<html lang><p>A", "fr", '<html lang="fr" lang><p>A'),
        ("<HTML LANG='en' xml:lang=en dir=\"rtl\"><p>A", "fr",
         "<HTML LANG='fr' xml:lang=\"fr\" dir=\"ltr\"><p>A"),
        ("<html dir=ltr><p dir=auto>A", "he", '<html lang="he" dir="rtl"><p dir=auto>A'),
        # inside the page, only around what was translated
        ("<html><div lang=en dir=ltr><p>A</div><div lang=en><pre>x</pre></div>", "ar",
         '<html lang="ar" dir="rtl"><div lang="ar" dir="rtl"><p>A</div>'
         "<div lang=en><pre>x</pre></div>"),
        ('<html><p>A <b lang="en">b</b>', "fr", '<html lang="fr"><p>A <b lang="fr">b</b>'),
        ("<html><p><span lang=en>A.</span> <i>B</i>", "fr",
         '<html lang="fr"><p><span lang="fr">A.</span> <i>B</i>'),
        # a page without the tag gets it, after what comes before a page
        ("<!DOCTYPE html>\n<!-- c -->\n<title>T</title><p>A", "ar",
         '<!DOCTYPE html>\n<!-- c -->\n<html lang="ar" dir="rtl"><title>T</title><p>A</html>'),
        ("A</html>\n", "fr", '<html lang="fr">A</html>\n'),
        ("<html><p>A", 'x"><script>', '<html lang="x&quot;&gt;&lt;script&gt;"><p>A'),
    ],
)  # fmt: skip
def test_language_and_direction(tmp_path, page, lang, expected):
    assert translate(tmp_path, page, lang=lang) == expected


def test_an_alt_text_is_written_in_its_quotes(tmp_path):
    page = """<html lang=en><img alt=Cat><p>A <img lang=en alt='A "cat"' src=i> b</p>"""
    assert translate(tmp_path, page, 'L\'"un" & <b>', "X", "Y'z") == (
        '<html lang="fr"><img alt="L&#x27;&quot;un&quot; &amp; &lt;b&gt;">'
        "<p>X<img lang=\"fr\" alt='Y&#x27;z' src=i></p>"
    )


# ------------------------------------------------------------------------- encodings


@pytest.mark.parametrize(
    ("page", "encoding"),
    [
        ('<html lang="en"><p>\u00e9t\u00e9</p>', "utf-8-sig"),
        ('<?xml version="1.0" encoding="UTF-8"?>\n<html lang="en"><p>\u00e9<br/>x</p>', "utf-8"),
        ('<html lang="en"><meta charset="windows-1251"><p>\u043a\u043e\u0442</p>', "cp1251"),
        ('<html lang="en"><meta charset="shift_jis"><p>\u732b</p>', "shift_jis"),
        ('<html lang="en"><p>\u00e9t\u00e9</p>', "latin-1"),  # none declared
    ],
)
def test_the_file_keeps_its_encoding(tmp_path, page, encoding):
    data, report = as_is(tmp_path, page.encode(encoding), lang="en")
    assert translated_html(report, data) == data


def test_a_character_the_encoding_cannot_hold_is_a_reference(tmp_path):
    page = '<html lang="fr"><meta charset="iso-8859-2"><p>\u0161</p>'.encode("iso-8859-2")
    data, report = as_is(tmp_path, page, change=lambda _: "\u732b")
    assert translated_html(report, data) == page.replace(b"\xb9", b"&#29483;")


@pytest.mark.parametrize(
    ("head", "written"),
    [
        ("", b"&#233;"),  # a browser guesses the encoding
        ('<meta charset="iso-8859-1">', b"&#233;"),
        ('<meta http-equiv=Content-Type content="text/html; charset=UTF-8">', "é".encode()),
        ("<meta charset=utf-8>", "é".encode()),
    ],
)
def test_a_page_of_plain_letters_reads_right_in_the_encoding_it_declares(tmp_path, head, written):
    page = f'<html lang="fr">{head}<p>e</p>'
    data, report = as_is(tmp_path, page, change=lambda _: "é")
    assert translated_html(report, data) == data.replace(b"<p>e", b"<p>" + written)


# -------------------------------------------------------------------------- refusals


def test_a_run_of_another_format_or_a_changed_file_is_refused(tmp_path):
    data, report = as_is(tmp_path, PAGE)
    with pytest.raises(ExportError, match="is not the file that was translated"):
        translated_html(report, data + b" ")
    other = report.document.model_copy(update={"format": "epub"})
    with pytest.raises(ExportError, match="only a translation of an HTML file"):
        translated_html(report.model_copy(update={"document": other}), data)


def test_a_file_that_reads_as_something_else_is_refused(tmp_path):
    data, report = as_is(tmp_path, "<p>One</p>")
    changed = b"<p>Two</p>"
    sha = hashlib.sha256(changed).hexdigest()
    document = report.document.model_copy(update={"sha256": sha})
    with pytest.raises(ExportError, match="does not match the text that was translated"):
        translated_html(report.model_copy(update={"document": document}), changed)


@pytest.mark.parametrize(
    ("page", "why"),
    [
        (b"<p>One</p><p title=x", "a tag is not closed"),
        (b"<p>One</p><p title='x>Two", "a quote is not closed"),
        (b"<p>One</p><!-- two", "a comment is not closed"),
        (b"<p>One</p></ two", "a comment is not closed"),
        ("<p>One \u00e9</p>".encode("utf-16"), "encoding"),
        (b'<meta charset="shift_jis"><p>One \x81\x82 \x87\x90 \xe9\x01</p>', "encoding"),
    ],
)
def test_a_file_that_cannot_be_followed_is_read_but_not_written(tmp_path, page, why):
    data, report = as_is(tmp_path, page)
    assert not any(b.provenance.word_kept for b in report.blocks)
    with pytest.raises(ExportError, match=f"could not be written back as an HTML file.*{why}"):
        translated_html(report, data)


def test_a_page_with_too_many_tags_has_every_download_but_this_one(tmp_path, monkeypatch):
    """CGL-304. One read before there was a limit too: its blocks can be marked."""
    page = "<p>Un <b>chat</b>.</p><p>Deux <q>chiens</q>.</p>"
    data, before = as_is(tmp_path, page, change=str.upper)
    assert [b.provenance.word_kept for b in before.blocks] == [False, True]
    monkeypatch.setattr(html_source, "_MOST_TAGS", 7)
    _, now = as_is(tmp_path, page, change=str.upper)
    for report in (before, now):
        with pytest.raises(ExportError) as refused:
            translated_html(report, data)
        assert str(refused.value) == (
            "source.html could not be written back as an HTML file: it has more than 7 tags"
        )
        assert "UN CHAT." in render_html(report)
    monkeypatch.setattr(html_source, "_MOST_TAGS", 8)
    assert b"<p>UN <b>CHAT</b>.</p>" in translated_html(now, data)


# ----------------------------------------------------------- whatever the markup is


def _linked(block) -> list[set[str]]:
    """The addresses that each of a block's characters but white space links to."""
    keys = char_keys(len(block.text), block.provenance.marks)
    return [
        {href for kind, href in held if kind is LINK}
        for held, c in zip(keys, block.text, strict=True)
        if not c.isspace()
    ]


def _inline(rng, words, depth=0) -> str:
    out = []
    while words:
        take = rng.randint(1, len(words))
        mine, words = words[:take], words[take:]
        tag = rng.choice(
            ["", "", "b", "i", "span", "span id=q", "code", "a href=http://x.y", "small", "u",
             "a href=z.html", "q", "sup", "p", "div"]
        )  # fmt: skip
        text = " ".join(mine) if depth > 2 or rng.random() < 0.4 else _inline(rng, mine, depth + 1)
        text = rng.choice(["", "", "<!--c-->", "<img src=i>", "<br>", "<i></i>"]) + text
        if tag:
            close = f"</{tag.split()[0]}>" if rng.random() < 0.9 else ""
            text = f"<{tag}>{text}{close}"
        out.append(text)
    return rng.choice([" ", " ", "\n"]).join(out)


@pytest.mark.parametrize("seed", range(150))
def test_no_word_is_lost_or_said_twice_and_no_other_block_changes(tmp_path, seed):
    rng = random.Random(seed)
    count = rng.randint(3, 14)
    words = [f"w{n}w" + rng.choice(["", "", "."]) for n in range(count)]
    page = f"<html lang=en><h1>first</h1><p>{_inline(rng, words)}</p><h2>last</h2></html>"
    data, report = as_is(tmp_path, page, change=str.upper)
    out = translated_html(report, data).decode()
    _, again = ingest(tmp_path, out)
    before = " ".join(b.text for b in report.blocks).split()
    after = " ".join(b.text for b in again).split()
    assert sorted(w.lower() for w in after) == sorted(w.lower() for w in before)
    assert re.findall("<(?:img|p|div|h1|h2)", out) == re.findall("<(?:img|p|div|h1|h2)", page)
    texts = [b.text for b in again]
    # the page's end is inside a <code> that isn't closed, or it is translated
    last = "last" if report.blocks[-1].provenance.keep else "LAST"
    assert (texts[0], texts[-1]) == ("FIRST", last)
    assert [b.text.lower() for b in again] == [b.text.lower() for b in report.blocks]
    for old, new in zip(report.blocks, again, strict=True):
        assert _linked(old) == _linked(new) or old.provenance.literals


@pytest.mark.parametrize("seed", range(100))
def test_any_translation_reads_as_it_was_written(tmp_path, seed):
    """Whatever its words, and the formatting and code in it, the block reads as the passage."""
    rng = random.Random(seed)
    words = [f"w{n}" for n in range(rng.randint(2, 8))]
    page = f"<html lang=en><p>{_inline(rng, words)}</p>"
    data, blocks = ingest(tmp_path, page)
    report = translated_report(blocks, data, fmt="html", target_lang="fr")
    said = {}
    for n, segment in enumerate(report.segments):
        held = [*segment.text.split(), "x", "y & <b>", "é"]
        text = " ".join(rng.choices(held, k=rng.randint(1, 7)))
        marks = []
        for kind in (BOLD, ITALIC, LINK):
            start, end = sorted(rng.sample(range(len(text) + 1), 2)) if len(text) > 1 else (0, 1)
            if rng.random() < 0.5 and text[start:end].strip():
                href = rng.choice(["http://x.y", "z.html"]) if kind is LINK else None
                marks.append(InlineMark(start=start, end=end, kind=kind, href=href))
        said[segment.block_id] = passage(n + 1, segment, text=text, marks=marks)
    report = report.model_copy(update={"spans": list(said.values())})
    _, again = ingest(tmp_path, translated_html(report, data))
    kept = kept_blocks(report.blocks, report.segments, report.spans)
    for before, after in zip(report.blocks, again, strict=True):
        if before.id in kept or before.provenance.keep is not None:
            assert after.text == before.text
            continue
        span = said[before.id]
        assert after.text == span.text
        if before.provenance.literals:  # code formatted in part goes back as it was
            continue
        wanted, found = (
            [
                {
                    key
                    for key in keys
                    # a link to a page of the site that this one hasn't is not made (CGL-282)
                    if key[0] in (BOLD, ITALIC, LINK) and (key[1] != "z.html" or "z.html" in page)
                }
                for keys, c in zip(char_keys(len(span.text), marks), span.text, strict=True)
                if not c.isspace()
            ]
            for marks in (span.formatting.marks, after.provenance.marks)
        )
        assert all(a <= b for a, b in zip(wanted, found, strict=True))


@pytest.mark.parametrize("tag", ['b title="{}"', 'a href="https://x.org/{}"'])
def test_a_page_whose_long_tags_would_be_written_too_often_is_refused(tmp_path, tag):
    """Each sentence in one long tag has the tag written again: 60 KB would make 80 MB."""
    page = f"<p>x <{tag.format('t' * 40_000)}>{'Aa bb. ' * 2_000}</{tag[0]}></p>"
    data, report = as_is(tmp_path, page)
    with pytest.raises(ExportError, match="source.html.*tags are too long"):
        translated_html(report, data)


def test_a_long_line_break_written_too_often_is_refused(tmp_path):
    page = f"<p>One<br title='{'t' * 50_000}'>two</p>"
    assert "a<br title=" in translate(tmp_path, page, "a\nb\nc")
    with pytest.raises(ExportError, match="tags are too long"):
        translate(tmp_path, page, "a\n" * 200 + "b")


def test_a_long_link_over_a_few_sentences_is_written_for_each(tmp_path):
    address = "https://x.org/" + "t" * 2_000
    said = translate(tmp_path, f'<p>x <a href="{address}">One. Two. Three.</a></p>')
    assert "One." in said and "Three." in said

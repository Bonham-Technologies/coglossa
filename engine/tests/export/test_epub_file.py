"""CGL-281: an EPUB book downloaded as the same file, translated."""

import hashlib
import io
import random
import re
import time
import weakref
import zipfile

import pytest
from lxml import etree

from coglossa.export.epub_file import translated_epub
from coglossa.export.kept import kept_notices
from coglossa.export.office import ExportError
from coglossa.ingest import html_source
from coglossa.ingest.epub import EpubIngestor
from coglossa.schema import BlockKind, InlineMark, MarkKind, Report, Segment
from tests.export.conftest import translated_report
from tests.export.test_html_file import passage, spread
from tests.ingest.test_epub import CONTAINER

DC = 'xmlns:dc="http://purl.org/dc/elements/1.1/"'
HTML = '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"'
METADATA = f"<metadata {DC}>\n  <dc:title>Un livre</dc:title>\n  <dc:language>fr</dc:language>"


def page(body: str, attrs: str = ' lang="fr" xml:lang="fr"', head: str = "") -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE html>\n'
        f"{HTML}{attrs}><head><title>T</title>{head}</head>\n<body>{body}</body></html>\n"
    )


def package(names, *, metadata=METADATA + "\n</metadata>", version="3.0", spine="", head="") -> str:
    ids = {name: f"c{n}" for n, name in enumerate(names)}
    items = "".join(
        f'<item id="{i}" href="{name.replace(" ", "%20")}" media-type="application/xhtml+xml"/>'
        for name, i in ids.items()
    )
    refs = "".join(f'<itemref idref="{ids[name]}"/>' for name in names)
    return (
        f"<?xml version='1.0' encoding='utf-8'?>\n{head}"
        f'<package xmlns="http://www.idpf.org/2007/opf" version="{version}">\n{metadata}\n'
        f"<manifest>{items}</manifest>\n<spine{spine}>{refs}</spine>\n</package>"
    )


def make_book(chapters: dict[str, str | bytes], opf: str | bytes | None = None, extra=()) -> bytes:
    """`chapters`: each one's name and source, in reading order."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("mimetype", "application/epub+zip", zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", CONTAINER.format(opf="OEBPS/content.opf"))
        z.writestr("OEBPS/content.opf", opf if opf is not None else package(chapters))
        for name, source in chapters.items():
            z.writestr(f"OEBPS/{name}", source)
        for name, data in extra:
            z.writestr(name, data, zipfile.ZIP_STORED)
    return out.getvalue()


def as_is(tmp_path, book: bytes, *, lang="fr", change=str) -> Report:
    """A run of `book` in which each sentence was "translated" by `change`, which keeps lengths,
    with its formatting."""
    path = tmp_path / "book.epub"
    path.write_bytes(book)
    blocks = EpubIngestor().ingest(path).blocks
    segments, spans = [], []
    for block in blocks:
        for m in re.finditer(r"\S.*?(?:[.!?](?=\s|$)|$)", block.text, re.DOTALL):
            at = {"id": f"s{len(segments) + 1}", "start": m.start(), "end": m.end()}
            segments.append(Segment(block_id=block.id, text=m[0], **at))
            text = m[0] if block.provenance.keep else change(m[0])
            marks = spread(block.provenance.marks, *m.span())
            spans.append(passage(len(spans) + 1, segments[-1], text=text, marks=marks))
    report = translated_report(blocks, book, fmt="epub", target_lang=lang)
    return report.model_copy(update={"segments": segments, "spans": spans})


def parts(book: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(book)) as z:
        return {name: z.read(name) for name in z.namelist()}


def upper(tmp_path, chapters, opf=None, lang="fr") -> dict[str, str]:
    """The parts of a book whose translation is its words in capitals."""
    book = make_book(chapters, opf)
    out = translated_epub(as_is(tmp_path, book, lang=lang, change=str.upper), book)
    return {name.removeprefix("OEBPS/"): data.decode() for name, data in parts(out).items()}


STYLE = "<style>/*<![CDATA[*/ p > a { color: red } /*]]>*/</style>"
BOOK = {
    "cover.xhtml": page(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1 1"><image href="c.png"/></svg>'
    ),
    "nav.xhtml": page(
        '<nav epub:type="toc"><ol><li><a href="chapter%201.xhtml">Un</a></li></ol></nav>'
    ),
    "chapter 1.xhtml": page(
        '<a id="top"/><h1 class="t">Le chat <b class="k">noir</b></h1>\n'
        '<p>Un <em>mot</em>, <a href="https://example.org/?a=1&amp;b=2">ici</a>.'
        '<a id="p2"/><sup><a epub:type="noteref" href="notes.xhtml#n1">1</a></sup> Deux.<br/>Trois'
        ' <code class="c">f(x)</code>.</p><hr/>\n<img src="i.png" alt="Un chat"/>',
        head=STYLE,
    ),
    "notes.xhtml": page(
        '<aside epub:type="footnote" id="n1"><p>Une note.</p></aside>'
        '<p><a href="chapter%201.xhtml#p2">1</a> Une note liée.</p>'
    ),
}


# ---------------------------------------------------------------- everything else stays


def test_a_book_translated_as_itself_keeps_every_byte(tmp_path):
    extra = [("OEBPS/i.png", bytes(range(256))), ("META-INF/signatures.xml", b"<signatures/>")]
    book = make_book(BOOK, extra=extra)
    report = as_is(tmp_path, book)
    out = translated_epub(report, book)
    # a thing in a sentence comes after it, and these come between two already
    assert parts(out) == parts(book)
    with zipfile.ZipFile(io.BytesIO(book)) as a, zipfile.ZipFile(io.BytesIO(out)) as b:
        was, now = (
            [(i.filename, i.compress_type, i.date_time, i.extra) for i in z.infolist()]
            for z in (a, b)
        )
        assert was == now
        assert b.testzip() is None
    assert out[30:58] == b"mimetypeapplication/epub+zip"


def test_only_the_words_and_the_languages_change(tmp_path):
    book = make_book(BOOK)
    report = as_is(tmp_path, book, lang="de", change=str.upper)
    was, now = parts(book), parts(translated_epub(report, book))
    changed = [name for name in was if was[name] != now[name]]
    assert changed == [
        *("OEBPS/content.opf", "OEBPS/nav.xhtml", "OEBPS/chapter 1.xhtml", "OEBPS/notes.xhtml")
    ]
    opf = was["OEBPS/content.opf"].decode()
    assert now["OEBPS/content.opf"].decode() == opf.replace(">fr<", ">de<")
    chapter = BOOK["chapter 1.xhtml"].replace('="fr"', '="de"')
    for words in ("Le chat ", "noir", "Un ", "mot", ">ici<", " Deux", "Trois"):
        chapter = chapter.replace(words, words.upper())
    chapter = chapter.replace('alt="UN chat"', 'alt="UN CHAT"')
    # the code's words changed too, so which of them are the code can't be told
    chapter = chapter.replace('<code class="c">f(x)</code>', "F(X)")
    assert now["OEBPS/chapter 1.xhtml"].decode() == chapter
    # with its link to another place in the book (CGL-282)
    notes = now["OEBPS/notes.xhtml"].decode()
    assert "<p>UNE NOTE.</p>" in notes
    assert '<p><a href="chapter%201.xhtml#p2">1</a> UNE NOTE LIÉE.</p>' in notes
    assert kept_notices("epub", report.blocks, report.segments, report.spans) == []
    for name in changed:
        etree.fromstring(now[name])


def test_a_book_read_before_these_links_were_recorded_downloads_as_it_did(tmp_path, monkeypatch):
    """A paragraph with a link to another place in the book keeps its words, and is named
    (CGL-282)."""
    book = make_book(BOOK)
    with monkeypatch.context() as then:
        then.setattr("coglossa.ingest.html.page_link", lambda href: None)
        report = as_is(tmp_path, book, lang="de", change=str.upper)
    notes = parts(translated_epub(report, book))["OEBPS/notes.xhtml"].decode()
    assert "<p>UNE NOTE.</p>" in notes
    assert '<p><a href="chapter%201.xhtml#p2">1</a> Une note liée.</p>' in notes
    [notice] = kept_notices("epub", report.blocks, report.segments, report.spans)
    assert notice.explanation == (
        'In the EPUB book download, 1 paragraph keeps its original words: "1 Une note liée." '
        "(OEBPS/notes.xhtml). It holds something a translation can't be written around, such as a "
        "tag that is not closed, or a link that was not recorded when the file was read, or is in "
        "a chapter that can't be changed safely. The other downloads have its translation."
    )


def test_a_link_goes_to_no_other_chapter(tmp_path):
    """Its address leads elsewhere from there; a web link's doesn't (CGL-282)."""
    for href, kept in (("#p", False), ("b.xhtml", False), ("http://x.y", True)):
        chapters = {
            "a.xhtml": page("<p>One</p>"),
            "b.xhtml": page(f'<p><a href="{href}">two</a> x</p>'),
        }
        book = make_book(chapters)
        report = as_is(tmp_path, book, lang="de")
        mark = InlineMark(start=5, end=9, kind=MarkKind.LINK, href=href)
        joined = passage(1, *report.segments, "Eins zwei", [mark])
        report = report.model_copy(update={"spans": [joined]})
        now = parts(translated_epub(report, book))["OEBPS/a.xhtml"].decode()
        words = f'Eins <a href="{href}">zwei</a>' if kept else "Eins zwei"
        assert f"<p>{words}</p>" in now


def test_names_that_do_not_say_their_encoding_stay(tmp_path):
    book = make_book({"a.xhtml": page("<p>Un</p>")}, extra=[("OEBPS/i__.png", b"x")])
    book = book.replace(b"i__.png", "i\u00e9.png".encode())
    out = translated_epub(as_is(tmp_path, book, change=str.upper), book)
    assert "OEBPS/i\u00e9.png" in parts(out)
    older = book.replace("i\u00e9.png".encode(), b"i\x82_.png")  # CP437
    out = translated_epub(as_is(tmp_path, older, change=str.upper), older)
    assert "OEBPS/i\u00e9_.png" in parts(out)


def test_a_passage_over_two_chapters_is_written_in_the_first(tmp_path):
    book = make_book({"a.xhtml": page("<p>One and</p>"), "b.xhtml": page("<p>two.</p><p>Z</p>")})
    report = as_is(tmp_path, book)
    s = report.segments
    spans = [passage(1, s[0], s[1], "Un et deux."), passage(2, s[2])]
    now = parts(translated_epub(report.model_copy(update={"spans": spans}), book))
    assert now["OEBPS/a.xhtml"].decode() == page("<p>Un et deux.</p>")
    assert now["OEBPS/b.xhtml"].decode() == page("<p></p><p>Z</p>")


def test_a_kept_paragraph_keeps_the_one_it_shares_a_passage_with_in_the_next_chapter(tmp_path):
    book = make_book(
        {
            "a.xhtml": page("<p>One <q>and</q></p>"),
            "b.xhtml": page("<p>two.</p><p>Z</p>"),
        }
    )
    report = as_is(tmp_path, book)
    s = report.segments
    spans = [passage(1, s[0], s[1], "Un et deux."), passage(2, s[2], text="Y")]
    now = parts(translated_epub(report.model_copy(update={"spans": spans}), book))
    assert now["OEBPS/a.xhtml"] == parts(book)["OEBPS/a.xhtml"]
    assert now["OEBPS/b.xhtml"].decode() == page("<p>two.</p><p>Y</p>")


def test_a_passage_without_a_translation_keeps_its_words(tmp_path):
    book = make_book({"a.xhtml": page("<p>One.</p>"), "b.xhtml": page("<p>Two.</p>")})
    report = as_is(tmp_path, book, lang="de", change=lambda t: "" if t == "One." else "Zwei.")
    was, now = parts(book), parts(translated_epub(report, book))
    assert now["OEBPS/a.xhtml"] == was["OEBPS/a.xhtml"]  # nor is its language said to be another
    assert now["OEBPS/b.xhtml"].decode() == page("<p>Zwei.</p>", ' lang="de" xml:lang="de"')
    [notice] = kept_notices("epub", report.blocks, report.segments, report.spans)
    assert '"One." (OEBPS/a.xhtml). It has a part that was not' in notice.explanation
    nothing = as_is(tmp_path, book, lang="de", change=lambda _: "")
    assert translated_epub(nothing, book) == book


# ------------------------------------------------------------- chapters that are kept whole

WORDS = "<p>First.</p><hr/><pre>code</pre>"


@pytest.mark.parametrize(
    "source",
    [
        page(f"{WORDS}<p>a <![CDATA[b > c]]> d</p>"),
        page(f"{WORDS}<p>a <![CDATA[b]]> d</p>"),
        page(f"{WORDS}<?x a > b?><p>c</p>"),
        page(WORDS).replace("html>", 'html [<!ENTITY e "x">]>', 1),
        page(f"{WORDS}<p title='x>never closed</p>"),
        page(f"{WORDS}<plaintext><b>x</b>"),  # it reads as other words with the markers in it
        page(f"{WORDS}\u00e9").encode("utf-16"),
        page(f"{WORDS}\u00e9").encode("latin-1"),  # it says UTF-8
        page(f"{WORDS}\u00e9").replace("UTF-8", "ISO-8859-1").encode("latin-1"),
        page(f"{WORDS}\u00e9").replace("UTF-8", "ISO-8859-1").encode(),  # it is UTF-8
    ],
)
def test_a_chapter_that_cannot_be_followed_keeps_its_words(tmp_path, source):
    book = make_book({"a.xhtml": source, "b.xhtml": page("<p>Next.</p>")})
    report = as_is(tmp_path, book, lang="de", change=str.upper)
    was, now = parts(book), parts(translated_epub(report, book))
    assert now["OEBPS/a.xhtml"] == was["OEBPS/a.xhtml"]
    assert "<p>NEXT.</p>" in now["OEBPS/b.xhtml"].decode()
    *chapter, last = report.blocks
    assert not last.provenance.word_kept
    for b in chapter:
        alone = b.kind is BlockKind.BREAK or b.provenance.keep is not None
        assert b.provenance.word_kept is not alone
    [notice] = kept_notices("epub", report.blocks, report.segments, report.spans)
    assert '"First." (OEBPS/a.xhtml)' in notice.explanation
    assert "or is in a chapter that can't be changed safely" in notice.explanation


def test_markup_that_ends_where_xml_ends_it_is_no_reason_to_keep_a_chapter(tmp_path):
    body = "<?page 3?><p>One.</p><script>//<![CDATA[\nif (a > b) c()\n//]]></script>"
    dtd = '"-//W3C//DTD XHTML 1.1//EN" "http://www.w3.org/TR/xhtml11/DTD/xhtml11.dtd"'
    source = page(body, head=STYLE).replace("html>", f"html PUBLIC {dtd}>", 1)
    now = upper(tmp_path, {"a.xhtml": source})
    assert now["a.xhtml"] == source.replace("One.", "ONE.")


@pytest.mark.parametrize("comment", ["<!--> x -->", "<!---> x -->"])
def test_a_comment_that_xml_ends_later_keeps_its_chapter_only(tmp_path, comment):
    """An HTML parser ends it at its first ">", so its words would be translated inside it, and
    the whole book refused."""
    odd = page(f"<p>Un. {comment}Deux.</p>")
    out = upper(tmp_path, {"a.xhtml": odd, "b.xhtml": page("<p>Trois.</p>")})
    assert out["a.xhtml"] == odd
    assert "<p>TROIS.</p>" in out["b.xhtml"]


def test_a_chapter_with_too_many_tags_keeps_its_words(tmp_path, monkeypatch):
    """Following a source takes far more memory than its size, and a small book can unpack to
    millions of tags."""
    monkeypatch.setattr(html_source, "_MOST_TAGS", 50)
    full = page("<p>Un.</p>" + "<b/>" * 50)
    out = upper(tmp_path, {"a.xhtml": full, "b.xhtml": page("<p>Deux.</p>" + "<b/>" * 10)})
    assert out["a.xhtml"] == full
    assert "<p>DEUX.</p>" in out["b.xhtml"]


def test_the_sources_of_all_chapters_are_not_held_at_once(tmp_path, monkeypatch):
    book = make_book({f"c{n}.xhtml": page(f"<p>Un {n}.</p>") for n in range(8)})
    report = as_is(tmp_path, book, change=str.upper)
    alive, most = weakref.WeakSet(), []

    class Watched(html_source.HtmlSource):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            alive.add(self)
            most.append(len(alive))

    monkeypatch.setattr("coglossa.ingest.epub.HtmlSource", Watched)
    out = parts(translated_epub(report, book))
    assert all(f"<p>UN {n}.</p>".encode() in out[f"OEBPS/c{n}.xhtml"] for n in range(8))
    assert max(most) <= 2


def test_a_chapter_that_is_there_twice_keeps_its_words(tmp_path):
    chapters = {"a.xhtml": page("<p>One.</p>"), "b.xhtml": page("<p>Two.</p>")}
    opf = package(chapters).replace("</spine>", '<itemref idref="c0"/></spine>')
    book = make_book(chapters, opf)
    report = as_is(tmp_path, book, change=str.upper)
    assert [b.provenance.word_kept for b in report.blocks] == [True, False, True]
    now = parts(translated_epub(report, book))
    assert now["OEBPS/a.xhtml"].decode() == chapters["a.xhtml"]
    assert "<p>TWO.</p>" in now["OEBPS/b.xhtml"].decode()


@pytest.mark.parametrize("own", ["../mimetype", "content.opf", "../META-INF/container.xml"])
def test_a_file_that_the_book_is_made_of_is_never_translated(tmp_path, own):
    opf = package(["a.xhtml", own], metadata=METADATA + "<x>Words</x></metadata>")
    chapters = {"a.xhtml": page("<p>One.</p>")}
    book = make_book(chapters, opf, extra=[("OEBPS/x", b"")])
    report = as_is(tmp_path, book, change=str.upper)
    was, now = parts(book), parts(translated_epub(report, book))
    assert [name for name in was if was[name] != now[name]] == ["OEBPS/a.xhtml"]


def test_a_book_read_before_blocks_were_marked(tmp_path):
    image = '<img src="i.png" alt="A cat"/>'
    chapters = {
        "a.xhtml": page(f"<p>See <q>b</q></p>{image}<p>One</p>"),
        "b.xhtml": page(f"<p>a <![CDATA[b]]></p>{image}"),
        "c.xhtml": page(f"{image}<p>Two</p>"),
    }
    book = make_book(chapters)
    report = as_is(tmp_path, book, change=str.upper)
    older = [
        b.model_copy(update={"provenance": b.provenance.model_copy(update={"word_kept": False})})
        for b in report.blocks
        if b.kind is not BlockKind.ALT_TEXT  # nor alt text read (CGL-197)
    ]
    ids = {b.id for b in older}
    segments = [s for s in report.segments if s.block_id in ids]
    spans = [p for p, s in zip(report.spans, report.segments, strict=True) if s.block_id in ids]
    report = report.model_copy(update={"blocks": older, "segments": segments, "spans": spans})
    now = parts(translated_epub(report, book))
    assert now["OEBPS/a.xhtml"].decode() == chapters["a.xhtml"].replace("One", "ONE")
    assert now["OEBPS/b.xhtml"].decode() == chapters["b.xhtml"]
    assert now["OEBPS/c.xhtml"].decode() == chapters["c.xhtml"].replace("Two", "TWO")


# ------------------------------------------------------------------------- the chapters


@pytest.mark.parametrize(
    ("attrs", "lang", "expected"),
    [
        ("", "fr", ' lang="fr" xml:lang="fr"{}'),
        (" xml:lang='en' class='x'", "fr", " lang=\"fr\"{} xml:lang='fr' class='x'"),
        (" lang='en' dir='rtl'", "fr", " xml:lang=\"fr\"{} lang='fr' dir='ltr'"),
        (' class="x"', "ar", ' lang="ar" xml:lang="ar" dir="rtl"{} class="x"'),
    ],
)
def test_the_language_and_direction_of_a_chapter(tmp_path, attrs, lang, expected):
    source = page('<p xml:lang="en">One</p><p xml:lang="en"><code>x</code></p>', attrs)
    now = upper(tmp_path, {"a.xhtml": source}, lang=lang)["a.xhtml"]
    spaces = HTML.removeprefix("<html")
    assert now == source.replace(spaces + attrs, expected.format(spaces)).replace(
        '<p xml:lang="en">One', f'<p xml:lang="{lang}">ONE'
    )
    etree.fromstring(now.encode())


def test_a_chapter_without_the_html_tag_gets_none(tmp_path):
    source = '<div xmlns="http://www.w3.org/1999/xhtml"><p>One</p></div>'
    now = upper(tmp_path, {"a.xhtml": source}, lang="ar")
    assert now["a.xhtml"] == source.replace("One", "ONE")


META = '<meta http-equiv="Content-Type" content="text/html; charset=%s"/>'


@pytest.mark.parametrize(
    ("source", "encoding", "written"),
    [
        (page("<p>e</p>"), "utf-8", "é"),
        (page("<p>e</p>").replace(' encoding="UTF-8"', ""), "utf-8", "é"),
        (page("<p>e</p>", head=META % "utf-8"), "utf-8", "é"),
        (page("<p>e</p>").replace("UTF-8", "us-ascii"), "ascii", "&#233;"),
        (page("<p>e</p>", head=META % "iso-8859-1"), "ascii", "&#233;"),
        ("\ufeff" + page("<p>è</p>"), "utf-8", "é"),
    ],
)
def test_a_chapter_keeps_its_encoding(tmp_path, source, encoding, written):
    book = make_book({"a.xhtml": source.encode(encoding)})
    report = as_is(tmp_path, book, change=lambda _: "é")
    now = parts(translated_epub(report, book))["OEBPS/a.xhtml"]
    assert now == re.sub("<p>.</p>", f"<p>{written}</p>", source).encode(encoding)
    assert etree.fromstring(now)[1][0].text == "é"


def test_a_chapter_in_an_encoding_its_meta_names_keeps_it(tmp_path):
    source = f'<html lang="fr" xml:lang="fr"><head>{META % "iso-8859-2"}</head><p>\u0161</p></html>'
    book = make_book({"a.xhtml": source.encode("iso-8859-2")})
    out = translated_epub(as_is(tmp_path, book, change=lambda _: "\u010d\u732b"), book)
    expected = source.replace("\u0161", "\u010d&#29483;").encode("iso-8859-2")
    assert parts(out)["OEBPS/a.xhtml"] == expected


def test_a_chapter_that_was_no_xml_is_written_all_the_same(tmp_path):
    """An HTML5 doctype with a name XML doesn't know: readers show it, so it is not refused."""
    source = page("<p>One&nbsp;two</p><p>Three</p>")
    with pytest.raises(etree.XMLSyntaxError):
        etree.fromstring(source.encode())
    now = upper(tmp_path, {"a.xhtml": source.replace("Three", "Three&nbsp;")})["a.xhtml"]
    assert "<p>ONE TWO</p><p>THREE&nbsp;</p>" in now


def test_a_chapter_that_would_break_is_refused(tmp_path, monkeypatch):
    book = make_book({"a.xhtml": page("<p>One</p>")})
    report = as_is(tmp_path, book)
    monkeypatch.setattr("coglossa.export.html_file.escape", lambda text, quote=True: f"{text}<")
    with pytest.raises(ExportError, match="source.epub could not .*a.xhtml would no longer be"):
        translated_epub(report, book)


# -------------------------------------------------------------------------- the package


def edited(tmp_path, lang="de", **how) -> tuple[str, str]:
    """A package before and after."""
    chapters = {"a.xhtml": page("<p>One</p>")}
    opf = package(chapters, **how)
    return opf, upper(tmp_path, chapters, opf, lang)["content.opf"]


@pytest.mark.parametrize(
    ("metadata", "expected"),
    [
        # the first of two; each as it was but for its words
        (f"<metadata {DC}><dc:language id='l'> fr\n</dc:language><dc:language>la</dc:language>"
         "</metadata>",
         f"<metadata {DC}><dc:language id='l'>de</dc:language><dc:language>la</dc:language>"
         "</metadata>"),
        ('<metadata xmlns:d="http://purl.org/dc/elements/1.1/"><d:language>fr</d:language>'
         "</metadata>",
         '<metadata xmlns:d="http://purl.org/dc/elements/1.1/"><d:language>de</d:language>'
         "</metadata>"),
        # empty ones
        (f"<metadata {DC}><dc:language /><!-- c --><dc:title/></metadata>",
         f"<metadata {DC}><dc:language>de</dc:language><!-- c --><dc:title/></metadata>"),
        (f"<metadata {DC}><dc:language></dc:language></metadata>",
         f"<metadata {DC}><dc:language>de</dc:language></metadata>"),
        # what is no element, or not the book's language
        (f"<metadata {DC}><!-- <dc:language>x</dc:language> --><dc:title><![CDATA[<dc:language>"
         "x</dc:language>]]></dc:title><?x <dc:language>?><meta a='b>' b=\"/>\"/>"
         "<x><dc:language>x</dc:language></x><dc:language>fr</dc:language></metadata>",
         f"<metadata {DC}><!-- <dc:language>x</dc:language> --><dc:title><![CDATA[<dc:language>"
         "x</dc:language>]]></dc:title><?x <dc:language>?><meta a='b>' b=\"/>\"/>"
         "<x><dc:language>x</dc:language></x><dc:language>de</dc:language></metadata>"),
        # what stands in its words
        (f"<metadata {DC}><dc:language><![CDATA[f]]>r<!-- c --> <?x y?>&#32;</dc:language>"
         "</metadata>",
         f"<metadata {DC}><dc:language>de<!-- c --><?x y?></dc:language></metadata>"),
        # none: one is added
        (f"<metadata {DC}>\n  <dc:title>T</dc:title></metadata>",
         f"<metadata {DC}><dc:language>de</dc:language>\n  <dc:title>T</dc:title></metadata>"),
        ("<metadata>\n</metadata>",
         f"<metadata><dc:language {DC}>de</dc:language>\n</metadata>"),
        ("<metadata />", f"<metadata><dc:language {DC}>de</dc:language></metadata>"),
        ('<m:metadata xmlns:m="http://www.idpf.org/2007/opf" xmlns="http://purl.org/dc/elements'
         '/1.1/"><title>T</title></m:metadata>',
         '<m:metadata xmlns:m="http://www.idpf.org/2007/opf" xmlns="http://purl.org/dc/elements'
         '/1.1/"><language>de</language><title>T</title></m:metadata>'),
        ("", ""),
    ],
)  # fmt: skip
def test_the_language_of_the_package(tmp_path, metadata, expected):
    was, now = edited(tmp_path, metadata=metadata)
    assert now == (was.replace(metadata, expected) if metadata else was)


R2L, L2R = ' page-progression-direction="rtl"', ' page-progression-direction="ltr"'


@pytest.mark.parametrize(
    ("version", "lang", "spine", "expected"),
    [
        ("3.0", "ar", "", R2L),
        ("3.0", "ar", ' toc="x/>" ', f' toc="x/>"{R2L} '),
        ("3.0", "ar", " page-progression-direction = 'default' toc=\"x\"",
         ' page-progression-direction = "rtl" toc="x"'),
        ("2.0", "ar", "", ""),  # EPUB 2 has no such attribute
        ("2.0", "ar", L2R, R2L),
        ("3.0", "de", R2L, L2R),
        ("3.0", "de", ' page-progression-direction="default"',
         ' page-progression-direction="default"'),
        ("3.0", "de", "", ""),
    ],
)  # fmt: skip
def test_the_direction_that_pages_turn_in(tmp_path, version, lang, spine, expected):
    was, now = edited(tmp_path, lang, version=version, spine=spine)
    assert now == was.replace(">fr<", f">{lang}<").replace(f"<spine{spine}>", f"<spine{expected}>")


def test_a_package_without_a_spine_element_name_is_never_reached():
    """The reading order comes from the spine: a book without one is not read at all."""
    from coglossa.export.epub_file import _package

    data = f"<package><metadata {DC}/></package>".encode()
    assert b"<dc:language>ar</dc:language>" in _package(data, "ar")


@pytest.mark.parametrize(
    "head",
    [
        '<!DOCTYPE package PUBLIC "+//ISBN//DTD x//EN" "x>y.dtd">',
        '<!DOCTYPE package [<!ENTITY a "]>"> <!-- \' ]> --> <?x ]>?> '
        "<!ATTLIST spine page-progression-direction CDATA 'ltr'>]>",
    ],
)
def test_the_doctype_of_a_package_is_one_piece(tmp_path, head):
    was, now = edited(tmp_path, "ar", head=head)
    assert now == was.replace(">fr<", ">ar<").replace("<spine>", f"<spine{R2L}>")


@pytest.mark.parametrize("encoding", ["utf-8-sig", "iso-8859-1", "utf-16"])
def test_a_package_keeps_its_encoding(tmp_path, encoding):
    chapters = {"a.xhtml": page("<p>One</p>")}
    declared = encoding.removesuffix("-sig")
    opf = package(chapters).replace("'utf-8'", f"'{declared}'").replace("Un livre", "Été")
    book = make_book(chapters, opf.encode(encoding))
    now = parts(translated_epub(as_is(tmp_path, book, lang="de"), book))["OEBPS/content.opf"]
    assert now == opf.replace(">fr<", ">de<").encode(encoding)


def test_a_language_written_as_an_entity(tmp_path):
    head = '<!DOCTYPE package [<!ENTITY l "fr"><!ENTITY t "T">]>'
    metadata = f"<metadata {DC}><dc:title>&t;</dc:title><dc:language>&l;</dc:language></metadata>"
    was, now = edited(tmp_path, head=head, metadata=metadata)
    assert now == was.replace("&l;", "de")


def test_a_package_that_cannot_be_changed_alone_is_refused(tmp_path):
    metadata = f"<metadata {DC}><dc:language><x/>fr</dc:language></metadata>"  # an element in it
    with pytest.raises(ExportError, match="source.epub could not .*language of the book can't be"):
        edited(tmp_path, metadata=metadata)


@pytest.mark.parametrize(
    ("name", "encoding", "start"),
    [("utf-16", "utf-16-be", b"\xfe\xff"), ("ARMSCII-8", "ascii", b"")],
)
def test_a_package_in_an_unknown_encoding_is_refused(tmp_path, name, encoding, start):
    """Or one that wouldn't come back as it was."""
    chapters = {"a.xhtml": page("<p>One</p>")}
    data = package(chapters).replace("utf-8", name).encode(encoding)
    book = make_book(chapters, start + data)
    with pytest.raises(ExportError, match="language of the book"):
        translated_epub(as_is(tmp_path, book), book)


# -------------------------------------------------------------------------- refusals


def test_a_run_of_another_format_or_a_changed_file_is_refused(tmp_path):
    book = make_book(BOOK)
    report = as_is(tmp_path, book)
    with pytest.raises(ExportError, match="is not the file that was translated"):
        translated_epub(report, book + b" ")
    other = report.document.model_copy(update={"format": "xhtml"})
    with pytest.raises(ExportError, match="only a translation of an EPUB file"):
        translated_epub(report.model_copy(update={"document": other}), book)


@pytest.mark.parametrize("body", ["<p>Two</p>", "", "<p>One</p><p>Two</p>"])
def test_a_book_that_reads_as_something_else_is_refused(tmp_path, body):
    report = as_is(tmp_path, make_book({"a.xhtml": page("<p>One</p>")}))
    book = make_book({"a.xhtml": page(body)})
    sha = hashlib.sha256(book).hexdigest()
    document = report.document.model_copy(update={"sha256": sha})
    with pytest.raises(ExportError, match="does not match the text that was translated"):
        translated_epub(report.model_copy(update={"document": document}), book)


def test_a_book_with_a_broken_part_is_refused(tmp_path):
    book = make_book({"a.xhtml": page("<p>One</p>")}, extra=[("OEBPS/i.png", b"a picture")])
    book = book.replace(b"a picture", b"a pictura")
    report = as_is(tmp_path, book)
    with pytest.raises(ExportError, match=r"source.epub could not .*can't be read \(Bad CRC-32"):
        translated_epub(report, book)


def test_long_tags_are_counted_over_the_whole_book(tmp_path):
    """Each chapter alone would be written; many of them would make a small book a huge one."""
    long = page(f"<p>x <b title='{'t' * 5_000}'>{'Aa. ' * 100}</b></p>")
    one = make_book({"a.xhtml": long})
    assert translated_epub(as_is(tmp_path, one), one)
    many = make_book({f"{n}.xhtml": long for n in range(5)})
    with pytest.raises(ExportError, match="source.epub could not .*tags are too long"):
        translated_epub(as_is(tmp_path, many), many)


# ----------------------------------------------------------------- notes, and any markup


def noted(version: int, *, chapters=4, paragraphs=40, every=10) -> bytes:
    """A made book: chapters of paragraphs of three sentences, one in `every` with a note, and
    the notes in a chapter of their own with a link back, as each version's books have them."""
    book, notes = {}, []
    for c in range(chapters):
        body = [f"<h1>Chapter {c}</h1>"]
        for n in range(paragraphs):
            mark = ""
            if n % every == 0:
                i, name = len(notes) + 1, f"c{c}.xhtml"
                back = f'<a href="{name}#r{i}">{i}</a>'
                if version == 2:
                    mark = f'<a id="r{i}" href="notes.xhtml#n{i}"><sup>{i}</sup></a>'
                    notes.append(f'<p id="n{i}">{back} A note here.</p>')
                else:
                    mark = f'<a id="r{i}" epub:type="noteref" href="notes.xhtml#n{i}">{i}</a>'
                    aside = f'<aside epub:type="footnote" id="n{i}"><p>A note here.</p>'
                    notes.append(f"{aside}<p>{back}</p></aside>")
            body.append(f"<p>One <i>word</i>.{mark} Then more. And the end.</p>")
        book[f"c{c}.xhtml"] = page("".join(body))
    book["notes.xhtml"] = page("".join(notes))
    return make_book(book, package(book, version=f"{version}.0"))


def test_a_paragraph_with_a_note_is_translated_and_so_is_the_note(tmp_path):
    """Until CGL-282 those of a book that doesn't say which links are a note's kept their words: a
    numbered link to a note is a link to another place in the book."""
    for version in (2, 3):
        book = noted(version)
        report = as_is(tmp_path, book, change=str.upper)
        assert not any(b.provenance.word_kept for b in report.blocks)
        assert len([b for b in report.blocks if b.kind is BlockKind.PARAGRAPH]) >= 160
        now = parts(translated_epub(report, book))
        texts = {name: data.decode() for name, data in now.items() if name.endswith(".xhtml")}
        words = " ".join(texts.values())
        assert "word" not in words and "A note here." not in words
        assert words.count("A NOTE HERE.") == 16
        was = {name: data.decode() for name, data in parts(book).items()}
        for name, text in texts.items():  # each link, with its attributes, and no other
            assert re.findall("<a [^>]*>", text) == re.findall("<a [^>]*>", was[name])


def _inside(rng, words, depth=0) -> str:
    out = []
    while words:
        take = rng.randint(1, len(words))
        mine, words = words[:take], words[take:]
        tag = rng.choice(
            ["", "", "b", "i", "span", 'span id="q"', "code", 'a href="http://x.y"', "u",
             'a href="z.xhtml"', "q", "sup", "small", 'a epub:type="noteref" href="#n"']
        )  # fmt: skip
        text = " ".join(mine) if depth > 2 or rng.random() < 0.4 else _inside(rng, mine, depth + 1)
        thing = rng.choice(
            ["", "", "", "<!--c-->", '<img src="i"/>', "<br/>", '<a id="p"/>', '<span class="x"/>',
             '<img src="i"></img>', "<br></br>", "<?x y?>", "<hr/>"]
        )  # fmt: skip
        text = thing + text
        out.append(f"<{tag}>{text}</{tag.split()[0]}>" if tag else text)
    return rng.choice([" ", "\n"]).join(out)


@pytest.mark.parametrize("seed", range(100))
def test_every_chapter_is_valid_and_no_word_is_lost_or_said_twice(tmp_path, seed):
    rng = random.Random(seed)
    words = [f"w{n}w" + rng.choice(["", "", ".", "&amp;"]) for n in range(rng.randint(3, 14))]
    source = page(f"<h1>first</h1><p>{_inside(rng, words)}</p><h2>last</h2>")
    book = make_book({"a.xhtml": source})
    report = as_is(tmp_path, book, lang="ar", change=str.upper)
    out = translated_epub(report, book)
    now = parts(out)["OEBPS/a.xhtml"].decode()
    etree.fromstring(now.encode())
    again = as_is(tmp_path, out).blocks
    assert [b.text.lower() for b in again] == [b.text.lower() for b in report.blocks]
    assert (again[0].text, again[-1].text) == ("FIRST", "LAST")
    things = "<(?:img|h1|h2|p|!--)|noteref"
    assert re.findall(things, now) == re.findall(things, source)


def test_long_books_are_written_in_linear_time(tmp_path):
    """Quadratic work on any of these takes minutes, past the suite's patience."""
    names = {f"{n}.xhtml": page("<p>One</p>") for n in range(500)}
    many = "".join(f" a{n}='>'" for n in range(50_000)) + "/>" + "<!-- ' --><y/>" * 50_000
    opf = package(names, metadata=f"<metadata {DC}><x{many}</metadata>")
    twice = "".join(f'<itemref idref="c{n % 2}"/>' for n in range(5_000))
    book = make_book(names, opf.replace("</spine>", f"{twice}</spine>"))
    started = time.perf_counter()
    assert translated_epub(as_is(tmp_path, book, change=str.upper), book)
    assert time.perf_counter() - started < 30

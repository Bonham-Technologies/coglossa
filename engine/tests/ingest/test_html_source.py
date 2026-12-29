"""CGL-270: ingest marks the blocks that a translation can't be written into safely."""

import time

import pytest

from coglossa.ingest import html_source
from coglossa.ingest.html import HtmlIngestor
from coglossa.ingest.html_source import HtmlSource, SourceError


def _ingest(tmp_path, page: str | bytes):
    path = tmp_path / "page.html"
    path.write_bytes(page.encode() if isinstance(page, str) else page)
    return HtmlIngestor().ingest(path).blocks


def test_only_the_blocks_that_cannot_be_written_back_are_marked(tmp_path):
    blocks = _ingest(
        tmp_path,
        """<h1>Safe</h1><ul><li><a href="two.html">Safe menu entry</a></ul>
        <p>Not <q>safe</q></p><pre>code <a href=x>left</a></pre><hr>
        <p>Safe <a href="https://example.org">link</a> and <b>bold</b><img alt="A safe cat">
        <p>Safe <a href="two.html">page</a>, <a href="#a">place</a>, <a href="">none</a>
        <p>Never <b>closed""",
    )
    assert [b.text for b in blocks if b.provenance.word_kept] == ["Not safe", "Never closed"]
    assert len(blocks) == 9


@pytest.mark.parametrize(
    "page", [b"<p>One <a href=x>two</a></p><p title='x", "<p>One\u00e9</p>".encode("utf-16")]
)
def test_a_file_that_cannot_be_followed_is_read_as_before(tmp_path, page):
    with pytest.raises(SourceError):
        HtmlSource(page)
    blocks = _ingest(tmp_path, page)
    assert blocks and not any(b.provenance.word_kept for b in blocks)


def test_a_page_with_every_private_character_is_refused():
    page = "<p>" + "".join(map(chr, range(0xE000, 0xF900)))
    with pytest.raises(SourceError, match="private-use"):
        HtmlSource(page.encode())


def test_a_page_with_too_many_tags_is_read_without_being_followed(tmp_path, monkeypatch):
    """CGL-304: following takes about two kilobytes a tag, so a page of a few megabytes took
    gigabytes. It is refused before any of that is used, and read as before."""
    page = "<p>Un <q>chat</q>.</p>" + "<b></b>" * 23  # 50 tags
    expected = _ingest(tmp_path, page)
    monkeypatch.setattr(html_source, "_MOST_TAGS", 50)
    assert _ingest(tmp_path, page) == expected  # as many as there can be
    assert [b.provenance.word_kept for b in expected] == [True]

    monkeypatch.setattr(html_source, "_tokens", lambda *_: pytest.fail("the source is followed"))
    with pytest.raises(SourceError, match="^it has more than 50 tags$"):
        HtmlSource(f"{page}<br>".encode())
    blocks = _ingest(tmp_path, f"{page}<br>")
    assert [(b.kind, b.text, b.provenance.marks) for b in blocks] == [
        (b.kind, b.text, b.provenance.marks) for b in expected
    ]
    assert not any(b.provenance.word_kept for b in blocks)


def test_a_page_can_have_as_many_tags_as_a_chapter_of_a_book():
    assert html_source._MOST_TAGS == 250_000


def test_a_page_that_uses_the_markers_attribute_is_followed(tmp_path):
    [block] = _ingest(tmp_path, "<p data-place=9 data-placex=7>One \ue001 two</p>")
    assert not block.provenance.word_kept
    source = HtmlSource("<p data-place=9>One \ue001 two</p>".encode())
    assert [text for _, text, _ in source.items] == [block.text]


def test_deep_nesting_is_read(tmp_path):
    page = "<p>a " + "<b>" * 3000 + "x" + "</b>" * 3000
    assert _ingest(tmp_path, page)


@pytest.mark.parametrize(
    "page",
    [
        "<p>a &#xE001;99999&#xE002; b</p>",  # what the markers are made of, as references
        '<p>a<!-- x --!> <img alt="A cat"> --> z',  # a comment that ends in an odd way
        "<p>Run <code>&ensp;</code> now",
        "<p>\u0130 <b\u0130 lang=en>a</b\u0130>",
    ],
)
def test_odd_pages_are_read_as_before(tmp_path, page):
    source = HtmlSource(page.encode())
    blocks = _ingest(tmp_path, page)
    assert [(b.kind, b.text) for b in blocks] == [(kind, text) for kind, text, _ in source.items]


def test_words_the_parser_reads_elsewhere_are_not_written_twice(tmp_path):
    blocks = _ingest(tmp_path, "<p>a</p><template>b</body>c</template>d")
    assert [b.text for b in blocks if b.provenance.word_kept] == ["cd"]


def test_an_empty_element_is_closed_in_its_own_tag(tmp_path):
    page = (
        '<html><head><script src="x.js"/><title/></head><body><p>One <b>two</b></p></body></html>'
    )
    assert not any(b.provenance.word_kept for b in _ingest(tmp_path, page))


@pytest.mark.parametrize("piece", ["<!-- x --!>", "<a href=http://x/>w<hr>", "<p>w ", "<b>w<hr>"])
def test_long_pages_are_read_in_linear_time(piece):
    """Quadratic work on any of these takes minutes, past the suite's patience."""
    started = time.perf_counter()
    HtmlSource((piece * 20_000).encode())
    assert time.perf_counter() - started < 30


def test_ends_that_belong_far_back_are_read_in_linear_time():
    """Each block would be read from its last link's start, over all the links between (CGL-270)."""
    started = time.perf_counter()
    HtmlSource(("<a>" * 20_000 + "a</a>b<hr>" * 20_000).encode())
    assert time.perf_counter() - started < 30


@pytest.mark.parametrize(
    "page",
    [
        "<p>w " + "<a>" * 5_000 + "x" + "</a>" * 5_000 + " z</p>",
        "<a>" * 5_000 + "a</a>b<br>" * 5_000,
        "<p>w " + "<code><i>" * 100 + "x" + "</i></code>" * 100 + " z</p>",
    ],
)
def test_deeply_nested_tags_are_read_and_kept(tmp_path, page):
    path = tmp_path / "deep.html"
    path.write_text(page)
    read = HtmlIngestor().ingest(path).blocks
    assert read and all(b.provenance.word_kept for b in read)


def test_a_reasonable_nesting_is_written_back(tmp_path):
    page = "<p>w " + "<span>" * 40 + "x" + "</span>" * 40 + " z</p>"
    assert not any(b.provenance.word_kept for b in _ingest(tmp_path, page))


def test_words_in_a_head_that_a_parser_ends_early_are_written_back(tmp_path):
    page = (
        "<html><head><title>T</title><noscript><img src=x></noscript>"
        "<h1>Hello</h1><p>One two.</p></head><body><p>x</p></body></html>"
    )
    blocks = _ingest(tmp_path, page)
    assert [b.text for b in blocks] == ["Hello", "One two.", "x"]
    assert not any(b.provenance.word_kept for b in blocks)

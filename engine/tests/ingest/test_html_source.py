"""CGL-270: ingest marks the blocks that a translation can't be written into safely."""

import pytest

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
        <p>Not <a href="two.html">safe</a></p><pre>code <a href=x>left</a></pre><hr>
        <p>Safe <a href="https://example.org">link</a> and <b>bold</b><img alt="A safe cat">
        <p>Never <b>closed""",
    )
    assert [b.text for b in blocks if b.provenance.word_kept] == ["Not safe", "Never closed"]
    assert len(blocks) == 8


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


def test_a_page_that_uses_the_markers_attribute_is_followed(tmp_path):
    [block] = _ingest(tmp_path, "<p data-place=9 data-placex=7>One \ue001 two</p>")
    assert not block.provenance.word_kept
    source = HtmlSource("<p data-place=9>One \ue001 two</p>".encode())
    assert [text for _, text, _ in source.items] == [block.text]


def test_deep_nesting_is_read(tmp_path):
    page = "<p>a " + "<b>" * 3000 + "x" + "</b>" * 3000
    assert _ingest(tmp_path, page)

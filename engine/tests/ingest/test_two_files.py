"""CGL-285: an original and its translation as two files: the archive they are stored in, and the
document of pairs made from their matches."""

import io
import zipfile

import pytest

from coglossa.ingest.align import MAX_PASSAGES, Match
from coglossa.ingest.two_files import (
    MAX_LISTED,
    MAX_LISTED_CHARS,
    ORIGINAL,
    TRANSLATION,
    StoredFile,
    TwoFilesError,
    bare_key,
    check_sizes,
    check_two_files_name,
    pack,
    pair_blocks,
    pairing,
    pairing_counts,
    passages,
    reworded,
    structure,
    unpack,
)
from coglossa.schema import (
    Block,
    BlockKind,
    KeepReason,
    PairedBy,
    Provenance,
    Region,
    SourceDocument,
    TableCellPosition,
)
from tests._timing import MAX_RATIO, scaling_ratio


def _archive(tmp_path, data):
    path = tmp_path / "two-files.zip"
    path.write_bytes(data)
    return path


def _zip(*members, compress=zipfile.ZIP_STORED) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compress) as z:
        for name, data in members:
            z.writestr(name, data)
    return out.getvalue()


def test_the_two_files_come_back_as_they_were_even_with_one_name(tmp_path):
    data = pack(("Été.docx", b"one"), ("Été.docx", b"two" * 1000))
    folder = tmp_path / "out"
    folder.mkdir()
    ours, theirs = unpack(_archive(tmp_path, data), folder)
    assert (ours.side, ours.name, ours.path.read_bytes()) == (ORIGINAL, "Été.docx", b"one")
    assert (theirs.side, theirs.name) == (TRANSLATION, "Été.docx")
    assert theirs.path.read_bytes() == b"two" * 1000
    assert ours.path != theirs.path and ours.path.suffix == ".docx"


def test_the_same_two_files_make_the_same_archive():
    a, b = ("a.docx", b"one"), ("b.docx", b"two")
    assert pack(a, b) == pack(a, b)
    assert pack(a, b) != pack(b, a)


def _tampered(find: bytes, put: bytes) -> bytes:
    data = pack(("a.txt", b"some text"), ("b.txt", b"other text"))
    assert find in data
    return data.replace(find, put)


@pytest.mark.parametrize(
    "data",
    [
        b"not a zip",
        _zip(("original", b"a")),
        _zip(("original", b"a"), ("translation", b"b"), ("more", b"c")),
        _zip(("original", b"a"), ("../translation", b"b")),
        _zip(("original", b"a" * 99), ("translation", b"b" * 99), compress=zipfile.ZIP_DEFLATED),
        _tampered(b"some text", b"evil text"),  # not what its checksum says
        _tampered(b"\x09\x00\x00\x00\x09\x00\x00\x00", b"\x09\x00\x00\x00\xff\xff\xff\x7f"),
        _tampered(b"\x09\x00\x00\x00\x09\x00\x00\x00", b"\xff\xff\xff\x7f\xff\xff\xff\x7f"),
        pack(("a.txt", b"some text"), ("b.txt", b"other"))[:-30],
        _tampered(b"b.txt", b"\xff\xfe\xfd\xfc\xfb"),  # a name that is not text
    ],
)
def test_an_archive_that_is_not_the_two_files_is_refused(tmp_path, data):
    folder = tmp_path / "out"
    folder.mkdir()
    with pytest.raises(TwoFilesError, match="upload them again"):
        unpack(_archive(tmp_path, data), folder)


def test_a_second_member_of_one_name_is_refused(tmp_path):
    with pytest.warns(UserWarning, match="Duplicate name"):
        data = _zip(("original", b"a"), ("original", b"b"))
    with pytest.raises(TwoFilesError, match="upload them again"):
        unpack(_archive(tmp_path, data), tmp_path)


@pytest.mark.parametrize(
    "name,why",
    [
        ("a.tmx", "one file of pairs"),
        ("a.CSV", "one file of pairs"),
        ("a.xlf", "a file of its own"),
        ("a.xliff", "a file of its own"),
        ("a.mp3", "only files of text"),
        ("a.mp4", "only files of text"),
    ],
)
def test_a_file_that_is_not_one_of_two_is_refused_by_name(name, why):
    with pytest.raises(TwoFilesError, match=why) as e:
        check_two_files_name(name)
    assert name in str(e.value)


@pytest.mark.parametrize("name", ["a.docx", "a.xlsx", "a.pdf", "a.txt"])
def test_a_readable_file_is_taken(name):
    check_two_files_name(name)


def block(text, kind=BlockKind.PARAGRAPH, **provenance) -> Block:
    return Block(
        id="b1", kind=kind, text=text, provenance=Provenance(source_path="x", index=0, **provenance)
    )


def document(*blocks) -> SourceDocument:
    return SourceDocument(source_path="x", format="docx", sha256="0", blocks=list(blocks))


def test_the_passages_are_the_blocks_with_text():
    doc = document(block("a"), block(" "), block("* * *", BlockKind.BREAK), block("b"))
    assert [b.text for b in passages(doc)] == ["a", "b"]


@pytest.mark.parametrize(
    "a,b,same",
    [
        ("1,000.50", "1.000,50", True),
        ("12/25/2024", "25.12.2024", True),
        ("٣٫٥", "3.5", True),
        ("* * *", "***", True),
        ("1", "2", False),
        ("***", "—", False),
        ("", "0", False),
    ],
)
def test_passages_without_letters_are_the_same_whatever_way_they_are_written(a, b, same):
    assert (bare_key(a) == bare_key(b)) is same


def test_a_number_too_long_to_be_one_is_still_compared():
    assert bare_key("9" * 10_000) == ("9" * 10_000,)


def cell(row, col):
    return TableCellPosition(table=1, rows=2, cols=2, row=row, col=col)


def test_the_structure_is_what_the_blocks_are_and_where_never_their_words():
    def made(*texts, level=1, at=1):
        title, text, value, price = texts
        return document(
            block(title, BlockKind.HEADING, level=level),
            block(text, region=Region.HEADER, locator="header 1"),
            block("* * *", BlockKind.BREAK),
            block(" "),
            block(value, BlockKind.TABLE_CELL, cell=cell(1, at)),
            block(price, BlockKind.TABLE_CELL, locator=f"sheet '{title}', cell B2"),
        )

    fr = structure(made("Un", "Le chat", "a", "b"))
    assert fr == structure(made("One", "The cat", "c", "d"))
    assert fr != structure(made("One", "The cat", "c", "d", level=2))
    assert fr != structure(made("One", "The cat", "c", "d", at=2))


def test_a_sheet_counts_by_its_order_and_a_cell_by_its_place():
    def made(*places):
        return document(
            *(block("x", BlockKind.TABLE_CELL, locator=f"sheet '{s}', cell {c}") for s, c in places)
        )

    fr = structure(made(("Prix, l'été", "A1"), ("Stock", "A1")))
    assert fr == structure(made(("Prices", "A1"), ("Stores", "A1")))
    assert fr != structure(made(("Prices", "A1"), ("Prices", "A1")))
    assert fr != structure(made(("Prices", "A1"), ("Stores", "A2")))


def test_too_many_passages_are_refused_naming_the_file(tmp_path):
    files = [StoredFile(ORIGINAL, "a.docx", tmp_path), StoredFile(TRANSLATION, "b.docx", tmp_path)]
    at_most = [block("x")] * MAX_PASSAGES
    check_sizes(files, [at_most, at_most])
    with pytest.raises(TwoFilesError, match="b.docx has 5,001 paragraphs"):
        check_sizes(files, [at_most, [*at_most, block("x")]])


def _texts(prefix, n):
    return [block(f"{prefix}{k}") for k in range(n)]


def test_passages_without_a_match_stay_with_the_pair_before_them_and_the_first_with_the_first():
    matches = [Match((1,), (2,), 0.9), Match((2, 3), (3,), 0.4), Match((5,), (5,), 0.8)]
    made = pair_blocks("a.docx", _texts("o", 7), _texts("t", 8), matches, PairedBy.MEANING)
    assert [(b.id, b.text, b.provenance.translation, b.provenance.similarity) for b in made] == [
        ("b1", "o1", "t2", 0.9),
        ("b2", "o2\no3", "t3", 0.4),
        ("b3", "o5", "t5", 0.8),
    ]
    held = [[(u.side, u.number, u.text) for u in b.provenance.unmatched] for b in made]
    assert held == [
        [(ORIGINAL, 1, "o0"), (TRANSLATION, 1, "t0"), (TRANSLATION, 2, "t1")],
        [(ORIGINAL, 5, "o4"), (TRANSLATION, 5, "t4")],
        [(ORIGINAL, 7, "o6"), (TRANSLATION, 7, "t6"), (TRANSLATION, 8, "t7")],
    ]
    counts = pairing_counts(made, 0.5)
    assert counts is not None
    assert counts.model_dump(mode="json") == {
        "paired_by": "meaning",
        "floor": 0.5,
        "pairs": 3,
        "below_floor": 1,
        "no_translation_found": 3,
        "not_in_the_original": 5,
    }
    found = pairing(made, counts)
    assert [u.number for u in found.missing] == [1, 5, 7]
    assert [u.number for u in found.added] == [1, 2, 5, 7, 8]


def test_stored_blocks_hold_the_pairing_and_other_blocks_dump_as_before():
    made = pair_blocks(
        "a", _texts("o", 2), _texts("t", 1), [Match((0,), (0,), 0.9)], PairedBy.MEANING
    )
    dumped = made[0].provenance.model_dump(mode="json")
    assert Provenance.model_validate(dumped) == made[0].provenance
    plain = Provenance(source_path="x", index=0).model_dump(mode="json")
    assert not {"paired_by", "similarity", "unmatched"} & set(plain)
    by_place = pair_blocks(
        "a", _texts("o", 1), _texts("t", 1), [Match((0,), (0,), 0.0)], PairedBy.POSITION
    )
    assert by_place[0].provenance.similarity is None
    assert not {"similarity", "unmatched"} & set(by_place[0].provenance.model_dump(mode="json"))
    assert pairing_counts([block("x")], 0.5) is None and pairing_counts([], 0.5) is None


def test_the_lists_are_capped_and_the_counts_are_not():
    originals = [*_texts("o", 1), *(block("x" * 2000) for _ in range(MAX_LISTED + 50))]
    made = pair_blocks("a", originals, _texts("t", 1), [Match((0,), (0,), 0.9)], PairedBy.MEANING)
    counts = pairing_counts(made, 0.5)
    assert counts is not None and counts.no_translation_found == MAX_LISTED + 50
    listed = pairing(made, counts).missing
    assert len(listed) == MAX_LISTED
    assert listed[0].text == "x" * MAX_LISTED_CHARS + "…"
    assert len(made[0].provenance.unmatched[0].text) == 2000  # kept whole


def test_text_left_as_written_stays_so_only_where_both_files_have_it():
    code = block("x = 1", keep=KeepReason.CODE)
    matches = [Match((0,), (0,), 1.0), Match((1,), (1,), 1.0), Match((2,), (2,), 0.9)]
    made = pair_blocks(
        "a", [code, code, block("o")], [block("x = 1"), block("y = 1"), block("t")],
        matches, PairedBy.MEANING,
    )  # fmt: skip
    assert [b.provenance.keep for b in made] == [KeepReason.CODE, None, None]
    counts = pairing_counts(made, 0.5)
    assert counts is not None and counts.pairs == 2
    with pytest.raises(TwoFilesError, match="nothing to check"):
        pair_blocks("a.md", [code], [code], matches[:1], PairedBy.MEANING)


def test_making_the_pairs_takes_time_in_step_with_the_passages():
    def make(n: int):
        ours, theirs = _texts("o", n), _texts("t", n)
        matches = [Match((k,), (k,), 1.0) for k in range(n)]
        return lambda: pair_blocks("a.docx", ours, theirs, matches, PairedBy.MEANING)

    assert scaling_ratio(make, 2500) < MAX_RATIO


def test_no_match_at_all_is_refused():
    with pytest.raises(TwoFilesError, match="don't look like the same document"):
        pair_blocks("a", _texts("o", 1), _texts("t", 1), [], PairedBy.MEANING)


def test_a_notice_names_the_file_it_is_about():
    from coglossa.ingest.base import UNREAD_PREFIX

    assert reworded(f"{UNREAD_PREFIX}2 pictures.", "b.docx") == (
        "Some parts of b.docx couldn't be read, so they weren't compared: 2 pictures."
    )
    assert reworded("Something else.", "b.docx") == "b.docx: Something else."

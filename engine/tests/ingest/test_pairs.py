"""CGL-145: reading a translation made elsewhere, as a file of pairs."""

import codecs

import openpyxl
import pytest

from coglossa.ingest import pairs as pairs_module
from coglossa.ingest.base import IngestError
from coglossa.ingest.pairs import (
    PAIRS_FORMAT,
    PairsError,
    check_pairs,
    is_pairs_file,
    made_elsewhere,
    read_pairs,
    same_language,
)
from coglossa.segment.segmenter import segment_document

TMX = """<?xml version="1.0" encoding="UTF-8"?>
<tmx version="1.4">
  <header srclang="en-US" datatype="plaintext" segtype="sentence" adminlang="en"
          creationtool="t" creationtoolversion="1" o-tmf="t"/>
  <body>
    {units}
  </body>
</tmx>
"""


def _tu(*variants: tuple[str, str], attr: str = "xml:lang") -> str:
    tuvs = "".join(f'<tuv {attr}="{lang}"><seg>{seg}</seg></tuv>' for lang, seg in variants)
    return f"<tu>{tuvs}</tu>"


def _write(tmp_path, name, data):
    path = tmp_path / name
    path.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
    return path


def _read(path, source="en", target="fr", **kw):
    return read_pairs(path, source_lang=source, target_lang=target, **kw)


def _check(path, source="en", target="fr", **kw):
    return check_pairs(path, source_lang=source, target_lang=target, **kw)


def _pairs(doc):
    return [(b.text, b.provenance.translation) for b in doc.blocks]


def _xlsx(tmp_path, rows, name="pairs.xlsx"):
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    for row in rows:
        sheet.append(row)
    workbook.create_sheet("Other").append(["ignored", "ignorée"])
    path = tmp_path / name
    workbook.save(path)
    return path


def test_names_and_formats():
    assert made_elsewhere(PAIRS_FORMAT) and not made_elsewhere("xlsx")
    assert is_pairs_file("a.TMX") and is_pairs_file("b.csv") and is_pairs_file("c.xlsx")
    assert not is_pairs_file("d.docx")
    assert same_language("pt_BR", "PT-br") and not same_language("pt", "pt-BR")
    assert issubclass(PairsError, IngestError)


# TMX ----------------------------------------------------------------------------------------


def test_tmx_pairs_match_regional_languages_and_leave_out_inline_codes(tmp_path):
    units = "".join(
        [
            _tu(("en-US", "The cat sleeps."), ("fr-FR", "Le chat dort.")),
            _tu(
                ("EN-us", 'Press <bpt i="1">&lt;b&gt;</bpt>Save<ept i="1">&lt;/b&gt;</ept> now.'),
                (
                    "fr-fr",
                    'Appuyez sur <ph x="1">{0}</ph><hi>Enregistrer</hi><!-- c --> maintenant.',
                ),
            ),
            # TMX 1.1 names the language with `lang`
            _tu(("en", "It rains."), ("fr", "Il pleut."), attr="lang"),
        ]
    )
    doc = _read(_write(tmp_path, "memory.tmx", TMX.format(units=units)))
    assert doc.format == PAIRS_FORMAT
    assert _pairs(doc) == [
        ("The cat sleeps.", "Le chat dort."),
        ("Press Save now.", "Appuyez sur Enregistrer maintenant."),
        ("It rains.", "Il pleut."),
    ]
    assert [b.provenance.locator for b in doc.blocks] == [
        "translation unit 1",
        "translation unit 2",
        "translation unit 3",
    ]
    assert doc.notices == []


def test_tmx_units_missing_a_side_are_left_out_and_counted(tmp_path):
    units = "".join(
        [
            _tu(("en", "One."), ("fr", "Un.")),
            _tu(("en", "Two.")),  # no French
            _tu(("en", "Three."), ("fr", "  ")),  # an empty translation
            _tu(("en", "Four."), ("fr", "Quatre."), ("de", "Vier.")),
            "<tu><tuv xml:lang='en'><seg>Five.</seg></tuv><tuv xml:lang='fr'/></tu>",  # no seg
            "<tu><tuv><seg>no language</seg></tuv></tu>",
        ]
    )
    doc = _read(_write(tmp_path, "m.tmx", TMX.format(units=units)))
    assert _pairs(doc) == [("One.", "Un."), ("Four.", "Quatre.")]
    assert doc.notices == [
        "4 pairs were left out because the original or its translation is missing or empty."
    ]


def test_one_pair_left_out_is_named_in_the_singular(tmp_path):
    units = _tu(("en", "One."), ("fr", "Un.")) + _tu(("en", "Two."))
    doc = _read(_write(tmp_path, "m.tmx", TMX.format(units=units)))
    assert doc.notices == [
        "1 pair was left out because the original or its translation is missing or empty."
    ]


def test_tmx_in_other_languages_is_refused_naming_them(tmp_path):
    units = _tu(("en", "One."), ("de", "Eins.")) + _tu(("en", "Two."), ("de-AT", "Zwei."))
    path = _write(tmp_path, "m.tmx", TMX.format(units=units))
    with pytest.raises(PairsError) as e:
        _read(path)
    assert str(e.value) == (
        "m.tmx has no pairs in English (en) and French (fr): the languages in it are "
        "German (de), German (de-AT), English (en)"
    )


def test_a_sibling_region_is_not_the_language(tmp_path):
    units = _tu(("pt-PT", "Olá."), ("en", "Hello."))
    path = _write(tmp_path, "m.tmx", TMX.format(units=units))
    with pytest.raises(PairsError, match="no pairs in"):
        _read(path, source="pt-BR", target="en")


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (TMX.format(units=""), "m.tmx has no translation units"),
        ("<tmx><body><tu>", "m.tmx is not a TMX file Coglossa can read (line 1"),
        ("<xliff/>", "m.tmx is not a TMX file: it has no <tmx> element"),
        (
            '<?xml version="1.0"?><!DOCTYPE tmx [<!ENTITY a "x">]><tmx/>',
            "m.tmx declares its own XML entities",
        ),
    ],
)
def test_unreadable_tmx_is_refused_in_plain_words(tmp_path, body, message):
    with pytest.raises(PairsError) as e:
        _read(_write(tmp_path, "m.tmx", body))
    assert str(e.value).startswith(message)


def test_tmx_never_reads_an_external_dtd_or_its_entities(tmp_path):
    secret = _write(tmp_path, "secret.txt", "SECRET")
    dtd = _write(tmp_path, "evil.dtd", f'<!ENTITY e SYSTEM "{secret.as_uri()}">')
    body = (
        f'<?xml version="1.0"?><!DOCTYPE tmx SYSTEM "{dtd.as_uri()}"><tmx><body>'
        '<tu><tuv xml:lang="en"><seg>One &e;.</seg></tuv><tuv xml:lang="fr"><seg>Un.</seg>'
        "</tuv></tu></body></tmx>"
    )
    path = _write(tmp_path, "m.tmx", body)
    for read in (_read, _check):  # the entity is never read: it is refused, not dropped
        with pytest.raises(PairsError) as e:
            read(path)
        assert "SECRET" not in str(e.value)
        assert str(e.value).startswith("m.tmx: translation unit 1 uses &e;")


DOCTYPE = '<?xml version="1.0"?><!DOCTYPE tmx SYSTEM "tmx14.dtd">'


def test_tmx_html_character_names_are_read_as_their_characters(tmp_path):
    # the usual DOCTYPE names the TMX DTD, which is never read: an HTML name such as &nbsp; is
    # read from a fixed table, never dropped from the text
    units = _tu(
        ("en", "Drive 10&nbsp;km &eacute; north &amp; &#233;."), ("fr", "&Eacute;t&eacute;")
    )
    path = _write(tmp_path, "m.tmx", DOCTYPE + TMX.format(units=units).split("?>", 1)[1])
    assert _pairs(_read(path)) == [("Drive 10\u00a0km é north & é.", "Été")]
    assert _check(path) is None


def test_tmx_with_an_entity_and_no_doctype_is_refused_naming_it(tmp_path):
    # without a DOCTYPE the XML can't hold an entity it doesn't declare: the parser's cause is
    # given, not the generic "no element found" it raises with, nor an earlier file's error
    broken = _write(tmp_path, "b.tmx", "<tmx><body><tu>")
    path = _write(tmp_path, "m.tmx", TMX.format(units=_tu(("en", "10&nbsp;km"), ("fr", "x"))))
    for read in (_read, _check):
        with pytest.raises(PairsError):
            read(broken)
        with pytest.raises(PairsError) as e:
            read(path)
        assert str(e.value) == (
            "m.tmx is not a TMX file Coglossa can read (line 6: Entity 'nbsp' not defined)"
        )


def test_tmx_with_an_unknown_entity_is_refused_naming_it(tmp_path):
    units = _tu(("en", "One."), ("fr", "Un.")) + _tu(("en", "Two &foo; x."), ("fr", "Deux."))
    path = _write(tmp_path, "m.tmx", DOCTYPE + TMX.format(units=units).split("?>", 1)[1])
    message = (
        "m.tmx: translation unit 2 uses &foo;, which is not a character Coglossa knows: "
        "write the character itself"
    )
    with pytest.raises(PairsError) as e:
        _read(path)
    assert str(e.value) == message
    assert _check(path) is None  # the check stops at the first pair; the worker's read refuses
    first = _write(
        tmp_path,
        "f.tmx",
        DOCTYPE + TMX.format(units=_tu(("en", "&foo;"), ("fr", "x"))).split("?>", 1)[1],
    )
    with pytest.raises(PairsError, match="^f.tmx: translation unit 1 uses &foo;"):
        _check(first)


def test_tmx_whose_units_all_lack_a_side_has_no_pairs(tmp_path):
    units = _tu(("en", "One."), ("fr", "")) + _tu(("en", ""), ("fr", "Deux."))
    with pytest.raises(PairsError, match="m.tmx has no pairs to check"):
        _read(_write(tmp_path, "m.tmx", TMX.format(units=units)))


# CSV ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "header",
    ["English,French\n", "en-US,fr\n", "source,target\n", "Original;Translation\n", ""],
)
def test_csv_pairs_with_or_without_a_header(tmp_path, header):
    sep = ";" if ";" in header else ","
    body = header + f'The cat sleeps.{sep}Le chat dort.\n\n"Yes, really."{sep}"Oui, vraiment."\n'
    doc = _read(_write(tmp_path, "pairs.csv", body))
    assert _pairs(doc) == [
        ("The cat sleeps.", "Le chat dort."),
        ("Yes, really.", "Oui, vraiment."),
    ]
    first = 2 if header else 1
    assert doc.blocks[0].provenance.locator == f"line {first}"


@pytest.mark.parametrize("header", ["French,English\n", "translation,original\n"])
def test_a_header_can_put_the_translation_first(tmp_path, header):
    doc = _read(_write(tmp_path, "pairs.csv", header + "Le chat dort.,The cat sleeps.\n"))
    assert _pairs(doc) == [("The cat sleeps.", "Le chat dort.")]


@pytest.mark.parametrize(
    "header",
    [
        "id,source,target\n",  # "id" reads as Indonesian: still a header, and not a column
        "id,French,English\n",  # the two languages, the translation first
        "notes,translation,original\n",
        "id,en-GB,fr-CA\n",  # regional codes for the bare languages chosen
    ],
)
def test_a_header_finds_the_columns_it_names(tmp_path, header):
    first, second = (
        ("Le chat dort.", "The cat sleeps.")
        if "French" in header
        else (("The cat sleeps.", "Le chat dort."))
    )
    if header.startswith("notes"):
        first, second = second, first
    body = header + f"7,{first},{second}\n"
    doc = _read(_write(tmp_path, "pairs.csv", body))
    assert _pairs(doc) == [("The cat sleeps.", "Le chat dort.")]


@pytest.mark.parametrize(
    ("header", "message"),
    [
        (
            "source,German\n",
            "pairs.csv: the columns are headed “source” and “German”: none of them is the "
            "translation in French (fr). Head that column “target”, or with its language",
        ),
        (
            "id,translation\n",
            "pairs.csv: the columns are headed “id” and “translation”: none of them is the "
            "original in English (en). Head that column “source”, or with its language",
        ),
        ("source,source\n", "pairs.csv: the columns are headed “source” and “source”: none"),
    ],
)
def test_a_header_that_does_not_name_both_columns_is_refused(tmp_path, header, message):
    path = _write(tmp_path, "pairs.csv", header + "1,One.,Un.\n")
    for read in (_read, _check):
        with pytest.raises(PairsError) as e:
            read(path)
        assert str(e.value).startswith(message)


def test_a_header_naming_other_languages_is_refused(tmp_path):
    path = _write(tmp_path, "pairs.csv", "German,Spanish\nEins.,Uno.\n")
    with pytest.raises(PairsError) as e:
        _read(path)
    assert str(e.value) == (
        "pairs.csv: the columns are headed “German” and “Spanish”, not English (en) and French (fr)"
    )


def test_csv_rows_with_an_empty_side_are_left_out(tmp_path):
    body = "One.,Un.\nTwo.,\n,Trois.\nFour.\nFive.,Cinq.,extra\n"
    doc = _read(_write(tmp_path, "pairs.csv", body))
    assert _pairs(doc) == [("One.", "Un."), ("Five.", "Cinq.")]
    assert doc.notices[0].startswith("3 pairs were left out")


def test_csv_in_utf16_is_read(tmp_path):
    data = codecs.BOM_UTF16_LE + "Thé.\tThé vert.\n".encode("utf-16-le")
    doc = _read(_write(tmp_path, "pairs.csv", data))
    assert _pairs(doc) == [("Thé.", "Thé vert.")]


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (b"\xff\xfe\x00", "pairs.csv: line 1 is not readable text"),
        (b"a,b\n\xe9t\xe9,x\n", "pairs.csv: line 2 is not readable text"),
        (b'"One.,"Un.\n', "pairs.csv: line 1 cannot be read"),
        (b"just one column\nand another\n", "pairs.csv has no pairs to check"),
        (b"\n\n", "pairs.csv has no pairs to check"),
    ],
)
def test_unreadable_csv_is_refused(tmp_path, body, message):
    with pytest.raises(PairsError) as e:
        _read(_write(tmp_path, "pairs.csv", body))
    assert str(e.value).startswith(message)


# Excel --------------------------------------------------------------------------------------


def test_xlsx_pairs_come_from_the_first_sheet(tmp_path):
    path = _xlsx(
        tmp_path,
        [
            ["English", "French"],
            ["The cat sleeps.", "Le chat dort."],
            [None, None],
            ["Room 12", 12],
            ["Line_x000D_\nbreak", "Saut"],
            ["No translation", None],
        ],
    )
    doc = _read(path)
    assert _pairs(doc) == [
        ("The cat sleeps.", "Le chat dort."),
        ("Room 12", "12"),
        ("Line\nbreak", "Saut"),
    ]
    assert [b.provenance.locator for b in doc.blocks] == ["row 2", "row 4", "row 5"]
    assert doc.notices[0].startswith("1 pair was left out")


def test_a_damaged_xlsx_is_refused(tmp_path):
    with pytest.raises(PairsError, match="pairs.xlsx is not a readable Excel file"):
        _read(_write(tmp_path, "pairs.xlsx", b"not a zip at all"))


def test_a_password_protected_xlsx_is_refused_naming_the_upload(tmp_path):
    path = _write(tmp_path, "stored.xlsx", bytes.fromhex("d0cf11e0a1b11ae1") + b"\0" * 512)
    with pytest.raises(PairsError, match="^Budget.xlsx is password-protected"):
        _read(path, name="Budget.xlsx")


def test_an_xlsx_that_unpacks_too_large_is_refused(tmp_path, monkeypatch):
    path = _xlsx(tmp_path, [["One.", "Un."]])
    monkeypatch.setattr("coglossa.ingest.base.MAX_OFFICE_UNCOMPRESSED_BYTES", 1024)
    with pytest.raises(PairsError, match="pairs.xlsx is too large to translate once unpacked"):
        _read(path)


def test_an_xlsx_that_opens_but_is_broken_is_refused(tmp_path):
    import zipfile

    path = tmp_path / "pairs.xlsx"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
    with pytest.raises(PairsError, match="pairs.xlsx is not a readable Excel file"):
        _read(path)


# The file ------------------------------------------------------------------------------------


def test_other_files_and_one_language_are_refused(tmp_path):
    path = _write(tmp_path, "notes.docx", b"x")
    with pytest.raises(PairsError, match="notes.docx is not a file of translations"):
        _read(path)
    csv = _write(tmp_path, "p.csv", "a,b\n")
    with pytest.raises(PairsError, match="can't be in the same language"):
        _read(csv, source="fr-FR", target="fr_fr")


def test_messages_name_the_uploaded_file(tmp_path):
    path = _write(tmp_path, "stored-safe-name.csv", "\n")
    with pytest.raises(PairsError, match="^Für Anna.csv has no pairs"):
        _read(path, name="Für Anna.csv")


def test_a_missing_file_is_refused(tmp_path):
    with pytest.raises(PairsError, match="gone.csv cannot be read") as e:
        _read(tmp_path / "gone.csv")
    assert e.value.retryable  # the disk, not the file: a retry may read it (CGL-170)


def test_each_pair_is_one_segment_whatever_its_sentences(tmp_path):
    body = "One. Two. Three.,Un. Deux. Trois.\nFour.,Quatre.\n"
    doc = _read(_write(tmp_path, "p.csv", body))
    segments = segment_document(doc)
    assert [(s.block_id, s.text) for s in segments] == [
        ("b1", "One. Two. Three."),
        ("b2", "Four."),
    ]


# The check before a file is stored ------------------------------------------------------------
# The API checks an upload before storing it, and the upload limit is large: the check reads
# only until it finds one pair in the two languages, and the worker's full read streams.


def test_the_upload_check_stops_at_the_first_pair_in_the_two_languages(tmp_path):
    # broken after the first pair: the check never gets there, the worker's full read does
    units = _tu(("en", "Two."), ("de", "Zwei.")) + _tu(("en", "One."), ("fr", "Un."))
    units += _tu(("en", "More."), ("fr", "Plus.")) * 5_000  # past the parser's read-ahead
    path = _write(tmp_path, "m.tmx", TMX.format(units=units + "<tu><tuv></tu>"))
    assert _check(path) is None
    with pytest.raises(PairsError, match="m.tmx is not a TMX file Coglossa can read"):
        _read(path)
    lines = "Two.,Deux.\n" * 20_000  # past any read-ahead
    csv_path = _write(tmp_path, "p.csv", b"One.,Un.\n" + lines.encode() + b"\xe9t\xe9,x\n")
    assert _check(csv_path) is None
    with pytest.raises(PairsError, match="^p.csv: line 20002 is not readable text"):
        _read(csv_path)


def test_a_bad_character_is_found_on_its_line_in_utf16(tmp_path):
    lines = "Two.\tDeux.\n" * 20_000
    data = codecs.BOM_UTF16_LE + (lines + "Three.\t").encode("utf-16-le") + b"\x00\xdc" + b"x\x00"
    with pytest.raises(PairsError, match="^p.csv: line 20001 is not readable text"):
        _read(_write(tmp_path, "p.csv", data))


@pytest.mark.parametrize(
    ("name", "body", "message"),
    [
        ("m.tmx", TMX.format(units=""), "m.tmx has no translation units"),
        ("m.tmx", TMX.format(units=_tu(("en", "One."), ("de", "Eins."))), "m.tmx has no pairs in"),
        ("m.tmx", "<xliff/>", "m.tmx is not a TMX file: it has no <tmx> element"),
        ("p.csv", "German,Spanish\nEins.,Uno.\n", "p.csv: the columns are headed"),
        ("p.csv", "One.,\n,Deux.\n", "p.csv has no pairs to check"),
        ("p.csv", b"\xe9,x\n", "p.csv: line 1 is not readable text"),
    ],
)
def test_the_upload_check_refuses_what_the_full_read_refuses(tmp_path, name, body, message):
    with pytest.raises(PairsError) as e:
        _check(_write(tmp_path, name, body))
    assert str(e.value).startswith(message)


def test_tmx_is_read_as_a_stream_never_as_one_tree(tmp_path, monkeypatch):
    def whole_tree(*args, **kwargs):
        raise AssertionError("the whole file parsed into one tree")

    monkeypatch.setattr(pairs_module.etree, "fromstring", whole_tree)
    monkeypatch.setattr(pairs_module.etree, "parse", whole_tree)
    units = _tu(("en", "One."), ("fr", "Un.")) + _tu(("en", "Two."), ("fr", "Deux."))
    path = _write(tmp_path, "m.tmx", TMX.format(units=units))
    assert _pairs(_read(path)) == [("One.", "Un."), ("Two.", "Deux.")]
    assert _check(path) is None


def _tree_sizes(monkeypatch):
    """The number of nodes in the tree being built, each time the TMX reader trims it."""
    sizes: list[int] = []
    trim = pairs_module._trim

    def counting(open_elements):
        if open_elements:  # none before the root starts or once it ends
            sizes.append(sum(1 for _ in open_elements[0].iter()))
        trim(open_elements)

    monkeypatch.setattr(pairs_module, "_trim", counting)
    monkeypatch.setattr(pairs_module, "_TMX_CHUNK", 4096)
    return sizes


@pytest.mark.parametrize("read", [_read, _check])
def test_tmx_without_units_never_builds_a_tree(tmp_path, monkeypatch, read):
    # 200,000 empty elements and no unit: the reader keeps only the elements still open
    sizes = _tree_sizes(monkeypatch)
    body = DOCTYPE + "<tmx><header/><body>" + "<x/>&nbsp;<!-- c -->" * 200_000 + "</body></tmx>"
    with pytest.raises(PairsError, match="^m.tmx has no translation units"):
        read(_write(tmp_path, "m.tmx", body))
    assert len(sizes) > 100
    assert max(sizes) < 2_000


@pytest.mark.parametrize("read", [_read, _check])
def test_tmx_with_a_heavy_header_never_builds_a_tree(tmp_path, monkeypatch, read):
    sizes = _tree_sizes(monkeypatch)
    header = '<header srclang="en">' + "<prop type='a'>b</prop>" * 100_000 + "</header>"
    units = (
        _tu(("en", "One."), ("fr", "Un.")) + "<x/>" * 50_000 + _tu(("en", "Two."), ("fr", "Deux."))
    )
    path = _write(tmp_path, "m.tmx", f"<tmx>{header}<body>{units}</body></tmx>")
    if read is _read:
        assert _pairs(read(path)) == [("One.", "Un."), ("Two.", "Deux.")]
    else:
        assert read(path) is None  # after reading the 100,000 header elements
    assert len(sizes) > 100
    assert max(sizes) < 2_000


_GOOD = _tu(("en", "One."), ("fr", "Un."))
_HUGE = "<tu>" + "<x/>" * 200_000  # a unit of 200,000 elements, not yet closed
_TOO_LARGE = "is too large to check (more than 10,000 elements): split it into smaller units"


@pytest.mark.parametrize("read", [_read, _check])
@pytest.mark.parametrize(
    "units",
    [_HUGE + "</tu>" + _GOOD + "</body></tmx>", _HUGE],
    ids=["closed", "never closed"],
)
def test_a_huge_unit_is_refused_before_it_becomes_a_tree(tmp_path, monkeypatch, read, units):
    # inside a unit the tree is kept whole until the unit ends: a unit past the limit is refused
    # as soon as it is, closed or not, never built in full
    sizes = _tree_sizes(monkeypatch)
    path = _write(tmp_path, "m.tmx", "<tmx><header/><body>" + units)
    with pytest.raises(PairsError) as e:
        read(path)
    assert str(e.value) == f"m.tmx: translation unit 1 {_TOO_LARGE}"
    assert max(sizes) < 12_000


def test_a_huge_unit_after_the_first_pair_is_refused_by_the_full_read(tmp_path, monkeypatch):
    sizes = _tree_sizes(monkeypatch)
    path = _write(tmp_path, "m.tmx", f"<tmx><header/><body>{_GOOD}{_HUGE}</tu></body></tmx>")
    assert _check(path) is None  # the check stops at the first pair
    with pytest.raises(PairsError) as e:
        _read(path)
    assert str(e.value) == f"m.tmx: translation unit 2 {_TOO_LARGE}"
    assert max(sizes) < 12_000


@pytest.mark.parametrize("read", [_read, _check])
def test_character_names_count_towards_a_units_elements(tmp_path, monkeypatch, read):
    sizes = _tree_sizes(monkeypatch)
    seg = "a&nbsp;" * 200_000
    body = DOCTYPE + f'<tmx><body><tu><tuv xml:lang="en"><seg>{seg}</seg></tuv></tu></body></tmx>'
    with pytest.raises(PairsError) as e:
        read(_write(tmp_path, "m.tmx", body))
    assert str(e.value) == f"m.tmx: translation unit 1 {_TOO_LARGE}"
    assert max(sizes) < 12_000


@pytest.mark.parametrize("read", [_read, _check])
@pytest.mark.parametrize("end", ["</seg></tuv></tu></body></tmx>", ""], ids=["closed", "open"])
def test_a_unit_with_too_much_text_is_refused(tmp_path, monkeypatch, read, end):
    monkeypatch.setattr(pairs_module, "_TMX_CHUNK", 4096)
    monkeypatch.setattr(pairs_module, "_MAX_UNIT_BYTES", 64 * 1024)
    seg = "word " * 100_000  # 500 KB in one text node
    body = f'<tmx><body><tu><tuv xml:lang="en"><seg>{seg}{end}'
    with pytest.raises(PairsError) as e:
        read(_write(tmp_path, "m.tmx", body))
    assert str(e.value) == (
        "m.tmx: translation unit 1 is too large to check (more than 0.0625 MB): split it into "
        "smaller units"
    )


def test_a_tmx_pair_as_long_as_the_longest_csv_cell_is_read(tmp_path):
    # the csv module's limit for one cell is 131,072 characters: a TMX pair that long is read
    # whatever its script (here 4 bytes a character in UTF-8), and so are many inline codes
    assert pairs_module.csv.field_size_limit() == 131_072
    original, translation = "\U0001f600" * 131_072, "\U0001f601" * 131_072
    codes = "x<ph/>" * 5_000
    units = _tu(("en", original), ("fr", translation)) + _tu(("en", codes), ("fr", "y"))
    path = _write(tmp_path, "m.tmx", TMX.format(units=units))
    assert _pairs(_read(path)) == [(original, translation), ("x" * 5_000, "y")]
    assert _check(path) is None


def test_excel_is_read_row_by_row_never_whole(tmp_path, monkeypatch):
    path = _xlsx(tmp_path, [["One.", "Un."], ["Two.", "Deux."]])
    opened = []
    load = openpyxl.load_workbook

    def spy(*args, **kwargs):
        opened.append(kwargs.get("read_only", False))
        return load(*args, **kwargs)

    monkeypatch.setattr(pairs_module.openpyxl, "load_workbook", spy)
    assert _pairs(_read(path)) == [("One.", "Un."), ("Two.", "Deux.")]
    assert _check(path) is None
    assert opened == [True, True]


def _rewrite_sheet(tmp_path, old: bytes, new: bytes):
    import zipfile

    path = _xlsx(tmp_path, [["One.", "Un."], ["Two.", "Deux."]])
    rewritten = tmp_path / "rewritten.xlsx"
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(rewritten, "w") as dst:
        for item in src.infolist():
            data = src.read(item)
            if item.filename == "xl/worksheets/sheet1.xml":
                assert old in data
                data = data.replace(old, new)
            dst.writestr(item, data)
    return rewritten


def test_excel_with_a_recorded_size_far_larger_than_its_cells(tmp_path):
    recorded = b'<dimension ref="A1:XFD1048576"/>'
    path = _rewrite_sheet(tmp_path, b'<dimension ref="A1:B2"/>', recorded)
    doc = _read(path)
    assert _pairs(doc) == [("One.", "Un."), ("Two.", "Deux.")]
    assert doc.notices == []


def test_excel_whose_rows_are_broken_is_refused_when_they_are_read(tmp_path):
    path = _rewrite_sheet(tmp_path, b"</sheetData>", b"<row><c></sheetData>")
    with pytest.raises(PairsError, match="^rewritten.xlsx is not a readable Excel file"):
        _read(path)

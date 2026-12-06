"""CGL-145: reading a translation made elsewhere, as a file of pairs."""

import codecs

import openpyxl
import pytest

from coglossa.ingest.base import IngestError
from coglossa.ingest.pairs import (
    PAIRS_FORMAT,
    PairsError,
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
    doc = _read(_write(tmp_path, "m.tmx", body))
    assert "SECRET" not in repr(doc.model_dump())
    assert _pairs(doc) == [("One .", "Un.")]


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


def test_a_header_of_two_words_that_name_nothing_is_still_a_header(tmp_path):
    doc = _read(_write(tmp_path, "pairs.csv", "source,source\nOne.,Un.\n"))
    assert _pairs(doc) == [("One.", "Un.")]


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
    with pytest.raises(PairsError, match="gone.csv cannot be read"):
        _read(tmp_path / "gone.csv")


def test_each_pair_is_one_segment_whatever_its_sentences(tmp_path):
    body = "One. Two. Three.,Un. Deux. Trois.\nFour.,Quatre.\n"
    doc = _read(_write(tmp_path, "p.csv", body))
    segments = segment_document(doc)
    assert [(s.block_id, s.text) for s in segments] == [
        ("b1", "One. Two. Three."),
        ("b2", "Four."),
    ]

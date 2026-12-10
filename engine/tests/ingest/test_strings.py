"""Software string files (CGL-163): JSON and .NET RESX, read string by string, with keys,
numbers, non-string resources, DTDs and entities left out."""

import codecs
import json

import pytest

from coglossa.ingest import jsonfile, registry, resx, strings
from coglossa.ingest.base import IngestError
from coglossa.scoring.literals import find_literals, literal_check

APP_JSON = """{
  "app": {"title": "My notes", "version": 3, "beta": true, "owner": null},
  "menu": [" Open a file ", "Save {0} of {1}", "Delete %s?", "00123", "{count}", ""],
  "a/b": {"c~d": "Hello, {name}!"},
  "url": "https://example.com/help",
  "ratio": 1.5e3
}
"""

RESX_HEAD = """<?xml version="1.0" encoding="utf-8"?>
<root>
  <xsd:schema id="root" xmlns="" xmlns:xsd="http://www.w3.org/2001/XMLSchema"
      xmlns:msdata="urn:schemas-microsoft-com:xml-msdata">
    <xsd:element name="root" msdata:IsDataSet="true" />
  </xsd:schema>
  <resheader name="resmimetype"><value>text/microsoft-resx</value></resheader>
  <resheader name="version"><value>2.0</value></resheader>
"""

RESX = (
    RESX_HEAD
    + """  <!-- the start page -->
  <data name="Welcome" xml:space="preserve">
    <value>Welcome back, {0}!</value>
    <comment>Shown after signing in; {0} is the user's name.</comment>
  </data>
  <data name="Total" xml:space="preserve">
    <value><![CDATA[Total: {0,10:N2} <b>now</b>]]></value></data>
  <data name="Typed" type="System.String, mscorlib"><value>A typed string</value></data>
  <data name="button1.Text" xml:space="preserve"><value>OK</value></data>
  <data name="&gt;&gt;button1.Name" xml:space="preserve"><value>button1</value></data>
  <data name="button1.Location" type="System.Drawing.Point, System.Drawing">
    <value>12, 40</value></data>
  <data name="Logo" type="System.Resources.ResXFileRef, System.Windows.Forms"
      mimetype="application/x-microsoft.net.object.bytearray.base64">
    <value>AAEAAAD/////</value></data>
  <data name="Code"><value>{0}</value></data>
  <data name="Marked"><value>Hello <b>world</b></value></data>
  <data name="Empty"><value /></data>
  <data name="NoValue" />
  <assembly alias="System.Drawing" name="System.Drawing, Version=4.0.0.0" />
</root>
"""
)


def _write(tmp_path, name, data):
    path = tmp_path / name
    path.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
    return path


def _texts(doc):
    return [(b.text, b.provenance.locator) for b in doc.blocks]


def test_a_json_file_gives_its_string_values_only(tmp_path):
    doc = registry.ingest_file(_write(tmp_path, "en.json", APP_JSON))
    assert doc.format == "json"
    assert _texts(doc) == [
        ("My notes", "value at /app/title"),
        ("Open a file", "value at /menu/0"),  # the spaces at its ends stay out of the block
        ("Save {0} of {1}", "value at /menu/1"),
        ("Delete %s?", "value at /menu/2"),
        ("Hello, {name}!", "value at /a~1b/c~0d"),  # RFC 6901: ~ is ~0, / is ~1
    ]
    assert all(b.provenance.separate for b in doc.blocks)


def test_json_keys_and_duplicates_follow_the_file(tmp_path):
    text = '{"": "Empty key", "k": "One", "k": "Two", "n": [[], {}, ["Deep"]]}'
    doc = registry.ingest_file(_write(tmp_path, "dup.json", text))
    assert _texts(doc) == [
        ("Empty key", "value at /"),
        ("One", "value at /k"),
        ("Two", "value at /k"),  # the same locator twice: the download goes by order
        ("Deep", "value at /n/2/0"),
    ]


def test_a_json_file_that_is_one_string(tmp_path):
    doc = registry.ingest_file(_write(tmp_path, "one.json", ' "Bonjour" \n'))
    assert _texts(doc) == [("Bonjour", "value at the top level")]


def test_json_escapes_are_read_as_the_characters_they_stand_for(tmp_path):
    text = '{"\\u006b": "\\u00e9t\\u00e9 \\ud83d\\ude00 \\"cool\\"\\n", "nan": NaN, "i": -Infinity}'
    doc = registry.ingest_file(_write(tmp_path, "esc.json", text))
    assert _texts(doc) == [('été 😀 "cool"', "value at /k")]


def test_json_with_no_text_is_refused(tmp_path):
    with pytest.raises(IngestError, match="no translatable text"):
        registry.ingest_file(_write(tmp_path, "n.json", '{"a": 1, "b": ["{0}", "42"]}'))


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"", r"not a readable JSON file \(Expecting value"),
        (b'{"a": "x",}', "not a readable JSON file"),
        (b'{"a": "b"} trailing', "not a readable JSON file"),
        (b"[" * 100_000 + b"]" * 100_000, "nested too deeply"),
        (b'{"n": ' + b"1" * 5000 + b"}", "not a readable JSON file"),  # Python's digit limit
        ('{"a": "x"}'.encode("utf-16"), "saved as UTF-16 or UTF-32"),
        ('{"a": "x"}'.encode("utf-16-le"), "saved as UTF-16 or UTF-32"),  # no BOM: NUL bytes
        (codecs.BOM_UTF32_LE + '{"a": "x"}'.encode("utf-32-le"), "UTF-16 or UTF-32"),
        (b'{"a": "caf\xe9"}', r"not valid UTF-8 \(byte 10\)"),
    ],
)
def test_unreadable_json_is_refused_in_plain_words(tmp_path, data, message):
    with pytest.raises(IngestError, match=message):
        registry.ingest_file(_write(tmp_path, "bad.json", data))


def test_a_utf8_byte_order_mark_is_read(tmp_path):
    path = _write(tmp_path, "bom.json", codecs.BOM_UTF8 + b'{"a": "Hi there"}')
    assert _texts(registry.ingest_file(path)) == [("Hi there", "value at /a")]
    assert jsonfile.decode(path.read_bytes(), "bom.json") == ('{"a": "Hi there"}', True)


def test_a_file_larger_than_the_limit_is_refused_without_reading_it_whole(tmp_path, monkeypatch):
    monkeypatch.setattr(strings, "MAX_STRING_FILE_BYTES", 16)
    path = _write(tmp_path, "big.json", '{"a": "' + "x" * 100 + '"}')
    reads = []
    real_open = type(path).open

    def tracked(self, *args, **kwargs):
        f = real_open(self, *args, **kwargs)
        if self != path:
            return f
        real_read = f.read
        f.read = lambda n=-1: reads.append(n) or real_read(n)
        return f

    monkeypatch.setattr(type(path), "open", tracked)
    with pytest.raises(IngestError, match=r"too large to translate as a JSON file"):
        registry.ingest_file(path)
    assert reads == [17]  # the limit and one byte more, never the whole file


def test_placeholders_in_strings_are_checked_exactly(tmp_path):
    """The existing literals check covers what string files hold; {0:N2} counts once."""
    assert [x.text for x in find_literals("Save {0} of {1}, {name}, %s, %1$s, {{v}}")] == [
        "{0}",
        "{1}",
        "{name}",
        "%s",
        "%1$s",
        "{{v}}",
    ]
    assert [x.text for x in find_literals("Total {0:N2}")] == ["{0:N2}"]
    assert literal_check("Delete %s?", "Supprimer %d ?") is not None
    assert literal_check("Hello, {name}!", "Bonjour, {nom} !") is not None
    assert literal_check("Hello, {name}!", "Bonjour, {name} !") is None


def test_aligned_dotnet_placeholders_are_kept_once_each(tmp_path):
    text = "{0,-10} | {1, 8:N2} | {0,-10} | {0:N2} | {{0,5}}"
    assert strings.aligned_placeholders(text) == ["{0,-10}", "{1, 8:N2}", "{0,-10}"]
    doc = registry.ingest_file(_write(tmp_path, "a.json", json.dumps({"row": "Name " + text})))
    block = doc.blocks[0]
    assert block.provenance.literals == ["{0,-10}", "{1, 8:N2}", "{0,-10}"]
    lost = literal_check(block.text, "Nom {0} | {1:N2} | {0,-10} | {0:N2} | {{0,5}}", ["{0,-10}"])
    assert lost is None  # one occurrence asked for, one there
    lost = literal_check(block.text, "Nom", block.provenance.literals)
    assert lost is not None and len(lost.missing) == 5  # {0:N2}, {{0,5}}, and three aligned


def test_a_resx_file_gives_its_string_resources_only(tmp_path):
    doc = registry.ingest_file(_write(tmp_path, "Strings.resx", RESX))
    assert doc.format == "resx"
    assert _texts(doc) == [
        ("Welcome back, {0}!", "resource 'Welcome'"),
        ("Total: {0,10:N2} <b>now</b>", "resource 'Total'"),  # CDATA is read as text
        ("A typed string", "resource 'Typed'"),
        ("OK", "resource 'button1.Text'"),
    ]
    assert doc.blocks[1].provenance.literals == ["{0,10:N2}"]
    assert doc.notices == [
        "Some parts of this file couldn't be read, so they aren't translated: "
        "1 resource with markup."
    ]


def test_a_resx_file_in_utf16_is_read(tmp_path):
    text = RESX.replace('encoding="utf-8"', 'encoding="utf-16"')
    for data in (text.encode("utf-16"), text.encode("utf-16-le"), text.encode("utf-16-be")):
        doc = registry.ingest_file(_write(tmp_path, "U.resx", data))
        assert [b.text for b in doc.blocks][:1] == ["Welcome back, {0}!"]


SECRET = "TOP-SECRET-LINE"


@pytest.mark.parametrize(
    "prolog",
    [
        # XXE: an external entity reading a local file
        '<!DOCTYPE root [<!ENTITY x SYSTEM "file://{secret}">]>',
        # billion laughs, expanded in an attribute
        '<!DOCTYPE root [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">'
        '<!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;">]>',
        # an external DTD over the network
        '<!DOCTYPE root SYSTEM "http://198.51.100.1/evil.dtd">',
        '<!doctype root PUBLIC "-//x//EN" "http://198.51.100.1/x.dtd">',
    ],
)
def test_dtds_and_entities_are_refused(tmp_path, prolog, monkeypatch):
    secret = _write(tmp_path, "secret.txt", SECRET)

    def no_network(*args, **kwargs):  # pragma: no cover - the test fails if it is called
        raise AssertionError("the network was used")

    monkeypatch.setattr("socket.socket.connect", no_network)
    head = '<?xml version="1.0" encoding="utf-8"?>\n' + prolog.format(secret=secret) + "\n"
    body = '<root><data name="A" note="&c;"><value>Hi &x; there</value></data></root>'
    with pytest.raises(IngestError, match="document type or entity declaration"):
        registry.ingest_file(_write(tmp_path, "evil.resx", head + body))


def test_a_declaration_the_text_scan_misses_is_refused_after_parsing(tmp_path, monkeypatch):
    """The tree is checked again: a DOCTYPE never reaches the reader."""
    monkeypatch.setattr(resx, "_DECLARATION", type("Never", (), {"search": lambda *_: None}))
    path = tmp_path / "secret.txt"
    path.write_text(SECRET)
    data = (
        f'<?xml version="1.0"?>\n<!DOCTYPE root [<!ENTITY x SYSTEM "file://{path}">]>\n'
        '<root><data name="A"><value>Hi &x;</value></data></root>'
    )
    with pytest.raises(IngestError, match="document type or entity declaration"):
        registry.ingest_file(_write(tmp_path, "evil.resx", data))


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"<root><data name='a'><value>x</value></root>", "not a readable RESX file"),
        (b"<resources><string>Hi</string></resources>", "top element is <resources>"),
        (b"<root>caf\xe9</root>", r"not valid UTF-8 or UTF-16 \(byte 9\)"),
        (codecs.BOM_UTF16_LE + b"<\x00\x00\xd8", r"not valid UTF-8 or UTF-16 \(byte 4\)"),
    ],
)
def test_unreadable_resx_is_refused_in_plain_words(tmp_path, data, message):
    with pytest.raises(IngestError, match=message):
        registry.ingest_file(_write(tmp_path, "bad.resx", data))


@pytest.mark.parametrize(
    ("declaration", "data"),
    [
        ("ISO-8859-1", "café"),  # valid UTF-8 bytes, which an XML reader would read as Latin-1
        ("windows-1252", "plain"),
        ("UTF-7", "caf+AOk-"),  # what a text scan reads is not what the XML reader reads
    ],
)
def test_a_resx_file_declared_in_another_encoding_is_refused(tmp_path, declaration, data):
    """The download is written as UTF-8 or UTF-16: a file that says it is in another encoding
    would be read and written in two different ones."""
    text = f'<?xml version="1.0" encoding="{declaration}"?><root><data name="A"><value>{data}'
    with pytest.raises(IngestError, match=rf"saved as {declaration}; re-save it as UTF-8"):
        registry.ingest_file(_write(tmp_path, "L.resx", text + "</value></data></root>"))

import io
import json
import zipfile

import docx
import yaml
from coglossa.config import load_config
from coglossa.testing.fake_openai import FakeOpenAIServer
from coglossa.testing.fake_scorer import FakeScorerServer
from coglossa.testing.pdf import make_pdf
from coglossa.testing.pictures import GREEN, solid
from coglossa.worker.app import run_worker
from docx.enum.section import WD_ORIENT
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls
from openpyxl import Workbook, load_workbook
from pptx import Presentation
from pptx.util import Inches

from coglossa_api.app import create_app
from coglossa_api.headers import EXPORT_CSP
from coglossa_api.routes.exports import (
    DOCX,
    EPUB,
    ODP,
    ODS,
    ODT,
    PPTX,
    RESX,
    SRT,
    VTT,
    XLIFF,
    XLSX,
    content_disposition,
)
from tests.conftest import serve

STORY = "\n\n".join(
    [
        "Le chat dort près de la fenêtre. Il pleut sur la ville.",
        "Marie ouvre la porte. Le chat se réveille et la regarde.",
    ]
)


def _config(tmp_path, llm, scorer):
    return {
        "backends": {"local": {"base_url": llm.base_url, "max_concurrency": 2}},
        "models": {
            "m1": {"backend": "local", "name": "fake-model", "context_window": 32768},
            "m2": {"backend": "local", "name": "fake-model", "context_window": 32768},
        },
        "roles": {
            "literal_translator": {"model": "m1"},
            "contextual_translator": {"model": "m1"},
            "reviewer": {"model": "m1"},
            "profiler_guide": {"model": "m1"},
            "judge": {"model": "m2"},
            "roundtrip": {"model": "m2"},
        },
        "scorer": {"url": scorer.base_url},
        "storage": {"path": str(tmp_path / "files")},
        "api": {"progress_poll_s": 0.02},
        "profiles": {"sweep": {"short": True}},  # the story is short; re-running needs the sweep
    }


async def test_upload_review_and_export_over_http(db, tmp_path, monkeypatch, pg_url):
    monkeypatch.setenv("COGLOSSA_DATABASE_URL", pg_url)
    with FakeOpenAIServer() as llm, FakeScorerServer() as scorer:
        path = tmp_path / "coglossa.yaml"
        path.write_text(yaml.safe_dump(_config(tmp_path, llm, scorer)), encoding="utf-8")
        cfg, _ = load_config(path)
        async with serve(create_app(cfg, path)) as client:
            project = (
                await client.post(
                    "/api/projects",
                    json={"name": "novel", "target_lang": "en", "source_lang": "fr"},
                )
            ).json()
            uploaded = await client.post(
                f"/api/projects/{project['id']}/runs",
                files={"file": ("histoire.txt", STORY.encode(), "text/plain")},
            )
            assert uploaded.status_code == 202, uploaded.text
            run_id = uploaded.json()["id"]
            scanned = await client.post(
                f"/api/projects/{project['id']}/runs",
                files={"file": ("scan.pdf", make_pdf([["Du texte."], "image"]), "application/pdf")},
            )
            assert scanned.status_code == 202

            await run_worker(cfg, burst=True, install_signal_handlers=False)

            detail = (await client.get(f"/api/runs/{run_id}")).json()
            assert detail["run"]["state"] == "complete", detail
            assert detail["report_available"] and detail["stats"]["spans"] >= 2
            events = await client.get(f"/api/runs/{run_id}/events")
            assert '"state":"complete"' in events.text

            failed = (await client.get(f"/api/runs/{scanned.json()['id']}")).json()
            assert failed["run"]["state"] == "failed"
            assert "needs OCR (needs_ocr): page(s) 2" in failed["run"]["error"]

            spans = (await client.get(f"/api/runs/{run_id}/spans")).json()["spans"]
            first = spans[0]
            span_url = f"/api/runs/{run_id}/spans/{first['id']}"
            edited = await client.post(f"{span_url}/edit", json={"text": "Edited by a reviewer."})
            assert edited.status_code == 200
            assert edited.json()["revisions"][0]["after"] == first["text"]  # history kept
            accepted = await client.post(f"/api/runs/{run_id}/spans/{spans[-1]['id']}/accept")
            assert accepted.status_code == 200

            page = await client.get(f"/api/runs/{run_id}/exports/html")
            assert "Edited by a reviewer." in page.text
            clean = await client.get(f"/api/runs/{run_id}/exports/docx")
            text = "\n".join(p.text for p in docx.Document(io.BytesIO(clean.content)).paragraphs)
            assert "Edited by a reviewer." in text
            report = (await client.get(f"/api/runs/{run_id}/report")).json()
            assert report["spans"][0]["text"] == "Edited by a reviewer."
            assert any(r["source"] == "user" for r in report["revisions"])

            guide = (await client.get(f"/api/projects/{project['id']}/guide")).json()
            locked = {
                **guide["guide"],
                "glossary": [
                    *guide["guide"]["glossary"],
                    {"term": "chat", "rendering": "cat", "locked": True},
                ],
            }
            saved = await client.put(
                f"/api/projects/{project['id']}/guide",
                json={"guide": locked, "base_version": guide["info"]["version"]},
            )
            assert saved.status_code == 200
            swept = await client.post(f"/api/runs/{run_id}/sweep")
            assert swept.status_code == 202, swept.text
            await run_worker(cfg, burst=True, install_signal_handlers=False)
            after = (await client.get(f"/api/runs/{run_id}")).json()
            assert after["run"]["state"] in ("complete", "complete_with_errors")
            assert after["guide_version"] == saved.json()["info"]["version"]
    assert llm.requests and all(r["model"] == "fake-model" for r in llm.requests)


def _deck() -> bytes:
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "Le marché du livre"
    slide.placeholders[1].text = "Les ventes augmentent chaque année."
    table = slide.shapes.add_table(1, 2, Inches(1), Inches(5), Inches(4), Inches(1)).table
    table.cell(0, 0).text = "Le prix baisse."
    slide.notes_slide.notes_text_frame.text = "Le chat dort sur la table."
    out = io.BytesIO()
    prs.save(out)
    return out.getvalue()


def _workbook() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Ventes"
    ws["A1"] = "Le chat dort près de la fenêtre."
    ws["B1"] = 42
    ws["C1"] = "=B1*2"
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


async def test_powerpoint_and_excel_files_come_back_translated(db, tmp_path, monkeypatch, pg_url):
    """CGL-110: a deck and a workbook are uploaded, translated and downloaded in their own
    format; a run of another format cannot be downloaded as one."""
    monkeypatch.setenv("COGLOSSA_DATABASE_URL", pg_url)
    with FakeOpenAIServer() as llm, FakeScorerServer() as scorer:
        path = tmp_path / "coglossa.yaml"
        path.write_text(yaml.safe_dump(_config(tmp_path, llm, scorer)), encoding="utf-8")
        cfg, _ = load_config(path)
        async with serve(create_app(cfg, path)) as client:
            project = (
                await client.post(
                    "/api/projects",
                    json={"name": "office", "target_lang": "en", "source_lang": "fr"},
                )
            ).json()
            runs = {}
            for name, data in (
                ("Rapport.pptx", _deck()),
                ("Ventes.xlsx", _workbook()),
                ("histoire.txt", STORY.encode()),
            ):
                uploaded = await client.post(
                    f"/api/projects/{project['id']}/runs", files={"file": (name, data)}
                )
                assert uploaded.status_code == 202, uploaded.text
                runs[name] = uploaded.json()["id"]
            await run_worker(cfg, burst=True, install_signal_handlers=False)

            deck_run = runs["Rapport.pptx"]
            spans = (await client.get(f"/api/runs/{deck_run}/spans")).json()["spans"]
            assert len(spans) == 4
            got = await client.get(f"/api/runs/{deck_run}/exports/pptx")
            assert got.status_code == 200, got.text
            assert got.headers["content-type"] == PPTX
            assert got.headers["content-disposition"] == content_disposition("Rapport.en.pptx")
            slide = Presentation(io.BytesIO(got.content)).slides[0]
            texts = [slide.shapes.title.text, slide.placeholders[1].text]
            table = next(s for s in slide.shapes if s.has_table).table
            texts += [table.cell(0, 0).text, slide.notes_slide.notes_text_frame.text]
            assert texts == [s["text"] for s in spans]
            assert table.cell(0, 1).text == ""

            book_run = runs["Ventes.xlsx"]
            spans = (await client.get(f"/api/runs/{book_run}/spans")).json()["spans"]
            got = await client.get(f"/api/runs/{book_run}/exports/xlsx")
            assert got.status_code == 200, got.text
            assert got.headers["content-type"] == XLSX
            assert got.headers["content-disposition"] == content_disposition("Ventes.en.xlsx")
            ws = load_workbook(io.BytesIO(got.content))["Ventes"]
            assert [ws["A1"].value, ws["B1"].value, ws["C1"].value] == [
                spans[0]["text"],
                42,
                "=B1*2",
            ]

            refused = await client.get(f"/api/runs/{runs['histoire.txt']}/exports/xlsx")
            assert refused.status_code == 422
            assert refused.json()["detail"] == (
                "only a translation of an Excel file can be downloaded as one"
            )
            refused = await client.get(f"/api/runs/{deck_run}/exports/xlsx")
            assert refused.status_code == 422


SUBTITLES = {
    "Film.srt": (
        "1\r\n00:00:01,000 --> 00:00:04,000\r\n<i>Le chat dort</i>\r\nsur la table.\r\n\r\n"
        "2\r\n00:00:05,000 --> 00:00:06,500\r\nIl pleut.\r\n"
    ),
    "Film.vtt": (
        "WEBVTT\n\nNOTE pas traduit\n\n00:01.000 --> 00:04.000 align:start\n"
        "<v Anne>Le chat dort &amp; rêve.</v>\n"
    ),
}


async def test_subtitle_files_come_back_with_the_same_cues(db, tmp_path, monkeypatch, pg_url):
    """CGL-131: an SRT and a WebVTT file are uploaded, translated and downloaded with the same
    cues, numbers and times; a run of another format cannot be downloaded as one."""
    monkeypatch.setenv("COGLOSSA_DATABASE_URL", pg_url)
    with FakeOpenAIServer() as llm, FakeScorerServer() as scorer:
        path = tmp_path / "coglossa.yaml"
        path.write_text(yaml.safe_dump(_config(tmp_path, llm, scorer)), encoding="utf-8")
        cfg, _ = load_config(path)
        async with serve(create_app(cfg, path)) as client:
            project = (
                await client.post(
                    "/api/projects",
                    json={"name": "films", "target_lang": "en", "source_lang": "fr"},
                )
            ).json()
            runs = {}
            for name, text in SUBTITLES.items():
                uploaded = await client.post(
                    f"/api/projects/{project['id']}/runs",
                    files={"file": (name, text.encode("utf-8"))},
                )
                assert uploaded.status_code == 202, uploaded.text
                runs[name] = uploaded.json()["id"]
            await run_worker(cfg, burst=True, install_signal_handlers=False)

            got = await client.get(f"/api/runs/{runs['Film.srt']}/exports/srt")
            assert got.status_code == 200, got.text
            assert got.headers["content-type"] == SRT
            assert got.headers["content-disposition"] == content_disposition("Film.en.srt")
            spans = (await client.get(f"/api/runs/{runs['Film.srt']}/spans")).json()["spans"]
            assert len(spans) == 2
            lines = got.content.decode("utf-8").split("\r\n")
            assert lines[:2] == ["1", "00:00:01,000 --> 00:00:04,000"]
            assert lines[4:7] == ["", "2", "00:00:05,000 --> 00:00:06,500"]
            assert lines[7] == spans[1]["text"]

            got = await client.get(f"/api/runs/{runs['Film.vtt']}/exports/vtt")
            assert got.status_code == 200, got.text
            assert got.headers["content-type"].startswith(VTT)
            text = got.content.decode("utf-8")
            assert text.startswith(
                "WEBVTT\n\nNOTE pas traduit\n\n00:01.000 --> 00:04.000 align:start\n"
            )
            assert text.endswith("&amp; rêve.</v>\n") and "<v Anne>" in text

            refused = await client.get(f"/api/runs/{runs['Film.srt']}/exports/vtt")
            assert refused.status_code == 422
            assert refused.json()["detail"] == (
                "only a translation of a WebVTT subtitle file can be downloaded as one"
            )


STRING_FILES = {
    "fr.json": '{\n  "titre": "Le chat dort.",\n  "n": 3,\n  "liste": ["Il pleut {0}."]\n}\n',
    "Strings.resx": (
        '<?xml version="1.0" encoding="utf-8"?>\n<root>\n'
        '  <data name="Chat" xml:space="preserve"><value>Le chat dort.</value>'
        "<comment>pas traduit</comment></data>\n"
        '  <data name="Taille" type="System.Drawing.Size, System.Drawing"><value>10, 20</value>'
        "</data>\n</root>\n"
    ),
}


async def test_app_text_files_come_back_with_their_strings_translated(
    db, tmp_path, monkeypatch, pg_url
):
    """CGL-163: a JSON and a RESX file are uploaded, translated and downloaded in their own
    format with only their strings changed; `json` is still the report."""
    monkeypatch.setenv("COGLOSSA_DATABASE_URL", pg_url)
    with FakeOpenAIServer() as llm, FakeScorerServer() as scorer:
        path = tmp_path / "coglossa.yaml"
        path.write_text(yaml.safe_dump(_config(tmp_path, llm, scorer)), encoding="utf-8")
        cfg, _ = load_config(path)
        async with serve(create_app(cfg, path)) as client:
            project = (
                await client.post(
                    "/api/projects",
                    json={"name": "app", "target_lang": "en", "source_lang": "fr"},
                )
            ).json()
            runs = {}
            for name, text in STRING_FILES.items():
                uploaded = await client.post(
                    f"/api/projects/{project['id']}/runs",
                    files={"file": (name, text.encode("utf-8"))},
                )
                assert uploaded.status_code == 202, uploaded.text
                runs[name] = uploaded.json()["id"]
            await run_worker(cfg, burst=True, install_signal_handlers=False)

            json_run = runs["fr.json"]
            spans = (await client.get(f"/api/runs/{json_run}/spans")).json()["spans"]
            got = await client.get(f"/api/runs/{json_run}/exports/json-file")
            assert got.status_code == 200, got.text
            assert got.headers["content-type"] == "application/json"
            assert got.headers["content-disposition"] == content_disposition("fr.en.json")
            assert json.loads(got.content) == {
                "titre": spans[0]["text"],
                "n": 3,
                "liste": [spans[1]["text"]],
            }
            report = await client.get(f"/api/runs/{json_run}/exports/json")
            assert report.headers["content-disposition"] == content_disposition("fr.en.report.json")

            resx_run = runs["Strings.resx"]
            spans = (await client.get(f"/api/runs/{resx_run}/spans")).json()["spans"]
            got = await client.get(f"/api/runs/{resx_run}/exports/resx")
            assert got.status_code == 200, got.text
            assert got.headers["content-type"] == RESX
            assert got.headers["content-disposition"] == content_disposition("Strings.en.resx")
            text = got.content.decode("utf-8")
            assert f"<value>{spans[0]['text']}</value><comment>pas traduit</comment>" in text
            assert "<value>10, 20</value>" in text

            refused = await client.get(f"/api/runs/{json_run}/exports/resx")
            assert refused.status_code == 422
            assert refused.json()["detail"] == (
                "only a translation of a RESX file can be downloaded as one"
            )


XLF = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2">\n'
    '<file original="a.docx" source-language="fr" target-language="en" datatype="plain">'
    "<body>\n"
    '<trans-unit id="1"><source>Le chat <g id="1">dort</g>.</source></trans-unit>\n'
    '<trans-unit id="2"><source>Il pleut.</source><target>It rains.</target></trans-unit>\n'
    "</body></file></xliff>\n"
)


async def test_a_translation_tool_s_xliff_comes_back_filled_in(db, tmp_path, monkeypatch, pg_url):
    """CGL-195: a CAT tool's XLIFF uploads as a document and downloads as the same file with
    its targets filled in (the translation it held left as it was, CGL-203); Coglossa's own
    XLIFF (CGL-90) is still its own download, and is refused as an upload."""
    monkeypatch.setenv("COGLOSSA_DATABASE_URL", pg_url)
    with FakeOpenAIServer() as llm, FakeScorerServer() as scorer:
        path = tmp_path / "coglossa.yaml"
        path.write_text(yaml.safe_dump(_config(tmp_path, llm, scorer)), encoding="utf-8")
        cfg, _ = load_config(path)
        async with serve(create_app(cfg, path)) as client:
            project = (
                await client.post("/api/projects", json={"name": "cat", "target_lang": "en"})
            ).json()
            uploaded = await client.post(
                f"/api/projects/{project['id']}/runs",
                files={"file": ("job.xlf", XLF.encode("utf-8"))},
            )
            assert uploaded.status_code == 202, uploaded.text
            run_id = uploaded.json()["id"]
            await run_worker(cfg, burst=True, install_signal_handlers=False)
            spans = (await client.get(f"/api/runs/{run_id}/spans")).json()["spans"]
            # CGL-203: the file's own translation is checked, and left as it was in the download
            assert [(s["text"], s["kept"]) for s in spans][1] == ("It rains.", None)

            got = await client.get(f"/api/runs/{run_id}/exports/xliff-file")
            assert got.status_code == 200, got.text
            assert got.headers["content-type"] == XLIFF
            assert got.headers["content-disposition"] == content_disposition(
                "job.en.translated.xlf"
            )
            text = got.content.decode("utf-8")
            target = spans[0]["text"].replace("⟦1⟧", '<g id="1">').replace("⟦/1⟧", "</g>")
            assert text == XLF.replace(
                "</source></trans-unit>", f"</source><target>{target}</target></trans-unit>", 1
            )

            own = await client.get(f"/api/runs/{run_id}/exports/xliff")
            assert own.status_code == 200
            assert own.headers["content-disposition"] == content_disposition("job.en.xlf")
            again = await client.post(
                f"/api/projects/{project['id']}/runs",
                files={"file": ("again.xlf", own.content)},
            )
            assert again.status_code == 422
            assert "Bring back edits" in again.json()["detail"]

            other = await client.post(
                f"/api/projects/{project['id']}/runs",
                data={"target_lang": "de"},
                files={"file": ("job.xlf", XLF.encode("utf-8"))},
            )
            assert other.status_code == 422
            assert "into en, not de" in other.json()["detail"]


_ODF_NS = (
    'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
    'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
    'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
    'xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0"'
)
_ODF = {  # format: (media type, office:body's element, its content)
    "odt": (ODT, "text", "<text:p>Le chat dort près de la fenêtre.</text:p>"),
    "ods": (
        ODS,
        "spreadsheet",
        '<table:table table:name="Ventes"><table:table-row><table:table-cell '
        'office:value-type="string"><text:p>Le chat dort.</text:p></table:table-cell>'
        '<table:table-cell office:value-type="float" office:value="42"><text:p>42</text:p>'
        "</table:table-cell></table:table-row></table:table>",
    ),
    "odp": (
        ODP,
        "presentation",
        "<draw:page><draw:frame><draw:text-box><text:p>Les ventes augmentent.</text:p>"
        "</draw:text-box></draw:frame></draw:page>",
    ),
}


def _odf(fmt: str) -> bytes:
    media, kind, body = _ODF[fmt]
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(zipfile.ZipInfo("mimetype"), media, zipfile.ZIP_STORED)
        z.writestr(
            "content.xml",
            f'<?xml version="1.0" encoding="UTF-8"?><office:document-content {_ODF_NS}>'
            f"<office:body><office:{kind}>{body}</office:{kind}></office:body>"
            "</office:document-content>",
        )
    return out.getvalue()


async def test_opendocument_files_come_back_translated(db, tmp_path, monkeypatch, pg_url):
    """CGL-146: an .odt, an .ods and an .odp are uploaded, translated and downloaded in their
    own format; a run of another format cannot be downloaded as one."""
    monkeypatch.setenv("COGLOSSA_DATABASE_URL", pg_url)
    with FakeOpenAIServer() as llm, FakeScorerServer() as scorer:
        path = tmp_path / "coglossa.yaml"
        path.write_text(yaml.safe_dump(_config(tmp_path, llm, scorer)), encoding="utf-8")
        cfg, _ = load_config(path)
        async with serve(create_app(cfg, path)) as client:
            project = (
                await client.post(
                    "/api/projects",
                    json={"name": "libre", "target_lang": "en", "source_lang": "fr"},
                )
            ).json()
            runs = {}
            for fmt in _ODF:
                uploaded = await client.post(
                    f"/api/projects/{project['id']}/runs",
                    files={"file": (f"Rapport.{fmt}", _odf(fmt))},
                )
                assert uploaded.status_code == 202, uploaded.text
                runs[fmt] = uploaded.json()["id"]
            await run_worker(cfg, burst=True, install_signal_handlers=False)

            for fmt, (media, _, _) in _ODF.items():
                spans = (await client.get(f"/api/runs/{runs[fmt]}/spans")).json()["spans"]
                assert len(spans) == 1
                got = await client.get(f"/api/runs/{runs[fmt]}/exports/{fmt}")
                assert got.status_code == 200, got.text
                assert got.headers["content-type"] == media
                assert got.headers["content-disposition"] == content_disposition(
                    f"Rapport.en.{fmt}"
                )
                with zipfile.ZipFile(io.BytesIO(got.content)) as z:
                    assert z.namelist()[0] == "mimetype"
                    content = z.read("content.xml").decode("utf-8")
                assert spans[0]["text"] in content
                if fmt == "ods":
                    assert 'office:value="42"><text:p>42</text:p>' in content

            refused = await client.get(f"/api/runs/{runs['odt']}/exports/ods")
            assert refused.status_code == 422
            assert refused.json()["detail"] == (
                "only a translation of an OpenDocument spreadsheet file can be downloaded as one"
            )


def _word_file() -> bytes:
    """A Word file with a header, a picture, a paragraph with a page number, a link and two
    sections, the second one turned on its side."""
    d = docx.Document()
    d.sections[0].header.paragraphs[0].text = "Note interne."
    d.add_paragraph("Le chat dort près de la fenêtre.", style="List Number")
    d.add_picture(io.BytesIO(solid(GREEN)))
    page = d.add_paragraph("Voir la page ")
    page._p.append(
        parse_xml(
            f'<w:fldSimple {nsdecls("w")} w:instr=" PAGE "><w:r><w:t>7</w:t></w:r></w:fldSimple>'
        )
    )
    section = d.add_section()
    section.orientation = WD_ORIENT.LANDSCAPE
    section.page_width, section.page_height = section.page_height, section.page_width
    d.add_paragraph("Il pleut encore ce matin.")
    out = io.BytesIO()
    d.save(out)
    return out.getvalue()


async def test_a_word_file_comes_back_as_the_same_file(db, tmp_path, monkeypatch, pg_url):
    """CGL-240: a .docx is uploaded, translated and downloaded as the same file, its pictures,
    sections and styles as they were; the run page names the paragraph that keeps its original
    words there, and a run of another format has no such download."""
    monkeypatch.setenv("COGLOSSA_DATABASE_URL", pg_url)
    original = _word_file()
    with FakeOpenAIServer() as llm, FakeScorerServer() as scorer:
        path = tmp_path / "coglossa.yaml"
        path.write_text(yaml.safe_dump(_config(tmp_path, llm, scorer)), encoding="utf-8")
        cfg, _ = load_config(path)
        async with serve(create_app(cfg, path)) as client:
            project = (
                await client.post(
                    "/api/projects",
                    json={"name": "word", "target_lang": "en", "source_lang": "fr"},
                )
            ).json()
            runs = {}
            for name, content in (("Rapport.docx", original), ("notes.txt", b"Le chat dort.")):
                uploaded = await client.post(
                    f"/api/projects/{project['id']}/runs", files={"file": (name, content)}
                )
                assert uploaded.status_code == 202, uploaded.text
                runs[name] = uploaded.json()["id"]
            await run_worker(cfg, burst=True, install_signal_handlers=False)

            got = await client.get(f"/api/runs/{runs['Rapport.docx']}/exports/docx-file")
            assert got.status_code == 200, got.text
            assert got.headers["content-type"] == DOCX
            assert got.headers["content-disposition"] == content_disposition(
                "Rapport.en.translated.docx"
            )
            detail = (await client.get(f"/api/runs/{runs['Rapport.docx']}")).json()
            [kept] = [n for n in detail["notices"] if n["code"] == "kept_in_word_file"]
            assert kept["explanation"].startswith("In the Same file (Word) download, ")
            assert "Voir la page 7" in kept["explanation"]

            refused = await client.get(f"/api/runs/{runs['notes.txt']}/exports/docx-file")
            assert refused.status_code == 422
            assert refused.json()["detail"] == (
                "only a translation of a Word file can be downloaded as one"
            )
    before, after = docx.Document(io.BytesIO(original)), docx.Document(io.BytesIO(got.content))
    texts = [p.text for p in after.paragraphs if p.text]
    assert texts == [
        "[en] Le chat dort près de la fenêtre.",
        "Voir la page ",  # and its page number, a field
        "[en] Il pleut encore ce matin.",
    ]
    [page] = [p._p.xml for p in after.paragraphs if p.text == "Voir la page "]
    assert page in [p._p.xml for p in before.paragraphs]
    assert after.sections[0].header.paragraphs[0].text == "[en] Note interne."
    assert after.paragraphs[0].style.name == "List Number"
    assert [(s.orientation, s.page_width) for s in after.sections] == [
        (s.orientation, s.page_width) for s in before.sections
    ]
    [picture] = after.inline_shapes
    assert picture.width == before.inline_shapes[0].width
    with zipfile.ZipFile(io.BytesIO(original)) as a, zipfile.ZipFile(io.BytesIO(got.content)) as b:
        assert a.namelist() == b.namelist()
        for name in ("word/media/image1.png", "word/styles.xml", "word/numbering.xml"):
            assert a.read(name) == b.read(name)


MARKDOWN_PAGE = """---
title: Le guide
lang: fr
---

# Le chat **noir**

Voir [nos prix](prix.html), dit le chat.

* Un chat
* Un chien

```sh
echo "Le chat"
```

<p>Il dort.</p>
"""


async def test_a_markdown_file_comes_back_as_the_same_file(db, tmp_path, monkeypatch, pg_url):
    """CGL-280: a .markdown is uploaded, translated and downloaded as the same file, only its text
    and language changed; the run page names what keeps its original words there, and a run of
    another format has no such download."""
    monkeypatch.setenv("COGLOSSA_DATABASE_URL", pg_url)
    with FakeOpenAIServer() as llm, FakeScorerServer() as scorer:
        path = tmp_path / "coglossa.yaml"
        path.write_text(yaml.safe_dump(_config(tmp_path, llm, scorer)), encoding="utf-8")
        cfg, _ = load_config(path)
        async with serve(create_app(cfg, path)) as client:
            project = (
                await client.post(
                    "/api/projects",
                    json={"name": "docs", "target_lang": "en", "source_lang": "fr"},
                )
            ).json()
            runs = {}
            files = (("Guide.markdown", MARKDOWN_PAGE.encode()), ("notes.txt", b"Le chat."))
            for name, content in files:
                uploaded = await client.post(
                    f"/api/projects/{project['id']}/runs", files={"file": (name, content)}
                )
                assert uploaded.status_code == 202, uploaded.text
                runs[name] = uploaded.json()["id"]
            await run_worker(cfg, burst=True, install_signal_handlers=False)

            got = await client.get(f"/api/runs/{runs['Guide.markdown']}/exports/md-file")
            assert got.status_code == 200, got.text
            assert got.headers["content-type"] == "text/markdown; charset=utf-8"
            assert got.headers["content-disposition"] == content_disposition(
                "Guide.en.translated.markdown"
            )
            detail = (await client.get(f"/api/runs/{runs['Guide.markdown']}")).json()
            report = (await client.get(f"/api/runs/{runs['Guide.markdown']}/report")).json()
            for notices in (detail["notices"], report["notices"]):
                [kept] = [n for n in notices if n["code"] == "kept_in_same_file"]
                assert kept["explanation"].startswith(
                    "In the Same file (Markdown) download, 2 paragraphs keep their original words: "
                    '"--- title: Le guide lang: fr ---"; "<p>Il dort.</p>". Each holds the settings'
                )

            refused = await client.get(f"/api/runs/{runs['notes.txt']}/exports/md-file")
            assert refused.status_code == 422
            assert refused.json()["detail"] == (
                "only a translation of a Markdown file can be downloaded as one"
            )
    expected = MARKDOWN_PAGE.replace("lang: fr", "lang: en").replace("# Le", "# [en] Le")
    expected = expected.replace("Voir", "[en] Voir").replace("* Un", "* [en] Un")
    assert got.text == expected


WEB_PAGE = """<!DOCTYPE html>
<html lang="fr" class=site><head><meta charset="utf-8"><title>Accueil</title>
<script>track("a < b")</script></head>
<body><h1 id=top>Le chat <b class="k">noir</b></h1>
<p>Voir <a href="prix.html">nos prix</a> ici.</p>
<p>Il <q>dort</q> ici.</p></body></html>
"""


async def test_a_web_page_comes_back_as_the_same_file(db, tmp_path, monkeypatch, pg_url):
    """CGL-270: an .htm is uploaded, translated and downloaded as the same file, only its text
    and language changed; the run page names the paragraph that keeps its original words there,
    and a run of another format has no such download."""
    monkeypatch.setenv("COGLOSSA_DATABASE_URL", pg_url)
    with FakeOpenAIServer() as llm, FakeScorerServer() as scorer:
        path = tmp_path / "coglossa.yaml"
        path.write_text(yaml.safe_dump(_config(tmp_path, llm, scorer)), encoding="utf-8")
        cfg, _ = load_config(path)
        async with serve(create_app(cfg, path)) as client:
            project = (
                await client.post(
                    "/api/projects",
                    json={"name": "web", "target_lang": "en", "source_lang": "fr"},
                )
            ).json()
            runs = {}
            for name, content in (("Accueil.htm", WEB_PAGE.encode()), ("notes.txt", b"Le chat.")):
                uploaded = await client.post(
                    f"/api/projects/{project['id']}/runs", files={"file": (name, content)}
                )
                assert uploaded.status_code == 202, uploaded.text
                runs[name] = uploaded.json()["id"]
            await run_worker(cfg, burst=True, install_signal_handlers=False)

            got = await client.get(f"/api/runs/{runs['Accueil.htm']}/exports/html-file")
            assert got.status_code == 200, got.text
            assert got.headers["content-type"] == "text/html"
            assert got.headers["content-security-policy"] == EXPORT_CSP
            assert got.headers["content-disposition"] == content_disposition(
                "Accueil.en.translated.htm"
            )
            detail = (await client.get(f"/api/runs/{runs['Accueil.htm']}")).json()
            [kept] = [n for n in detail["notices"] if n["code"] == "kept_in_same_file"]
            assert kept["explanation"].startswith(
                "In the Same file (web page) download, 1 paragraph keeps its original words: "
                '"Il dort ici.". It holds something'
            )

            refused = await client.get(f"/api/runs/{runs['notes.txt']}/exports/html-file")
            assert refused.status_code == 422
            assert refused.json()["detail"] == (
                "only a translation of an HTML file can be downloaded as one"
            )
    expected = WEB_PAGE.replace('lang="fr"', 'lang="en"').replace("Le chat", "[en] Le chat")
    assert got.text == expected.replace("Voir", "[en] Voir")  # with its link (CGL-282)


def _book(chapters: dict[str, str], language: str) -> bytes:
    items = "".join(
        f'<item id="{n}" href="{n}.xhtml" media-type="application/xhtml+xml"/>' for n in chapters
    )
    refs = "".join(f'<itemref idref="{n}"/>' for n in chapters)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr(
            "META-INF/container.xml",
            '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
            '<rootfile full-path="book.opf"/></rootfiles></container>',
        )
        z.writestr(
            "book.opf",
            '<package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Le livre</dc:title>'
            f"<dc:language>{language}</dc:language></metadata><manifest>{items}</manifest>"
            f"<spine>{refs}</spine></package>",
        )
        for name, body in chapters.items():
            z.writestr(
                f"{name}.xhtml",
                f'<html xmlns="http://www.w3.org/1999/xhtml" lang="{language}" '
                f'xml:lang="{language}"><head><title>T</title></head><body>{body}</body></html>',
            )
    return out.getvalue()


async def test_a_book_comes_back_as_the_same_file(db, tmp_path, monkeypatch, pg_url):
    """CGL-281: an .epub is uploaded, translated and downloaded as the same book, only the text of
    its chapters and its language changed; the run page names what keeps its original words there,
    and a run of another format has no such download."""
    monkeypatch.setenv("COGLOSSA_DATABASE_URL", pg_url)
    link, kept = '<p>{}Voir <a href="un.xhtml">la page</a> ici.</p>', "<p>Il <q>dort</q> ici.</p>"
    book = _book({"un": "<h1>Le chat <b>noir</b></h1>", "deux": link.format("") + kept}, "fr")
    with FakeOpenAIServer() as llm, FakeScorerServer() as scorer:
        path = tmp_path / "coglossa.yaml"
        path.write_text(yaml.safe_dump(_config(tmp_path, llm, scorer)), encoding="utf-8")
        cfg, _ = load_config(path)
        async with serve(create_app(cfg, path)) as client:
            project = (
                await client.post(
                    "/api/projects",
                    json={"name": "book", "target_lang": "en", "source_lang": "fr"},
                )
            ).json()
            runs = {}
            for name, content in (("Roman.EPUB", book), ("notes.txt", b"Le chat.")):
                uploaded = await client.post(
                    f"/api/projects/{project['id']}/runs", files={"file": (name, content)}
                )
                assert uploaded.status_code == 202, uploaded.text
                runs[name] = uploaded.json()["id"]
            await run_worker(cfg, burst=True, install_signal_handlers=False)

            got = await client.get(f"/api/runs/{runs['Roman.EPUB']}/exports/epub")
            assert got.status_code == 200, got.text
            assert got.headers["content-type"] == EPUB
            assert got.headers["content-disposition"] == content_disposition("Roman.en.epub")
            detail = (await client.get(f"/api/runs/{runs['Roman.EPUB']}")).json()
            [notice] = [n for n in detail["notices"] if n["code"] == "kept_in_same_file"]
            assert notice["explanation"].startswith(
                "In the EPUB book download, 1 paragraph keeps its original words: "
                '"Il dort ici." (deux.xhtml). It holds something'
            )
            page = (await client.get(f"/api/runs/{runs['Roman.EPUB']}/exports/html")).text
            assert "In the EPUB book download, 1 paragraph keeps" in page

            refused = await client.get(f"/api/runs/{runs['notes.txt']}/exports/epub")
            assert refused.status_code == 422
            assert refused.json()["detail"] == (
                "only a translation of an EPUB file can be downloaded as one"
            )
    expected = _book(
        {"un": "<h1>[en] Le chat <b>noir</b></h1>", "deux": link.format("[en] ") + kept}, "en"
    )
    with (
        zipfile.ZipFile(io.BytesIO(got.content)) as a,
        zipfile.ZipFile(io.BytesIO(expected)) as b,
    ):
        assert a.namelist() == b.namelist()
        for name in a.namelist():
            assert a.read(name).decode() == b.read(name).decode()


async def test_check_two_files_over_http(db, tmp_path, monkeypatch, pg_url):
    """CGL-285: two Word files, the translation without one paragraph: the pairs are checked, the
    paragraph is listed, no translator or reviewer is asked, and the memory download goes back in
    through "Add past translations"."""

    def word(*paragraphs):
        document = docx.Document()
        for text in paragraphs:
            document.add_paragraph(text)
        out = io.BytesIO()
        document.save(out)
        return out.getvalue()

    # the fake scorer compares spelling, so the two sides share names
    original = [
        "Marie Dupont habite Montmartre",
        "Kowalski arrive de Varsovie",
        "Le Titanic quitte Southampton",
        "Beethoven compose Fidelio",
    ]
    translation = [
        "Marie Dupont lives in Montmartre",
        "Kowalski arrives from Varsovie",
        "Beethoven composes Fidelio",
    ]
    monkeypatch.setenv("COGLOSSA_DATABASE_URL", pg_url)
    with FakeOpenAIServer() as llm, FakeScorerServer() as scorer:
        path = tmp_path / "coglossa.yaml"
        path.write_text(yaml.safe_dump(_config(tmp_path, llm, scorer)), encoding="utf-8")
        cfg, _ = load_config(path)
        async with serve(create_app(cfg, path)) as client:
            project = (
                await client.post(
                    "/api/projects",
                    json={"name": "checks", "target_lang": "en", "source_lang": "fr"},
                )
            ).json()
            uploaded = await client.post(
                f"/api/projects/{project['id']}/checks",
                files={
                    "file": ("original.docx", word(*original), DOCX),
                    "translation": ("translation.docx", word(*translation), DOCX),
                },
            )
            assert uploaded.status_code == 202, uploaded.text
            run_id = uploaded.json()["id"]
            await run_worker(cfg, burst=True, install_signal_handlers=False)

            detail = (await client.get(f"/api/runs/{run_id}")).json()
            assert detail["run"]["state"] == "complete", detail
            counts = detail["pairing"]
            assert (counts["paired_by"], counts["pairs"], counts["below_floor"]) == (
                "meaning",
                3,
                0,
            )
            pairing = (await client.get(f"/api/runs/{run_id}/pairing")).json()
            assert pairing["missing"] == [{"side": "original", "number": 3, "text": original[2]}]
            assert pairing["added"] == []
            spans = (await client.get(f"/api/runs/{run_id}/spans")).json()["spans"]
            assert [s["text"] for s in spans] == translation
            report = (await client.get(f"/api/runs/{run_id}/exports/json")).json()
            roles = {c["role"] for c in report["llm_calls"]}
            assert {"judge", "roundtrip"} <= roles  # each pair is judged and translated back
            assert not {r for r in roles if "translator" in r or "reviewer" in r}

            memory = await client.get(f"/api/runs/{run_id}/exports/tmx")
            assert memory.status_code == 200
            added = await client.post(
                f"/api/projects/{project['id']}/memory",
                files={"file": ("original.en.tmx", memory.content, "application/x-tmx+xml")},
                data={"source_lang": "fr", "target_lang": "en"},
            )
            assert added.status_code == 200, added.text
            assert added.json()["added"] == 3

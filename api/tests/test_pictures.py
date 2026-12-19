"""CGL-160: pictures of text and scanned PDFs over HTTP, read by a fake vision endpoint; and
(CGL-241) the pictures inside a PowerPoint file."""

import io

import yaml
from coglossa.config import load_config
from coglossa.stages.ocr import READ_FROM_PICTURE
from coglossa.testing.fake_openai import FakeOpenAIServer
from coglossa.testing.fake_scorer import FakeScorerServer
from coglossa.testing.pdf import make_pdf
from coglossa.testing.pictures import (
    BLUE,
    GREEN,
    PAGE_TEXTS,
    RED,
    jpeg_scan,
    read_colour,
    solid,
)
from coglossa.testing.seed import SEED_CONFIG
from coglossa.worker.app import run_worker
from pptx import Presentation
from pptx.util import Inches

from coglossa_api.app import create_app
from tests.conftest import serve
from tests.test_integration import _config


async def test_me_says_whether_pictures_can_be_read(api, make_api):
    assert (await api.client.get("/api/me")).json()["reads_pictures"] is False
    roles = {**SEED_CONFIG["roles"], "ocr": {"model": "model-a"}}
    async with make_api(roles=roles) as with_ocr:
        assert (await with_ocr.client.get("/api/me")).json()["reads_pictures"] is True
    # CGL-196: a route's picture reader counts too
    routes = [{"target": ["ha"], "roles": {"ocr": {"model": "model-a"}}}]
    async with make_api(routes=routes) as routed:
        assert (await routed.client.get("/api/me")).json()["reads_pictures"] is True
        view = (await routed.client.get("/api/system/config")).json()
        assert view["config"]["routes"] == routes


async def test_a_picture_is_refused_in_plain_words_without_an_ocr_role(api):
    project = await api.client.post("/api/projects", json={"name": "p", "target_lang": "en"})
    response = await api.client.post(
        f"/api/projects/{project.json()['id']}/runs",
        files={"file": ("lettre.png", solid(RED), "image/png")},
    )
    assert response.status_code == 422
    assert "lettre.png is a picture, and reading text in pictures needs OCR" in response.text
    assert api.queue.jobs == []


async def test_scanned_pdfs_and_pictures_are_read_by_the_vision_model(
    db, tmp_path, monkeypatch, pg_url
):
    monkeypatch.setenv("COGLOSSA_DATABASE_URL", pg_url)
    with (
        FakeOpenAIServer(models=("fake-model", "fake-vision"), pictures=read_colour) as llm,
        FakeScorerServer() as scorer,
    ):
        data = _config(tmp_path, llm, scorer)
        data["models"]["eyes"] = {"backend": "local", "name": "fake-vision", "context_window": 8192}
        data["roles"]["ocr"] = {"model": "eyes"}
        path = tmp_path / "coglossa.yaml"
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
        cfg, _ = load_config(path)
        async with serve(create_app(cfg, path)) as client:
            project = (
                await client.post(
                    "/api/projects",
                    json={"name": "scans", "target_lang": "en", "source_lang": "fr"},
                )
            ).json()
            runs = {}
            for name, content, kind in [
                ("scan.pdf", make_pdf([["Du texte."], jpeg_scan(RED)]), "application/pdf"),
                ("page.png", solid(BLUE), "image/png"),
                ("deck.pptx", _deck(), PPTX),
            ]:
                uploaded = await client.post(
                    f"/api/projects/{project['id']}/runs", files={"file": (name, content, kind)}
                )
                assert uploaded.status_code == 202, uploaded.text
                runs[name] = uploaded.json()["id"]

            await run_worker(cfg, burst=True, install_signal_handlers=False)

            for name, run_id in runs.items():
                detail = (await client.get(f"/api/runs/{run_id}")).json()
                assert detail["run"]["state"] == "complete", (name, detail)
            report = (await client.get(f"/api/runs/{runs['scan.pdf']}/report")).json()
            picture_code = "read_from_picture"
            notes = {
                s["text"]: [f["explanation"] for f in s["flags"] if f["code"] == picture_code]
                for s in report["spans"]
            }
            assert notes[f"[en] {PAGE_TEXTS[RED]}"] == [READ_FROM_PICTURE]
            assert notes["[en] Du texte."] == []
            picture = (await client.get(f"/api/runs/{runs['page.png']}/report")).json()
            assert [s["text"] for s in picture["spans"]] == [
                f"[en] {t}" for t in PAGE_TEXTS[BLUE].split("\n\n")
            ]
            # CGL-241: the text in a slide's picture is a passage of its own, with the note
            deck = (await client.get(f"/api/runs/{runs['deck.pptx']}/report")).json()
            notes = {
                s["text"]: [f["explanation"] for f in s["flags"] if f["code"] == picture_code]
                for s in deck["spans"]
            }
            assert notes == {
                "[en] Une diapositive.": [],
                f"[en] {PAGE_TEXTS[GREEN]}": [READ_FROM_PICTURE],
            }
            kinds = {b["text"]: b["kind"] for b in deck["blocks"]}
            assert kinds[PAGE_TEXTS[GREEN]] == "picture_text"
            got = await client.get(f"/api/runs/{runs['deck.pptx']}/exports/pptx")
            assert got.status_code == 200
            shapes = list(Presentation(io.BytesIO(got.content)).slides[0].shapes)
            assert shapes[0].text_frame.text == "[en] Une diapositive."
            assert shapes[1].image.blob == solid(GREEN)  # the picture as it was
    pictures = [r for r in llm.requests if isinstance(r["messages"][0]["content"], list)]
    assert len(pictures) == 3
    assert {r["model"] for r in pictures} == {"fake-vision"}
    parts = pictures[0]["messages"][0]["content"]
    assert [p["type"] for p in parts] == ["text", "image_url"]
    assert parts[1]["image_url"]["url"].startswith("data:image/png;base64,")


PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"


def _deck() -> bytes:
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    box = (Inches(1), Inches(1), Inches(2), Inches(2))
    slide.shapes.add_textbox(*box).text_frame.text = "Une diapositive."
    slide.shapes.add_picture(io.BytesIO(solid(GREEN)), *box)
    out = io.BytesIO()
    prs.save(out)
    return out.getvalue()

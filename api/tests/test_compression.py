"""CGL-176: the web app's files and JSON answers go out gzipped when the browser asks; the
progress stream and file downloads go out exactly as before."""

import asyncio
import gzip
from pathlib import Path

import httpx
import pytest
from coglossa.testing.seed import seed_run

from coglossa_api.compression import MINIMUM_SIZE, CompressionMiddleware
from coglossa_api.headers import CSP

GZIP = {"Accept-Encoding": "gzip, br"}
BUNDLE = "const x = 1;\n" * 2000  # 26 kB of script, like the app's bundle but smaller


@pytest.fixture
def web_dir(tmp_path) -> Path:
    root = tmp_path / "dist"
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_text("<!doctype html><title>Coglossa</title>", encoding="utf-8")
    (root / "assets" / "app-1a2b.js").write_text(BUNDLE, encoding="utf-8")
    (root / "assets" / "tiny-1a2b.js").write_text("console.log(1)", encoding="utf-8")
    return root


async def _raw(client: httpx.AsyncClient, path: str, headers: dict) -> tuple[httpx.Response, bytes]:
    """The response and its body as sent, before httpx undoes any content encoding."""
    async with client.stream("GET", path, headers=headers) as response:
        return response, b"".join([chunk async for chunk in response.aiter_raw()])


async def test_a_script_asset_is_gzipped_when_asked(make_api, web_dir):
    async with make_api(api={"web_dir": str(web_dir)}) as api:
        response, raw = await _raw(api.client, "/assets/app-1a2b.js", GZIP)
        assert response.status_code == 200
        assert response.headers["content-encoding"] == "gzip"
        assert "accept-encoding" in response.headers["vary"].lower()
        assert gzip.decompress(raw).decode() == BUNDLE
        assert len(raw) < len(BUNDLE) / 10
        # the asset keeps its caching and every security header
        assert response.headers["cache-control"] == "public, max-age=31536000, immutable"
        assert response.headers["content-security-policy"] == CSP
        assert response.headers["x-content-type-options"] == "nosniff"

        plain, raw = await _raw(api.client, "/assets/app-1a2b.js", {"Accept-Encoding": "identity"})
        assert "content-encoding" not in plain.headers
        assert raw.decode() == BUNDLE

        small, raw = await _raw(api.client, "/assets/tiny-1a2b.js", GZIP)
        assert "content-encoding" not in small.headers
        assert raw == b"console.log(1)"


async def test_the_report_json_is_gzipped_when_asked(api, db):
    seeded = await seed_run(db)
    path = f"/api/runs/{seeded.run_id}/report"
    response, raw = await _raw(api.client, path, GZIP)
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.headers["content-encoding"] == "gzip"
    body = gzip.decompress(raw)
    assert len(body) > MINIMUM_SIZE
    assert int(response.headers["content-length"]) == len(raw) < len(body)
    assert response.headers["content-security-policy"] == CSP

    # a small JSON answer is not worth compressing
    health, raw = await _raw(api.client, "/api/health", GZIP)
    assert "content-encoding" not in health.headers and raw.startswith(b"{")


async def test_the_progress_stream_is_never_compressed(api, db):
    seeded = await seed_run(db)
    response, raw = await _raw(api.client, f"/api/runs/{seeded.run_id}/events", GZIP)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert "content-encoding" not in response.headers
    assert raw.startswith(b"retry: 3000\n\nevent: progress\n")
    assert response.headers["x-accel-buffering"] == "no"


async def test_downloads_are_sent_unchanged(api, db):
    seeded = await seed_run(db)
    for kind in ("json", "html"):
        path = f"/api/runs/{seeded.run_id}/exports/{kind}"
        plain, expected = await _raw(api.client, path, {"Accept-Encoding": "identity"})
        assert len(expected) > MINIMUM_SIZE, kind
        response, raw = await _raw(api.client, path, GZIP)
        assert response.headers["content-disposition"].startswith("attachment;"), kind
        assert "content-encoding" not in response.headers, kind
        assert raw == expected, kind
        assert int(response.headers["content-length"]) == len(raw), kind


async def _collect(app, accept: str = "gzip", sent: list[dict] | None = None) -> list[dict]:
    """What the middleware sends on, in order, for one request to an ASGI app."""
    sent = [] if sent is None else sent
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": [(b"accept-encoding", accept.encode())],
    }

    async def receive() -> dict:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict) -> None:
        sent.append(message)

    await CompressionMiddleware(app)(scope, receive, send)
    return sent


async def test_a_stream_starts_at_once_and_each_event_goes_out_as_sent():
    """Not buffered: the browser has the stream's headers before its first event, and every
    event as soon as the app sends it, whatever its size."""
    seen_before_first_event: list[list[str]] = []
    sent: list[dict] = []

    async def app(scope, receive, send):
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/event-stream; charset=utf-8")],
            }
        )
        await asyncio.sleep(0)
        seen_before_first_event.append([m["type"] for m in sent])
        for event in (b"retry: 3000\n\n", b"data: " + b"x" * 5000 + b"\n\n"):
            await send({"type": "http.response.body", "body": event, "more_body": True})
        await send({"type": "http.response.body", "body": b"", "more_body": False})

    await _collect(app, sent=sent)
    assert seen_before_first_event == [["http.response.start"]]
    assert all(h[0] != b"content-encoding" for h in sent[0]["headers"])
    assert [m.get("body") for m in sent[1:]] == [
        b"retry: 3000\n\n",
        b"data: " + b"x" * 5000 + b"\n\n",
        b"",
    ]


async def test_an_attachment_of_any_type_is_left_alone():
    body = b'{"a": 1}' * 1000

    async def app(scope, receive, send):
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                    (b"content-disposition", b'Attachment; filename="r.json"'),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})

    sent = await _collect(app)
    assert all(h[0] != b"content-encoding" for h in sent[0]["headers"])
    assert sent[1]["body"] == body


async def test_without_gzip_in_the_request_nothing_changes():
    body = b'{"a": 1}' * 1000
    start = {
        "type": "http.response.start",
        "status": 200,
        "headers": [(b"content-type", b"application/json")],
    }

    async def app(scope, receive, send):
        await send(start)
        await send({"type": "http.response.body", "body": body})

    sent = await _collect(app, accept="br")
    assert sent == [start, {"type": "http.response.body", "body": body}]

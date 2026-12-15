"""CGL-176: responses go out gzipped when the browser asks, so the web app's scripts and styles
and the API's JSON (a long file's report runs to megabytes) cost a third or less to transfer,
whether or not a site's proxy compresses.

Two kinds of response always go out exactly as the app sent them, headers at once and every
chunk as it comes: the progress stream (text/event-stream), which must reach the browser event
by event, and file downloads (Content-Disposition: attachment), which stay byte for byte the
file. Images, fonts, audio and archives are already compressed and are left alone too."""

from starlette.datastructures import Headers
from starlette.middleware.gzip import DEFAULT_EXCLUDED_CONTENT_TYPES, GZipResponder
from starlette.types import ASGIApp, Message, Receive, Scope, Send

MINIMUM_SIZE = 1024  # smaller answers gain too little to be worth compressing
COMPRESSLEVEL = 6  # gzip's own default: nearly level 9's size, at a fraction of its time

# Starlette's list already names text/event-stream; it is named again so that a change to
# that list can never start compressing the progress stream.
EXCLUDED_CONTENT_TYPES = tuple(sorted({*DEFAULT_EXCLUDED_CONTENT_TYPES, "text/event-stream"}))


def _sent_as_is(start: Message) -> bool:
    headers = Headers(raw=start["headers"])
    media_type = headers.get("content-type", "").partition(";")[0].strip().lower()
    disposition = headers.get("content-disposition", "").partition(";")[0].strip().lower()
    return media_type == "text/event-stream" or disposition == "attachment"


class _Responder(GZipResponder):
    """Starlette's gzip, except that a stream or a download is passed straight through. The
    stock responder holds the response's start until the first chunk of its body, which a
    quiet progress stream may not send for a while; this one sends it at once."""

    as_is = False

    async def send_with_compression(self, message: Message) -> None:
        if message["type"] == "http.response.start" and _sent_as_is(message):
            self.as_is = True
        if self.as_is:
            await self.send(message)
            return
        await super().send_with_compression(message)


class CompressionMiddleware:
    """A pure ASGI middleware, like the others here. A request that does not accept gzip
    passes through untouched."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or "gzip" not in Headers(scope=scope).get("accept-encoding", ""):
            await self.app(scope, receive, send)
            return
        responder = _Responder(
            self.app,
            MINIMUM_SIZE,
            compresslevel=COMPRESSLEVEL,
            exclude_content_types=EXCLUDED_CONTENT_TYPES,
        )
        await responder(scope, receive, send)

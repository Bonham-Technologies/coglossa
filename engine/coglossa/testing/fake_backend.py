"""In-process Backend for tests: scripted faults first, synthetic answers otherwise. A request
with a picture (CGL-160) is the task "picture", read by `pictures` (default: by the colour at
its centre, coglossa.testing.pictures.read_colour)."""

import base64
import json
from collections import defaultdict, deque
from collections.abc import Callable

from coglossa.llm.payload import has_input, parse_input
from coglossa.llm.types import ChatRequest, ChatResponse
from coglossa.testing.pictures import read_colour
from coglossa.testing.synthetic import synthetic_plain, synthetic_response

Scripted = str | BaseException


class FakeBackend:
    def __init__(
        self,
        name: str = "fake",
        models: tuple[str, ...] = ("fake-model",),
        pictures: Callable[[bytes], str] = read_colour,
    ) -> None:
        self.name = name
        self.pictures = pictures
        self._models = list(models)
        self._scripts: dict[str, deque[Scripted]] = defaultdict(deque)
        self.requests: list[ChatRequest] = []
        self.closed = False

    def script(self, task: str, *items: Scripted) -> None:
        """Queue raw replies (str) or exceptions to raise for the next calls of `task`."""
        self._scripts[task].extend(items)

    async def chat(self, request: ChatRequest) -> ChatResponse:
        self.requests.append(request)
        messages = [m.model_dump() for m in request.messages]
        images = [url for m in request.messages for url in m.images]
        # a plain-text prompt (CGL-91) is scripted as the task "plain"
        if images:
            payload = {"task": "picture"}
        else:
            payload = parse_input(messages) if has_input(messages) else {"task": "plain"}
        queue = self._scripts.get(payload["task"])
        if queue:
            item = queue.popleft()
            if isinstance(item, BaseException):
                raise item
            return ChatResponse(content=item, tokens_in=1, tokens_out=1)
        if images:
            content = self.pictures(base64.b64decode(images[0].split(",", 1)[1]))
        elif payload["task"] == "plain":
            content = synthetic_plain(request.messages[-1].content)
        else:
            content = json.dumps(synthetic_response(payload), ensure_ascii=False)
        return ChatResponse(content=content, tokens_in=10, tokens_out=10)

    async def list_models(self) -> list[str]:
        return list(self._models)

    async def aclose(self) -> None:
        self.closed = True

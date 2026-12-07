"""Requests waiting for the harness, and the answers it gives.

A model call ``ask``s the bridge and awaits its answer. The harness ``take``s waiting
requests (long poll): a taken request is *leased* to it for ``LEASE`` seconds, then
offered again, so a harness that stops halfway loses nothing. An answer is validated
against the call's schema: a wrong one is refused with the errors and the request stays
open, so the harness can correct it. A stopped book drops its requests (``drop_book``).
"""

import asyncio
import json
import re
import time
import uuid
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from langchain_core.messages import BaseMessage
from pydantic import BaseModel, ValidationError

from app.services import usage
from app.services.usage import KINDS

# The book whose run makes the call: set by the job runner, inherited by its tasks
current_book: ContextVar[int | None] = ContextVar("harness_book", default=None)

LEASE = 300.0  # seconds a taken request stays with the harness before it is offered again
MAX_TAKES = 3  # offered this often without an answer: the call fails, resume retries it
MAX_REFUSED = 5  # refused answers before the call fails
STALL = 90.0  # requests waiting this long with no harness seen: the run is stalled
CONNECTED = 60.0  # a harness seen within this many seconds counts as connected
MAX_WAIT = 30.0  # longest long poll

_ROLES = {"human": "user", "ai": "assistant", "system": "system"}
_DATA_URL = re.compile(r"data:(?P<mime>[\w/+.-]+);base64,(?P<data>.+)", re.DOTALL)


class HarnessRejected(RuntimeError):
    """The harness declined a request: the call fails (and the chain may retry it)."""


class HarnessAnswerError(ValueError):
    """An answer that does not match the request's schema; the request stays open."""

    def __init__(self, message: str, errors: list[dict] | None = None):
        super().__init__(message)
        self.errors = errors or []


def _parts(content: Any) -> list[dict]:
    """A message's content as text and image parts (images as base64)."""
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    parts = []
    for part in content or []:
        if isinstance(part, str):
            parts.append({"type": "text", "text": part})
        elif part.get("type") == "text":
            parts.append({"type": "text", "text": part.get("text", "")})
        elif part.get("type") == "image_url":
            url = (
                part["image_url"]["url"]
                if isinstance(part["image_url"], dict)
                else part["image_url"]
            )
            match = _DATA_URL.match(url)
            if match:
                parts.append({"type": "image", "mime_type": match["mime"], "data": match["data"]})
            else:
                parts.append({"type": "text", "text": f"[image: {url}]"})
    return parts


def to_messages(messages: list[BaseMessage]) -> list[dict]:
    return [{"role": _ROLES.get(m.type, m.type), "content": _parts(m.content)} for m in messages]


@dataclass
class HarnessRequest:
    id: str
    kind: str
    schema: type[BaseModel] | None
    messages: list[dict]
    book_id: int | None
    model: str
    future: asyncio.Future
    created: float = field(default_factory=time.time)
    leased_until: float = 0.0
    taken: int = 0  # times handed to the harness
    error: str | None = None  # the last refused answer
    first_taken: float | None = None  # when the harness first took it
    refused: int = 0  # answers refused (schema errors)

    @property
    def working(self) -> bool:
        return self.leased_until > time.time()

    def summary(self) -> dict:
        now = time.time()
        return {
            "id": self.id,
            "kind": self.kind,
            "book_id": self.book_id,
            "model": self.model,
            "status": "working" if self.working else "waiting",
            "age_seconds": round(now - self.created, 1),
            "taken": self.taken,
            "last_error": self.error,
        }

    def full(self) -> dict:
        return {
            **self.summary(),
            "messages": self.messages,
            "schema_name": self.schema.__name__ if self.schema else None,
            "response_schema": self.schema.model_json_schema() if self.schema else None,
        }


class HarnessBridge:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        """A fresh state (app startup): asyncio objects belong to the running loop."""
        self.requests: dict[str, HarnessRequest] = {}
        self.last_seen: float | None = None
        self.listening = 0  # harness calls waiting in a long poll right now
        self.answered: dict[int | None, int] = {}  # per book
        self.rejected = 0
        self._wake: asyncio.Event | None = None
        self._warned: set[int] = set()  # books told that no harness is connected
        self._stalled: set[int] = set()  # books told that their run is stalled
        # a book's log message (the job runner's event bus), for the site's activity log
        self.listener: Callable[[int, dict], None] | None = None

    # --- the pipeline side ---

    async def ask(
        self, messages: list[BaseMessage], schema: type[BaseModel] | None, model: str
    ) -> Any:
        """Wait for the harness's answer: a ``schema`` instance, or text without a schema."""
        request = HarnessRequest(
            id=uuid.uuid4().hex[:10],
            kind=KINDS.get(schema.__name__, schema.__name__) if schema else "text",
            schema=schema,
            messages=to_messages(messages),
            book_id=current_book.get(),
            model=model,
            future=asyncio.get_running_loop().create_future(),
        )
        self.requests[request.id] = request
        self._notify()
        watch = asyncio.create_task(self._watch(request))
        if (
            request.book_id is not None
            and not self.status()["connected"]
            and request.book_id not in self._warned
        ):
            self._warned.add(request.book_id)
            self._log(
                request.book_id,
                "waiting",
                request,
                "Waiting for the MCP harness: no client is connected. Start your harness "
                "(e.g. Claude Code with the translatio MCP server) and let it take the requests",
            )
        try:
            result = await request.future
        except HarnessRejected:
            self._tally(request, declined=True)
            raise
        finally:
            watch.cancel()
            self.requests.pop(request.id, None)
        self._tally(request)
        return result

    async def _watch(self, request: HarnessRequest) -> None:
        """Tell the book's log once when its request waits and no harness answers."""
        await asyncio.sleep(STALL)
        if (
            request.book_id is not None
            and request.id in self.requests
            and self._stalled_now()
            and request.book_id not in self._stalled
        ):
            self._stalled.add(request.book_id)
            self._log(
                request.book_id,
                "stalled",
                request,
                "The run is stalled: no harness is answering. Launch a translatio-worker (or "
                "call next_request) again; nothing is lost, the requests are still waiting",
            )

    def _stalled_now(self) -> bool:
        ago = None if self.last_seen is None else time.time() - self.last_seen
        now = time.time()
        waiting = any(not r.working and now - r.created > STALL for r in self.requests.values())
        return waiting and self.listening == 0 and (ago is None or ago > STALL)

    @staticmethod
    def _tally(request: HarnessRequest, declined: bool = False) -> None:
        """The request in the run's statistics: waiting and working time, corrections."""
        run = usage.current.get()
        if run is None:
            return
        now, taken = time.time(), request.first_taken or time.time()
        run.harness.add(
            usage.HarnessTally(
                requests=0 if declined else 1,
                wait_seconds=taken - request.created,
                work_seconds=0.0 if declined else now - taken,
                refused=request.refused,
                retaken=max(request.taken - 1, 0),
                declined=1 if declined else 0,
            )
        )

    def drop_book(self, book_id: int) -> None:
        """A book's run is over: nobody waits for its requests any more."""
        for request in list(self.requests.values()):
            if request.book_id == book_id:
                self.requests.pop(request.id, None)
                if not request.future.done():
                    request.future.cancel()

    # --- the harness side ---

    async def take(
        self, limit: int = 1, wait: float = 0.0, book_id: int | None = None
    ) -> list[HarnessRequest]:
        """Up to ``limit`` requests not with the harness, waiting up to ``wait`` seconds."""
        self._seen()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + min(max(wait, 0.0), MAX_WAIT)
        self.listening += 1
        try:
            while True:
                free = [
                    r
                    for r in self.requests.values()
                    if not r.working and (book_id is None or r.book_id == book_id)
                ]
                for request in [r for r in free if r.taken >= MAX_TAKES]:
                    self.reject(request.id, f"taken {MAX_TAKES} times without a valid answer")
                free = [r for r in free if r.taken < MAX_TAKES]
                remaining = deadline - loop.time()
                if free or remaining <= 0:
                    break
                if self._wake is None:
                    self._wake = asyncio.Event()
                try:  # woken by a new request; a lease running out is seen within a second
                    await asyncio.wait_for(self._wake.wait(), min(remaining, 1.0))
                except TimeoutError:
                    pass
        finally:
            self.listening -= 1
            self._seen()
        taken = sorted(free, key=lambda r: r.created)[: max(1, limit)]
        for request in taken:
            request.leased_until = time.time() + LEASE
            request.taken += 1
            request.first_taken = request.first_taken or time.time()
            self._stalled.discard(request.book_id)
            if request.book_id in self._warned:
                self._warned.discard(request.book_id)
                self._log(request.book_id, "connected", request, "The MCP harness is connected")
        return taken

    def get(self, request_id: str) -> HarnessRequest | None:
        return self.requests.get(request_id)

    def answer(self, request_id: str, result: Any) -> HarnessRequest:
        """Resolve a request; raises ``KeyError`` if it is gone, ``HarnessAnswerError`` if wrong."""
        self._seen()
        request = self.requests.get(request_id)
        if request is None or request.future.done():
            raise KeyError(request_id)
        if request.schema is None:
            value = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
        else:
            if isinstance(result, str):
                try:
                    result = json.loads(result)
                except json.JSONDecodeError as e:
                    request.error = f"Not valid JSON: {e}"
                    request.refused += 1
                    raise HarnessAnswerError(request.error)
            try:
                value = request.schema.model_validate(result)
            except ValidationError as e:
                errors = e.errors(include_url=False, include_input=False)
                request.error = "; ".join(
                    f"{'.'.join(map(str, err['loc'])) or '(root)'}: {err['msg']}" for err in errors
                )
                request.leased_until = time.time() + LEASE  # still with the same harness
                request.refused += 1
                self._log(
                    request.book_id, "refused", request, f"Harness answer refused: {request.error}"
                )
                if request.refused >= MAX_REFUSED:
                    self.reject(request.id, f"{MAX_REFUSED} refused answers: {request.error}")
                raise HarnessAnswerError(
                    f"The answer does not match {request.schema.__name__}: {request.error}",
                    [{"loc": list(err["loc"]), "msg": err["msg"]} for err in errors],
                )
        request.future.set_result(value)
        self.requests.pop(request.id, None)
        self.answered[request.book_id] = self.answered.get(request.book_id, 0) + 1
        return request

    def reject(self, request_id: str, reason: str) -> HarnessRequest:
        self._seen()
        request = self.requests.get(request_id)
        if request is None or request.future.done():
            raise KeyError(request_id)
        request.future.set_exception(HarnessRejected(reason or "rejected by the harness"))
        self.requests.pop(request.id, None)
        self.rejected += 1
        self._log(request.book_id, "rejected", request, f"The harness declined a request: {reason}")
        return request

    def release(self, request_id: str) -> HarnessRequest:
        """Give a taken request back: it is offered again at once."""
        self._seen()
        request = self.requests.get(request_id)
        if request is None:
            raise KeyError(request_id)
        request.leased_until = 0.0
        self._notify()
        return request

    # --- status, for the site and the harness ---

    def status(self, book_id: int | None = None) -> dict:
        requests = [r for r in self.requests.values() if book_id is None or r.book_id == book_id]
        ago = None if self.last_seen is None else time.time() - self.last_seen
        return {
            "connected": self.listening > 0 or (ago is not None and ago < CONNECTED),
            "listening": self.listening > 0,
            "stalled": self._stalled_now(),
            "last_seen_seconds": None if ago is None else round(ago, 1),
            "waiting": sum(not r.working for r in requests),
            "working": sum(r.working for r in requests),
            "answered": (
                sum(self.answered.values()) if book_id is None else self.answered.get(book_id, 0)
            ),
            "rejected": self.rejected,
            "requests": [r.summary() for r in sorted(requests, key=lambda r: r.created)],
        }

    def _log(self, book_id: int | None, action: str, request: HarnessRequest, text: str) -> None:
        if book_id is not None and self.listener is not None:
            data = {"action": action, "kind": request.kind, "request_id": request.id}
            self.listener(book_id, {"event": "harness", "message": text, "data": data})

    def _seen(self) -> None:
        self.last_seen = time.time()

    def _notify(self) -> None:
        if self._wake is not None:
            self._wake.set()
            self._wake = None


bridge = HarnessBridge()

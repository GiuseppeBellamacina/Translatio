"""The MCP harness: the requests it answers in place of a model API, and its state.

The MCP server (``mcp-server/``) is a thin client of these routes; any other agent can
use them directly: take a request, answer it with JSON matching ``response_schema``.
"""

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.harness import HarnessAnswerError, bridge

router = APIRouter()


@router.get("/harness")
async def harness_status(book_id: int | None = None):
    """Whether a harness is connected, and the requests waiting for it (all, or a book's)."""
    return bridge.status(book_id)


@router.post("/harness/next")
async def next_requests(limit: int = 1, wait: float = 0, book_id: int | None = None):
    """Take up to ``limit`` waiting requests, long-polling up to ``wait`` seconds (max 30).

    A taken request stays with the caller for 10 minutes, then is offered again.
    """
    taken = await bridge.take(limit=limit, wait=wait, book_id=book_id)
    return {"requests": [r.full() for r in taken], "status": bridge.status()}


@router.get("/harness/requests/{request_id}")
async def get_request(request_id: str):
    request = bridge.get(request_id)
    if request is None:
        raise HTTPException(404, "No such request: answered, or its book stopped")
    return request.full()


class Answer(BaseModel):
    result: Any


@router.post("/harness/requests/{request_id}/answer")
async def answer_request(request_id: str, data: Answer):
    """The answer: an object matching ``response_schema`` (or text when it has none)."""
    try:
        request = bridge.answer(request_id, data.result)
    except KeyError:
        raise HTTPException(404, "No such request: answered, or its book stopped")
    except HarnessAnswerError as e:
        raise HTTPException(422, {"message": str(e), "errors": e.errors})
    return {"status": "accepted", "kind": request.kind, "book_id": request.book_id}


class Rejection(BaseModel):
    reason: str = ""


@router.post("/harness/requests/{request_id}/reject")
async def reject_request(request_id: str, data: Rejection):
    """Decline a request: the call fails (it may be retried, then its chunk fails)."""
    try:
        request = bridge.reject(request_id, data.reason)
    except KeyError:
        raise HTTPException(404, "No such request: answered, or its book stopped")
    return {"status": "rejected", "kind": request.kind, "book_id": request.book_id}


@router.post("/harness/requests/{request_id}/release")
async def release_request(request_id: str):
    """Give a taken request back without answering: it is offered again at once."""
    try:
        bridge.release(request_id)
    except KeyError:
        raise HTTPException(404, "No such request: answered, or its book stopped")
    return {"status": "released"}

"""The MCP harness provider: model calls become requests that an external agent answers."""

import asyncio
import time
import zipfile

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import HumanMessage, SystemMessage

from app.core.fake_llm import FakeChatModel
from app.harness import HarnessAnswerError, HarnessRejected, bridge, current_book
from app.harness.llm import HarnessChatModel
from app.main import app
from app.models import schemas
from app.models.schemas import Transcription, TranslationResult


@pytest.fixture(autouse=True)
def fresh_bridge():
    bridge.reset()
    yield
    bridge.reset()


async def test_a_structured_call_waits_for_the_harness_answer():
    llm = HarnessChatModel()
    token = current_book.set(7)
    try:
        call = asyncio.create_task(
            llm.with_structured_output(TranslationResult).ainvoke(
                [SystemMessage("rules"), HumanMessage("TRANSLATE: Hello.")]
            )
        )
        (request,) = await bridge.take(wait=1)
    finally:
        current_book.reset(token)
    assert request.book_id == 7 and request.kind == "translate"
    full = request.full()
    assert [m["role"] for m in full["messages"]] == ["system", "user"]
    assert full["response_schema"]["title"] == "TranslationResult"

    with pytest.raises(HarnessAnswerError) as wrong:  # refused: the request stays open
        bridge.answer(request.id, {"new_terms": []})
    assert "translated_text" in str(wrong.value)
    assert not call.done() and bridge.get(request.id) is not None

    bridge.answer(request.id, '{"translated_text": "Ciao."}')  # JSON text is accepted too
    result = await call
    assert result == TranslationResult(translated_text="Ciao.")
    assert bridge.status()["answered"] == 1 and not bridge.requests


async def test_images_are_passed_as_base64_parts():
    llm = HarnessChatModel()
    message = HumanMessage(
        content=[
            {"type": "text", "text": "Boxes: 1."},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="}},
        ]
    )
    call = asyncio.create_task(llm.with_structured_output(Transcription).ainvoke([message]))
    (request,) = await bridge.take(wait=1)
    parts = request.messages[0]["content"]
    assert parts[1] == {"type": "image", "mime_type": "image/png", "data": "iVBORw0KGgo="}
    bridge.answer(request.id, {"texts": ["CIAO"]})
    assert (await call).texts == ["CIAO"]


async def test_a_taken_request_is_not_offered_twice_until_released():
    call = asyncio.create_task(HarnessChatModel().ainvoke("Say ok"))
    (request,) = await bridge.take(wait=1)
    assert request.kind == "text" and await bridge.take(wait=0) == []
    assert bridge.status()["working"] == 1
    bridge.release(request.id)
    (again,) = await bridge.take(wait=0)
    assert again.id == request.id and again.taken == 2
    bridge.answer(request.id, "ok")
    assert (await call).content == "ok"


async def test_reject_fails_the_call_and_drop_book_cancels_it():
    token = current_book.set(3)
    try:
        doubt = HarnessChatModel().with_structured_output(schemas.DoubtResolution)
        rejected = asyncio.create_task(doubt.ainvoke("one"))
        dropped = asyncio.create_task(doubt.ainvoke("two"))
        first, second = await bridge.take(limit=2, wait=1)
    finally:
        current_book.reset(token)
    bridge.reject(first.id, "cannot")
    with pytest.raises(HarnessRejected):
        await rejected
    bridge.drop_book(3)
    with pytest.raises(asyncio.CancelledError):
        await dropped
    assert not bridge.requests


async def test_the_long_poll_wakes_on_a_new_request():
    waiting = asyncio.create_task(bridge.take(wait=5))
    await asyncio.sleep(0.05)
    assert bridge.status()["listening"] and bridge.status()["connected"]
    call = asyncio.create_task(HarnessChatModel().ainvoke("hi"))
    start = time.monotonic()
    (request,) = await waiting
    assert time.monotonic() - start < 2
    bridge.answer(request.id, "hello")
    await call


# --- the whole run through the REST routes the MCP server uses ---


@pytest.fixture
def client(db):
    with TestClient(app) as c:
        yield c


def _answer(request: dict):
    """What the fake provider would answer: the harness plays the model."""
    schema = getattr(schemas, request["schema_name"])
    messages = [
        (SystemMessage if m["role"] == "system" else HumanMessage)(
            "".join(p.get("text", "") for p in m["content"])
        )
        for m in request["messages"]
    ]
    return FakeChatModel()._build_result(schema, messages).model_dump()


def test_a_book_is_translated_by_the_harness(client, sample_epub):
    providers = client.get("/api/providers").json()
    provider = client.post(
        "/api/providers", json={"name": "Harness", "provider_type": "harness"}
    ).json()
    assert provider["id"] not in [p["id"] for p in providers]
    assert client.get(f"/api/providers/{provider['id']}/models").json()[0]["id"] == "harness"
    with open(sample_epub, "rb") as f:
        book = client.post("/api/upload", files={"file": ("s.epub", f)}).json()

    client.post(
        "/api/queue",
        json={"book_ids": [book["id"]], "provider_id": provider["id"], "model": "harness"},
    )
    kinds, refused = [], False
    deadline = time.time() + 60
    while time.time() < deadline:
        taken = client.post("/api/harness/next", params={"wait": 0.5, "limit": 2}).json()
        for request in taken["requests"]:
            assert request["book_id"] == book["id"]
            kinds.append(request["kind"])
            if not refused:  # a wrong answer is refused and the request stays open
                bad = client.post(
                    f"/api/harness/requests/{request['id']}/answer", json={"result": [1]}
                )
                assert bad.status_code == 422 and bad.json()["detail"]["errors"]
                refused = True
            r = client.post(
                f"/api/harness/requests/{request['id']}/answer", json={"result": _answer(request)}
            )
            assert r.status_code == 200, r.text
        if not taken["requests"] and not client.get("/api/queue").json()["running"]:
            break

    assert client.get(f"/api/books/{book['id']}").json()["status"] == "completed"
    assert {"analysis", "translate", "review"} <= set(kinds)
    status = client.get("/api/harness", params={"book_id": book["id"]}).json()
    assert status["answered"] == len(kinds) and status["requests"] == []
    progress = client.get(f"/api/books/{book['id']}/progress").json()
    log = progress["recent_events"]
    assert any(e["event"] == "harness" and e["data"]["action"] == "refused" for e in log)
    # its statistics: every call estimated (a harness reports no tokens), the harness's own
    stats = progress["stats"]
    assert stats["totals"]["calls"] == stats["totals"]["estimated"] == len(kinds)
    assert {r["provider"] for r in stats["rows"]} == {"harness"}
    assert stats["harness"]["requests"] == len(kinds) and stats["harness"]["refused"] == 1
    page = client.get("/api/stats").json()
    assert page["harness"]["totals"]["calls"] == len(kinds) and page["api"] is None

    download = client.get(f"/api/books/{book['id']}/download")
    assert download.status_code == 200
    with zipfile.ZipFile(__import__("io").BytesIO(download.content)) as epub:
        text = "".join(epub.read(n).decode("utf-8", "ignore") for n in epub.namelist())
    assert "BAU" in text and "MIAO" in text


def test_the_connection_check_reports_the_harness(client):
    r = client.post("/api/providers/test", json={"provider_type": "harness", "model": "harness"})
    assert r.json()["success"] is False and "No harness connected" in r.json()["error"]
    assert client.post("/api/harness/requests/nope/answer", json={"result": {}}).status_code == 404


async def test_a_request_taken_too_often_fails_and_a_silent_harness_is_stalled(monkeypatch):
    import importlib

    bridge_module = importlib.import_module("app.harness.bridge")

    monkeypatch.setattr(bridge_module, "STALL", 0.05)
    logged = []
    bridge.listener = lambda book, message: logged.append(message["data"]["action"])
    token = current_book.set(3)
    try:
        call = asyncio.create_task(
            HarnessChatModel().with_structured_output(TranslationResult).ainvoke("x")
        )
        await asyncio.sleep(0.2)
    finally:
        current_book.reset(token)
    assert bridge.status()["stalled"] and "stalled" in logged

    for _ in range(bridge_module.MAX_TAKES):
        (request,) = await bridge.take(wait=1)
        bridge.release(request.id)
    assert await bridge.take(wait=0) == []  # the fourth offer rejects it instead
    with pytest.raises(HarnessRejected):
        await call
    assert not bridge.requests

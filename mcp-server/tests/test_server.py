"""The MCP tools against a fake Translatio backend (httpx.MockTransport)."""

import json

import httpx
import pytest
from mcp import Client

from translatio_mcp import server as module
from translatio_mcp.client import Translatio

REQUEST = {
    "id": "r1",
    "kind": "translate",
    "book_id": 1,
    "taken": 1,
    "last_error": None,
    "schema_name": "TranslationResult",
    "response_schema": {"title": "TranslationResult", "type": "object"},
    "messages": [
        {"role": "system", "content": [{"type": "text", "text": "You are a translator."}]},
        {"role": "user", "content": [{"type": "text", "text": "TRANSLATE: Hello."}]},
    ],
}


class Backend:
    """Just enough of Translatio's REST API."""

    def __init__(self):
        self.pending = [dict(REQUEST), dict(REQUEST, id="r2")]
        self.answers: list = []
        self.queued: list = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        if path == "/api/harness/next":
            taken, self.pending = self.pending[:1], self.pending[1:]
            return httpx.Response(200, json={"requests": taken, "status": {}})
        if path.endswith("/answer"):
            result = json.loads(request.content)["result"]
            if "translated_text" not in result:
                detail = {
                    "message": "The answer does not match TranslationResult",
                    "errors": [{"loc": ["translated_text"], "msg": "Field required"}],
                }
                return httpx.Response(422, json={"detail": detail})
            self.answers.append(result)
            return httpx.Response(
                200, json={"status": "accepted", "kind": "translate", "book_id": 1}
            )
        if path == "/api/books/1/progress":
            progress = {"status": "translating", "completed_units": 1, "total_units": 4}
            return httpx.Response(200, json={**progress, "in_flight": [1], "failed_units": []})
        if path == "/api/books/1":
            book = {"id": 1, "filename": "book.epub", "manga": False, "target_language": "italian"}
            return httpx.Response(200, json={**book, "source_language": "english"})
        if path == "/api/providers" and method == "GET":
            return httpx.Response(200, json=[{"id": 5, "name": "H", "provider_type": "harness"}])
        if path == "/api/queue" and method == "POST":
            self.queued.append(json.loads(request.content))
            return httpx.Response(200, json={"queued": 1})
        if path == "/api/queue":
            item = {"book_id": 1, "filename": "book.epub", "status": "done"}
            items = [{**item, "completed_units": 4, "total_units": 4}]
            return httpx.Response(200, json={"running": False, "items": items})
        if path == "/api/books/1/download":
            headers = {"content-disposition": 'attachment; filename="translated_book.epub"'}
            return httpx.Response(200, content=b"EPUB", headers=headers)
        return httpx.Response(404, json={"detail": "not found"})


@pytest.fixture
def backend(monkeypatch, tmp_path):
    fake = Backend()
    monkeypatch.setattr(module, "api", Translatio("http://t", transport=httpx.MockTransport(fake)))
    monkeypatch.setattr(module, "_shown", {})
    monkeypatch.setattr(module, "_names", {})
    monkeypatch.setenv("TRANSLATIO_MCP_ROOT", str(tmp_path))
    return fake


def text(result) -> str:
    return "\n".join(c.text for c in result.content if c.type == "text")


async def test_the_harness_loop(backend, tmp_path):
    async with Client(module.server) as client:
        started = text(await client.call_tool("start_translation", {"book_id": 1}))
        assert "queued" in started and backend.queued[0]["provider_id"] == 5
        assert backend.queued[0]["model"] == "harness" and backend.queued[0]["ocr_model"] == ""

        first = text(await client.call_tool("next_request", {"wait_seconds": 0}))
        assert first.startswith('REQUEST r1 · translate · book 1 "book.epub"')
        assert "You are a translator." in first and '"title":"TranslationResult"' in first

        refused = text(
            await client.call_tool("submit_response", {"request_id": "r1", "result": {"x": 1}})
        )
        assert refused.startswith("REFUSED") and "translated_text: Field required" in refused
        accepted = text(
            await client.call_tool(
                "submit_response", {"request_id": "r1", "result": {"translated_text": "Ciao."}}
            )
        )
        assert accepted.startswith("Accepted (translate)") and "1/4 units" in accepted
        assert backend.answers == [{"translated_text": "Ciao."}]

        second = text(await client.call_tool("next_request", {"wait_seconds": 0}))
        assert "You are a translator." not in second  # shown once per session
        assert 'show_request("r2")' in second

        idle = text(await client.call_tool("next_request", {"wait_seconds": 0}))
        assert idle.startswith("Nothing is translating") and "download_translation" in idle

        saved = text(await client.call_tool("download_translation", {"book_id": 1}))
        assert (tmp_path / "translated_book.epub").read_bytes() == b"EPUB"
        assert str(tmp_path / "translated_book.epub") in saved


async def test_an_unreachable_backend_is_a_readable_error(monkeypatch):
    def down(request):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(module, "api", Translatio("http://t", transport=httpx.MockTransport(down)))
    async with Client(module.server) as client:
        result = await client.call_tool("list_books", {})
    assert result.is_error and "Translatio is not reachable at http://t" in text(result)


async def test_the_prompt_explains_the_loop():
    async with Client(module.server) as client:
        prompt = await client.get_prompt("translate_book", {"path": "b.epub"})
    assert "next_request" in prompt.messages[0].content.text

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
        if path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if path == "/api/settings":
            return httpx.Response(200, json={"harness_workers": 3})
        if path == "/api/harness":
            return httpx.Response(
                200, json={"waiting": 2, "working": 0, "answered": 0, "stalled": True}
            )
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
        if path == "/api/stats":
            return httpx.Response(200, json=STATS_PAGE)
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
        refused = text(await client.call_tool("start_translation", {"book_id": 1}))
        assert refused.startswith("Not started") and not backend.queued
        started = text(
            await client.call_tool(
                "start_translation",
                {"book_id": 1, "settings_confirmed": True, "more_book_ids": [2], "series": True},
            )
        )
        assert "queued" in started and "2 books queued, as a series" in started
        assert backend.queued[0]["book_ids"] == [1, 2] and backend.queued[0]["keep_glossary"]
        backend.queued.clear()
        await client.call_tool("start_translation", {"book_id": 1, "settings_confirmed": True})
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
        assert accepted.startswith("Accepted (translate)") and "units" not in accepted
        assert backend.answers == [{"translated_text": "Ciao."}]

        second = text(await client.call_tool("next_request", {"wait_seconds": 0}))
        assert "You are a translator." in second  # a fresh subagent never saw the first one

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


async def test_the_prompt_takes_words_not_settings():
    async with Client(module.server) as client:
        prompt = await client.get_prompt("work", {"what": "continue the stalled book"})
    body = prompt.messages[0].content.text
    assert "continue the stalled book" in body and "translatio-worker" in body
    assert "chosen on the Translatio site" in body and "start_translation" not in body


STATS = {
    "totals": {"calls": 12, "failed": 1, "input_tokens": 24000, "output_tokens": 6100,
               "estimated": 12, "cost": None, "cost_complete": False},
    "harness": {"requests": 11, "refused": 2, "declined": 1, "wait_seconds": 22.0,
                "work_seconds": 110.0, "retaken": 0},
}  # fmt: skip
STATS_PAGE = {"runs": 1, "all": STATS, "api": None, "harness": STATS,
              "books": [{"book_id": 1, "filename": "book.epub", "runs": 1, "calls": 12,
                         "input_tokens": 24000, "output_tokens": 6100}]}  # fmt: skip


def test_usage_line():
    line = module.usage_line(STATS)
    assert line.startswith(
        "Usage: 12 model calls (1 failed), 24.0k tokens in, 6.1k out (estimated)"
    )
    assert "11 answered, 2 answers refused, 1 declined, waited 2.0 s and worked 10.0 s" in line
    assert module.usage_line(None) == "Usage: no model calls yet"


async def test_usage_stats_tool(backend):
    async with Client(module.server) as client:
        report = text(await client.call_tool("usage_stats", {}))
    assert report.startswith("1 runs in the last 30 days.")
    assert "MCP harness: Usage: 12 model calls" in report and "API providers" not in report
    assert '- book 1 "book.epub": 1 runs, 12 calls, 30.1k tokens' in report


async def test_a_stalled_run_says_how_to_resume(backend):
    async with Client(module.server) as client:
        progress = text(await client.call_tool("get_progress", {"book_id": 1}))
    assert "STALLED" in progress and "translatio-worker" in progress


async def test_settings_fixes_and_knowledge_tools(backend):
    base = backend.__call__

    def routes(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/books/1/fixes":
            return httpx.Response(200, json={"started": True})
        if path == "/api/books/1/bookmarks":
            row = {"unit": 0, "block": 2, "quote": "il faro", "reason": "now la luce",
                   "status": "open", "resolution": None}  # fmt: skip
            return httpx.Response(200, json=[row])
        if path == "/api/glossary/1":
            return httpx.Response(200, json=[{"id": 9, "source_term": "Lighthouse"}])
        if path.startswith("/api/glossary/1/entry"):
            backend.saved = (request.method, path, json.loads(request.content))
            return httpx.Response(200, json={"bookmarked": 80, "fixing": False, "confirm": True})
        return base(request)

    module.api = Translatio("http://t", transport=httpx.MockTransport(routes))
    async with Client(module.server) as client:
        assert "review (on)" in text(await client.call_tool("run_options", {}))
        await client.call_tool(
            "start_translation",
            {"book_id": 1, "review": False, "use_glossary": False, "settings_confirmed": True},
        )
        assert backend.queued[-1]["enable_review"] is False
        assert backend.queued[-1]["use_glossary"] is False
        assert "launch translatio-worker" in text(
            await client.call_tool("start_fixes", {"book_id": 1})
        )
        assert "il faro" in text(await client.call_tool("list_doubts", {"book_id": 1}))
        saved = text(
            await client.call_tool(
                "set_glossary_term",
                {"book_id": 1, "source_term": "lighthouse", "target_term": "faro"},
            )
        )
    assert backend.saved[:2] == ("PUT", "/api/glossary/1/entry/9")  # same term, found by name
    assert "80 translated passages need fixing" in saved and "start_fixes" in saved


async def test_status_tells_how_many_subagents_the_user_chose(backend):
    async with Client(module.server) as client:
        status = text(await client.call_tool("translatio_status", {}))
    assert "Subagents to launch: 3" in status

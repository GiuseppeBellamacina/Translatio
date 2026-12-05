"""Execution statistics: every structured call counted, with the provider's tokens or an estimate."""

from typing import Any

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import RunnableLambda

from app.core.llm_factory import structured, structured_chain
from app.main import app
from app.models.schemas import DoubtResolution
from app.services import usage
from app.services.usage import RunUsage, combine


class ReportingModel(BaseChatModel):
    """A chat model that reports its usage like the provider SDKs do."""

    model_name: str = "gpt-4o-mini"
    fail: int = 0  # the first calls that fail

    @property
    def _llm_type(self) -> str:
        return "reporting"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        raise NotImplementedError

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        if self.fail:
            self.fail -= 1
            raise RuntimeError("provider down")
        message = AIMessage(
            content='{"translation": "Ciao", "note": ""}',
            usage_metadata={
                "input_tokens": 120,
                "output_tokens": 30,
                "total_tokens": 150,
                "output_token_details": {"reasoning": 10},
                "input_token_details": {"cache_read": 100},
            },
        )
        return ChatResult(generations=[ChatGeneration(message=message)])

    def with_structured_output(self, schema: Any, **kwargs: Any):  # type: ignore[override]
        return self | RunnableLambda(lambda m: schema.model_validate_json(m.content))


@pytest.fixture
def run():
    run = RunUsage("openai")
    token = usage.current.set(run)
    yield run
    usage.current.reset(token)


async def test_reported_tokens_are_counted_with_their_cost(run):
    result = await structured(ReportingModel(), DoubtResolution).ainvoke([HumanMessage("Fix it")])
    assert result.translation == "Ciao"
    (row,) = run.to_dict()["rows"]
    assert (row["model"], row["kind"], row["calls"], row["estimated"]) == (
        "gpt-4o-mini",
        "doubt",
        1,
        0,
    )
    assert (row["input_tokens"], row["output_tokens"]) == (120, 30)
    assert (row["reasoning_tokens"], row["cached_tokens"]) == (10, 100)
    from app.services.pricing import get_prices

    stats = run.to_dict(await get_prices())
    assert stats["totals"]["cost"] > 0 and stats["totals"]["cost_complete"]


async def test_failed_attempts_are_counted_and_estimated(run):
    prompt = ChatPromptTemplate.from_messages([("human", "{text}")])
    chain = structured_chain(prompt, ReportingModel(fail=1), DoubtResolution, attempts=2)
    await chain.ainvoke({"text": "x" * 400})
    (row,) = run.to_dict()["rows"]
    assert (row["calls"], row["failed"], row["estimated"]) == (2, 1, 1)
    assert row["input_tokens"] == 120 + 100  # reported, plus the failed prompt estimated


async def test_nothing_is_counted_outside_a_run():
    await structured(ReportingModel(), DoubtResolution).ainvoke([HumanMessage("Fix it")])
    assert usage.current.get() is None


def test_combine_adds_runs_up_and_keeps_unknown_costs_unknown():
    a = {"rows": [{"provider": "openai", "model": "m", "kind": "translate", "calls": 2,
                   "failed": 0, "input_tokens": 10, "output_tokens": 5, "reasoning_tokens": 0,
                   "cached_tokens": 0, "seconds": 1.0, "estimated": 0, "cost": 0.5}],
         "harness": None, "elapsed": 3}  # fmt: skip
    b = {**a, "rows": [{**a["rows"][0], "cost": None}]}
    both = combine([a, a, None])
    assert both["totals"]["calls"] == 4 and both["totals"]["cost"] == 1.0 and both["elapsed"] == 6
    assert combine([a, b])["totals"]["cost"] is None


@pytest.fixture
def client(db):
    with TestClient(app) as c:
        yield c


def test_a_run_s_statistics_are_kept_on_the_book_and_in_the_usage_page(client, sample_epub):
    from tests.test_api import _run, _upload

    provider, book = _upload(client, sample_epub)
    assert client.get(f"/api/books/{book['id']}/progress").json()["stats"] is None
    _run(client, book["id"], provider["id"])
    progress = client.get(f"/api/books/{book['id']}/progress").json()
    stats = progress["stats"]
    kinds = {r["kind"] for r in stats["rows"]}
    assert {"analysis", "translate", "review"} <= kinds
    totals = stats["totals"]
    assert totals["calls"] == totals["estimated"] > 0  # the fake provider reports no usage
    assert totals["input_tokens"] > totals["output_tokens"] > 0
    assert totals["cost"] is None and stats["harness"] is None
    assert progress["book_stats"]["runs"] == 1

    _run(client, book["id"], provider["id"], restart=True)
    book_stats = client.get(f"/api/books/{book['id']}/progress").json()["book_stats"]
    assert book_stats["runs"] == 2 and book_stats["totals"]["calls"] > totals["calls"]

    page = client.get("/api/stats").json()
    assert page["runs"] == 2 and page["harness"] is None
    assert page["all"]["totals"]["calls"] == book_stats["totals"]["calls"]
    assert page["books"][0]["book_id"] == book["id"] and page["books"][0]["runs"] == 2
    assert len(page["daily"]) == 1 and len(page["recent"]) == 2

"""Execution statistics of translation runs: model calls, tokens, time, failures, cost.

Every structured model call goes through ``llm_factory.structured``, which ``measure``s it
into the run's ``RunUsage`` (``current``, a context variable the job runner sets, inherited by
the run's tasks). Tokens are the provider's own counts when it reports them (``usage_metadata``
of the chat model's answer, read by a callback), otherwise estimated from the prompt and the
answer (a harness, the fake provider, an endpoint that reports nothing): those calls are
counted in ``estimated``. A harness run also records how long requests waited before the
harness took them and how many answers it had refused (``HarnessTally``).

``RunUsage.to_dict`` is what a job stores (``TranslationJob.stats``) and the API returns;
``combine`` adds stored dicts up (a book's runs, the usage page).
"""

import asyncio
import json
import time
from collections.abc import Iterable
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field, fields
from typing import Any
from uuid import UUID

from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.messages import BaseMessage
from langchain_core.outputs import LLMResult
from pydantic import BaseModel

CHARS_PER_TOKEN = 4  # the estimate for models that report no usage (as the chunker's)
IMAGE_TOKENS = 1000  # an image in a prompt (a manga OCR sheet), when not reported

# what each structured call is (by its schema)
KINDS = {
    "AnalysisResult": "analysis",
    "TranslationResult": "translate",
    "ReviewResult": "review",
    "DoubtResolution": "doubt",
    "Transcription": "ocr",
}


@dataclass
class Tally:
    calls: int = 0
    failed: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0  # part of output_tokens: the model's thinking
    cached_tokens: int = 0  # part of input_tokens: read from the provider's prompt cache
    seconds: float = 0.0  # wall time of the calls (rate-limit waits included)
    estimated: int = 0  # calls whose tokens were estimated: the model reported none

    def add(self, other: "Tally") -> None:
        for f in fields(self):
            setattr(self, f.name, getattr(self, f.name) + getattr(other, f.name))


@dataclass
class HarnessTally:
    requests: int = 0  # answered by the harness
    wait_seconds: float = 0.0  # from the request to the harness taking it
    work_seconds: float = 0.0  # from taking it to the accepted answer
    refused: int = 0  # answers that did not match the schema (corrected by the harness)
    retaken: int = 0  # requests offered again (lease expired or released)
    declined: int = 0  # requests the harness rejected

    def add(self, other: "HarnessTally") -> None:
        for f in fields(self):
            setattr(self, f.name, getattr(self, f.name) + getattr(other, f.name))


@dataclass
class RunUsage:
    provider: str  # provider type: openai, anthropic, harness, ...
    rows: dict[tuple[str, str], Tally] = field(default_factory=dict)  # (model, kind)
    harness: HarnessTally = field(default_factory=HarnessTally)
    started: float = field(default_factory=time.time)

    def record(self, model: str, kind: str, tally: Tally) -> None:
        self.rows.setdefault((model, kind), Tally()).add(tally)

    def to_dict(self, prices: Any = None) -> dict:
        rows = [
            {"provider": self.provider, "model": model, "kind": kind, **asdict(t)}
            for (model, kind), t in self.rows.items()
        ]
        return summarize(
            rows,
            self.harness if self.provider == "harness" else None,
            prices,
            elapsed=time.time() - self.started,
        )


current: ContextVar[RunUsage | None] = ContextVar("run_usage", default=None)


def _cost(row: dict, prices: Any) -> float | None:
    if prices is None:
        return None
    from app.services.model_catalog import price_for

    price = price_for(row["provider"], row["model"], prices)
    if price is None:
        return None
    return (
        row["input_tokens"] * price.input_per_token + row["output_tokens"] * price.output_per_token
    )


def summarize(
    rows: list[dict],
    harness: HarnessTally | None,
    prices: Any = None,
    elapsed: float | None = None,
) -> dict:
    """Rows per (provider, model, kind) with their cost (``None``: price unknown), totals."""
    for row in rows:
        if prices is not None or "cost" not in row:
            row["cost"] = _cost(row, prices)
        row["seconds"] = round(row["seconds"], 2)
    total = Tally()
    for row in rows:
        total.add(Tally(**{f.name: row[f.name] for f in fields(Tally)}))
    costs = [r["cost"] for r in rows if r["calls"]]
    known = [c for c in costs if c is not None]
    return {
        "rows": sorted(rows, key=lambda r: (r["provider"], r["model"], r["kind"])),
        "totals": {
            **asdict(total),
            "seconds": round(total.seconds, 2),
            "cost": sum(known) if known else None,
            "cost_complete": len(known) == len(costs),  # every model's price known
        },
        "harness": asdict(harness) if harness and harness.requests + harness.declined else None,
        "elapsed": round(elapsed, 1) if elapsed is not None else None,
    }


def combine(stats: Iterable[dict | None]) -> dict:
    """Several stored ``to_dict`` results added up (costs as they were stored)."""
    rows: dict[tuple[str, str, str], dict] = {}
    harness = HarnessTally()
    elapsed = 0.0
    for s in stats:
        if not s:
            continue
        for row in s.get("rows", []):
            key = (row["provider"], row["model"], row["kind"])
            into = rows.setdefault(
                key,
                {"provider": key[0], "model": key[1], "kind": key[2], "cost": 0.0}
                | {f.name: 0 for f in fields(Tally)},
            )
            for f in fields(Tally):
                into[f.name] += row.get(f.name, 0)
            into["cost"] = (
                None
                if into["cost"] is None or row.get("cost") is None
                else into["cost"] + row["cost"]
            )
        if s.get("harness"):
            harness.add(HarnessTally(**s["harness"]))
        elapsed += s.get("elapsed") or 0
    return summarize(list(rows.values()), harness, elapsed=elapsed)


# --- measuring calls -----------------------------------------------------------------------


def estimate_tokens(value: Any) -> int:
    """Tokens of a prompt or answer, estimated (``CHARS_PER_TOKEN``; images flat)."""
    if value is None:
        return 0
    if hasattr(value, "to_messages"):
        value = value.to_messages()
    if isinstance(value, BaseMessage):  # its text, not its fields
        return estimate_tokens(value.content)
    if isinstance(value, BaseModel):  # a structured answer
        value = value.model_dump_json()
    if isinstance(value, list):
        return sum(estimate_tokens(v) for v in value)
    if isinstance(value, dict):
        if value.get("type") in ("image_url", "image"):
            return IMAGE_TOKENS
        if value.get("type") == "text":
            return estimate_tokens(value.get("text", ""))
        return estimate_tokens(json.dumps(value, ensure_ascii=False, default=str))
    return max(1, len(str(value)) // CHARS_PER_TOKEN)


class _Collector(AsyncCallbackHandler):
    """The token counts the chat model reports during one measured call."""

    def __init__(self) -> None:
        self.tally = Tally()
        self.reported = False

    async def on_llm_end(
        self, response: LLMResult, *, run_id: UUID, parent_run_id: UUID | None = None, **kw: Any
    ) -> None:
        for generations in response.generations:
            for generation in generations:
                usage = getattr(getattr(generation, "message", None), "usage_metadata", None)
                if not usage:
                    continue
                self.reported = True
                self.tally.input_tokens += usage.get("input_tokens", 0)
                self.tally.output_tokens += usage.get("output_tokens", 0)
                details = usage.get("output_token_details") or {}
                self.tally.reasoning_tokens += details.get("reasoning", 0) or 0
                cached = usage.get("input_token_details") or {}
                self.tally.cached_tokens += cached.get("cache_read", 0) or 0


def model_name(llm: Any) -> str:
    for attr in ("model_name", "model"):
        value = getattr(llm, attr, None)
        if isinstance(value, str) and value:
            return value
    return getattr(llm, "_llm_type", "model")


async def measure(inner: Any, value: Any, config: dict | None, model: str, kind: str) -> Any:
    """Run one structured call through ``inner`` and record it in the current run's usage."""
    usage = current.get()
    if usage is None:
        return await inner.ainvoke(value, config)
    collector = _Collector()
    config = dict(config or {})
    callbacks = config.get("callbacks")
    if callbacks is None:
        config["callbacks"] = [collector]
    elif isinstance(callbacks, list):
        config["callbacks"] = [*callbacks, collector]
    else:  # a callback manager: a copy with the collector, inherited by the chat model's run
        manager = callbacks.copy()
        manager.add_handler(collector, inherit=True)
        config["callbacks"] = manager
    start = time.monotonic()
    tally = collector.tally
    try:
        result = await inner.ainvoke(value, config)
    except asyncio.CancelledError:  # a pause: the call is abandoned, not failed
        raise
    except Exception:
        tally.calls, tally.failed = 1, 1
        tally.seconds = time.monotonic() - start
        if not collector.reported:  # the prompt was sent; nothing came back
            tally.input_tokens = estimate_tokens(value)
            tally.estimated = 1
        usage.record(model, kind, tally)
        raise
    tally.calls = 1
    tally.seconds = time.monotonic() - start
    if not collector.reported:
        tally.input_tokens = estimate_tokens(value)
        tally.output_tokens = estimate_tokens(result)
        tally.estimated = 1
    usage.record(model, kind, tally)
    return result

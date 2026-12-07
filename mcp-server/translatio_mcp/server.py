"""The Translatio MCP server: the connected MCP client is the language model of Translatio.

Translatio runs as usual (pipeline, checkpoints, glossary, compendium, the site's live
view); a provider of type ``harness`` sends every model call to this server's client
instead of an API. The client takes a request (``next_request``), answers it as the model
would (``submit_response``), and so on until the book is done; it can also upload books,
start runs, follow them and download the translated file.

Environment: ``TRANSLATIO_URL`` (the backend, default http://localhost:8000),
``TRANSLATIO_WEB_URL`` (the site, default http://localhost:3000), ``TRANSLATIO_MCP_ROOT``
(the folder relative paths are read from and written to, default the working directory).
"""

import argparse
import base64
import hashlib
import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Literal

from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from translatio_mcp.client import Translatio, TranslatioError

INSTRUCTIONS = """\
Translatio translates EPUB/PDF books and manga with an LLM pipeline (analysis, translation,
review, glossary, compendium, doubt review). Through this server YOU are that LLM: Translatio
makes no API call, it hands you each model call as a request.

How it works: the user configures and starts a book or a queue on the Translatio site
(provider "Harness (MCP)"), then asks you in their own words what to do: one book, the
queue, or continuing a stopped or stalled book (the prompt `work`).
1. translatio_status shows the queue, paused or stalled books and the number of subagents the
   user chose. Do NOT upload or start with your own settings: they were chosen on the site.
   Only if the user asks you to translate a file that is not there, upload_book and tell them
   to configure it on the site (start_translation exists, with defaults; run_options lists
   its settings).
2. Answering requests costs context: every request carries the prompt, glossary and text, and
   the conversation would grow with each one. So do NOT answer them yourself: launch up to N
   `translatio-worker` subagents in parallel (Agent tool, subagent_type "translatio-worker",
   prompt "book_id=N" or empty for the whole queue). Each answers up to 8 requests in a fresh
   context and returns one line: DONE n (launch another), BUSY n (wait a little, launch
   another), IDLE n (nothing is translating: stop). A worker that fails or stalls costs
   nothing: launch another, a taken request is offered again. Keep that loop until a worker
   returns IDLE and translatio_status shows no running book (STALLED there means no worker
   is answering: launch one). Without subagents, loop next_request() -> answer ->
   submit_response() yourself.
3. Glossary/compendium edits (set_glossary_term, set_compendium_entry), list_doubts and
   start_fixes also work on completed books: the doubt reviews they cause are `doubt`
   requests, so launch workers again afterwards. Manga pages need `ocr` requests too.
4. download_translation(book_id) saves the translated file locally.

Rules for the answers: translate faithfully and completely (never summarise or skip text),
keep the paragraph count and every inline placeholder (<1>...</1>, <2/>) exactly as the
request demands, and fill the schema's fields as described. A refused answer comes back with
the errors: fix it and submit again with the same request_id. Use reject_request only for a
request you really cannot answer. The user follows the progress live on the Translatio site.
"""

logging.getLogger("httpx").setLevel(logging.WARNING)  # stderr is the client's log

server = MCPServer("translatio", instructions=INSTRUCTIONS)
api = Translatio()
WEB_URL = os.environ.get("TRANSLATIO_WEB_URL", "http://localhost:3000").rstrip("/")

# Texts already shown in this session (system prompts, schemas): repeated ones are elided
_shown: dict[str, str] = {}
_names: dict[int, str] = {}  # book id -> file name


def _root() -> Path:
    return Path(os.environ.get("TRANSLATIO_MCP_ROOT") or os.getcwd())


def _path(path: str) -> Path:
    resolved = Path(path).expanduser()
    return resolved if resolved.is_absolute() else _root() / resolved


async def _call(coro):
    try:
        return await coro
    except TranslatioError as e:
        raise ToolError(str(e)) from e


async def _book_name(book_id: int | None) -> str:
    if book_id is None:
        return "no book"
    if book_id not in _names:
        try:
            _names[book_id] = (await api.book(book_id))["filename"]
        except TranslatioError:
            return f"book {book_id}"
    return f'book {book_id} "{_names[book_id]}"'


STALLED = (
    "STALLED: requests are waiting and no worker is answering. Launch a translatio-worker "
    "(or call next_request); nothing is lost, resume_translations() if the book is paused."
)


def _units(book: dict) -> str:
    name = "pages" if book.get("manga") or book["filename"].lower().endswith(".pdf") else "chapters"
    return f"{book.get('translated_chapters', 0)}/{book['total_chapters']} {name}"


def _progress_line(progress: dict, name: str) -> str:
    line = (
        f"{name}: {progress['status']}, {progress['completed_units']}/{progress['total_units']} "
        "units done"
    )
    if progress.get("in_flight"):
        line += f", in progress: {', '.join(str(i + 1) for i in progress['in_flight'][:5])}"
    if progress.get("failed_units"):
        line += f", failed: {', '.join(str(i + 1) for i in progress['failed_units'][:5])}"
    if progress.get("eta_seconds"):
        line += f", about {max(1, round(progress['eta_seconds'] / 60))} min left"
    return line


# --- rendering a request for the model ---


def _tokens(n: float) -> str:
    return (
        f"{n / 1_000_000:.2f}M" if n >= 1_000_000 else f"{n / 1000:.1f}k" if n >= 1000 else str(n)
    )


def usage_line(stats: dict | None) -> str:
    """One line of execution statistics (services/usage on the backend)."""
    if not stats or not stats.get("totals", {}).get("calls"):
        return "Usage: no model calls yet"
    t = stats["totals"]
    line = (
        f"Usage: {t['calls']} model calls ({t['failed']} failed), {_tokens(t['input_tokens'])} "
        f"tokens in, {_tokens(t['output_tokens'])} out"
    )
    if t["estimated"]:
        line += " (estimated)" if t["estimated"] == t["calls"] else f" ({t['estimated']} estimated)"
    if t.get("cost") is not None:
        line += f", ${t['cost']:.4f}" + ("" if t.get("cost_complete") else " (some prices unknown)")
    if harness := stats.get("harness"):
        served = max(harness["requests"], 1)
        line += (
            f"; harness: {harness['requests']} answered, {harness['refused']} answers refused, "
            f"{harness['declined']} declined, waited {harness['wait_seconds'] / served:.1f} s and "
            f"worked {harness['work_seconds'] / served:.1f} s per request"
        )
    return line


def _once(label: str, text: str, request_id: str, compact: bool) -> str:
    """The text, or a pointer to the request that showed it already in this session."""
    key = hashlib.sha1(text.encode()).hexdigest()
    first = _shown.setdefault(key, request_id)
    if compact and first != request_id:
        return (
            f"(identical to the {label} of request {first}, shown earlier in this session; "
            f'show_request("{request_id}") prints it again)'
        )
    return text


def render(request: dict, book: str, compact: bool = True) -> list[Any]:
    """A request as text (and images), with the way to answer it."""
    rid = request["id"]
    schema = request.get("schema_name")
    out: list[Any] = []
    lines = [
        f"REQUEST {rid} · {request['kind']} · {book}"
        + (f" · offered {request['taken']} times" if request.get("taken", 1) > 1 else ""),
        (
            f'Answer with submit_response(request_id="{rid}", result=<a JSON object matching '
            f"the {schema} schema below>)."
            if schema
            else f'Answer with submit_response(request_id="{rid}", result="<your reply as text>").'
        )
        + " Your answer is the model's output: follow the instructions exactly.",
    ]
    if request.get("last_error"):
        lines.append(f"A previous answer was refused: {request['last_error']}")
    for message in request["messages"]:
        role = message["role"].upper()
        texts = [p["text"] for p in message["content"] if p["type"] == "text"]
        text = "\n".join(texts)
        if role == "SYSTEM":
            text = _once("system instructions", text, rid, compact)
        lines.append(f"\n===== {role} =====\n{text}")
        images = [p for p in message["content"] if p["type"] == "image"]
        if images:
            out.append("\n".join(lines))
            lines = []
            for part in images:
                fmt = part["mime_type"].split("/")[-1]
                out.append(Image(data=base64.b64decode(part["data"]), format=fmt))
    if request.get("response_schema"):
        schema_text = json.dumps(
            request["response_schema"], ensure_ascii=False, separators=(",", ":")
        )
        lines.append(
            f"\n===== RESPONSE SCHEMA: {schema} =====\n"
            + _once(f"{schema} schema", schema_text, rid, compact)
        )
    out.append("\n".join(lines))
    return out


async def _idle_message() -> str:
    """No request waiting: is Translatio busy (call again) or is everything done?"""
    queue = await api.queue()
    items = queue["items"]
    active = [i for i in items if i["status"] == "running"]
    waiting = [i for i in items if i["status"] == "pending"] if queue["running"] else []
    if active or waiting:
        lines = [
            "No request right now: Translatio is working on its side. Call next_request again."
        ]
        for item in active + waiting:
            lines.append(
                f'- book {item["book_id"]} "{item["filename"]}": {item["status"]}, '
                f"{item['completed_units']}/{item['total_units']} units"
            )
        return "\n".join(lines)
    lines = ["Nothing is translating: there is no work for you now."]
    done = [i for i in items if i["status"] in ("done", "failed")]
    paused = [i for i in items if i["status"] == "paused"]
    for item in done[-5:]:
        lines.append(
            f'- book {item["book_id"]} "{item["filename"]}": {item["status"]}'
            + (" (download_translation saves it)" if item["status"] == "done" else "")
        )
    if paused:
        lines.append(f"{len(paused)} book(s) paused: resume_translations() runs them again.")
    return "\n".join(lines)


# --- tools ---


@server.tool(structured_output=False)
async def translatio_status() -> str:
    """Whether Translatio is reachable, the harness requests waiting, and the queue."""
    health = await _call(api.json("GET", "/health"))
    harness = await _call(api.harness())
    queue = await _call(api.queue())
    workers = (await _call(api.settings())).get("harness_workers", 2)
    lines = [
        f"Translatio at {api.base_url}: {health.get('status')}. Site: {WEB_URL}",
        (
            f"Harness requests: {harness['waiting']} waiting, {harness['working']} taken, "
            f"{harness['answered']} answered in this run of the server."
        ),
        f"Queue: {'running' if queue['running'] else 'stopped'}",
        f"Subagents to launch: {workers} (chosen on the Translatio site)",
    ]
    if harness.get("stalled"):
        lines.append(STALLED)
    for item in queue["items"]:
        lines.append(
            f'- book {item["book_id"]} "{item["filename"]}": {item["status"]}, '
            f"{item['completed_units']}/{item['total_units']} units"
        )
    return "\n".join(lines)


@server.tool(structured_output=False)
async def list_books() -> str:
    """The books uploaded to Translatio, newest first, with their status and progress."""
    books = await _call(api.books())
    if not books:
        return "No books yet: upload one with upload_book(path)."
    return "\n".join(
        f'- book {b["id"]} "{b["filename"]}": {b["status"]}, {_units(b)}, '
        f"{b['source_language']} → {b['target_language']}" + (" (manga)" if b.get("manga") else "")
        for b in books
    )


@server.tool(structured_output=False)
async def upload_book(path: str) -> str:
    """Upload a book from this machine: an .epub, .pdf, .cbz/.zip (manga), or a folder of
    manga page images. Relative paths are read from the server's working folder."""
    file = _path(path)
    if not file.exists():
        raise ToolError(f"{file} does not exist")
    book = await _call(api.upload(file))
    _names[book["id"]] = book["filename"]
    return (
        f'Uploaded as book {book["id"]} "{book["filename"]}": {_units(book)}, '
        f"source language {book['source_language']}"
        + (" (manga: the pages are read with OCR first)" if book.get("manga") else "")
        + f". Start it with start_translation({book['id']}, target_language=...). "
        f"Site: {WEB_URL}/translate/{book['id']}"
    )


RUN_OPTIONS = """\
Settings of a run (start_translation arguments; the defaults are Translatio's own):
- target_language / source_language: e.g. "italian", "english" (default: the book's own).
- style_instructions: free text added to the translator's prompt (tone, register, names).
- review (on): a second pass checks each translated chunk; off halves the requests, less quality.
- analysis (on): reads the book first (summary, characters) to seed glossary and compendium.
- use_glossary / learn_glossary / enforce_glossary (on): consult it, add terms, apply it exactly.
- use_compendium / learn_compendium (on): characters/places with gender, for agreement.
- doubt_review (on): at the end the passages translated with doubts are reviewed once more.
- ask_before_fixes (on): after a glossary/compendium edit touching many passages, ask first.
- reflow_pdf (off, PDF only): output as continuous text, the page count may change.
- ocr (manga only): "harness" = you read the lettering from page images (heavy: every request
  carries images); "local" = Translatio's OCR service (no tokens, needs the manga ML service
  running: docker-compose.manga.yml). reading_order (manga): "rtl" (manga) or "ltr" (western comics).
- restart (off): discard saved progress. Do not use it to resume a stopped book.
Also the number of translatio-worker subagents (default 2): more workers only help up to the
provider's Concurrency (Providers page, default 2).
"""


@server.tool(structured_output=False)
async def run_options() -> str:
    """The settings start_translation accepts, with their defaults. Show them to the user
    and let them choose BEFORE starting a run."""
    return RUN_OPTIONS


@server.tool(structured_output=False)
async def start_translation(
    book_id: int,
    target_language: str | None = None,
    source_language: str | None = None,
    style_instructions: str = "",
    review: bool = True,
    restart: bool = False,
    doubt_review: bool = True,
    reflow_pdf: bool = False,
    ocr: Literal["harness", "local"] = "harness",
    analysis: bool = True,
    use_glossary: bool = True,
    learn_glossary: bool = True,
    enforce_glossary: bool = True,
    use_compendium: bool = True,
    learn_compendium: bool = True,
    ask_before_fixes: bool = True,
    reading_order: Literal["rtl", "ltr"] = "rtl",
    settings_confirmed: bool = False,
    more_book_ids: list[int] | None = None,
    series: bool = False,
) -> str:
    """Translate (or resume) a book with you as the model: it joins Translatio's queue.

    The user normally configures and starts runs on the site. Here, ask the user for the
    settings (run_options) and pass settings_confirmed=True, or nothing starts.
    more_book_ids: more books in the same queue with the same settings; series: they share
    one glossary and compendium. Then launch translatio-worker subagents.
    """
    if not settings_confirmed:
        return (
            "Not started: the settings must be chosen by the user (on the Translatio site, or "
            "ask them now). Show them this and call again with settings_confirmed=True:\n"
            + RUN_OPTIONS
        )
    book = await _call(api.book(book_id))
    provider = await _call(api.harness_provider())
    config = {
        "provider_id": provider["id"],
        "model": "harness",
        "enable_review": review,
        "doubt_review": doubt_review,
        "restart": restart,
        "reflow_pdf": reflow_pdf,
        "style_instructions": style_instructions,
        "source_language": source_language,
        "target_language": target_language,
        "ocr_model": "harness" if book.get("manga") and ocr == "harness" else "",
        "analysis": analysis,
        "use_glossary": use_glossary,
        "learn_glossary": learn_glossary,
        "enforce_glossary": enforce_glossary,
        "use_compendium": use_compendium,
        "learn_compendium": learn_compendium,
        "ask_before_fixes": ask_before_fixes,
        "reading_order": reading_order,
    }
    ids = [book_id, *(more_book_ids or [])]
    await _call(api.enqueue(ids, {**config, "keep_glossary": series, "keep_compendium": series}))
    _names[book_id] = book["filename"]
    target = target_language or book["target_language"]
    return (
        f'Book {book_id} "{book["filename"]}" queued: {source_language or book["source_language"]}'
        f' → {target}, provider "{provider["name"]}". Now launch the translatio-worker '
        f"subagents. The user can follow it at {WEB_URL}/translate/{book_id}"
        + (f" ({len(ids)} books queued{', as a series' if series else ''})" if len(ids) > 1 else "")
    )


@server.tool(structured_output=False)
async def start_fixes(book_id: int, remember: bool = False) -> str:
    """Review a book's open doubts now (a review-only run for a completed book). Needed when
    a glossary/compendium edit asked for confirmation, or to re-run the doubt review. Then
    launch translatio-worker subagents: the review arrives as `doubt` requests.
    remember: the user said yes, do not ask again for this book."""
    started = (await _call(api.start_fixes(book_id, remember)))["started"]
    if not started:
        return (
            "Not started: the book is not completed (a partly translated book reviews its "
            "doubts in its next run: resume_translations / start_translation)."
        )
    return "Doubt review started: launch translatio-worker subagents to answer its requests."


@server.tool(structured_output=False)
async def list_doubts(book_id: int, status: str = "open") -> str:
    """The passages translated with doubts and what the review decided (status: open,
    fixed, kept, or all)."""
    rows = await _call(api.bookmarks(book_id))
    rows = [r for r in rows if status == "all" or r["status"] == status]
    if not rows:
        return f"No {status} doubts for book {book_id}."
    lines = [
        f"- unit {r['unit'] + 1} block {r['block'] + 1} [{r['status']}] “{r['quote']}”: "
        f"{r['reason']}" + (f" → {r['resolution']}" if r.get("resolution") else "")
        for r in rows[:50]
    ]
    return "\n".join(lines + ([f"(+{len(rows) - 50} more)"] if len(rows) > 50 else []))


def _follow(result: dict) -> str:
    if result.get("confirm"):
        return (
            f" {result['bookmarked']} translated passages need fixing: call "
            "start_fixes(book_id, remember=True) if the user agrees."
        )
    if result.get("fixing"):
        return " The passages are being fixed: launch translatio-worker subagents."
    if result.get("bookmarked"):
        return f" {result['bookmarked']} passages bookmarked for the next doubt review."
    return ""


@server.tool(structured_output=False)
async def glossary(book_id: int) -> str:
    """The book's glossary (term → translation)."""
    rows = await _call(api.knowledge("glossary", book_id))
    return (
        "\n".join(
            f"- {r['source_term']} → {'(keep)' if r['do_not_translate'] else r['target_term']}"
            + (" [yours]" if r.get("user_edited") else "")
            for r in rows
        )
        or "The glossary is empty."
    )


@server.tool(structured_output=False)
async def set_glossary_term(
    book_id: int,
    source_term: str,
    target_term: str,
    do_not_translate: bool = False,
    context: str | None = None,
) -> str:
    """Add a glossary term or change its translation (also while translating). Changing it
    follows the change to the passages already translated."""
    entry = {
        "source_term": source_term,
        "target_term": target_term,
        "do_not_translate": do_not_translate,
        "context": context,
    }
    result = await _call(api.save_entry("glossary", book_id, entry, "source_term"))
    return f"Saved {source_term} → {target_term}." + _follow(result)


@server.tool(structured_output=False)
async def compendium(book_id: int) -> str:
    """The book's compendium: characters, places and other elements with their gender."""
    rows = await _call(api.knowledge("compendium", book_id))
    return (
        "\n".join(
            f"- {r['name']} ({r['kind']}, {r['gender']})"
            + (f", aliases: {', '.join(r['aliases'])}" if r["aliases"] else "")
            + (f": {r['notes']}" if r["notes"] else "")
            for r in rows
        )
        or "The compendium is empty."
    )


@server.tool(structured_output=False)
async def set_compendium_entry(
    book_id: int,
    name: str,
    gender: Literal["male", "female", "unknown", "n/a"] = "unknown",
    kind: Literal["character", "place", "organization", "item", "other"] = "character",
    aliases: list[str] | None = None,
    notes: str = "",
) -> str:
    """Add a compendium entry or change it (same name). A new gender is followed to the
    passages already translated."""
    entry = {"name": name, "kind": kind, "gender": gender, "aliases": aliases or [], "notes": notes}
    result = await _call(api.save_entry("compendium", book_id, entry, "name"))
    return f"Saved {name} ({gender})." + _follow(result)


@server.tool(structured_output=False)
async def next_request(
    wait_seconds: int = 25, max_requests: int = 1, book_id: int | None = None, compact: bool = False
) -> list[Any]:
    """Take the next model call Translatio needs you to answer (waits up to wait_seconds).

    max_requests > 1 takes several at once (to answer them in parallel, e.g. with
    sub-agents). book_id limits to one book. compact: system instructions and schemas already
    shown in this session are replaced by a pointer (only for one long-lived caller: a fresh
    subagent never saw them). A taken request is yours for 10 minutes, then offered again.
    """
    wait = max(0, min(wait_seconds, 30))
    taken = await _call(api.take(max(1, min(max_requests, 10)), wait, book_id))
    if not taken["requests"]:
        return [await _call(_idle_message())]
    out: list[Any] = []
    for request in taken["requests"]:
        out.extend(render(request, await _book_name(request["book_id"]), compact))
    return out


@server.tool(structured_output=False)
async def submit_response(request_id: str, result: dict[str, Any] | list[Any] | str) -> str:
    """Answer a request: result is a JSON object matching its response schema (text for a
    request without one). A wrong answer is refused with the errors: fix it and resubmit."""
    response = await _call(api.answer(request_id, result))
    if response.status_code == 404:
        return (
            f"Request {request_id} is gone: already answered, or its book was paused. "
            "Call next_request()."
        )
    if response.status_code == 422:
        detail = response.json()["detail"]
        errors = "\n".join(
            f"- {'.'.join(map(str, e['loc'])) or '(root)'}: {e['msg']}" for e in detail["errors"]
        )
        return (
            f"REFUSED: {detail['message']}\n{errors}\nFix the answer and call "
            f'submit_response("{request_id}", ...) again.'
        )
    if response.status_code != 200:
        raise ToolError(f"Answer not accepted: HTTP {response.status_code}: {response.text[:300]}")
    return f"Accepted ({response.json()['kind']}). Call next_request() for the next one."


@server.tool(structured_output=False)
async def reject_request(request_id: str, reason: str) -> str:
    """Decline a request you cannot answer: the call fails (Translatio may ask again,
    then leaves that part untranslated, to retry on a later resume)."""
    response = await _call(api.reject(request_id, reason))
    if response.status_code == 404:
        return f"Request {request_id} is gone already."
    return f"Request {request_id} rejected."


@server.tool(structured_output=False)
async def release_request(request_id: str) -> str:
    """Give back a request you took without answering: it is offered again at once."""
    response = await _call(api.release(request_id))
    if response.status_code == 404:
        return f"Request {request_id} is gone already."
    return f"Request {request_id} released."


@server.tool(structured_output=False)
async def show_request(request_id: str) -> list[Any]:
    """A pending request again, in full (system instructions and schema included)."""
    request = await _call(api.get_request(request_id))
    if request is None:
        return [f"Request {request_id} is gone: already answered, or its book was paused."]
    return render(request, await _book_name(request["book_id"]), compact=False)


@server.tool(structured_output=False)
async def get_progress(book_id: int, events: int = 15) -> str:
    """A book's progress and its latest activity (what the site's activity log shows)."""
    progress = await _call(api.progress(book_id))
    lines = [_progress_line(progress, await _book_name(book_id))]
    if progress.get("config"):
        config = progress["config"]
        lines.append(
            f"Run: {config.get('source_language') or 'the book language'} → "
            f"{config.get('target_language') or 'the book target'}"
            f", model {config.get('model')}, review {'on' if config.get('enable_review') else 'off'}"
        )
    lines.append(usage_line(progress.get("stats")))
    if (await _call(api.harness(book_id))).get("stalled"):
        lines.append(STALLED)
    for event in progress.get("recent_events", [])[: max(0, events)]:
        if not event.get("message"):
            continue
        at = time.strftime("%H:%M:%S", time.localtime(event.get("ts", 0)))
        unit = f" [{event['chapter_index'] + 1}]" if event.get("chapter_index") is not None else ""
        lines.append(f"{at} {event['event']}{unit}: {event['message']}")
    lines.append(f"Site: {WEB_URL}/translate/{book_id}")
    return "\n".join(lines)


@server.tool(structured_output=False)
async def usage_stats(days: int = 30) -> str:
    """Execution statistics of the runs of the last ``days`` days (0: all): model calls,
    tokens, cost, and how this harness served its requests."""
    stats = await _call(api.stats(days))
    period = f"the last {days} days" if days > 0 else "all time"
    lines = [f"{stats['runs']} runs in {period}.", "All: " + usage_line(stats["all"])]
    for via in ("api", "harness"):
        if stats.get(via):
            lines.append(
                f"{'API providers' if via == 'api' else 'MCP harness'}: " + usage_line(stats[via])
            )
    for book in stats["books"][:10]:
        lines.append(
            f'- book {book["book_id"]} "{book["filename"]}": {book["runs"]} runs, '
            f"{book['calls']} calls, {_tokens(book['input_tokens'] + book['output_tokens'])} tokens"
        )
    lines.append(f"Site: {WEB_URL}/usage")
    return "\n".join(lines)


@server.tool(structured_output=False)
async def pause_translation(book_id: int | None = None) -> str:
    """Pause a book (or, without book_id, the whole queue); progress is kept."""
    await _call(api.stop(book_id))
    return (
        "Paused; resume_translations() runs the paused books again."
        if book_id is None
        else f"Book {book_id} paused; resume_translations() or start_translation resumes it."
    )


@server.tool(structured_output=False)
async def resume_translations() -> str:
    """Run the paused books of the queue again, from their saved progress."""
    await _call(api.resume())
    return "Queue running. Call next_request() in a loop."


@server.tool(structured_output=False)
async def download_translation(book_id: int, destination: str | None = None) -> str:
    """Save a translated book on this machine. destination: a folder or a file path
    (relative to the server's working folder); default: the working folder."""
    name, content = await _call(api.download(book_id))
    target = _path(destination) if destination else _root()
    if target.is_dir() or (destination or "").endswith(("/", "\\")):
        target = target / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)
    return f"Saved {target} ({len(content) / 1024:.0f} KB)."


# --- prompts ---


@server.prompt()
def work(what: str = "") -> str:
    """Answer Translatio's requests as its language model. Say in words what to do: one
    book, the queue, or continue a stopped one (nothing: whatever is queued)."""
    return f"""Work for Translatio as its language model through the translatio MCP tools. \
What I want: {what or "everything that is queued or running"}.

The settings (languages, review, glossary, OCR…) were chosen on the Translatio site: do not \
upload or start anything with your own settings.
1. translatio_status: queue, paused or stalled books, and how many subagents N I chose.
2. If what I want needs it: resume_translations() to run a paused or stopped book again from \
its saved progress (pause_translation to stop one). If the book or queue I mean is not there, \
tell me to configure and start it on the site.
3. Do not answer the requests yourself (they would fill your context): launch up to N \
translatio-worker subagents in parallel (subagent_type "translatio-worker", prompt "book_id=X" \
for a single book, empty for the queue). Each answers up to 8 requests and returns DONE n / \
BUSY n / IDLE n. Launch new ones until a worker returns IDLE and translatio_status shows \
nothing running; if it shows STALLED, launch a worker. Do not read the requests.
4. Doubts and fixes arrive as `doubt` requests, also after a book is complete: launch workers \
again after set_glossary_term / set_compendium_entry or start_fixes.
5. download_translation(book_id) for every book that finished and tell me where the files went.

Do not ask me for confirmation between requests: I follow the progress on the Translatio site."""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--transport", choices=["stdio", "streamable-http"], default="stdio", help="default: stdio"
    )
    parser.add_argument("--url", help="Translatio's backend (default: $TRANSLATIO_URL)")
    parser.add_argument("--host", default="127.0.0.1", help="streamable-http only")
    parser.add_argument("--port", type=int, default=8765, help="streamable-http only")
    args = parser.parse_args()
    if args.url:
        global api
        api = Translatio(args.url)
    if args.transport == "stdio":
        server.run()
    else:
        server.run(transport="streamable-http", host=args.host, port=args.port)


if __name__ == "__main__":
    main()

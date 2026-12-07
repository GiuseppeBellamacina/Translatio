# translatio-mcp

An [MCP](https://modelcontextprotocol.io) server that makes an MCP client — Claude Code, or any
other agent harness — the language model of Translatio. Translatio makes no API call and needs
no API key: every model call of its pipeline (book analysis, translation, review, doubt review,
manga OCR) becomes a *request* that the harness takes, answers as the model would, and hands
back. Everything else works as usual: checkpoints, glossary, compendium, the site's live view
and activity log, the output file in the input's format.

```text
 Translatio pipeline ──ask──▶ /api/harness bridge ◀──next_request/submit_response── translatio-mcp ◀──MCP── harness
        │                                                                                         (Claude Code, …)
        └── the site (http://localhost:3000) shows progress, the requests waiting and those with the harness
```

## Setup

Start Translatio as usual (`./run.ps1 start`). The backend must be reachable from where the
MCP server runs (default `http://localhost:8000`).

**Claude Code, in this repository**: the root `.mcp.json` declares the server, so just run
`claude` in the repository and approve the `translatio` server. It needs
[uv](https://docs.astral.sh/uv/) on the host (it installs the server's own Python and
dependencies in `mcp-server/.venv`, nothing global).

**Claude Code, anywhere else**:

```bash
claude mcp add translatio -- uv run --project /path/to/Translatio/mcp-server translatio-mcp
```

**Any other MCP client** (stdio): command `uv`, arguments
`run --project /path/to/Translatio/mcp-server translatio-mcp`. For an HTTP client:
`translatio-mcp --transport streamable-http [--port 8765]` serves `http://127.0.0.1:8765/mcp`.

**In Docker** (no uv on the host), the client starts:

```bash
docker compose -f docker-compose.yml -f docker-compose.mcp.yml run --rm -T mcp
```

Files are then exchanged through `data/mcp/` (or `$TRANSLATIO_MCP_FILES`): `upload_book` and
`download_translation` take paths relative to it.

| Variable | Default | |
|---|---|---|
| `TRANSLATIO_URL` | `http://localhost:8000` | the backend |
| `TRANSLATIO_WEB_URL` | `http://localhost:3000` | the site, for the links the tools give |
| `TRANSLATIO_MCP_ROOT` | working directory | where relative paths are read and written |

## Use

Configure the book or the queue on the Translatio site as with any provider (pick **Harness
(MCP)**, languages, review, glossary, OCR…) and start it there; the site shows the command to
type. Then, in Claude Code, say in words what to do:

```text
/mcp__translatio__work the queue
/mcp__translatio__work only the book "novel.epub"
/mcp__translatio__work continue the stalled book
```

The prompt and the server's instructions tell it the loop:

1. `translatio_status` shows the queue, stopped or stalled books and the number of subagents
   you set (Providers → MCP harness, `harness_workers`, 1–8; more than the provider's
   Concurrency only waits). The harness does not upload or start with its own settings;
   `resume_translations()` runs a stopped book again from its saved progress;
2. it launches that many `translatio-worker` subagents (`.claude/agents/translatio-worker.md`,
   sonnet): each does `next_request()` → what it asks → `submit_response(request_id, result)`
   for up to 8 requests in a fresh context and returns `DONE`/`BUSY`/`IDLE n`; the main
   conversation never holds the requests (they carry the whole LangGraph context), until a
   worker says nothing is translating. Without subagents the harness loops itself;
3. `download_translation(book_id)` saves the translated file next to the harness.

Follow it on the site: the translate page shows an **MCP harness** card (connected or not,
requests waiting and with the harness, answer refusals), the sidebar shows whether a harness
is connected, and the activity log notes when the run waits for one.

## Tools

| Tool | |
|---|---|
| `translatio_status` | backend reachable, harness requests, queue |
| `list_books`, `upload_book(path)` | books on the server; upload an EPUB/PDF/CBZ/ZIP or a folder of manga pages |
| `run_options()` | every setting of a run with its default: for clients that start a run themselves; normally you set them on the site |
| `start_translation(book_id, …)` | for clients without the site: refuses until `settings_confirmed=True` (the user chose the settings); `more_book_ids` + `series` queue several books sharing glossary and compendium; queue a book with the harness provider: languages, style, review, analysis, glossary and compendium switches, doubt review, `ask_before_fixes`, PDF reflow, manga OCR (harness or local) and reading order, restart |
| `start_fixes(book_id, remember)`, `list_doubts(book_id, status)` | review a book's open doubts now (also for a completed book); list them and what the review decided |
| `glossary`, `set_glossary_term` / `compendium`, `set_compendium_entry` | read and edit the knowledge; a changed translation or gender is followed to the passages already translated (the reply says when `start_fixes` is needed) |
| `next_request(wait_seconds, max_requests, book_id, compact)` | take the next model call(s); long-polls up to 30 s |
| `submit_response(request_id, result)` | answer: a JSON object matching the request's schema (text when it has none) |
| `reject_request`, `release_request`, `show_request` | decline, give back, or print a request again in full |
| `get_progress(book_id)` | progress, the run's usage (calls, tokens, harness waits) and the latest activity, as on the site |
| `usage_stats(days)` | execution statistics of the runs of the last days: API and harness apart, per book |
| `pause_translation`, `resume_translations` | pause a book or the queue; run paused books again |
| `download_translation(book_id, destination)` | save the translated file locally |

Details:

- **Answers are validated** against the call's schema; a wrong one comes back as `REFUSED`
  with the errors, the request stays open and the harness fixes it.
- **Leases**: a taken request is the harness's for 5 minutes, then offered again; offered 3
  times without a valid answer (or refused 5 times) it fails and the chunk is retried on the
  next resume. A paused book drops its requests.
- **Stalled runs**: requests waiting 90 s with no harness answering show `STALLED` in
  `translatio_status`/`get_progress`, in the book's log and as a banner on the translate page.
  Nothing is lost: launch a worker again (or `resume_translations()` if the book is paused).
- **Fewer tokens**: workers keep the main context small and `submit_response` returns one line.
  `compact` (off by default) replaces system instructions and schemas already shown in the
  session with a pointer, for one long-lived caller only: a fresh subagent never saw them.
- **Parallel work**: with the provider's *Concurrency* raised (Providers → Edit → Advanced
  settings), several requests wait at once; `next_request(max_requests=N)` takes them together,
  e.g. for sub-agents.
- **Manga**: with OCR by the harness, page crops arrive as images in the request.
- **Cost**: Translatio cannot price it; it is what your harness bills.

## Without MCP

The server is a thin client of the backend's REST routes, usable by any agent:

- `GET /api/harness[?book_id=]` — state: connected, waiting/working/answered, the requests;
- `POST /api/harness/next?limit=&wait=&book_id=` — take requests (messages, JSON schema);
- `POST /api/harness/requests/{id}/answer` `{"result": …}` — 422 with the errors if wrong;
- `POST /api/harness/requests/{id}/reject` `{"reason": …}`, `…/release`, `GET …/{id}`.

## Development

```bash
cd mcp-server
uv run --extra dev pytest        # tools against a mocked backend
```

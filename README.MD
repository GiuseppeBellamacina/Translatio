# Translatio

Translate whole books (EPUB and PDF) and manga or comics (CBZ, folders of pages, scanned PDFs)
with LLMs, keeping the original format and layout. Only the language changes. A per-book glossary
and compendium keep names, terms and the gender of every character consistent from the first page
to the last. Manga pages are read with text detection and OCR, then the original lettering is
erased and the translation lettered into each bubble.

![Translating a book: progress, queue, live original/translation and activity](docs/screenshots/translate-running.png)

## Features

- **Same format, same layout**: EPUB in → EPUB out, PDF in → PDF out, CBZ in → CBZ out. Structure, images, inline formatting and page layout are kept; PDF text is re-typeset in place with metric-compatible fonts (subset, so the file stays the size of the original).
- **Or continuous text (PDF)**: with the *Continuous text* switch the translated PDF is laid out again as one flow at the book's own size — no half-empty pages before an illustration, chapters on a new page, illustrations right after the page where the text reaches them, footers, outline and contents links renumbered. The page count may change. `scripts/reflow_pdf.py` does the same for PDFs already translated.
- **Agentic pipeline on LangGraph**: analysis → per chunk *context → translate → review → learn → finalize* → doubt review ([diagram below](#how-a-chapter-is-translated)). A reviewer flags only major issues; its correction is taken when it keeps the chunk's paragraphs and markup, otherwise the chunk is retranslated with them.
- **Glossary**: built while translating, enforced; near-duplicates (*Demon Kings* / *Demon King*, *Kingdom of Asura* / *Asura Kingdom*, spelling variants) are recognised and never added twice. Each prompt gets only the terms its passage uses (plurals and possessives included), the passage's own first.
- **Compendium**: characters with their gender, aliases and translation notes, plus places, organizations, items and other recurring elements, shown by kind. English often leaves gender implicit, Italian never does: the translator uses it for every agreement and the reviewer treats a wrong gender as a major issue. A guessed gender is corrected when the text proves otherwise (the quote is kept as evidence).
- **Edit while translating**: change or delete a single glossary term or compendium entry at any time; the running job uses it from the next chunk.
- **Targeted fixes after the fact**: change a term's translation or a character's gender once the book is done, and only the passages that name it are fixed — by direct replacement where the old translation appears as is and nothing around it has to change, by the model elsewhere (one passage at a time, told exactly what changed, free to rewrite the sentence so articles, adjectives and pronouns agree). Nothing else is read again. Large changes ask once per book, or never with the *Ask before large fixes* switch off.
- **Doubts**: the translator bookmarks what it had to guess (a gender not revealed yet, who *she* is, an unknown term); a corrected gender bookmarks the passages already translated. At the end of the book a dedicated review revisits them with everything learned since and fixes what was wrong.
- **Fewer, fuller calls**: chunks of a configurable size (default ~1000 tokens); short PDF pages are translated together, so a sentence crossing pages stays in one call.
- **Switches**: turn the analysis, glossary (use / learn / enforce), compendium (use / learn), per-chunk review and doubt review on or off per run.
- **Queues**: upload several books at once, translate them in order or in parallel on the server, reorder them by drag and drop, add books to a running queue, and share glossary and compendium live across a series. The translate page follows the queue to its next book.
- **Resumable**: progress is checkpointed per chunk. Pause, a closed page, a crash or a restart never lose finished work; failed parts are retried on resume.
- **Live view**: progress, ETA, cost so far, the current passage side by side and a filterable activity log.
- **Execution statistics**: every run counts its model calls, tokens in and out (thinking and cached ones apart), failures, time and cost per model and step — the provider's own token counts, estimated for a harness, which also reports how long requests waited for it and how many answers it had to correct. On the translate page (this run or all of a book's runs) and on the **Usage** page (per day, model and book, API and harness apart).
- **Cost estimate** per model before you start, from the book's real chunks and daily-updated prices.
- **Providers**: OpenAI, Anthropic, OpenRouter, Ollama, any OpenAI-compatible endpoint; models listed live from each provider; rate limits, retries with backoff and per-provider concurrency.
- **Your agent as the model (MCP)**: with the *Harness (MCP)* provider Translatio calls no API — an MCP client such as Claude Code answers every model call through `mcp-server/`, and can upload books, start them and download the result while you follow the run on the site ([MCP harness](#mcp-harness)).
- **Manga and comics** (optional GPU service): CBZ/ZIP chapters and scanned PDFs are read with text detection and OCR, translated by the same pipeline, then the original lettering is erased and the translation lettered into each bubble ([Manga mode](#manga-mode)).
- **Runs in Docker**: nothing to install on the host but Docker.

## How a chapter is translated

![Chapter graph: context, translate, review, learn, finalize](docs/translation-graph.svg)

Each chapter (or PDF page) is split into chunks of whole paragraphs and runs through a LangGraph `StateGraph`. Only *translate* and *review* call the model:

| Node | What it does |
| --- | --- |
| **context** | Picks the glossary terms and compendium entries the chunk mentions — also in the text right before it, since a *she* may refer to someone named earlier. |
| **translate** | Translates the chunk (one output paragraph per source paragraph, inline markup kept as placeholders) and, in the same call, reports new terms and what the passage reveals about characters and places. |
| **review** | Optional. Checks meaning, omissions, glossary and gender against the compendium; only *major* issues reject the chunk, which is retranslated with them. |
| **learn** | Merges the new terms (near-duplicates rejected) and the compendium updates (only facts the text states; a known gender changes only with a quote that proves it; your own edits are never changed), and bookmarks the translator's doubts. |
| **finalize** | Enforces the glossary and saves the checkpoint used to resume. |

Before the first chapter, an analysis of the opening pages seeds the glossary and the compendium with the main terms and characters. Chapters run concurrently (bounded), sharing the same glossary and compendium; consecutive short PDF pages go through the graph together. When every chapter is done, the **doubt review** sends each bookmarked passage, with the final glossary and compendium, to the review model; a fix is applied only if it keeps the paragraph and its inline markup. Then the book is saved.

## Screenshots

| | |
| --- | --- |
| ![Translation running](docs/screenshots/translate-running.png) | ![Doubts and fixes](docs/screenshots/fixes.png) |
| **Translate** — live passage side by side, queue progress, activity log | **Doubts and fixes** — a glossary change (*faro* → *torre del faro*) fixed only where it occurs, agreements included |
| ![Compendium of a book](docs/screenshots/compendium.png) | ![Glossary of a book](docs/screenshots/glossary.png) |
| **Compendium** — by kind, gender, aliases and notes; edit one entry at a time, also while translating | **Glossary** — terms learned while translating; a change is followed to the passages that use it |
| ![Library with a running queue](docs/screenshots/library.png) | ![Queue several books](docs/screenshots/queue-dialog.png) |
| **Library** — queues (drag to reorder), books in parallel, add books to a running queue | **Queue** — one set of settings and feature switches; a series shares glossary and compendium live |
| ![Providers](docs/screenshots/providers.png) | ![Side-by-side preview](docs/screenshots/preview.png) |
| **Providers** — live status and models; how much glossary and compendium each prompt gets | **Preview** — original and translation side by side |

## Quick start

Only Docker is required: development, tests and linting all run in containers.

1. Put your API keys in a `.env` at the repo root (see [`.env.example`](.env.example); `OPENAI-API-KEY` style names work too).
2. Start the stack:

   ```powershell
   ./run.ps1 start          # development, hot reload
   ./run.ps1 start -Prod    # production images
   ./run.ps1 stop           # add -Prod if started with -Prod
   ```

   or directly:

   ```bash
   docker compose -f docker-compose.yml -f docker-compose.dev.yml up --build   # development
   docker compose up --build                                                   # production
   ```

3. Open <http://localhost:3000> (API at <http://localhost:8000>).

All data — uploads, translated files and the SQLite database — lives in the repo-root `data/` folder.

## Manga mode

Manga chapters (`.cbz`/`.zip` of page images) and scanned PDFs (no text layer) are translated through the same pipeline as books — analysis, glossary, compendium, review, doubts — with one unit per page and one block per text region:

1. **Read** (once per page, cached next to the upload):
   - **Detection**: text and speech bubbles are found by [comic-text-and-bubble-detector](https://huggingface.co/ogkalu/comic-text-and-bubble-detector); webtoon strips are detected in overlapping slices.
   - **Order**: regions are read panel by panel, right to left as printed manga are in every language, or left to right for western comics (the run's **Reading order**).
   - **OCR**: by a vision model on the run's provider, or by a local OCR.
   - **Sound effects**: drawn ones are never picked up; lettered ones (marked by the vision OCR, or recognised as onomatopoeia after the local OCR) are left alone.
2. **Erase**:
   - in plain bubbles and caption boxes the lettering is filled with the background colour;
   - text over the artwork is inpainted with [LaMa](https://github.com/advimman/lama).
3. **Letter**:
   - the translation goes in the area inscribed in each bubble's oval where it comes out largest, in Comic Neue (SIL OFL; Chinese, Japanese and Korean in a built-in fallback font, horizontally), at the original size or smaller so it fits, centred; long words are hyphenated in the target language when that keeps the text noticeably larger;
   - text over the artwork gets a white outline.

The output has the input's format: CBZ in → CBZ out, scanned PDF in → PDF out. The preview shows the original and translated pages side by side.

It needs an NVIDIA GPU (Docker with GPU support) for the detection, OCR and inpainting service in `ml/`:

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml -f docker-compose.manga.yml up --build
```

The models are downloaded on first use into the `ml_models` volume (about 1.5 GB with every OCR engine).

On the translate page of a manga, pick the **OCR model**:
- **a vision model** on the same provider (accurate, about $0.001 a page on a cheap model);
- **empty**, for the free local OCR (fast, but more reading errors).

The cost estimate counts the pages not read yet like the ones read so far, and shows what reading them with each vision model costs.

Measured results are in [docs/manga-eval.md](docs/manga-eval.md), the design is in [docs/manga-plan.md](docs/manga-plan.md) and what is left in [todo.md](todo.md).

## MCP harness

Instead of an API key, an agent harness can be the model: Claude Code (or any MCP client)
connects to the MCP server in [`mcp-server/`](mcp-server/README.md), and every model call of
the pipeline becomes a request it answers. Output, checkpoints, glossary and compendium are
the same; the site shows the run as usual, plus what waits for the harness.

```bash
./run.ps1 start            # Translatio as usual
claude                     # in this repository: .mcp.json starts the translatio MCP server (uv)
# set the book or queue up on the site (provider Harness (MCP)) and start it, then:
> /mcp__translatio__work the queue    # or: only the book "novel.epub" / continue the stalled book
```

Elsewhere: `claude mcp add translatio -- uv run --project /path/to/Translatio/mcp-server translatio-mcp`,
or in Docker with `docker-compose.mcp.yml`. A run can also be started from the site with the
**Harness (MCP)** provider: the connected harness then takes its requests. Setup, tools and the
REST routes behind them are in [mcp-server/README.md](mcp-server/README.md).

A harness run's statistics (requests answered, estimated tokens, waiting and working time
per request, answers refused) are on the translate and Usage pages, and in the harness's
`get_progress` and `usage_stats` tools.

## Usage

1. **Upload** one or more EPUB/PDF files, or manga chapters as CBZ/ZIP or as a folder of page images (see [Manga mode](#manga-mode)). A single book shows its cost estimate per model.
2. **Translate**: pick provider, model, optional reviewer model, languages and style, then start — or **Queue N books** to translate several in a row.
3. **Follow** the progress live; edit the glossary and the compendium whenever the translation is paused. You can close the page: the job runs on the server.
4. **Preview** original and translation side by side, then **Download** the translated file.
5. **Usage** shows what the runs spent: calls, tokens, time and cost, through API providers or the MCP harness.

## Configuration

`config.yaml` (repo root, mounted read-only) is applied at startup:

```yaml
providers:                 # upserted by name; skipped if their key is missing from .env
  - name: OpenRouter
    type: openrouter
    api_key_env: OPENROUTER_API_KEY
    params:
      requests_per_second: 0.25   # per-provider overrides: max_concurrency, max_retries, ...
  - name: OpenAI
    type: openai
    api_key_env: OPENAI_API_KEY

translation:               # defaults for every job
  max_concurrency: 2       # chapters translated in parallel
  chunk_tokens: 1000       # text per call (300–3000); short PDF pages are grouped up to it
  max_parallel_books: 1    # these three are also set from the UI, which writes them here
  max_glossary_terms: 150  # glossary terms per prompt (0 = all the passage names)
  max_compendium_entries: 60
  requests_per_second: 0.5
  llm_max_retries: 5       # SDK retries with backoff on 429/5xx
  chain_retries: 3         # retries of a whole call (invalid structured output)
  enable_review: true

pricing:
  models:                  # models shown in the cost estimate
    openai: [gpt-4.1-nano, gpt-4.1-mini, gpt-5.4-mini, gpt-6-luna]
```

Without a `providers:` section, one provider is created per known key in `.env` (OpenAI, OpenRouter, Anthropic). Providers can also be added and edited from the **Providers** page.

| Provider | Type | Notes |
| --- | --- | --- |
| OpenAI | `openai` | GPT-4.1, GPT-5.x, GPT-6, o-series (reasoning models handled automatically) |
| Anthropic | `anthropic` | Claude models |
| OpenRouter | `openrouter` | Hundreds of models, many free (`:free`), prices read from the listing |
| Ollama | `ollama` | Local models, listed from the Ollama server |
| Custom | `custom` | Any OpenAI-compatible endpoint (vLLM, LM Studio, Together, …) |
| Fake | `fake` | Offline test provider, deterministic output, no key |

## Architecture

```text
├── frontend/              React 19 + Vite + Tailwind v4 (Bun)
│   └── src/               pages (upload, translate, library, providers, preview), components, API client
├── backend/               FastAPI + LangChain/LangGraph + SQLAlchemy (SQLite)
│   ├── app/agents/        analyzer, translator, reviewer, chapter graph, glossary, compendium
│   ├── app/services/      job runner and queue, documents (EPUB/PDF), chunker, persistence, pricing
│   ├── app/api/           REST + WebSocket
│   ├── app/harness/       the harness provider: model calls as requests an MCP client answers
│   └── tests/             pytest, scripted fake LLMs (no network)
├── mcp-server/            MCP server: an agent harness (Claude Code, …) as the model
├── docs/                  diagram and screenshots
├── config.yaml            providers and defaults
└── docker-compose*.yml    production + development override
```

Developer notes (commands, architecture in depth, conventions) are in [CLAUDE.md](CLAUDE.md).

## Development

```bash
DC="docker compose -f docker-compose.yml -f docker-compose.dev.yml"
$DC run --rm --no-deps backend pytest            # backend tests
$DC run --rm --no-deps backend pytest -m live    # real-provider smoke tests (uses API quota)
$DC run --rm frontend bun run lint               # frontend lint
./format.ps1                                     # isort, black, ruff, eslint, tsc
```

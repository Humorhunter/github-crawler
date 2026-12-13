# github-crawler

A local crawler that discovers GitHub users' personal homepages served at
`https://<user>.github.io`, summarizes each page with a small local LLM, and
makes the results searchable.

## Objective

Make it simple to search for and discover personal homepages of interest
(e.g. people working on a topic or using a particular technology), without
manually browsing GitHub profiles.

## Scope and decisions

| Topic | Decision |
| --- | --- |
| Discovery | Enumerate users via GitHub API `/users?since=` cursor |
| Target | Root user site `https://<user>.github.io/` only |
| Scale | A few thousand users per run, single machine |
| Rendering | Static HTTP only; no headless browser |
| Politeness | Honor `robots.txt`, rate-limit, identify the crawler |
| Summary | English summary + structured tags, small local LLM |
| Storage / search | SQLite + FTS5 (BM25 keyword search) |
| Dedup | One record per normalized host |
| Queue | Resumable cursor + idempotent upserts; retries on failure |

Non-goals for the MVP: project pages (`<user>.github.io/<repo>`), semantic
vector search, distributed crawling, web UI.

## Quick start

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
./scripts/download_model.sh

python -m ghcrawler init
python -m ghcrawler crawl --max-users 200
python -m ghcrawler search "distributed systems" --limit 10
python -m ghcrawler stats
```

`scripts/download_model.sh` fetches the Qwen3-4B GGUF (~2.4 GB) into `models/`
through `HF_ENDPOINT` (defaults to `https://hf-mirror.com`). `models/`, `data/`
and `.venv/` are gitignored.

To build `llama-cpp-python` with CUDA:

```bash
CMAKE_ARGS="-DGGML_CUDA=on -DCMAKE_CUDA_ARCHITECTURES=80" \
  pip install --force-reinstall --no-cache-dir llama-cpp-python
```

Without a GitHub token the API allows 60 requests/hour; each request returns up
to 100 users, so a few thousand users are still reachable. The crawl stops
cleanly on the limit, records the cursor, and resumes on the next run. Set
`GITHUB_TOKEN` or pass `--token` to use 5,000 requests/hour.

Other commands:

```bash
python -m ghcrawler crawl --max-users 50 --no-summarize
python -m ghcrawler summarize --limit 20
python -m ghcrawler list --state valid --limit 20
python -m ghcrawler search "rust" --topic compiler --tech postgres --json
```

## Architecture

```mermaid
flowchart LR
    A[GitHub API<br/>/users?since] --> B[Candidate<br/>login]
    B --> C[Probe<br/>https://login.github.io/]
    C -->|404 / NXDOMAIN| X[Record invalid]
    C -->|200 + meaningful HTML| D[Fetch & extract<br/>main text + metadata]
    D --> E[Summarize<br/>local LLM -> JSON]
    E --> F[(SQLite<br/>sites / pages / summaries)]
    F --> G[FTS5 index]
    G --> H[Search CLI]
    C --> S[(attempts / stats)]
    D --> S
    E --> S
```

Probing the URL directly does not consume GitHub API quota and is cheap for a
few thousand users. The repo check (`GET /users/{login}/repos`) is intentionally
not used in the MVP.

## Pipeline

### 1. Discovery

- Walk `GET /users?since=<cursor>&per_page=100`. This endpoint is ordered by
  user id and has no 1000-result cap (unlike `/search/users`).
- Persist `cursor` (last user id) in `kv` after every batch so a run can resume.
- With an authenticated token the limit is 5,000 requests/hour, i.e. up to
  500,000 users/hour in theory. Stay around 1 request/second to avoid secondary
  rate limits, and sleep until `X-RateLimit-Reset` when remaining hits 0.
- On `403`/`429`, back off with jitter and resume from the persisted cursor.
- `login` is case-insensitive; normalize the host to lowercase.

### 2. Probe and validate

For each login, request `https://<login>.github.io/`:

- Treat DNS failure, `404`, and `410` as "no site".
- Treat `5xx`, timeouts, and connection resets as retryable errors.
- Follow at most 3 redirects. Store `final_url`; do not recurse past the root.
  A redirect to a custom domain is recorded but not expanded in the MVP.
- A page is **valid** only if all hold:
  - HTTP `200`
  - `Content-Type` is HTML
  - extracted main text length >= 200 characters
  - it is not a GitHub Pages placeholder/404 page (match known marker strings)
- Fetch and cache `https://<host>/robots.txt`; honor `Disallow` and
  `Crawl-delay`. Record `blocked` when disallowed.

### 3. Fetch and extract

- Static GET with a clear User-Agent, 10s connect / 30s total timeout, and a
  2 MB HTML cap.
- Extract main content with `trafilatura`; fall back to `readability-lxml` +
  `BeautifulSoup`.
- Capture `title`, meta description, `lang`, canonical URL, and outbound links.
- Strip scripts, styles, nav, and footer; collapse whitespace.
- Store extracted text (cap at ~200k chars) and a `text_hash` to skip unchanged
  pages on re-runs.

### 4. Summarize

- Input: title + meta description + extracted text, truncated to ~8k tokens.
  For longer pages, summarize chunks and merge (map-reduce), or keep the first
  N tokens plus headings.
- Output: strict JSON (see schema below) using constrained decoding
  (Ollama `format` / llama.cpp grammar), temperature 0.1-0.3.
- Validate JSON; on failure, retry once with a repair prompt, then mark the
  summary as failed and keep the page for later retry.
- Store `model` and `prompt_version` so summaries can be regenerated and
  compared.

Recommended JSON schema:

```json
{
  "summary": "2-4 factual sentences in English",
  "topics": ["up to 6 short lowercase tags"],
  "tech_stack": ["only technologies explicitly mentioned"],
  "content_type": "blog | portfolio | resume | project | academic | other",
  "lang": "page language code",
  "contact": { "email": "or null", "links": ["relevant personal links"] }
}
```

### 5. Store and index

SQLite in WAL mode. Use `INSERT ... ON CONFLICT ... DO UPDATE` everywhere so
re-runs are idempotent.

```sql
CREATE TABLE users (
  github_id   INTEGER PRIMARY KEY,
  login       TEXT NOT NULL UNIQUE,
  enriched_at TEXT
);

CREATE TABLE sites (
  id              INTEGER PRIMARY KEY,
  host            TEXT NOT NULL UNIQUE,      -- lowercased <login>.github.io
  login           TEXT NOT NULL,
  url             TEXT NOT NULL,
  final_url       TEXT,
  state           TEXT NOT NULL,             -- pending|valid|invalid|blocked|error
  http_status     INTEGER,
  title           TEXT,
  description     TEXT,
  lang            TEXT,
  content_hash    TEXT,
  first_seen_at   TEXT NOT NULL,
  last_checked_at TEXT
);

CREATE TABLE pages (
  id            INTEGER PRIMARY KEY,
  site_id       INTEGER NOT NULL REFERENCES sites(id),
  url           TEXT NOT NULL UNIQUE,
  path          TEXT NOT NULL DEFAULT '/',
  http_status   INTEGER,
  content_type  TEXT,
  etag          TEXT,
  last_modified TEXT,
  text          TEXT,
  text_hash     TEXT,
  fetched_at    TEXT,
  UNIQUE (site_id, path)
);

CREATE TABLE summaries (
  id             INTEGER PRIMARY KEY,
  page_id        INTEGER NOT NULL REFERENCES pages(id),
  model          TEXT NOT NULL,
  prompt_version TEXT NOT NULL,
  summary        TEXT NOT NULL,
  topics         TEXT,        -- JSON array
  tech_stack     TEXT,        -- JSON array
  content_type   TEXT,
  contact        TEXT,        -- JSON object
  lang           TEXT,
  created_at     TEXT NOT NULL,
  UNIQUE (page_id, model, prompt_version)
);

CREATE TABLE attempts (
  id         INTEGER PRIMARY KEY,
  kind       TEXT NOT NULL,   -- enumerate|probe|fetch|summary
  target     TEXT NOT NULL,
  outcome    TEXT NOT NULL,   -- ok|not_found|blocked|invalid|error
  detail     TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE kv (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE VIRTUAL TABLE search_fts USING fts5(
  host, title, summary, topics, tech_stack, content_type, body,
  tokenize = 'unicode61'
);
```

`search_fts` is refreshed from the upserted rows. Rank with `bm25()` and give
`title` and `summary` higher weights than `body`.

### 6. Search

A small CLI over FTS5 plus structured filters:

```text
python -m ghcrawler search "distributed systems" --topic rust --tech postgres --limit 20
python -m ghcrawler search "compiler research" --content-type academic --json
python -m ghcrawler stats
```

Each result shows `host`, `title`, a summary snippet, and the URL.

## Metrics

The two counters requested in the original design are tracked per run and
cumulatively:

- `users_enumerated` — users returned by the GitHub API.
- `sites_probed` — candidate URLs actually requested.
- `valid_sites` — distinct hosts with `state = valid`.
- `probe_404`, `blocked`, `fetch_errors`, `summary_ok`, `summary_fail`.
- `valid_rate = valid_sites / sites_probed`.

"Attempts" is reported per stage (`probe`, `fetch`, `summary`) rather than as a
single number, because the stages fail for different reasons. Counts are derived
from `attempts`; cursor and run metadata live in `kv`.

## Politeness and limits

- User-Agent: `github-io-homepage-crawler/0.1 (+<contact>)`.
- Global concurrency: 8-16 HTTP workers; one in-flight request per host.
- Minimum 1s between requests to the same host (root-only crawling makes this
  mostly moot).
- Honor `robots.txt` (cached ~24h) and `Retry-After`.
- Exponential backoff with jitter on `429`/`5xx`; cap retries at 3.
- Checkpoint the GitHub cursor frequently; never restart a large run from zero.
- Crawl only public pages, store minimal data, and honor deletion requests.

## Recommended summary LLM (<= 8 GB VRAM)

Primary recommendation: **Qwen3-4B-Instruct-2507** (Q4_K_M, ~2.5-3 GB). It is
non-thinking (fast), good at instruction following and JSON output, and leaves
plenty of VRAM for an 8k-token context on an 8 GB card. Run it with Ollama or
llama.cpp.

| Model | Size (Q4) | Context | Notes |
| --- | --- | --- | --- |
| **Qwen3-4B-Instruct-2507** | ~2.5 GB | 262k | Best default; strong JSON, fast |
| Gemma 3 4B IT (QAT q4) | ~3.3 GB | 128k | Strong summarization, good multilingual |
| Phi-4-mini-instruct (3.8B) | ~2.5 GB | 128k | Good reasoning/structured output |
| Qwen2.5-7B-Instruct | ~4.7 GB | 32k | Higher quality, tight on 8 GB with long context |
| Llama 3.2 3B Instruct | ~2 GB | 128k | Ultra-light fallback |

Notes:

- Prefer the non-thinking/instruct variant for latency; disable reasoning
  traces so the output stays a clean JSON object.
- Use constrained/grammar decoding for the JSON schema, `temperature` 0.1-0.3,
  and max ~400 output tokens.
- Keep the model resident between requests and batch prompts when possible.
- No embedding model is needed for the MVP (FTS5 only).

## Configuration

Environment or a small TOML file:

```text
GITHUB_TOKEN=...              # see appendix
DB_PATH=data/crawler.sqlite
USER_AGENT=github-io-homepage-crawler/0.1 (+you@example.com)
HTTP_CONCURRENCY=12
REQUEST_TIMEOUT=30
MAX_USERS=5000
LLM_PROVIDER=ollama           # or llama.cpp
LLM_MODEL=qwen3:4b-instruct-2507
LLM_MAX_INPUT_TOKENS=8192
```

## Failure handling and resumability

- Every stage is retryable and idempotent; failures are recorded in `attempts`
  with enough detail to retry selectively.
- Unchanged pages (same `text_hash`) skip re-summarization unless the model or
  `prompt_version` changed.
- A run is safe to kill and restart; it resumes from the `kv` cursor and skips
  already-valid hosts.
- Optional: a `queue(kind, target, state, attempts, next_at)` table if retries
  need to be scheduled across runs.

## Milestones

1. **M0 — Discovery:** token setup, `/users?since` enumeration, cursor
   persistence, probe + validation, attempt counters.
2. **M1 — Storage & search:** extraction, SQLite upserts, FTS5 index,
   `search`/`stats` CLI over raw text.
3. **M2 — Summaries:** local LLM integration, JSON schema validation, summary
   storage, search over summaries and tags.
4. **M3 — Robustness:** resume/retry, robots caching, rate-limit handling,
   re-run/change detection.
5. **M4 — Optional:** project pages, off-site custom-domain following, vector
   search, simple web UI.

## Assumptions

- Root user sites only; project pages are out of scope for now.
- Summaries are always in English, even for non-English pages.
- Extracted text is stored; raw HTML is not.
- One machine, a few thousand users, SQLite.
- No JavaScript rendering.
- Custom-domain redirects are recorded but not crawled.

## Appendix: GitHub token

1. GitHub → Settings → Developer settings → Personal access tokens.
2. Create a **classic** token with no scopes (public read-only data is enough
   for `/users`). Fine-grained tokens are tied to selected repositories and are
   awkward for global user enumeration.
3. Export it as `GITHUB_TOKEN`; never commit it.
4. Authenticated limit: 5,000 requests/hour. Watch `X-RateLimit-Remaining` and
   `X-RateLimit-Reset`; back off before hitting zero to avoid secondary limits.

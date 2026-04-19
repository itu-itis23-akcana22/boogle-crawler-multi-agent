# Product Requirements Document — Boogle Web Crawler & Search Engine (HW2)

## Project Overview

Boogle is a self-contained web crawler and search engine that runs entirely on `localhost`. This document describes the product **as built in Homework 2**, where the development process employed a four-agent AI workflow. The codebase produced is identical in behavior to HW1 but was designed, reviewed, and documented through structured agent collaboration.

The system exposes two core capabilities — **indexing** (recursive web crawling) and **searching** (full-text relevance retrieval) — plus a real-time dashboard for observing system state.

---

## System Architecture

```
┌─────────────────────────────────────────────────────────┐
│                       Flask Server (app.py)             │
│   /api/index  /api/search  /api/status  /api/stop       │
└───────────────────┬─────────────────────────────────────┘
                    │
        ┌───────────┴──────────┐
        │                      │
  ┌─────▼──────┐        ┌──────▼──────┐
  │ crawler.py │        │  search.py  │
  │ BFS engine │        │ Score & rank│
  │ ThreadPool │        │ .data files │
  └─────┬──────┘        └─────────────┘
        │
  ┌─────▼──────────────────┐
  │      database.py        │
  │ SQLite (WAL mode)       │
  │ pages / queue / sessions│
  └─────────────────────────┘
        │
  ┌─────▼───────────────┐
  │  data/storage/*.data │
  │  Inverted index files│
  │  (one file per letter)│
  └──────────────────────┘
```

---

## Core Requirements

### `index(origin, k)`

Given a starting URL (`origin`) and a maximum depth `k`, the crawler performs a **breadth-first search** traversal of the web graph up to `k` hops from the origin URL. The same URL is never crawled twice (checked both in-memory via a per-session visited set and in the SQLite database).

**Implementation details:**
- Uses Python's built-in `urllib.request` for HTTP (no Requests, no Scrapy)
- Uses Python's built-in `html.parser` for HTML parsing (no BeautifulSoup)
- Runs inside a `ThreadPoolExecutor` with `MAX_WORKERS = 5` concurrent threads
- Back pressure: maximum in-memory queue depth of `MAX_QUEUE_SIZE = 500`; overflow is persisted to the SQLite `queue` table and reloaded when in-memory queue drains
- Rate limiting: `REQUEST_DELAY = 0.35 s` sleep per worker between requests
- Page size cap: `MAX_PAGE_SIZE = 2 MB` to avoid memory blowout on large pages
- HTTP request timeout: `REQUEST_TIMEOUT = 12 s`
- Depth cap enforced in the API layer: `0 ≤ depth ≤ 10`
- Optional `max_urls` parameter to bound total pages per session

**Resumability:** When a crawl is interrupted (server stop, manual stop), pending queue items are persisted to SQLite. On the next `start_crawl` call for the same origin, the crawler reloads from the queue, automatically resuming progress without re-crawling already-visited pages.

---

### `search(query)`

Given a search string, return all relevant pages as a list of **triples** `(relevant_url, origin_url, depth)` plus a relevance score and page title.

**How it works:**
1. The query is tokenized and normalized (lowercased, punctuation stripped).
2. For each query token, the system reads the corresponding letter-shard file (`data/storage/<first_letter>.data`).
3. Each entry in the `.data` file has the format: `word url origin_url depth frequency`.
4. A relevance score is computed per URL: `score = (frequency × 10) + 1000 − (depth × 5)`.
5. Scores across all query tokens are summed per URL, then results are sorted descending by score.

**Concurrent access:** Search reads append-only flat files and the SQLite database, both of which support concurrent reads. This means search can be called while a crawl is still writing new entries — results will reflect whatever has been indexed so far, without any locking required from the search side.

**Autocomplete:** A prefix-scan of the `.data` files powers a live autocomplete dropdown.

---

## API Endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| `POST` | `/api/index` | Start a crawl: `{ url, depth, max_urls? }` → `{ session_id, status }` |
| `GET` | `/api/search?q=<query>` | Search with relevance scoring → list of result triples |
| `GET` | `/search?query=<query>&sortBy=relevance` | Alternate search endpoint (homework format) |
| `GET` | `/api/status` | Live crawler status: jobs, queue depth, throttling, total pages |
| `POST` | `/api/stop` | Stop a crawl: `{ session_id }` |
| `GET` | `/api/autocomplete?q=<prefix>` | Autocomplete suggestions |
| `POST` | `/api/clear` | Wipe all data (pages, queue, sessions, storage files) |
| `GET` | `/api/random-word` | Return a random indexed word (powers "I'm Feeling Lucky") |

---

## UI / Dashboard

Two HTML pages are served:

**`/` — Search Page (`index.html`)**
- Search bar with live autocomplete
- "I'm Feeling Lucky" random word seeder
- Paginated, card-based result list with title, URL, origin, depth, and relevance score
- Auto-refreshing mini status badge showing live page count

**`/admin` — Admin Dashboard (`admin.html`)**
- Start new crawl (URL + depth + optional max URL limit)
- Live status panel: active jobs, queue depth, back-pressure indicator, total pages indexed
- Per-session control (stop individual crawls)
- Danger zone: clear all data
- Auto-refresh every 3 seconds without page reload

---

## Data Model

### SQLite Tables

**`pages`** — one row per successfully crawled URL
```
id, url (UNIQUE), origin_url, depth, title, body_text, crawled_at
```

**`queue`** — pending URLs for resumable crawls
```
id, url, origin_url, depth, session_id, status ('pending')
```

**`crawl_sessions`** — metadata per crawl job
```
id, origin_url, max_depth, status ('running'|'done'|'stopped'|'error'), created_at, pages_crawled
```

### Flat-File Inverted Index

`data/storage/<letter>.data` — append-only, one entry per (word, url) occurrence:
```
<word> <url> <origin_url> <depth> <frequency>
```

---

## Technical Constraints

- Python 3.11+; standard library only for crawl/parse logic
- `flask` is the only third-party dependency (`requirements.txt`)
- SQLite with WAL journal mode and per-thread connections for safe concurrent access
- Single command startup: `python app.py` → `http://localhost:5090`
- No Docker, no external services, no databases other than SQLite

---

## Non-Functional Requirements

| Concern | Approach |
|---------|----------|
| Concurrency | `ThreadPoolExecutor(5)` + thread-local SQLite connections |
| Back pressure | In-memory queue cap (500 items) + DB overflow spill |
| Rate limiting | 350 ms sleep per worker thread |
| Deduplication | In-memory visited set per session + SQLite `pages.url UNIQUE` |
| Resumability | Pending queue rows survive server restart |
| Search concurrency | Reads only; no locks needed against crawler writes |

---

## Multi-Agent Development Process

This project was built using a four-agent AI workflow:

| Agent | Role |
|-------|------|
| **BackendAgent** | Designed and implemented `crawler.py`, `database.py`, `search.py`, `normalize.py`, `parser.py`, `app.py` |
| **FrontendAgent** | Designed and implemented `templates/index.html`, `templates/admin.html`, `static/style.css` |
| **ReviewerAgent** | Audited code for correctness, concurrency safety, edge cases, and alignment with requirements |
| **WriterAgent** | Produced `readme.md`, `product_prd.md`, `recommendation.md`, `multi_agent_workflow.md` |

See `multi_agent_workflow.md` for the full agent interaction log and design decisions.

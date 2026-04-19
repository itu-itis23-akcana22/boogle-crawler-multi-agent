# Boogle — Web Crawler & Search Engine

Boogle is a self-contained BFS web crawler and full-text search engine that runs entirely on `localhost`. It indexes HTML pages from any starting URL and lets you search the resulting corpus through a Google-style search interface. No external databases, no Docker, no cloud services — just Python and a browser.

---

## Architecture Overview

```
┌─────────────────────────────────────────────────────────┐
│                   Flask Server (app.py)                  │
│  / (search UI)   /admin (dashboard)   /api/* (REST)     │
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

| File | Responsibility |
|------|---------------|
| `app.py` | Flask server. All API routes and HTML page routes. |
| `crawler.py` | BFS crawl engine. `ThreadPoolExecutor`, back-pressure, resumability. |
| `database.py` | SQLite layer. Thread-safe via `threading.local()`. WAL journal mode. |
| `search.py` | Inverted-index search, autocomplete, and random-word. |
| `parser.py` | HTML parser (`html.parser` only). Extracts title, text, and links. |
| `normalize.py` | Tokenization, lowercasing, punctuation stripping, stopword removal. |
| `templates/index.html` | Search page with autocomplete and paginated results. |
| `templates/admin.html` | Admin dashboard for starting/stopping crawls and clearing data. |
| `static/style.css` | Shared dark-mode stylesheet (Inter font, CSS custom properties). |

---

## Prerequisites

- Python 3.11 or later
- `pip` (comes with Python)

No other system dependencies are required.

---

## Setup & Installation

```bash
# 1. Navigate to the project directory
cd hw2

# 2. (Recommended) Create and activate a virtual environment
python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS/Linux:
source .venv/bin/activate

# 3. Install the only dependency
pip install flask

# 4. Start the server
python app.py
```

The server starts on **http://localhost:5090**.

---

## How to Use

### Start a crawl (Admin Dashboard)

1. Open **http://localhost:5090/admin**
2. Enter a start URL (e.g., `https://en.wikipedia.org/wiki/Web_crawler`)
3. Set **Depth** (1–10) — controls how many BFS hops from the origin
4. Optionally set **Max URLs** to cap the total pages per session
5. Click **Start Crawl**

The live status panel refreshes every 3 seconds and shows pages indexed, queue depth, and whether back pressure is active.

### Search indexed content

1. Open **http://localhost:5090**
2. Type a query in the search box — autocomplete suggestions appear as you type
3. Press **Search** or hit Enter
4. Results are ranked by relevance score and paginated at 20 per page
5. Click **I'm Feeling Lucky** to search a random indexed word

### Stop a crawl

In the Admin Dashboard, click **■ Stop** next to any active job.

### Clear all data

In the Admin Dashboard's **Danger Zone**, click **Clear All Data** and confirm. This stops all active crawlers, wipes the SQLite database, and deletes all inverted index files.

---

## How Back Pressure Works

The in-memory BFS queue is capped at **500 items**. When the queue exceeds this limit, overflow URLs are written to the SQLite `queue` table (back pressure spill). The crawler reads back from SQLite when the in-memory queue falls below 50 items. While spilling, the session's `throttling` flag is set, which is reflected in the Admin Dashboard as an orange badge.

---

## How Search Works While Indexing Is Active

Search is fully concurrent with indexing — you can search at any point during a crawl and results will reflect whatever has been indexed so far.

**Why this works without locking:**

The inverted index is stored in append-only flat files (`data/storage/<letter>.data`). The crawler only ever *appends* to these files; it never rewrites or truncates them. Search only ever *reads* them. Because the OS appends atomically at the file level and Python's file reads see the last-committed data, there is no risk of a search thread reading a corrupted state. The only edge case — a partial line at the very end of a file written by a concurrent crawler — is handled by the `len(parts) < 5` guard in `search.py`, which silently skips any malformed entry.

**Design trade-off acknowledged:**

The append-only approach means a URL indexed in one crawl will accumulate multiple entries over time if it is encountered again. For a prototype this is acceptable; in production the index would need a merge/compaction step or an MVCC-capable store (e.g., SQLite FTS5, Lucene) to give consistent point-in-time query snapshots.

**Alternative designs considered:**

| Approach | Pros | Cons |
|----------|------|------|
| Read/write lock per `.data` file | Strict consistency | Blocks search whenever crawler writes (throughput penalty) |
| Separate read replica (snapshot) | Zero contention | Stale results; extra memory/disk |
| SQLite WAL (used for `pages` table) | Built-in MVCC; readers never block writers | Requires all index data in SQLite, losing the fast append-file advantage |
| Current: append-only flat files | Zero locking; search always available | Slightly stale for the last few bytes; duplicate entries accumulate |

The current approach prioritises **search availability** — a search issued mid-crawl always returns a result, just not the newest 350 ms of progress.

---

## How Resumability Works

Every URL the crawler cannot fit into the in-memory queue (because it is at the 500-item cap) is persisted to the `queue` table in SQLite. If the server is restarted while a crawl is in progress:

1. On the **next** `POST /api/index` call with the same origin URL, `start_crawl` detects pending rows in the `queue` table for that session and loads them back into memory.
2. The visited set is rebuilt from the `pages` table (all already-crawled URLs for that origin), preventing any URL from being re-fetched.
3. The crawl continues from exactly where it left off.

**Auto-resume on server restart:** When `app.py` starts, it calls `db.get_running_sessions()` and automatically resumes any session that was marked `running` at shutdown. This means a clean server restart picks up all in-progress crawls without any manual `POST /api/index` call.

---

## API Quick Reference

| Method | Endpoint | Description |
|--------|----------|-------------|
| `POST` | `/api/index` | Start a crawl: `{ url, depth, max_urls? }` → `{ session_id, status, origin_url, max_depth }` |
| `GET` | `/api/search?q=<query>` | Search: → `{ query, count, results: [...] }` |
| `GET` | `/search?query=<query>&sortBy=relevance` | Alternate search endpoint (homework-compatible) |
| `GET` | `/api/status` | System state: jobs, queue depth, total pages, throttling |
| `POST` | `/api/stop` | Stop a session: `{ session_id }` → `{ stopped, session_id }` |
| `GET` | `/api/autocomplete?q=<prefix>` | Autocomplete: `{ suggestions: [...] }` |
| `POST` | `/api/clear` | Wipe all data (stops crawlers first) |
| `GET` | `/api/random-word` | Return a random indexed word: `{ word }` |

### Result object format

```json
{
  "url": "https://example.com/page",
  "origin_url": "https://example.com",
  "depth": 2,
  "title": "Page Title",
  "relevance_score": 1020
}
```

### Relevance scoring formula

```
score = (frequency × 10) + 1000 − (depth × 5)
```

Scores are summed per URL across all query tokens for multi-word searches.

---

## Data Files

| Path | Description |
|------|-------------|
| `data/boogle.db` | SQLite database (pages, queue, crawl_sessions) |
| `data/storage/<letter>.data` | One inverted-index file per first letter of word |

The `.data` files are append-only, one entry per line:

```
<word> <url> <origin_url> <depth> <frequency>
```

---

## Known Limitations

- **Single machine only.** No distributed crawling; all workers run in the same process.
- **No deduplication across sessions.** Two sessions starting from different origins can index the same URL.
- **Inverted index is append-only.** Entries are never updated; if a page is re-crawled, new entries are appended, inflating scores slightly.
- **No HTTPS certificate validation.** `urllib` is used without SSL verification customization; pages on hosts with invalid certificates may fail silently.
- **No robots.txt respect.** The crawler does not parse or honor `robots.txt` files.
- **Rate limiting is per-worker.** With `MAX_WORKERS=5` and a 350ms delay, the effective crawl rate is up to ~14 pages/second under ideal conditions.

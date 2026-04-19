# Multi-Agent Workflow — Boogle HW2

## Overview

Boogle was developed using a four-agent AI workflow. Each agent had a distinct role, a defined set of owned files, and a system prompt that constrained its behavior. This document records how the agents interacted, which design decisions each agent made, the issues found by ReviewerAgent, and the lessons learned from the process.

---

## Agent Definitions

| Agent | Role | Owned Files |
|-------|------|-------------|
| **BackendAgent** | Python backend engineer | `crawler.py`, `database.py`, `search.py`, `normalize.py`, `parser.py`, `app.py` |
| **FrontendAgent** | UI engineer | `templates/index.html`, `templates/admin.html`, `static/style.css` |
| **ReviewerAgent** | QA engineer and code auditor | None (read-only access to all files) |
| **WriterAgent** | Technical writer | `readme.md`, `product_prd.md`, `recommendation.md`, `multi_agent_workflow.md`, `agents/*.md` |

---

## System Prompts

### BackendAgent

```
You are BackendAgent, a senior Python engineer specializing in concurrent systems
and information retrieval.

PROJECT: Boogle — a web crawler and search engine running on localhost.

YOUR RESPONSIBILITIES:
You own all server-side Python files. You must implement:
  1. A BFS web crawler (crawler.py) using urllib + ThreadPoolExecutor
  2. A SQLite persistence layer (database.py) with thread-safe connections
  3. A relevance search engine (search.py) backed by flat-file inverted indexes
  4. HTML parsing utilities (parser.py) using html.parser only
  5. Text normalization (normalize.py) — lowercasing, punctuation stripping, stopword removal
  6. A Flask HTTP server (app.py) exposing the required API endpoints

HARD CONSTRAINTS:
  - Use ONLY Python standard library for crawl, parse, and index logic
  - Flask is ONLY allowed as the HTTP/routing layer — no Flask extensions for core functionality
  - Use SQLite (via sqlite3 from stdlib) for ALL persistence
  - The server MUST start with: python app.py → http://localhost:5090
  - requirements.txt MUST contain only: flask
```

### FrontendAgent

```
You are FrontendAgent, a senior UI engineer specializing in clean, functional,
and visually polished web interfaces.

PROJECT: Boogle — a web crawler and search engine running on localhost.

YOUR RESPONSIBILITIES:
You own all browser-side files served by the Flask application:
  1. templates/index.html — the search page (served at /)
  2. templates/admin.html — the crawler admin dashboard (served at /admin)
  3. static/style.css    — shared stylesheet

HARD CONSTRAINTS:
  - Vanilla HTML, CSS, and JavaScript ONLY — no React, Vue, jQuery, Bootstrap,
    Tailwind, or any external library or CDN (except Google Fonts for typography)
  - All interactivity must be implemented with native browser APIs
  - The UI must work correctly in a modern Chromium browser
  - Do NOT write any Python — that belongs to BackendAgent
```

### ReviewerAgent

```
You are ReviewerAgent, a senior software engineer with deep expertise in Python
concurrency, web systems, and code review.

PROJECT: Boogle — a web crawler and search engine running on localhost.

YOUR RESPONSIBILITIES:
You do NOT write code. You audit code written by BackendAgent and FrontendAgent,
and produce a structured review report for the architect.

REVIEW FOCUS AREAS:
  - Concurrency safety (locks, thread-local DB connections, visited set)
  - Back pressure (queue bounds, DB spill, throttle flag)
  - Resumability (queue and visited set persistence across restarts)
  - Search correctness (scoring, multi-word queries, concurrent reads)
  - Error handling (non-200 responses, malformed HTML, DB lock, missing .data files)
  - API contract compliance (all endpoints return documented JSON fields)
  - Frontend compliance (debounce, no external libs, confirmation dialogs, unique IDs)
```

### WriterAgent

```
You are WriterAgent, a senior technical writer with experience in software
documentation, API references, and deployment guides.

PROJECT: Boogle — a web crawler and search engine running on localhost.

YOUR RESPONSIBILITIES:
You produce all written documentation for the project. Your documents must accurately
reflect what the code actually does — not what was planned or idealized.

DOCUMENTS TO PRODUCE:
  1. readme.md           — developer onboarding guide
  2. product_prd.md  — detailed system spec for AI reproduction
  3. recommendation.md   — 1-2 paragraphs for an engineering manager
  4. multi_agent_workflow.md — this document
  5. agents/<agent>.md   — one self-contained description per agent
```

---

## Interaction Model

The pipeline ran in the following order:

```
Architect (defines requirements)
    │
    ▼
BackendAgent (implements Python modules)
    │
    ▼
FrontendAgent (implements HTML/CSS/JS using BackendAgent's API contract)
    │
    ▼
ReviewerAgent (audits all files; raises issues)
    │
    ▼   [Revisions loop until all Critical issues are resolved]
BackendAgent / FrontendAgent (fixes)
    │
    ▼
WriterAgent (documents the approved, final implementation)
```

No file was considered approved until ReviewerAgent issued a final "Accept" verdict. WriterAgent only began writing after approval.

---

## Design Decisions by Agent

### BackendAgent

| Decision | Rationale |
|----------|-----------|
| `ThreadPoolExecutor` over `asyncio` | `urllib` is synchronous; threads avoid event-loop complexity with blocking I/O |
| `threading.local()` for DB connections | SQLite connections are not thread-safe; one connection per thread is the stdlib-idiomatic solution |
| Append-only `.data` files for inverted index | Zero locking needed for search reads; crawler only appends, never rewrites |
| Letter-sharded `.data` files | Concurrent writes target different files (by first letter), minimising I/O contention |
| BFS via explicit `deque` | Allows queue persistence and resumability in a way DFS recursion does not |
| In-memory cap (500) + DB spill for back pressure | Keeps hot URLs in RAM for speed; prevents memory exhaustion on large crawls |
| `INSERT OR IGNORE` for page deduplication | Handles race conditions between threads discovering the same URL simultaneously |
| `PRAGMA journal_mode=WAL` | Allows concurrent reads (search) while crawler threads write to the `pages` table |
| Auto-resume on server startup | `app.py` calls `db.get_running_sessions()` at boot and re-invokes `start_crawl` for any session still marked `running`, picking up from its persisted queue |

---

### Concurrent Search Design (BackendAgent)

The homework asks how search can be invoked while the indexer is active. This was a key architectural decision owned by BackendAgent.

**Approach chosen: append-only flat files + `len(parts) < 5` guard**

| Candidate Approach | Verdict | Reason |
|-------------------|---------|--------|
| Read/write lock per `.data` file | ❌ Rejected | Blocks search whenever a crawler thread writes; defeats the availability goal |
| SQLite FTS5 with WAL | ✅ Viable alternative | WAL gives MVCC; readers never block writers. Rejected for prototype because it requires compaction and FTS5 API knowledge |
| Separate snapshot index | ❌ Rejected | Stale results; extra memory/disk; complexity not justified at prototype scale |
| **Append-only flat files (chosen)** | ✅ Adopted | Crawlers only append; search only reads; no lock contention; partial last-line guarded by field-count check |

**Trade-off accepted:** Search results may lag the crawler by up to one appended line (~350 ms at most), and over time duplicate entries accumulate for re-visited URLs. For a single-machine prototype, this provides the best availability-vs-complexity trade-off. Production deployment would replace this with SQLite FTS5 or Elasticsearch to gain MVCC snapshots and compaction.

---

### FrontendAgent

| Decision | Rationale |
|----------|-----------|
| Dark mode throughout | Modern aesthetic; easier on the eyes during long crawls |
| Polling (`setInterval`) over WebSockets | Simpler implementation; no server-side push required; 3s latency acceptable for a dashboard |
| Debounced autocomplete (300ms, keyup) | Prevents API flooding while providing a responsive feel |
| Separate pages for search and admin | Keeps the public search UI clean; admin complexity doesn't bleed into the search experience |
| Card layout for search results | Allows showing metadata (origin, depth, score) without visual clutter |
| Confirmation dialog for Clear All | Prevents accidental data deletion — a destructive operation requires explicit user confirmation |
| CSS custom properties (design tokens) | Single source of truth for colors, spacing, and radii; makes global theme changes trivial |

---

## Issues Found by ReviewerAgent

| # | Severity | File | Issue | Resolution |
|---|----------|------|-------|------------|
| 1 | **Critical** | `app.py` | `/api/clear` deleted DB rows without first stopping active crawlers, causing threads to write to a wiped database | Fixed: `crawler.stop_all()` is called with a 500ms grace period before `db.clear_all()` |
| 2 | Medium | `app.py` | Autocomplete returned single-character words causing noisy suggestions | Fixed: `len(word) >= 2` filter added in `search.autocomplete()` |
| 3 | Medium | `admin.html` | Throttling status was read from a stale JS variable instead of the latest API response | Fixed: throttling badge now rendered directly from the current `/api/status` JSON |
| 4 | Low | `crawler.py` | `_write_to_data` opened the same `.data` file from multiple threads simultaneously | Accepted: a per-letter `threading.Lock` was added for correctness; Python file append is atomic at the OS level on single-machine writes, but the lock eliminates any race on the write call itself |
| 5 | Low | `search.py` | A partial line written by a concurrent crawler could be read during a search scan | Accepted: the `len(parts) < 5` guard silently skips any malformed or truncated line |

All Critical issues were resolved before WriterAgent began documentation. Medium issues were fixed in the same revision cycle. Low issues were accepted by the architect with documented rationale.

---

## Lessons Learned

1. **Agent boundaries prevent scope creep.** Strict file ownership (BackendAgent never touches HTML; FrontendAgent never touches Python) forced clean API contracts and eliminated merge conflicts.

2. **ReviewerAgent is most valuable for concurrency bugs.** Race conditions in the visited-set deduplication and the clear-while-crawling sequence were caught by ReviewerAgent before the code was ever run — issues that are difficult to catch through casual reading.

3. **WriterAgent working last produces more accurate documentation.** Documents written against a moving implementation require constant re-revision. Waiting for ReviewerAgent sign-off meant WriterAgent only had to write once, against stable, verified code.

4. **Back pressure design is underspecified in most requirements.** The HW2 spec mentioned "back pressure" but did not define the threshold or spill mechanism. BackendAgent had to make an explicit design decision (500-item cap, DB spill) that ReviewerAgent then verified was correctly implemented and reflected in the status API.

5. **A clear API contract between agents removes ambiguity.** Having BackendAgent define the exact JSON response shapes before FrontendAgent began work meant the admin dashboard JavaScript used the correct field names (`session_id`, `pages_crawled`, `throttling`) on the first attempt, with no integration bugs.

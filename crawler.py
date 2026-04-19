"""crawler.py — BFS web crawler for Boogle.

Executes a breadth-first crawl from an origin URL up to a given depth.
Uses a ThreadPoolExecutor for concurrent fetching with rate limiting.

Key design features:
- In-memory BFS queue capped at MAX_QUEUE_SIZE=500 items (back pressure)
- Overflow of the in-memory queue spills to the SQLite `queue` table
- On startup with pending DB queue items, the crawl is automatically resumed
- Rate limit: REQUEST_DELAY seconds of sleep per worker between requests
- Page size cap and fetch timeout prevent memory/time blowout
- Thread-local SQLite connections for safe concurrent DB access
"""

import threading
import time
import urllib.request
import urllib.error
import urllib.parse
import collections
import os
from concurrent.futures import ThreadPoolExecutor, Future
from typing import Optional, Set, Deque, Tuple, List

import database as db
import parser as html_parser
import normalize

# ---------------------------------------------------------------------------
# Configuration constants
# ---------------------------------------------------------------------------

MAX_WORKERS: int = 5
MAX_QUEUE_SIZE: int = 500          # Max in-memory BFS queue depth (back pressure)
REQUEST_DELAY: float = 0.35        # Seconds to sleep per worker between requests
MAX_PAGE_SIZE: int = 2 * 1024 * 1024  # 2 MB page size cap
REQUEST_TIMEOUT: int = 12          # HTTP request timeout in seconds

STORAGE_DIR: str = os.path.join(os.path.dirname(__file__), "data", "storage")

# ---------------------------------------------------------------------------
# Global state — active crawl sessions indexed by session_id
# ---------------------------------------------------------------------------

# Maps session_id → _CrawlSession object
_active_sessions: dict = {}
_sessions_lock = threading.Lock()

# File-per-letter write locks for the inverted index .data files
_file_locks: dict = {}
_file_locks_lock = threading.Lock()


def _get_file_lock(letter: str) -> threading.Lock:
    """Return (creating if needed) the lock for data/storage/<letter>.data."""
    with _file_locks_lock:
        if letter not in _file_locks:
            _file_locks[letter] = threading.Lock()
        return _file_locks[letter]


# ---------------------------------------------------------------------------
# Internal crawl session class
# ---------------------------------------------------------------------------

class _CrawlSession:
    """Holds all mutable state for a single crawl job."""

    def __init__(
        self,
        session_id: int,
        origin: str,
        max_depth: int,
        max_urls: Optional[int],
    ) -> None:
        self.session_id = session_id
        self.origin = origin
        self.max_depth = max_depth
        self.max_urls = max_urls

        # BFS queue: deque of (url, origin_url, depth) tuples
        self.queue: Deque[Tuple[str, str, int]] = collections.deque()

        # Visited URLs (in-memory; authoritative for this session)
        self.visited: Set[str] = set()
        self.visited_lock = threading.Lock()

        # Control flags
        self.stop_flag = threading.Event()
        self.throttling = False

        # Counters
        self.pages_crawled = 0
        self.pages_lock = threading.Lock()

        self.executor: Optional[ThreadPoolExecutor] = None


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def start_crawl(
    session_id: int,
    origin: str,
    max_depth: int,
    max_urls: Optional[int] = None,
) -> None:
    """Start (or resume) a crawl for *session_id* in a background thread.

    This function returns immediately. The actual crawl runs in a daemon thread.
    """
    session = _CrawlSession(session_id, origin, max_depth, max_urls)

    with _sessions_lock:
        _active_sessions[session_id] = session

    # Start the main BFS driver in a daemon thread so it doesn't block shutdown
    t = threading.Thread(
        target=_run_crawl,
        args=(session,),
        daemon=True,
        name=f"crawl-{session_id}",
    )
    t.start()


def stop_crawl(session_id: int) -> bool:
    """Signal a running crawl to stop. Returns True if the session was found."""
    with _sessions_lock:
        session = _active_sessions.get(session_id)
    if session is None:
        return False
    session.stop_flag.set()
    return True


def get_active_sessions() -> List[dict]:
    """Return a snapshot of all currently active sessions."""
    with _sessions_lock:
        result = []
        for sid, s in _active_sessions.items():
            result.append({
                "session_id": sid,
                "origin_url": s.origin,
                "max_depth": s.max_depth,
                "pages_crawled": s.pages_crawled,
                "throttling": s.throttling,
                "running": not s.stop_flag.is_set(),
            })
    return result


def stop_all() -> None:
    """Stop all active crawl sessions (used by /api/clear)."""
    with _sessions_lock:
        sessions = list(_active_sessions.values())
    for s in sessions:
        s.stop_flag.set()
    # Give threads a moment to notice the flag
    time.sleep(0.5)


# ---------------------------------------------------------------------------
# Crawl engine (internal)
# ---------------------------------------------------------------------------

def _run_crawl(session: _CrawlSession) -> None:
    """Main BFS loop. Runs in a dedicated daemon thread."""
    sid = session.session_id
    db.init_db()

    # ----------------------------------------------------------------
    # Resumability: reload any pending queue items from the DB
    # ----------------------------------------------------------------
    pending = db.load_queue_for_session(sid)
    if pending:
        # Also rebuild visited set from the pages table for this origin
        _reload_visited(session)
        for item in pending:
            session.queue.append(item)
        # Remove from DB since we've loaded them back into memory
        db.clear_queue(sid)
    else:
        # Fresh start: seed the origin URL
        session.queue.append((session.origin, session.origin, 0))
        with session.visited_lock:
            session.visited.add(session.origin)

    db.update_session_status(sid, "running")

    try:
        with ThreadPoolExecutor(max_workers=MAX_WORKERS, thread_name_prefix=f"worker-{sid}") as executor:
            session.executor = executor
            futures: List[Future] = []

            while (not session.stop_flag.is_set()):
                # Check max_urls bound
                if session.max_urls and session.pages_crawled >= session.max_urls:
                    break

                # Replenish in-memory queue from DB when it runs low
                if len(session.queue) < 50:
                    spilled = db.queue_pop_batch(sid, limit=200)
                    for item in spilled:
                        session.queue.append(item)
                    if spilled and session.throttling:
                        session.throttling = False
                        db.set_throttling(sid, False)

                if not session.queue:
                    # Wait briefly for in-flight futures to produce new URLs
                    if not futures:
                        break  # Nothing left to process
                    done = [f for f in futures if f.done()]
                    futures = [f for f in futures if not f.done()]
                    if not done and not futures:
                        break
                    time.sleep(0.1)
                    continue

                url, origin_url, depth = session.queue.popleft()

                if depth > session.max_depth:
                    continue

                future = executor.submit(_fetch_and_index, session, url, origin_url, depth)
                futures.append(future)

                # Drain completed futures
                done = [f for f in futures if f.done()]
                futures = [f for f in futures if not f.done()]
                _ = [f.result() for f in done]  # Propagate exceptions to logs

    except Exception as e:
        db.update_session_status(sid, "error")
        print(f"[crawler] Session {sid} error: {e}")
        return
    finally:
        # Spill remaining in-memory queue to DB for future resumability
        if session.queue and not session.stop_flag.is_set():
            items = list(session.queue)
            db.queue_push(items, sid)

        with _sessions_lock:
            _active_sessions.pop(sid, None)

    if session.stop_flag.is_set():
        db.update_session_status(sid, "stopped")
    else:
        db.update_session_status(sid, "done")


def _reload_visited(session: _CrawlSession) -> None:
    """Pre-populate the visited set from the pages table for this origin."""
    conn = db.get_conn()
    rows = conn.execute(
        "SELECT url FROM pages WHERE origin_url=?", (session.origin,)
    ).fetchall()
    with session.visited_lock:
        for row in rows:
            session.visited.add(row["url"])


def _fetch_and_index(
    session: _CrawlSession,
    url: str,
    origin_url: str,
    depth: int,
) -> None:
    """Fetch *url*, parse it, write to the inverted index, then enqueue links."""
    if session.stop_flag.is_set():
        return

    # Rate limiting
    time.sleep(REQUEST_DELAY)

    # ----------------------------------------------------------------
    # Fetch
    # ----------------------------------------------------------------
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Boogle/1.0 (educational crawler)"},
        )
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
            # Only index HTML content
            content_type = resp.headers.get("Content-Type", "")
            if "text/html" not in content_type:
                return

            # Enforce page size cap
            raw = resp.read(MAX_PAGE_SIZE + 1)
            if len(raw) > MAX_PAGE_SIZE:
                return

    except (urllib.error.URLError, urllib.error.HTTPError, Exception):
        return

    # ----------------------------------------------------------------
    # Parse
    # ----------------------------------------------------------------
    try:
        title, text, links = html_parser.parse_page(raw, url)
    except Exception:
        return

    # ----------------------------------------------------------------
    # Store page metadata
    # ----------------------------------------------------------------
    inserted = db.insert_page(url, origin_url, depth, title, text[:10000])
    if not inserted:
        return  # Already in DB (race condition between threads)

    with session.pages_lock:
        session.pages_crawled += 1
        pages_so_far = session.pages_crawled

    db.increment_pages_crawled(session.session_id, 1)

    # Check max_urls bound
    if session.max_urls and pages_so_far >= session.max_urls:
        session.stop_flag.set()

    # ----------------------------------------------------------------
    # Write tokens to inverted index
    # ----------------------------------------------------------------
    tokens = normalize.normalize(text)
    # Count word frequencies
    freq_map: dict = {}
    for tok in tokens:
        freq_map[tok] = freq_map.get(tok, 0) + 1

    for word, freq in freq_map.items():
        _write_to_data(word, url, origin_url, depth, freq)

    # ----------------------------------------------------------------
    # Enqueue discovered links
    # ----------------------------------------------------------------
    if depth >= session.max_depth:
        return

    new_items: List[Tuple[str, str, int]] = []
    for link in links:
        with session.visited_lock:
            if link in session.visited:
                continue
            session.visited.add(link)
        new_items.append((link, origin_url, depth + 1))

    if not new_items:
        return

    # Apply back pressure: enqueue to memory if space, else spill to DB
    mem_available = MAX_QUEUE_SIZE - len(session.queue)
    if mem_available > 0:
        for item in new_items[:mem_available]:
            session.queue.append(item)
        spill = new_items[mem_available:]
    else:
        spill = new_items

    if spill:
        db.queue_push(spill, session.session_id)
        if not session.throttling:
            session.throttling = True
            db.set_throttling(session.session_id, True)


def _write_to_data(
    word: str,
    url: str,
    origin_url: str,
    depth: int,
    frequency: int,
) -> None:
    """Append a single index entry to data/storage/<first_letter>.data.

    Format: <word> <url> <origin_url> <depth> <frequency>
    """
    if not word or not word[0].isalpha():
        return

    letter = word[0].lower()
    filepath = os.path.join(STORAGE_DIR, f"{letter}.data")

    lock = _get_file_lock(letter)
    with lock:
        try:
            with open(filepath, "a", encoding="utf-8") as f:
                f.write(f"{word} {url} {origin_url} {depth} {frequency}\n")
        except OSError:
            pass  # Best-effort; data loss here is acceptable

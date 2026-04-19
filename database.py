"""database.py — SQLite persistence layer for Boogle.

Provides thread-safe database access via threading.local() so each thread
owns its own SQLite connection. Uses WAL journal mode for concurrent reads
(search) while crawler threads write.

Tables:
    pages           — one row per successfully fetched URL
    queue           — overflow queue for pending BFS URLs (back-pressure spill)
    crawl_sessions  — metadata per crawl job
"""

import sqlite3
import threading
import os
import time
from typing import List, Optional, Tuple, Any, Dict

# Default database path (can be overridden before calling init_db)
DB_PATH: str = os.path.join(os.path.dirname(__file__), "data", "boogle.db")

# Thread-local storage: one connection per thread
_local = threading.local()


def _ensure_data_dir() -> None:
    """Create the data/ and data/storage/ directories if they don't exist."""
    base = os.path.join(os.path.dirname(__file__), "data")
    os.makedirs(base, exist_ok=True)
    os.makedirs(os.path.join(base, "storage"), exist_ok=True)


def get_conn() -> sqlite3.Connection:
    """Return the SQLite connection for the current thread.

    Creates a new connection if one does not exist for this thread yet.
    The connection has WAL mode and a 15-second busy timeout enabled.
    """
    conn = getattr(_local, "conn", None)
    if conn is None:
        conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=15000")
        _local.conn = conn
    return conn


def init_db() -> None:
    """Create tables if they do not already exist. Call once at startup."""
    _ensure_data_dir()
    conn = get_conn()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS pages (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            url         TEXT    NOT NULL UNIQUE,
            origin_url  TEXT    NOT NULL,
            depth       INTEGER NOT NULL DEFAULT 0,
            title       TEXT    NOT NULL DEFAULT '',
            body_text   TEXT    NOT NULL DEFAULT '',
            crawled_at  TEXT    NOT NULL DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS queue (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            url         TEXT    NOT NULL,
            origin_url  TEXT    NOT NULL,
            depth       INTEGER NOT NULL DEFAULT 0,
            session_id  INTEGER NOT NULL,
            status      TEXT    NOT NULL DEFAULT 'pending'
        );

        CREATE TABLE IF NOT EXISTS crawl_sessions (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            origin_url      TEXT    NOT NULL,
            max_depth       INTEGER NOT NULL,
            max_urls        INTEGER,
            status          TEXT    NOT NULL DEFAULT 'running',
            created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
            pages_crawled   INTEGER NOT NULL DEFAULT 0,
            throttling      INTEGER NOT NULL DEFAULT 0
        );

        CREATE INDEX IF NOT EXISTS idx_pages_url       ON pages(url);
        CREATE INDEX IF NOT EXISTS idx_queue_session   ON queue(session_id, status);
    """)
    conn.commit()


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------

def insert_page(url: str, origin_url: str, depth: int, title: str, body_text: str) -> bool:
    """Insert a crawled page. Returns True if inserted, False if already exists."""
    conn = get_conn()
    try:
        conn.execute(
            """INSERT OR IGNORE INTO pages (url, origin_url, depth, title, body_text)
               VALUES (?, ?, ?, ?, ?)""",
            (url, origin_url, depth, title, body_text),
        )
        conn.commit()
        return conn.execute("SELECT changes()").fetchone()[0] > 0
    except sqlite3.Error:
        conn.rollback()
        return False


def count_pages() -> int:
    """Return total number of indexed pages."""
    conn = get_conn()
    row = conn.execute("SELECT COUNT(*) FROM pages").fetchone()
    return row[0] if row else 0


def get_page_title(url: str) -> str:
    """Return the stored title for *url*, or empty string."""
    conn = get_conn()
    row = conn.execute("SELECT title FROM pages WHERE url=?", (url,)).fetchone()
    return row["title"] if row else ""


# ---------------------------------------------------------------------------
# Queue (back-pressure spill)
# ---------------------------------------------------------------------------

def queue_push(items: List[Tuple[str, str, int]], session_id: int) -> None:
    """Persist a batch of (url, origin_url, depth) items to the DB queue."""
    conn = get_conn()
    conn.executemany(
        "INSERT INTO queue (url, origin_url, depth, session_id) VALUES (?, ?, ?, ?)",
        [(url, origin, depth, session_id) for url, origin, depth in items],
    )
    conn.commit()


def queue_pop_batch(session_id: int, limit: int = 100) -> List[Tuple[str, str, int]]:
    """Retrieve and delete up to *limit* pending items for *session_id*."""
    conn = get_conn()
    rows = conn.execute(
        """SELECT id, url, origin_url, depth FROM queue
           WHERE session_id=? AND status='pending' LIMIT ?""",
        (session_id, limit),
    ).fetchall()
    if not rows:
        return []
    ids = [r["id"] for r in rows]
    placeholders = ",".join("?" * len(ids))
    conn.execute(f"DELETE FROM queue WHERE id IN ({placeholders})", ids)
    conn.commit()
    return [(r["url"], r["origin_url"], r["depth"]) for r in rows]


def queue_depth(session_id: int) -> int:
    """Count pending queue items for *session_id* in the DB."""
    conn = get_conn()
    row = conn.execute(
        "SELECT COUNT(*) FROM queue WHERE session_id=? AND status='pending'",
        (session_id,),
    ).fetchone()
    return row[0] if row else 0


def total_queue_depth() -> int:
    """Count all pending queue items across all sessions."""
    conn = get_conn()
    row = conn.execute("SELECT COUNT(*) FROM queue WHERE status='pending'").fetchone()
    return row[0] if row else 0


def clear_queue(session_id: int) -> None:
    """Delete all pending queue items for *session_id*."""
    conn = get_conn()
    conn.execute("DELETE FROM queue WHERE session_id=?", (session_id,))
    conn.commit()


def load_queue_for_session(session_id: int) -> List[Tuple[str, str, int]]:
    """Load all pending queue items for *session_id* (used at resume time)."""
    conn = get_conn()
    rows = conn.execute(
        """SELECT url, origin_url, depth FROM queue
           WHERE session_id=? AND status='pending'""",
        (session_id,),
    ).fetchall()
    return [(r["url"], r["origin_url"], r["depth"]) for r in rows]


# ---------------------------------------------------------------------------
# Crawl sessions
# ---------------------------------------------------------------------------

def create_session(origin_url: str, max_depth: int, max_urls: Optional[int]) -> int:
    """Create a new crawl session row and return its id."""
    conn = get_conn()
    cursor = conn.execute(
        "INSERT INTO crawl_sessions (origin_url, max_depth, max_urls) VALUES (?, ?, ?)",
        (origin_url, max_depth, max_urls),
    )
    conn.commit()
    return cursor.lastrowid


def update_session_status(session_id: int, status: str) -> None:
    """Update the status field of a session ('running'|'done'|'stopped'|'error')."""
    conn = get_conn()
    conn.execute(
        "UPDATE crawl_sessions SET status=? WHERE id=?",
        (status, session_id),
    )
    conn.commit()


def increment_pages_crawled(session_id: int, n: int = 1) -> None:
    """Increment the pages_crawled counter for a session."""
    conn = get_conn()
    conn.execute(
        "UPDATE crawl_sessions SET pages_crawled=pages_crawled+? WHERE id=?",
        (n, session_id),
    )
    conn.commit()


def set_throttling(session_id: int, throttling: bool) -> None:
    """Set or clear the throttling flag on a session."""
    conn = get_conn()
    conn.execute(
        "UPDATE crawl_sessions SET throttling=? WHERE id=?",
        (1 if throttling else 0, session_id),
    )
    conn.commit()


def get_session(session_id: int) -> Optional[Dict[str, Any]]:
    """Return a dict for the given session, or None if not found."""
    conn = get_conn()
    row = conn.execute(
        "SELECT * FROM crawl_sessions WHERE id=?", (session_id,)
    ).fetchone()
    return dict(row) if row else None


def get_all_sessions() -> List[Dict[str, Any]]:
    """Return all sessions ordered by creation time descending."""
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM crawl_sessions ORDER BY created_at DESC"
    ).fetchall()
    return [dict(r) for r in rows]


def get_running_sessions() -> List[Dict[str, Any]]:
    """Return all sessions currently marked 'running'."""
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM crawl_sessions WHERE status='running'"
    ).fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# Maintenance
# ---------------------------------------------------------------------------

def clear_all() -> None:
    """Wipe all data from all tables. Called by /api/clear after stopping crawlers."""
    conn = get_conn()
    conn.executescript("""
        DELETE FROM pages;
        DELETE FROM queue;
        DELETE FROM crawl_sessions;
    """)
    conn.commit()

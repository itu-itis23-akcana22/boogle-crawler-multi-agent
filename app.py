"""app.py — Flask HTTP server for Boogle.

Exposes all API endpoints and serves the search and admin HTML pages.
Start with: python app.py → http://localhost:5090

All error responses are JSON: {"error": "<message>"}
"""

import os
import json
from flask import Flask, request, jsonify, render_template, abort

import database as db
import crawler
import search as search_engine

# ---------------------------------------------------------------------------
# App setup
# ---------------------------------------------------------------------------

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

app = Flask(
    __name__,
    template_folder=os.path.join(BASE_DIR, "templates"),
    static_folder=os.path.join(BASE_DIR, "static"),
)

# ---------------------------------------------------------------------------
# Page routes
# ---------------------------------------------------------------------------

@app.route("/")
def index():
    """Serve the search page."""
    return render_template("index.html")


@app.route("/admin")
def admin():
    """Serve the admin dashboard."""
    return render_template("admin.html")


# ---------------------------------------------------------------------------
# API — Crawl control
# ---------------------------------------------------------------------------

@app.route("/api/index", methods=["POST"])
def api_index():
    """Start a new crawl.

    Body (JSON): { url, depth, max_urls? }
    Response:    { session_id, status, origin_url, max_depth }
    """
    data = request.get_json(silent=True) or {}
    url = data.get("url", "").strip()
    depth = data.get("depth", 2)
    max_urls = data.get("max_urls")

    if not url:
        return jsonify({"error": "url is required"}), 400

    # Normalize URL
    if not url.startswith(("http://", "https://")):
        url = "https://" + url

    # Clamp depth to [0, 10]
    try:
        depth = max(0, min(10, int(depth)))
    except (TypeError, ValueError):
        return jsonify({"error": "depth must be an integer between 0 and 10"}), 400

    # Validate max_urls
    if max_urls is not None:
        try:
            max_urls = int(max_urls)
            if max_urls <= 0:
                max_urls = None
        except (TypeError, ValueError):
            max_urls = None

    session_id = db.create_session(url, depth, max_urls)
    crawler.start_crawl(session_id, url, depth, max_urls)

    return jsonify({
        "session_id": session_id,
        "status": "running",
        "origin_url": url,
        "max_depth": depth,
    }), 202


@app.route("/api/stop", methods=["POST"])
def api_stop():
    """Stop a crawl session.

    Body: { session_id }
    Response: { stopped, session_id }
    """
    data = request.get_json(silent=True) or {}
    session_id = data.get("session_id")
    if session_id is None:
        return jsonify({"error": "session_id is required"}), 400

    try:
        session_id = int(session_id)
    except (TypeError, ValueError):
        return jsonify({"error": "session_id must be an integer"}), 400

    stopped = crawler.stop_crawl(session_id)
    if not stopped:
        # Session may already be done; update its status anyway
        sess = db.get_session(session_id)
        if sess and sess["status"] == "running":
            db.update_session_status(session_id, "stopped")
        stopped = sess is not None

    return jsonify({"stopped": stopped, "session_id": session_id})


@app.route("/api/clear", methods=["POST"])
def api_clear():
    """Wipe all indexed data, queue, and sessions.

    Stops all active crawlers first to prevent orphaned threads writing to
    a cleared database.

    Response: { cleared: true, message: "..." }
    """
    # Stop all active crawlers before clearing
    crawler.stop_all()

    # Clear storage .data files
    storage_dir = os.path.join(BASE_DIR, "data", "storage")
    cleared_files = 0
    if os.path.isdir(storage_dir):
        for fname in os.listdir(storage_dir):
            if fname.endswith(".data"):
                try:
                    os.remove(os.path.join(storage_dir, fname))
                    cleared_files += 1
                except OSError:
                    pass

    db.clear_all()

    return jsonify({
        "cleared": True,
        "message": f"All data cleared. Removed {cleared_files} index files.",
    })


# ---------------------------------------------------------------------------
# API — Search
# ---------------------------------------------------------------------------

@app.route("/api/search")
def api_search():
    """Search the index.

    Query param: q=<query>
    Response: { query, count, results: [{url, origin_url, depth, title, relevance_score}] }
    """
    query = request.args.get("q", "").strip()
    if not query:
        return jsonify({"query": query, "count": 0, "results": []})

    results = search_engine.search(query)
    return jsonify({
        "query": query,
        "count": len(results),
        "results": results,
    })


@app.route("/search")
def search_compat():
    """Alternate search endpoint compatible with homework format.

    Query params: query=<query>&sortBy=relevance
    Response: same as /api/search
    """
    query = request.args.get("query", "").strip()
    if not query:
        return jsonify({"query": query, "count": 0, "results": []})

    results = search_engine.search(query)
    return jsonify({
        "query": query,
        "count": len(results),
        "results": results,
    })


# ---------------------------------------------------------------------------
# API — Status
# ---------------------------------------------------------------------------

@app.route("/api/status")
def api_status():
    """Return live system state.

    Response: {
        active_crawlers, total_pages_indexed, queue_depth,
        jobs: [{session_id, origin_url, max_depth, pages_crawled, throttling, running}],
        sessions: [...all sessions...]
    }
    """
    active_jobs = crawler.get_active_sessions()
    all_sessions = db.get_all_sessions()
    total_pages = db.count_pages()
    q_depth = db.total_queue_depth()

    return jsonify({
        "active_crawlers": len(active_jobs),
        "total_pages_indexed": total_pages,
        "queue_depth": q_depth,
        "jobs": active_jobs,
        "sessions": all_sessions,
    })


# ---------------------------------------------------------------------------
# API — Autocomplete & Random Word
# ---------------------------------------------------------------------------

@app.route("/api/autocomplete")
def api_autocomplete():
    """Return autocomplete suggestions.

    Query param: q=<prefix>
    Response: { suggestions: ["word1", "word2", ...] }
    """
    prefix = request.args.get("q", "").strip()
    if not prefix:
        return jsonify({"suggestions": []})

    suggestions = search_engine.autocomplete(prefix)
    return jsonify({"suggestions": suggestions})


@app.route("/api/random-word")
def api_random_word():
    """Return a random indexed word (powers 'I'm Feeling Lucky').

    Response: { word: "..." } or { word: null }
    """
    word = search_engine.random_word()
    return jsonify({"word": word})


# ---------------------------------------------------------------------------
# Error handlers
# ---------------------------------------------------------------------------

@app.errorhandler(404)
def not_found(e):
    return jsonify({"error": "not found"}), 404


@app.errorhandler(405)
def method_not_allowed(e):
    return jsonify({"error": "method not allowed"}), 405


@app.errorhandler(500)
def internal_error(e):
    return jsonify({"error": "internal server error"}), 500


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    db.init_db()

    # Auto-resume: restart any sessions that were marked 'running' at shutdown.
    # These sessions have pending queue rows in SQLite and a visited set that
    # can be rebuilt from the 'pages' table — no URLs will be re-crawled.
    running = db.get_running_sessions()
    if running:
        print(f"[startup] Resuming {len(running)} interrupted crawl session(s)...")
        for sess in running:
            sid = sess["id"]
            print(f"[startup]   Resuming session #{sid} → {sess['origin_url']}")
            crawler.start_crawl(
                session_id=sid,
                origin=sess["origin_url"],
                max_depth=sess["max_depth"],
                max_urls=sess.get("max_urls"),
            )

    print("Boogle server starting on http://localhost:5090")
    print("  Search: http://localhost:5090/")
    print("  Admin:  http://localhost:5090/admin")
    app.run(host="0.0.0.0", port=5090, debug=False, threaded=True)

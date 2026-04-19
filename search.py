"""search.py — Relevance search and autocomplete for Boogle.

Reads the letter-sharded append-only .data files in data/storage/ to score
and rank results. Can run concurrently with active crawlers (reads only;
no locking against crawler writes).

Scoring formula per (word, URL) entry:
    score = (frequency × 10) + 1000 − (depth × 5)

Multi-word queries: scores are summed per URL across all query tokens.
Results are sorted descending by total score.
"""

import os
import random
from typing import List, Tuple, Dict, Optional

import normalize
import database as db

STORAGE_DIR: str = os.path.join(os.path.dirname(__file__), "data", "storage")

# Maximum number of autocomplete suggestions to return
AUTOCOMPLETE_LIMIT: int = 10


# ---------------------------------------------------------------------------
# Public interface
# ---------------------------------------------------------------------------

def search(query: str) -> List[Dict]:
    """Search the inverted index for *query*.

    Args:
        query: Raw user search string (may be multi-word).

    Returns:
        List of result dicts sorted by relevance_score descending:
            url, origin_url, depth, title, relevance_score
    """
    tokens = normalize.normalize_query(query)
    if not tokens:
        return []

    # Accumulate scores per URL: {url: {"score": int, "origin_url": str, "depth": int}}
    url_scores: Dict[str, Dict] = {}

    for token in tokens:
        if not token:
            continue
        letter = token[0].lower()
        if not letter.isalpha():
            continue
        filepath = os.path.join(STORAGE_DIR, f"{letter}.data")

        entries = _scan_file_for_word(filepath, token)
        for (url, origin_url, depth, freq) in entries:
            score = (freq * 10) + 1000 - (depth * 5)
            if url not in url_scores:
                url_scores[url] = {
                    "url": url,
                    "origin_url": origin_url,
                    "depth": depth,
                    "relevance_score": 0,
                }
            url_scores[url]["relevance_score"] += score

    if not url_scores:
        return []

    # Enrich with titles from SQLite
    results = list(url_scores.values())
    for r in results:
        r["title"] = db.get_page_title(r["url"]) or r["url"]

    # Sort by score descending
    results.sort(key=lambda x: x["relevance_score"], reverse=True)
    return results


def autocomplete(prefix: str) -> List[str]:
    """Return up to AUTOCOMPLETE_LIMIT words starting with *prefix*.

    Scans only the .data file whose first letter matches the prefix.
    """
    prefix = prefix.lower().strip()
    if not prefix or not prefix[0].isalpha():
        return []

    letter = prefix[0]
    filepath = os.path.join(STORAGE_DIR, f"{letter}.data")

    seen: set = set()
    suggestions: List[str] = []

    if not os.path.isfile(filepath):
        return []

    try:
        with open(filepath, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                parts = line.rstrip("\n").split(" ", 1)
                if not parts:
                    continue
                word = parts[0]
                if (
                    word.startswith(prefix)
                    and word not in seen
                    and len(word) >= 2
                ):
                    seen.add(word)
                    suggestions.append(word)
                    if len(suggestions) >= AUTOCOMPLETE_LIMIT:
                        break
    except OSError:
        pass

    return suggestions


def random_word() -> Optional[str]:
    """Return a random indexed word from any .data file, or None if no data."""
    if not os.path.isdir(STORAGE_DIR):
        return None

    files = [
        f for f in os.listdir(STORAGE_DIR)
        if f.endswith(".data") and os.path.getsize(os.path.join(STORAGE_DIR, f)) > 0
    ]
    if not files:
        return None

    random.shuffle(files)
    for filename in files:
        filepath = os.path.join(STORAGE_DIR, filename)
        try:
            with open(filepath, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()
            if not lines:
                continue
            # Pick a random line and extract the word
            line = random.choice(lines).strip()
            parts = line.split(" ")
            if parts and len(parts[0]) >= 2:
                return parts[0]
        except OSError:
            continue
    return None


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _scan_file_for_word(
    filepath: str,
    word: str,
) -> List[Tuple[str, str, int, int]]:
    """Scan *filepath* for entries matching *word* exactly.

    Returns list of (url, origin_url, depth, frequency) tuples.
    A partial line at the end of the file (written by a concurrent crawler)
    is silently skipped due to the `len(parts) < 5` guard.
    """
    results: List[Tuple[str, str, int, int]] = []

    if not os.path.isfile(filepath):
        return results

    try:
        with open(filepath, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                parts = line.rstrip("\n").split(" ")
                if len(parts) < 5:
                    # Partial line or malformed entry — skip
                    continue
                entry_word = parts[0]
                if entry_word != word:
                    continue
                entry_url = parts[1]
                entry_origin = parts[2]
                try:
                    entry_depth = int(parts[3])
                    entry_freq = int(parts[4])
                except ValueError:
                    continue
                results.append((entry_url, entry_origin, entry_depth, entry_freq))
    except OSError:
        pass

    return results

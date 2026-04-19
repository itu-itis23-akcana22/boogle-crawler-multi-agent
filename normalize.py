"""normalize.py — Text normalization utilities for Boogle.

Provides tokenization, lowercasing, punctuation stripping, and stopword
removal. All functions operate on plain strings and return lists of tokens.
No third-party libraries are used.
"""

import re
import string
from typing import List

# Common English stopwords to exclude from indexing and search
STOPWORDS: set = {
    "a", "an", "the", "and", "or", "but", "in", "on", "at", "to", "for",
    "of", "with", "by", "from", "is", "are", "was", "were", "be", "been",
    "being", "have", "has", "had", "do", "does", "did", "will", "would",
    "shall", "should", "may", "might", "must", "can", "could", "not", "no",
    "nor", "so", "yet", "both", "either", "neither", "each", "every", "all",
    "any", "few", "more", "most", "other", "some", "such", "than", "too",
    "very", "just", "as", "if", "when", "while", "about", "above", "after",
    "before", "between", "into", "through", "during", "up", "down", "out",
    "off", "over", "under", "again", "then", "once", "here", "there",
    "this", "that", "these", "those", "i", "me", "my", "we", "our", "you",
    "your", "he", "she", "it", "its", "they", "their", "what", "which",
    "who", "whom", "how", "why", "where",
}

# Regex to strip punctuation (keeps only alphanumeric and whitespace)
_PUNCT_RE = re.compile(r"[^\w\s]", re.UNICODE)
_WHITESPACE_RE = re.compile(r"\s+")


def normalize(text: str) -> List[str]:
    """Return a list of cleaned, meaningful tokens from *text*.

    Steps applied:
    1. Lowercase the entire string.
    2. Strip all punctuation characters.
    3. Split on whitespace.
    4. Remove tokens that are: empty, purely numeric, single-character,
       or in the stopword list.
    """
    if not text:
        return []

    # Step 1 & 2: lowercase + remove punctuation
    lowered = text.lower()
    cleaned = _PUNCT_RE.sub(" ", lowered)

    # Step 3: split
    tokens = _WHITESPACE_RE.split(cleaned)

    # Step 4: filter
    result: List[str] = []
    for tok in tokens:
        if (
            tok
            and len(tok) >= 2
            and not tok.isdigit()
            and tok not in STOPWORDS
        ):
            result.append(tok)

    return result


def normalize_query(query: str) -> List[str]:
    """Normalize a user search query.

    Unlike index normalization, stopword removal is applied lightly so that
    single-keyword searches for common words can still work.
    """
    if not query:
        return []
    lowered = query.lower()
    cleaned = _PUNCT_RE.sub(" ", lowered)
    tokens = _WHITESPACE_RE.split(cleaned)
    return [tok for tok in tokens if tok and len(tok) >= 1]

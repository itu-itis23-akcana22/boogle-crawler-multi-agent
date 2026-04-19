"""parser.py — HTML parsing utilities for Boogle.

Uses only Python's built-in html.parser module. Extracts page title,
visible text content, and all hyperlinks from raw HTML bytes/strings.
Resolves relative URLs against the page's base URL.
"""

from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse, urlunparse
from typing import List, Tuple


# Tags whose text content should NOT be indexed (non-visible or irrelevant)
_SKIP_TAGS = {"script", "style", "head", "noscript", "meta", "link", "svg"}


class _BoogleParser(HTMLParser):
    """Internal HTML parser that collects title, visible text, and links."""

    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url

        self._title_parts: List[str] = []
        self._text_parts: List[str] = []
        self._links: List[str] = []

        self._in_title = False
        self._skip_depth = 0  # >0 means we are inside a skippable tag
        self._tag_stack: List[str] = []

    # ------------------------------------------------------------------
    # HTMLParser callbacks
    # ------------------------------------------------------------------

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, str]]) -> None:
        tag = tag.lower()
        self._tag_stack.append(tag)

        if tag in _SKIP_TAGS:
            self._skip_depth += 1

        if tag == "title":
            self._in_title = True

        if tag == "a":
            attr_dict = dict(attrs)
            href = attr_dict.get("href", "")
            if href:
                resolved = self._resolve(href)
                if resolved:
                    self._links.append(resolved)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in _SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        if tag == "title":
            self._in_title = False
        if self._tag_stack and self._tag_stack[-1] == tag:
            self._tag_stack.pop()

    def handle_data(self, data: str) -> None:
        text = data.strip()
        if not text:
            return
        if self._in_title:
            self._title_parts.append(text)
        elif self._skip_depth == 0:
            self._text_parts.append(text)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _resolve(self, href: str) -> str:
        """Resolve *href* against *self.base_url*, return canonical URL or ''."""
        href = href.strip()
        # Skip non-HTTP schemes, anchors-only, javascript:, mailto:, etc.
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
            return ""
        try:
            full = urljoin(self.base_url, href)
            parsed = urlparse(full)
            # Only index http/https
            if parsed.scheme not in ("http", "https"):
                return ""
            # Drop fragment
            clean = urlunparse(parsed._replace(fragment=""))
            return clean
        except Exception:
            return ""

    @property
    def title(self) -> str:
        return " ".join(self._title_parts).strip() or "(no title)"

    @property
    def text(self) -> str:
        return " ".join(self._text_parts)

    @property
    def links(self) -> List[str]:
        return self._links


def parse_page(html_bytes: bytes, base_url: str) -> Tuple[str, str, List[str]]:
    """Parse *html_bytes* relative to *base_url*.

    Returns:
        title       — page title string
        text        — concatenated visible text
        links       — list of absolute URL strings found in <a href>
    """
    # Attempt UTF-8 first; fall back to latin-1 which never raises
    try:
        html_str = html_bytes.decode("utf-8", errors="replace")
    except Exception:
        html_str = html_bytes.decode("latin-1", errors="replace")

    p = _BoogleParser(base_url)
    try:
        p.feed(html_str)
    except Exception:
        # Malformed HTML — return whatever we collected so far
        pass

    return p.title, p.text, p.links

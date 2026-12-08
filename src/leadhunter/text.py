"""Small text helpers shared by sources and the pipeline."""

from __future__ import annotations

import re
import warnings
from collections.abc import Iterable

from bs4 import BeautifulSoup, MarkupResemblesLocatorWarning

_URL_RE = re.compile(r"https?://[^\s<>\"')\]]+")
_BLANK_LINES_RE = re.compile(r"\n{3,}")


def html_to_text(html: str) -> str:
    """Strip HTML to readable text, keeping line breaks between blocks."""
    if "<" not in html:
        return html.strip()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", MarkupResemblesLocatorWarning)
        soup = BeautifulSoup(html, "html.parser")
    text = soup.get_text(separator="\n")
    lines = [line.strip() for line in text.splitlines()]
    return _BLANK_LINES_RE.sub("\n\n", "\n".join(lines)).strip()


def html_links(html: str) -> list[str]:
    """Return absolute http(s) links found in href attributes, in order, without duplicates."""
    if "<" not in html:
        return find_urls(html)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", MarkupResemblesLocatorWarning)
        soup = BeautifulSoup(html, "html.parser")
    links = [str(a["href"]) for a in soup.find_all("a", href=True)]
    return _unique([link for link in links if link.startswith(("http://", "https://"))])


def find_urls(text: str) -> list[str]:
    return _unique(match.rstrip(".,;:!?") for match in _URL_RE.findall(text))


def truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _unique(items: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out

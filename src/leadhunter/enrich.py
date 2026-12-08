"""Read the posting page for feed items that carry almost no text.

Many city and county bid feeds publish only a title and a link. The due date,
status and scope are on the linked page, so without it the model judges a bid
from its title and a bid that closed months ago looks like a fresh lead. For
those items the page is fetched (politely, through the same client as
everything else), trimmed to its main content and handed to the model. A due
date on the page is also read in code, so the past-deadline filter works even
when the model misses it.
"""

from __future__ import annotations

import asyncio
import logging
import re
import warnings
from datetime import date

import httpx
from bs4 import BeautifulSoup, MarkupResemblesLocatorWarning

from leadhunter.http import HostUnreachable, PoliteClient, RobotsDisallowed
from leadhunter.models import RawLead
from leadhunter.text import truncate

logger = logging.getLogger(__name__)

# A feed item whose own text (title aside) is shorter than this is "thin".
THIN_CHARS = 60
PAGE_TEXT_CHARS = 3000

_NOISE_TAGS = ("script", "style", "noscript", "nav", "header", "footer", "form", "aside")


def is_thin(lead: RawLead) -> bool:
    # Social posts and API results are the whole item; only feed items link to a page.
    if lead.roundup or lead.part_of or lead.source_type not in ("rss", "substack"):
        return False
    body = lead.text
    if lead.title:
        body = body.removeprefix(lead.title)
    return len(body.strip()) < THIN_CHARS


async def read_thin_posts(leads: list[RawLead], client: PoliteClient) -> tuple[int, int]:
    """Fill ``page_text`` and ``page_deadline`` on thin items. Returns (thin, read)."""
    thin = [lead for lead in leads if is_thin(lead)]
    for lead in thin:
        lead.thin = True
    results = await asyncio.gather(*(_read_one(lead, client) for lead in thin))
    return len(thin), sum(results)


async def _read_one(lead: RawLead, client: PoliteClient) -> bool:
    if not lead.url.startswith(("http://", "https://")):
        return False
    try:
        response = await client.get_page(lead.url)
    except (RobotsDisallowed, HostUnreachable, httpx.HTTPError, ValueError) as exc:
        logger.info("Couldn't read posting page %s: %s", lead.url, exc)
        return False
    if response.status_code >= 400 or "html" not in response.headers.get("content-type", "html"):
        return False
    text = posting_text(response.text, lead.title)
    if not text:
        return False
    lead.page_text = text
    lead.page_deadline = find_deadline(text)
    return True


def posting_text(html: str, title: str | None = None) -> str:
    """The main text of a posting page, without menus, headers and footers."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", MarkupResemblesLocatorWarning)
        soup = BeautifulSoup(html, "html.parser")
    for tag in soup.find_all(_NOISE_TAGS):
        tag.decompose()
    root = (
        soup.find("main")
        or soup.find(attrs={"role": "main"})
        or soup.find("article")
        or soup.body
        or soup
    )
    lines = [line.strip() for line in root.get_text(separator="\n").splitlines()]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    if title:
        # Sites without semantic markup still put the posting under its own title.
        at = text.lower().rfind(title.strip().lower())
        if at > 0:
            text = text[at:]
    return truncate(text, PAGE_TEXT_CHARS)


_MONTHS = {
    m: i
    for i, names in enumerate(
        [
            ("jan", "january"),
            ("feb", "february"),
            ("mar", "march"),
            ("apr", "april"),
            ("may",),
            ("jun", "june"),
            ("jul", "july"),
            ("aug", "august"),
            ("sep", "sept", "september"),
            ("oct", "october"),
            ("nov", "november"),
            ("dec", "december"),
        ],
        1,
    )
    for m in names
}
_MONTH = r"(?P<month>jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?"  # noqa: E501
_DATE_PATTERNS = [
    re.compile(rf"{_MONTH}\s+(?P<day>\d{{1,2}})(?:st|nd|rd|th)?,?\s+(?P<year>20\d\d)", re.I),
    re.compile(rf"(?P<day>\d{{1,2}})\s+{_MONTH}\s+(?P<year>20\d\d)", re.I),
    re.compile(r"(?P<year>20\d\d)-(?P<mnum>\d{1,2})-(?P<day>\d{1,2})"),
    re.compile(r"(?P<mnum>\d{1,2})/(?P<day>\d{1,2})/(?P<year>20\d\d)"),
]
# "Bid/RFP Due Date:", "Proposals due", "Closing date", "Deadline", "Submissions close".
_DUE_LABEL = re.compile(
    r"\b(due date|due|deadline|closing date|closing|closes|close date|submit(?:ted)? by"
    r"|submissions? (?:close|deadline))\b",
    re.I,
)


def find_deadline(text: str) -> date | None:
    """The first date that follows a due/closing label within a short distance."""
    for label in _DUE_LABEL.finditer(text):
        window = text[label.end() : label.end() + 80]
        found = _first_date(window)
        if found is not None:
            return found
    return None


def _first_date(text: str) -> date | None:
    best: tuple[int, date] | None = None
    for pattern in _DATE_PATTERNS:
        match = pattern.search(text)
        if not match:
            continue
        parts = match.groupdict()
        month = (
            int(parts["mnum"])
            if parts.get("mnum")
            else _MONTHS.get(parts["month"].lower().rstrip("."), 0)
        )
        try:
            value = date(int(parts["year"]), month, int(parts["day"]))
        except ValueError:
            continue
        if best is None or match.start() < best[0]:
            best = (match.start(), value)
    return best[1] if best else None

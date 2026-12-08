from __future__ import annotations

import json
from datetime import timedelta

from conftest import DEMO_DIR, FIXTURES, NOW, make_client
from leadhunter.config import HackerNewsSource, MastodonSource, RSSSource
from leadhunter.sources import collect_from
from leadhunter.sources.hackernews import parse_hits
from leadhunter.sources.mastodon import parse_statuses
from leadhunter.sources.rss import parse_feed

CUTOFF = NOW - timedelta(days=14)


def test_rss_parses_entries_and_skips_old_ones() -> None:
    body = (DEMO_DIR / "http" / "journalism-jobs.rss").read_text()
    leads = parse_feed(body, "Example Journalism Jobs", CUTOFF)
    titles = [lead.title for lead in leads]
    assert "Senior Investigative Reporter (Remote, US)" in titles
    assert "Features Editor" not in titles  # published before the cutoff
    first = leads[0]
    assert first.source == "Example Journalism Jobs"
    assert "The Harbor Ledger" in first.text
    assert "<p>" not in first.text
    assert first.published_at is not None


def test_rss_collects_links_from_entry_body() -> None:
    body = (DEMO_DIR / "http" / "pitchdesk.rss").read_text()
    (lead,) = parse_feed(body, "Pitch Desk", CUTOFF)
    assert lead.extra_urls == ["https://northwind-review.example.com/pitch-guidelines"]


def test_mastodon_unwraps_reblogs_and_extracts_links() -> None:
    statuses = json.loads((DEMO_DIR / "http" / "mastodon-journojobs.json").read_text())
    leads = parse_statuses(statuses, "Mastodon", CUTOFF)
    by_author = {lead.author: lead for lead in leads}
    assert set(by_author) == {"lanternaudio", "somejournalist", "ledgerweekly"}
    reblogged = by_author["ledgerweekly"]
    assert reblogged.url.endswith("/113000000000000004")
    assert "https://ledger-weekly.example.com/pitch" in reblogged.extra_urls
    assert all("tags/journojobs" not in lead.text for lead in leads)


def test_hackernews_parses_hits() -> None:
    payload = json.loads((FIXTURES / "hn_search.json").read_text())
    leads = parse_hits(payload, "HN", CUTOFF)
    assert [lead.url for lead in leads] == [
        "https://news.ycombinator.com/item?id=90000001",
        "https://news.ycombinator.com/item?id=90000002",
    ]
    assert leads[0].extra_urls == ["https://example-logistics.example.com/contract"]


async def test_hackernews_request_scopes_to_thread() -> None:
    client, transport = make_client(
        {"https://hn.algolia.com/api/v1/search_by_date": {"file": "hn_search.json"}}
    )
    source = HackerNewsSource(type="hackernews", story_id=4242, query="python")
    async with client:
        result = await collect_from(source, client, CUTOFF)
    assert len(result.leads) == 2
    request = next(r for r in transport.requests if "search_by_date" in r)
    assert "tags=comment%2Cstory_4242" in request
    assert "query=python" in request


async def test_mastodon_uses_public_tag_timeline() -> None:
    client, transport = make_client(
        {
            "https://social.example.net/api/v1/timelines/tag/journojobs": {
                "file": "mastodon-journojobs.json"
            }
        },
        base_dir=DEMO_DIR / "http",
    )
    source = MastodonSource(type="mastodon", instance="social.example.net", hashtag="journojobs")
    async with client:
        result = await collect_from(source, client, CUTOFF)
    assert len(result.leads) == 3
    assert any("limit=40" in r for r in transport.requests)


async def test_failing_source_reports_error_instead_of_raising() -> None:
    client, _ = make_client(
        {"https://feeds.example.org/broken.rss": {"status": 500}}, max_retries=0
    )
    source = RSSSource(type="rss", name="Broken", url="https://feeds.example.org/broken.rss")
    async with client:
        result = await collect_from(source, client, CUTOFF)
    assert result.leads == []
    assert result.errors and result.errors[0].startswith("Broken:")


async def test_html_served_as_feed_is_an_error() -> None:
    client, _ = make_client(
        {"https://feeds.example.org/rss": {"body": "<table><tr><td>not a feed</td></table>"}}
    )
    source = RSSSource(type="rss", name="Fake feed", url="https://feeds.example.org/rss")
    async with client:
        result = await collect_from(source, client, CUTOFF)
    assert result.errors

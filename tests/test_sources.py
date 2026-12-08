from __future__ import annotations

import json
from datetime import timedelta

from conftest import DEMO_DIR, FIXTURES, NOW, make_client
from leadhunter.config import HackerNewsSource, HttpSettings, MastodonSource, RSSSource
from leadhunter.http import PoliteClient
from leadhunter.sources import collect_from
from leadhunter.sources.hackernews import parse_hits
from leadhunter.sources.mastodon import parse_statuses
from leadhunter.sources.rss import parse_feed

CUTOFF = NOW - timedelta(days=14)
API = "https://hn.algolia.com/api/v1/search_by_date"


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
    assert lead.extra_urls == [
        "https://northwind-review.example.com/pitch-guidelines",
        "https://cedar-health.example.com/write-for-us",
        "https://atlas-travel.example.com/pitches",
        "https://copperline.example.com/contribute",
    ]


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


def test_hackernews_skips_job_seeker_threads() -> None:
    payload = json.loads((FIXTURES / "hn_search.json").read_text())
    payload["hits"][1]["story_title"] = "Ask HN: Who wants to be hired? (December 2026)"
    stats: dict[str, int] = {}
    leads = parse_hits(payload, "HN", CUTOFF, stats=stats)
    assert [lead.url[-8:] for lead in leads] == ["90000001"]
    assert stats["job_seekers"] == 1


async def test_hackernews_finds_current_who_is_hiring_thread() -> None:
    stories = {
        "hits": [
            {"objectID": "777", "title": "Ask HN: Who wants to be hired? (December 2026)"},
            {"objectID": "778", "title": "Ask HN: Who is hiring? (December 2026)"},
        ]
    }
    client, transport = make_client(
        {
            f"{API}?tags=story%2Cauthor_whoishiring&hitsPerPage=10": {"json": stories},
            "https://hn.algolia.com/api/v1/search_by_date": {"file": "hn_search.json"},
        }
    )
    source = HackerNewsSource(type="hackernews", thread="who_is_hiring", query="contract")
    async with client:
        result = await collect_from(source, client, CUTOFF)
    assert result.errors == []
    assert any("story_778" in r for r in transport.requests)
    assert source.display_name == "Hacker News: Who is hiring? (contract)"


async def test_rss_counts_old_items_and_applies_limit() -> None:
    client, _ = make_client(
        {
            "https://feeds.example.org/journalism-jobs.rss": {
                "file": "journalism-jobs.rss",
                "content_type": "application/rss+xml",
            }
        },
        base_dir=DEMO_DIR / "http",
    )
    source = RSSSource(
        type="rss", name="Jobs", url="https://feeds.example.org/journalism-jobs.rss", limit=2
    )
    async with client:
        result = await collect_from(source, client, CUTOFF)
    assert len(result.leads) == 2
    assert result.too_old == 1


async def test_unreachable_host_error_says_why() -> None:
    import httpx

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("[Errno 8] nodename nor servname provided", request=request)

    client = PoliteClient(HttpSettings(min_delay_seconds=0), transport=httpx.MockTransport(refuse))
    source = RSSSource(type="rss", name="Gone", url="https://nonexistent.example/feed")
    async with client:
        result = await collect_from(source, client, CUTOFF)
    assert result.errors == [
        "Gone: https://nonexistent.example unreachable (DNS lookup failed); skipped"
    ]


async def test_robots_disallow_error_names_robots() -> None:
    client, _ = make_client(
        {"https://feeds.example.org/robots.txt": {"body": "User-agent: *\nDisallow: /\n"}}
    )
    source = RSSSource(type="rss", name="Private", url="https://feeds.example.org/feed")
    async with client:
        result = await collect_from(source, client, CUTOFF)
    assert "robots.txt on https://feeds.example.org disallows" in result.errors[0]


FEED = """<?xml version="1.0"?>
<rss version="2.0"><channel><title>Jobs</title>
<item><title>Relative link</title><link>/jobs/7</link><description>Remote editor</description>
<pubDate>Wed, 18 Nov 2026 10:00:00 GMT</pubDate></item>
<item><title>No link at all</title><description>Hiring a contract Python dev $100/hr</description>
<pubDate>Wed, 18 Nov 2026 10:00:00 GMT</pubDate></item>
<item><title>From the future</title><link>https://jobs.example.org/9</link>
<description>Reporter</description><pubDate>Sun, 20 Dec 2026 10:00:00 GMT</pubDate></item>
</channel></rss>"""


def test_rss_resolves_relative_links_and_reports_odd_items() -> None:
    warnings: list[str] = []
    stats: dict[str, int] = {}
    leads = parse_feed(
        FEED,
        "Jobs",
        CUTOFF,
        base_url="https://jobs.example.org/feed.rss",
        warnings=warnings,
        stats=stats,
        now=NOW,
    )
    by_title = {lead.title: lead for lead in leads}
    assert by_title["Relative link"].url == "https://jobs.example.org/jobs/7"
    assert "No link at all" not in by_title
    assert by_title["From the future"].published_at is None
    assert stats == {"no_link": 1, "future_dated": 1}
    assert warnings == [
        "Jobs: skipped 1 item(s) with no link",
        "Jobs: 1 item(s) dated in the future; their dates were ignored",
    ]


def test_malformed_feed_with_entries_is_a_warning_not_silence() -> None:
    broken = FEED.replace("</channel></rss>", "<item><title>cut off")
    warnings: list[str] = []
    leads = parse_feed(broken, "Jobs", CUTOFF, warnings=warnings, now=NOW)
    assert leads
    assert any("feed is malformed" in w for w in warnings)


def test_hackernews_skips_replies_inside_a_thread_and_titles_by_first_line() -> None:
    created = int(NOW.timestamp()) - 3600
    payload = {
        "hits": [
            {"objectID": "1", "parent_id": 500, "created_at_i": created,
             "story_title": "Ask HN: Who is hiring? (November 2026)",
             "comment_text": "Example Co | Backend contractor | Remote<p>Up to $100/hour."},
            {"objectID": "2", "parent_id": 1, "created_at_i": created,
             "story_title": "Ask HN: Who is hiring? (November 2026)",
             "comment_text": "Question: do you hire outside the US?"},
        ]
    }  # fmt: skip
    stats: dict[str, int] = {}
    leads = parse_hits(payload, "HN", CUTOFF, top_level_of=500, stats=stats)
    assert [lead.url[-1] for lead in leads] == ["1"]
    assert leads[0].title == "Example Co | Backend contractor | Remote"
    assert stats["replies"] == 1

from __future__ import annotations

import pytest

from conftest import FakeClock, make_client
from leadhunter.http import RobotsDisallowed


async def test_robots_disallow_blocks_request() -> None:
    client, transport = make_client(
        {
            "https://site.example.org/robots.txt": {"body": "User-agent: *\nDisallow: /private/"},
            "https://site.example.org/*": {"body": "ok"},
        }
    )
    async with client:
        with pytest.raises(RobotsDisallowed):
            await client.get("https://site.example.org/private/page")
        ok = await client.get("https://site.example.org/public/page")
    assert ok.status_code == 200
    assert "https://site.example.org/private/page" not in transport.requests
    # robots.txt is fetched once per host, not per request
    assert transport.requests.count("https://site.example.org/robots.txt") == 1


async def test_missing_robots_means_allowed() -> None:
    client, _ = make_client({"https://site.example.org/page": {"body": "ok"}})
    async with client:
        assert (await client.get("https://site.example.org/page")).status_code == 200


async def test_robots_server_error_means_stay_out() -> None:
    client, _ = make_client(
        {
            "https://site.example.org/robots.txt": {"status": 503},
            "https://site.example.org/page": {"body": "ok"},
        },
        max_retries=0,
    )
    async with client:
        assert not await client.allowed("https://site.example.org/page")


async def test_requests_to_same_host_are_spaced(clock: FakeClock) -> None:
    client, _ = make_client(
        {"https://site.example.org/*": {"body": "ok"}}, clock=clock, min_delay_seconds=3
    )
    async with client:
        for page in range(3):
            await client.get(f"https://site.example.org/{page}")
    # robots.txt + 3 pages = 4 requests -> 3 waits of 3 seconds
    assert clock.sleeps == [3, 3, 3]


async def test_crawl_delay_overrides_smaller_min_delay(clock: FakeClock) -> None:
    client, _ = make_client(
        {
            "https://site.example.org/robots.txt": {"body": "User-agent: *\nCrawl-delay: 10\n"},
            "https://site.example.org/*": {"body": "ok"},
        },
        clock=clock,
        min_delay_seconds=1,
    )
    async with client:
        await client.get("https://site.example.org/a")
        await client.get("https://site.example.org/b")
    assert clock.sleeps[-1] == 10


async def test_retries_429_using_retry_after(clock: FakeClock) -> None:
    client, transport = make_client(
        {"https://api.example.org/data": {"status": 429, "retry_after": 7}},
        clock=clock,
        max_retries=2,
    )
    async with client:
        response = await client.get("https://api.example.org/data")
    assert response.status_code == 429
    assert transport.requests.count("https://api.example.org/data") == 3
    assert clock.sleeps.count(7) == 2


async def test_params_are_encoded_and_checked_against_robots() -> None:
    client, transport = make_client({"https://api.example.org/search": {"json": {"ok": True}}})
    async with client:
        response = await client.get("https://api.example.org/search", params={"q": "a b"})
    assert response.json() == {"ok": True}
    assert "https://api.example.org/search?q=a+b" in transport.requests

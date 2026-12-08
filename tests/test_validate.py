from __future__ import annotations

import httpx

from conftest import make_client, make_lead
from leadhunter.config import ValidationSettings
from leadhunter.models import LinkStatus
from leadhunter.validate import is_generic_page, validate_leads

ROUTES = {
    "https://jobs.example.org/robots.txt": {"body": "User-agent: *\nDisallow: /members/\n"},
    "https://jobs.example.org/live": {"body": "ok"},
    "https://jobs.example.org/gone": {"status": 404},
    "https://jobs.example.org/moved": {
        "status": 301,
        "location": "https://jobs.example.org/careers/",
    },
    "https://jobs.example.org/careers/": {"body": "all jobs"},
    "https://jobs.example.org/blocked": {"status": 403},
    "https://jobs.example.org/down": {"status": 503},
}


async def test_link_check_outcomes() -> None:
    leads = [
        make_lead(title=name, url=f"https://jobs.example.org/{name}")
        for name in ("live", "gone", "moved", "blocked", "down", "members/secret")
    ]
    client, transport = make_client(ROUTES, max_retries=0)
    async with client:
        kept = await validate_leads(leads, client, ValidationSettings())

    status = {lead.title: lead.link_status for lead in kept}
    assert status == {
        "live": LinkStatus.OK,
        "blocked": LinkStatus.UNVERIFIED,
        "down": LinkStatus.UNVERIFIED,
        "members/secret": LinkStatus.ROBOTS,
    }
    assert "https://jobs.example.org/members/secret" not in transport.requests


async def test_apply_url_is_checked_when_present() -> None:
    lead = make_lead(url="https://jobs.example.org/gone", apply_url="https://jobs.example.org/live")
    client, _ = make_client(ROUTES)
    async with client:
        kept = await validate_leads([lead], client, ValidationSettings())
    assert kept == [lead]


class TimeoutTransport(httpx.AsyncBaseTransport):
    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404, request=request)
        raise httpx.ReadTimeout("slow", request=request)


async def test_timeouts_are_kept_as_unverified() -> None:
    from leadhunter.config import HttpSettings
    from leadhunter.http import PoliteClient

    async with PoliteClient(HttpSettings(min_delay_seconds=0), transport=TimeoutTransport()) as c:
        kept = await validate_leads([make_lead()], c, ValidationSettings())
    assert kept[0].link_status is LinkStatus.UNVERIFIED


def test_is_generic_page() -> None:
    paths = ValidationSettings().generic_paths
    assert is_generic_page("https://example.org/careers/", paths)
    assert is_generic_page("https://example.org/about/jobs?x=1", paths)
    assert not is_generic_page("https://example.org/jobs/123-reporter", paths)

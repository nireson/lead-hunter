"""A polite HTTP client: robots.txt, per-host spacing, and bounded retries.

Every network request the tool makes goes through PoliteClient, so the rules
live in one place:

* robots.txt is fetched once per host and honored (RFC 9309 semantics: a 4xx
  robots file means "no rules", a 5xx or network failure means "stay out").
* Requests to the same host are spaced at least ``min_delay_seconds`` apart,
  or the host's ``Crawl-delay`` if it asks for more.
* 429 and 5xx responses are retried a small number of times with backoff,
  honoring ``Retry-After`` up to a cap.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from leadhunter.config import HttpSettings

logger = logging.getLogger(__name__)

MAX_RETRY_AFTER_SECONDS = 60.0
RETRY_STATUSES = {429, 500, 502, 503, 504}


class RobotsDisallowed(Exception):
    """Raised when robots.txt asks us not to fetch a URL."""


class HostUnreachable(Exception):
    """Raised when a host's robots.txt couldn't be read (DNS, connection, 5xx).

    RFC 9309 says to stay out in that case, so no request is made to the URL.
    """


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}".lower()


class _HostState:
    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.last_request: float | None = None
        self.robots: RobotFileParser | None = None
        self.robots_problem: str | None = None
        self.robots_lock = asyncio.Lock()


class PoliteClient:
    def __init__(
        self,
        settings: HttpSettings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.settings = settings
        self._sleep = sleep
        self._clock = clock
        self._hosts: dict[str, _HostState] = {}
        # Large downloads (the SAM.gov extract) are cached only for live network runs;
        # a replayed snapshot must never be mistaken for today's file.
        self.caching = transport is None
        # Posting pages read for thin feed items, reused by the link check.
        self._pages: dict[str, httpx.Response] = {}
        self._client = httpx.AsyncClient(
            transport=transport,
            timeout=httpx.Timeout(settings.timeout_seconds),
            follow_redirects=True,
            headers={"User-Agent": settings.user_agent},
        )

    async def __aenter__(self) -> PoliteClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    # -- public API -----------------------------------------------------------

    async def allowed(self, url: str) -> bool:
        robots = await self._robots_for(url)
        return robots.can_fetch(self.settings.user_agent, url)

    async def get(self, url: str, params: dict[str, Any] | None = None) -> httpx.Response:
        """GET a URL politely. Raises RobotsDisallowed or httpx errors."""
        full_url = str(httpx.URL(url, params=params)) if params else url
        await self._check_allowed(full_url)
        return await self._request_with_retries(full_url)

    async def get_page(self, url: str) -> httpx.Response:
        """GET a posting page once per run: the thin-item reader and the link check share it."""
        cached = self._pages.get(url)
        if cached is not None:
            return cached
        response = await self.get(url)
        self._pages[url] = response
        return response

    async def download(self, url: str, dest: Path) -> int:
        """Stream a large file (the SAM.gov extract) to ``dest``. Returns bytes written.

        Same robots and spacing rules as ``get``. The file is written next to ``dest``
        and renamed when complete, so a dropped connection never leaves half a file
        that looks like a good cache.
        """
        await self._check_allowed(url)
        host = self._host(url)
        dest.parent.mkdir(parents=True, exist_ok=True)
        partial = dest.with_name(dest.name + ".part")
        written = 0
        async with host.lock:
            if host.last_request is not None:
                wait = self._delay_for(url) - (self._clock() - host.last_request)
                if wait > 0:
                    await self._sleep(wait)
            try:
                timeout = httpx.Timeout(self.settings.timeout_seconds, read=120.0)
                async with self._client.stream("GET", url, timeout=timeout) as response:
                    response.raise_for_status()
                    with partial.open("wb") as fh:
                        async for chunk in response.aiter_bytes(1 << 20):
                            fh.write(chunk)
                            written += len(chunk)
            except BaseException:
                partial.unlink(missing_ok=True)
                raise
            finally:
                host.last_request = self._clock()
        partial.replace(dest)
        return written

    async def post_json(self, url: str, payload: dict[str, Any]) -> httpx.Response:
        """POST a JSON body to a search API, with the same robots, spacing and retry rules."""
        await self._check_allowed(url)
        return await self._request_with_retries(url, payload)

    async def _check_allowed(self, url: str) -> None:
        if not await self.allowed(url):
            problem = self._host(url).robots_problem
            if problem:
                raise HostUnreachable(f"{_origin(url)} unreachable ({problem}); skipped")
            raise RobotsDisallowed(f"robots.txt on {_origin(url)} disallows {url}")

    # -- internals ------------------------------------------------------------

    def _host(self, url: str) -> _HostState:
        origin = _origin(url)
        if origin not in self._hosts:
            self._hosts[origin] = _HostState()
        return self._hosts[origin]

    def _delay_for(self, url: str) -> float:
        delay = self.settings.min_delay_seconds
        robots = self._host(url).robots
        if robots is not None:
            crawl_delay = robots.crawl_delay(self.settings.user_agent)
            if crawl_delay:
                delay = max(delay, float(crawl_delay))
        return delay

    async def _spaced_request(
        self, url: str, payload: dict[str, Any] | None = None
    ) -> httpx.Response:
        host = self._host(url)
        async with host.lock:
            if host.last_request is not None:
                wait = self._delay_for(url) - (self._clock() - host.last_request)
                if wait > 0:
                    await self._sleep(wait)
            try:
                if payload is not None:
                    return await self._client.post(url, json=payload)
                return await self._client.get(url)
            finally:
                host.last_request = self._clock()

    async def _request_with_retries(
        self, url: str, payload: dict[str, Any] | None = None
    ) -> httpx.Response:
        attempt = 0
        while True:
            response = await self._spaced_request(url, payload)
            if response.status_code not in RETRY_STATUSES or attempt >= self.settings.max_retries:
                return response
            attempt += 1
            wait = self._retry_wait(response, attempt)
            logger.info("HTTP %s from %s, retrying in %.1fs", response.status_code, url, wait)
            await self._sleep(wait)

    @staticmethod
    def _retry_wait(response: httpx.Response, attempt: int) -> float:
        header = response.headers.get("Retry-After")
        if header:
            try:
                return min(float(header), MAX_RETRY_AFTER_SECONDS)
            except ValueError:
                pass
        return min(2.0**attempt, MAX_RETRY_AFTER_SECONDS)

    async def _robots_for(self, url: str) -> RobotFileParser:
        host = self._host(url)
        async with host.robots_lock:
            if host.robots is None:
                host.robots = await self._fetch_robots(url)
            return host.robots

    async def _fetch_robots(self, url: str) -> RobotFileParser:
        robots_url = f"{_origin(url)}/robots.txt"
        parser = RobotFileParser(robots_url)
        host = self._host(url)
        try:
            response = await self._spaced_request(robots_url)
        except httpx.HTTPError as exc:
            logger.info("Could not fetch %s (%s); treating host as off-limits", robots_url, exc)
            host.robots_problem = _short_error(exc)
            parser.disallow_all = True
            return parser

        if response.status_code >= 500:
            host.robots_problem = f"robots.txt returned HTTP {response.status_code}"
            parser.disallow_all = True
        elif response.status_code >= 400:
            parser.allow_all = True
        else:
            parser.parse(response.text.splitlines())
        return parser


def _short_error(exc: Exception) -> str:
    text = str(exc).strip()
    if isinstance(exc, httpx.ConnectError) and (
        "nodename" in text or "Name or service" in text or "getaddrinfo" in text
    ):
        return "DNS lookup failed"
    if isinstance(exc, httpx.TimeoutException):
        return "timed out"
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__

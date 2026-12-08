"""Offline HTTP: serve recorded responses instead of touching the network.

Used by the demo and the test suite. A routes file maps URLs to canned
responses::

    {
      "https://feeds.example.org/jobs.rss": {"file": "jobs.rss"},
      "https://jobs.example.org/*": {"status": 200, "body": "<html>ok</html>"},
      "https://jobs.example.org/old": {"status": 301, "location": "https://jobs.example.org/careers"}
    }

Exact URLs win over URLs without their query string, which win over the
longest matching ``*`` prefix. Anything unmatched is a 404, which also means
"no robots.txt" for hosts that don't define one.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx


class FixtureTransport(httpx.AsyncBaseTransport):
    def __init__(self, routes: dict[str, dict[str, Any]], base_dir: Path) -> None:
        self.routes = routes
        self.base_dir = base_dir
        self.requests: list[str] = []

    @classmethod
    def from_file(cls, path: Path) -> FixtureTransport:
        routes = json.loads(path.read_text(encoding="utf-8"))
        return cls(routes, path.parent)

    def _match(self, url: str) -> dict[str, Any] | None:
        if url in self.routes:
            return self.routes[url]
        bare = url.split("?", 1)[0]
        if bare in self.routes:
            return self.routes[bare]
        prefixes = [k for k in self.routes if k.endswith("*") and url.startswith(k[:-1])]
        if prefixes:
            return self.routes[max(prefixes, key=len)]
        return None

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.requests.append(url)
        route = self._match(url)
        if route is None:
            return httpx.Response(404, text="not found", request=request)

        status = int(route.get("status", 200))
        headers = {"Content-Type": route.get("content_type", "text/html; charset=utf-8")}
        if "location" in route:
            headers["Location"] = route["location"]
        if "retry_after" in route:
            headers["Retry-After"] = str(route["retry_after"])

        if "file" in route:
            content = (self.base_dir / route["file"]).read_bytes()
        elif "json" in route:
            content = json.dumps(route["json"]).encode()
            headers["Content-Type"] = "application/json"
        else:
            content = str(route.get("body", "")).encode()
        return httpx.Response(status, headers=headers, content=content, request=request)

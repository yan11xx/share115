"""Version info and update check against published Docker Hub tags.

The console shows the running image's version in the top bar and compares it
with the newest semantic-version tag published on Docker Hub. Any failure is
swallowed: the update hint is best-effort and must never break the page.
"""
from __future__ import annotations

import json
import re
import time
import urllib.request
from typing import Any

from . import __version__

TAGS_URL = (
    "https://hub.docker.com/v2/repositories/yan11xx/share115/tags"
    "?page_size=100&ordering=last_updated"
)
REPO_URL = "https://hub.docker.com/r/yan11xx/share115/tags"

_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
_CACHE_TTL = 3600  # seconds

_cache: dict[str, Any] = {"latest": "", "checked_at": 0.0}


def _key(value: str) -> tuple[int, int, int]:
    parts = [int(p) for p in str(value).split(".") if p.isdigit()]
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts[:3])  # type: ignore[return-value]


def compare(left: str, right: str) -> int:
    """Compare two dotted numeric versions; returns -1, 0 or 1."""
    a, b = _key(left), _key(right)
    return (a > b) - (a < b)


def parse_tags(payload: Any) -> list[str]:
    """Extract semantic version tags from a Docker Hub tags response."""
    results = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(results, list):
        return []
    tags: list[str] = []
    for item in results:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        if _SEMVER_RE.fullmatch(name):
            tags.append(name)
    return tags


def pick_latest(tags: list[str]) -> str:
    return max(tags, key=_key) if tags else ""


def check_latest(opener: Any = None, force: bool = False) -> str:
    """Return the newest published version, cached for an hour. Never raises."""
    now = time.time()
    if not force and _cache["latest"] and now - _cache["checked_at"] < _CACHE_TTL:
        return _cache["latest"]
    try:
        request = urllib.request.Request(
            TAGS_URL, headers={"User-Agent": "share115-organizer"}
        )
        agent = opener or urllib.request
        with agent.open(request, timeout=8) as response:
            payload = json.loads(response.read().decode("utf-8"))
        latest = pick_latest(parse_tags(payload))
        if latest:
            _cache["latest"] = latest
            _cache["checked_at"] = now
            return latest
    except Exception:
        pass
    return _cache["latest"] or ""


def version_info(latest: str) -> dict[str, Any]:
    """Build the payload returned by /api/version."""
    current = __version__
    update = bool(latest and compare(latest, current) > 0)
    return {
        "current": current,
        "latest": latest or current,
        "update_available": update,
        "url": REPO_URL,
    }

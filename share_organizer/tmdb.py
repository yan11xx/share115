"""TMDB client: search + details, with disk cache, retries and v3/v4 auth.

Recognition is TMDB-first: search results only give a candidate, then the
details endpoint supplies the metadata used by classification and naming
(genre_ids / origin_country / original_language / canonical title/year).
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from .config import ProxyConfig, RecognizeConfig


def build_opener(proxy: ProxyConfig | None) -> Any:
    """Build a request-scoped urllib opener using the web-edited proxy.

    Used by TMDB lookups and Telegram notifications. It never mutates
    process-wide environment variables: ``no_proxy`` is implemented as a
    per-opener bypass handler instead of ``os.environ.setdefault``. When the
    proxy is disabled, an opener that blocks all proxies is returned so no
    process ``HTTP_PROXY``/``HTTPS_PROXY`` can leak in. 115 link resolution and
    playback code paths do not call this function and always connect directly.
    """
    proxy = proxy or ProxyConfig()
    if not proxy.enabled:
        # No ProxyHandler => urllib will not apply any proxy, even if the
        # process environment happens to define HTTP_PROXY/HTTPS_PROXY.
        return urllib.request.build_opener(urllib.request.ProxyHandler({}))
    proxies: dict[str, str] = {}
    if proxy.http_proxy:
        proxies["http"] = proxy.http_proxy
    if proxy.https_proxy:
        proxies["https"] = proxy.https_proxy
    # Per-opener bypass: never touch os.environ (that would leak to 115).
    return urllib.request.build_opener(_ScopedProxyHandler(proxies, proxy.no_proxy))


class _ScopedProxyHandler(urllib.request.ProxyHandler):
    """ProxyHandler with a local no_proxy list; no process-wide side effects.

    Returning None from proxy_open leaves this as the only proxy handler in the
    opener, so urllib connects directly for bypassed hosts.
    """

    def __init__(self, proxies: dict[str, str], no_proxy: str) -> None:
        super().__init__(proxies)
        self._bypass = [
            h.strip().lower().lstrip(".")
            for h in (no_proxy or "").split(",")
            if h.strip()
        ]

    def proxy_open(self, req: Any, proxy: str, proto: str) -> Any:
        host = (req.host or "").lower()
        for entry in self._bypass:
            if entry == "*" or host == entry or host.endswith("." + entry):
                return None  # direct connection, no proxy applied
        return super().proxy_open(req, proxy, proto)


def _norm(text: str) -> str:
    text = (text or "").lower()
    text = re.sub(r"[\s._\-–—:：!！?？'’\"“”()（）\[\]【】]+", "", text)
    return text


def pick_best(results: list[dict[str, Any]], title: str, year: str | None, media_type: str | None) -> dict[str, Any] | None:
    """Pick the most plausible search hit using title similarity + year + type."""
    if not results:
        return None
    wanted = _norm(title)
    best: dict[str, Any] | None = None
    best_score = -100.0
    best_anchor = 0.0
    for item in results:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        candidate = _norm(str(item.get("title") or item.get("name") or ""))
        original = _norm(str(item.get("original_title") or item.get("original_name") or ""))
        title_score = 0.0
        if wanted and candidate:
            if candidate == wanted:
                title_score = 8.0
            elif wanted in candidate or candidate in wanted:
                # "Making The Matrix" must not outrank the film itself,
                # whose localized title differs but original title matches.
                title_score = 3.0
        if title_score == 0.0 and wanted and original:
            if original == wanted:
                title_score = 6.0
            elif wanted in original or original in wanted:
                title_score = 2.0
        date = str(item.get("release_date") or item.get("first_air_date") or "")
        year_score = 0.0
        if year and date[:4].isdigit():
            if date.startswith(str(year)):
                year_score = 3.0
            elif abs(int(date[:4]) - int(year)) <= 1:
                year_score = 1.0
        hit_type = item.get("media_type") or ("tv" if item.get("name") else "movie")
        score = title_score + year_score
        if media_type:
            score += 2.0 if hit_type == media_type else -1.5
        score += min(float(item.get("popularity") or 0.0) / 1000.0, 1.0)
        anchor = title_score + year_score
        if score > best_score:
            best, best_score, best_anchor = item, score, anchor
    # popularity/type alone must never turn an unrelated hit into a match
    if best_anchor <= 0.0:
        return None
    return best


class TmdbClient:
    def __init__(self, config: RecognizeConfig, proxy: ProxyConfig | None = None):
        self.domain = config.tmdb_api_domain.rstrip("/")
        self.img_domain = config.tmdb_img_domain.rstrip("/")
        self.language = config.tmdb_language
        self.api_key = config.tmdb_api_key
        self.bearer_token = config.tmdb_bearer_token
        self.timeout = max(1, int(config.tmdb_timeout or 10))
        self.retries = max(0, int(config.tmdb_retries or 0))
        self.cache_path = config.tmdb_cache_path or ""
        self._opener = build_opener(proxy)
        self._cache: dict[str, dict[str, Any]] = {}
        self._load_cache()

    @property
    def configured(self) -> bool:
        return bool(self.bearer_token or self.api_key)

    def _load_cache(self) -> None:
        if not self.cache_path or not os.path.exists(self.cache_path):
            return
        try:
            with open(self.cache_path, encoding="utf-8") as handle:
                data = json.load(handle)
            if isinstance(data, dict):
                self._cache = data
        except Exception:
            self._cache = {}

    def _save_cache(self) -> None:
        if not self.cache_path:
            return
        tmp_path = ""
        try:
            directory = os.path.dirname(self.cache_path) or "."
            os.makedirs(directory, exist_ok=True)
            # keep the cache from growing without bound
            if len(self._cache) > 5000:
                items = sorted(self._cache.items(), key=lambda kv: kv[1].get("_ts", 0), reverse=True)[:2500]
                self._cache = dict(items)
            # Atomic write: another process reading the cache (or a second
            # TmdbClient instance) must never observe a half-written JSON file.
            # Writing in place used to corrupt the cache when a long job kept
            # saving while another process read the same file.
            fd, tmp_path = tempfile.mkstemp(
                prefix=".tmdb_cache_", suffix=".tmp", dir=directory
            )
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(self._cache, handle, ensure_ascii=False)
            os.replace(tmp_path, self.cache_path)
            tmp_path = ""
        except Exception:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except Exception:
                    pass

    def _request(self, path: str, params: dict[str, Any]) -> dict[str, Any] | None:
        query = dict(params)
        query.setdefault("language", self.language)
        if self.api_key and not self.bearer_token:
            query["api_key"] = self.api_key
        url = "%s%s?%s" % (self.domain, path, urllib.parse.urlencode(query))
        headers = {"Accept": "application/json", "User-Agent": "share-organizer/1.0"}
        if self.bearer_token:
            headers["Authorization"] = "Bearer %s" % self.bearer_token
        request = urllib.request.Request(url, headers=headers)
        for attempt in range(self.retries + 1):
            try:
                with self._opener.open(request, timeout=self.timeout) as response:
                    data = json.loads(response.read().decode("utf-8"))
                return data if isinstance(data, dict) else None
            except urllib.error.HTTPError as exc:
                if exc.code not in (429, 500, 502, 503, 504) or attempt >= self.retries:
                    return None
            except Exception:
                if attempt >= self.retries:
                    return None
            time.sleep(0.8 * (2 ** attempt))
        return None

    def details(self, tmdb_id: str, media_type: str | None = None) -> dict[str, Any] | None:
        if not tmdb_id:
            return None
        key = "%s:%s:%s" % (media_type or "auto", tmdb_id, self.language)
        cached = self._cache.get(key)
        if cached:
            return cached
        types = [media_type] if media_type in ("movie", "tv") else []
        for other in ("movie", "tv"):
            if other not in types:
                types.append(other)
        for kind in types:
            data = self._request("/3/%s/%s" % (kind, tmdb_id), {})
            if data and data.get("id"):
                data["media_type"] = kind
                if not data.get("genre_ids"):
                    data["genre_ids"] = [g.get("id") for g in data.get("genres", []) if g.get("id")]
                data["_ts"] = int(time.time())
                self._cache[key] = data
                self._save_cache()
                return data
        return None

    def fetch_image(self, path: str, size: str = "w500") -> bytes | None:
        """Download a TMDB poster through the same scoped proxy as the API."""
        path = str(path or "").strip()
        if not path.startswith("/"):
            return None
        url = "%s/t/p/%s%s" % (self.img_domain, size, path)
        request = urllib.request.Request(
            url, headers={"User-Agent": "share-organizer/1.0"}
        )
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                if not str(response.headers.get("Content-Type") or "").startswith("image/"):
                    return None
                data = response.read(5 * 1024 * 1024 + 1)
        except Exception:
            return None
        return data if data and len(data) <= 5 * 1024 * 1024 else None

    def search(
        self,
        title: str,
        year: str | None = None,
        media_type: str | None = None,
        page: int = 1,
    ) -> dict[str, Any]:
        """List a page of candidates for the manual correction UI.

        Unlike ``search_best`` this returns every hit so a human can pick the
        right identity (including the exact season/group for TV shows).
        """
        empty: dict[str, Any] = {
            "items": [], "page": 1, "total_pages": 0, "total_results": 0,
        }
        if not title or not self.configured:
            return empty
        try:
            page_no = max(1, int(page))
        except (TypeError, ValueError):
            page_no = 1

        paths: list[tuple[str, str | None]]
        if media_type in ("movie", "tv"):
            paths = [("/3/search/%s" % media_type, media_type)]
        else:
            paths = [("/3/search/multi", None)]

        for path, forced in paths:
            params: dict[str, Any] = {
                "query": title, "include_adult": "false", "page": page_no,
            }
            if year and str(year).isdigit():
                if forced == "movie":
                    params["year"] = str(year)
                elif forced == "tv":
                    params["first_air_date_year"] = str(year)
            data = self._request(path, params)
            if data is None:
                continue
            items: list[dict[str, Any]] = []
            for hit in data.get("results") or []:
                if not isinstance(hit, dict) or not hit.get("id"):
                    continue
                kind = (
                    hit.get("media_type")
                    or forced
                    or ("tv" if hit.get("name") else "movie")
                )
                items.append({
                    "id": hit.get("id"),
                    "title": hit.get("title") or hit.get("name") or "",
                    "original_title": hit.get("original_title") or hit.get("original_name") or "",
                    "media_type": kind,
                    "release_date": hit.get("release_date") or hit.get("first_air_date") or "",
                    "poster_path": hit.get("poster_path") or "",
                    "overview": hit.get("overview") or "",
                    "vote_average": hit.get("vote_average") or 0,
                })
            return {
                "items": items,
                "page": int(data.get("page") or page_no),
                "total_pages": int(data.get("total_pages") or 0),
                "total_results": int(data.get("total_results") or len(items)),
            }
        return empty

    def search_best(self, title: str, year: str | None = None, media_type: str | None = None) -> dict[str, Any] | None:
        if not title:
            return None
        key = "search:%s:%s:%s:%s" % (_norm(title), year or "", media_type or "", self.language)
        cached = self._cache.get(key)
        if cached:
            if cached.get("hit") is None:
                return None
            return self.details(str(cached["hit"]["id"]), cached["hit"].get("media_type"))

        paths = []
        if media_type in ("movie", "tv"):
            paths.append(("/3/search/%s" % media_type, media_type))
        paths.append(("/3/search/multi", None))
        for path, forced in paths:
            params: dict[str, Any] = {"query": title, "include_adult": "false", "page": 1}
            if year:
                params["year"] = year
            data = self._request(path, params)
            results = (data or {}).get("results") or []
            hit = pick_best(results, title, year, forced or media_type)
            if hit:
                hit_type = hit.get("media_type") or forced or ("tv" if hit.get("name") else "movie")
                hit = dict(hit)
                hit["media_type"] = hit_type
                self._cache[key] = {"hit": hit, "_ts": int(time.time())}
                self._save_cache()
                return self.details(str(hit["id"]), hit_type)
        # negative result is cached too, so repeated failures don't hammer the API
        self._cache[key] = {"hit": None, "_ts": int(time.time())}
        self._save_cache()
        return None

    def check(self, probe: str = "流浪地球") -> dict[str, Any]:
        """Connectivity probe used by --check-tmdb."""
        if not self.configured:
            return {"ok": False, "error": "未配置 tmdb_api_key 或 tmdb_bearer_token"}
        data = self._request("/3/search/multi", {"query": probe, "page": 1})
        if data is None:
            return {"ok": False, "error": "TMDB 请求失败，请检查网络/凭证/域名"}
        return {
            "ok": True,
            "probe": probe,
            "results": [
                {"id": x.get("id"), "title": x.get("title") or x.get("name"),
                 "media_type": x.get("media_type")}
                for x in (data.get("results") or [])[:3]
            ],
        }

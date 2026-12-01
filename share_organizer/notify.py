"""Telegram bot notifications for organize jobs and Emby webhook events.

Messages use the same web-edited proxy configuration as TMDB. The opener is
scoped to this request only: 115 link resolution and playback never use it,
and process-wide proxy environment variables are never modified.
"""
from __future__ import annotations

import html
import ipaddress
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime
from typing import Any

from .config import EMBY_EVENT_KEYS, NotifyConfig, ProxyConfig
from .tmdb import build_opener

API_BASE = "https://api.telegram.org"


def _opener(proxy: ProxyConfig | None = None):
    """Build a request-scoped opener; disabled proxy means a direct opener.

    Both branches suppress process ``HTTP_PROXY``/``HTTPS_PROXY`` so Telegram
    traffic follows only the proxy configured in the web console.
    """
    return build_opener(proxy)


def _http_error(exc: Exception) -> str:
    """Keep Telegram's description, not just 'HTTP Error 400: Bad Request'."""
    text = str(exc)
    if not isinstance(exc, urllib.error.HTTPError):
        return text
    try:
        body = exc.read().decode("utf-8", "replace")
    except Exception:
        return text
    if not body:
        return text
    try:
        description = str((json.loads(body) or {}).get("description") or "")
    except Exception:
        description = body
    return f"{text}: {description[:300]}" if description else text


def truncate_html(text: str, limit: int) -> str:
    """Cut an HTML caption without breaking a tag or an entity.

    Telegram rejects a photo when the caption ends in the middle of
    ``&amp;``/``&quot;`` (or a tag). Batched ingest captions used to be cut at
    an arbitrary character, which produced HTTP 400 and a text-only fallback.
    """
    if not text or len(text) <= limit:
        return text
    budget = max(1, limit - 1)
    cut = text[:budget]
    entity = re.search(r"&[A-Za-z#0-9]{1,12}$", cut)
    if entity:
        cut = cut[:entity.start()]
    opening = re.findall(r"<(b|strong|i|em|u|ins|s|strike|del|code|pre)\b[^>]*>", cut, re.I)
    closing = re.findall(r"</(b|strong|i|em|u|ins|s|strike|del|code|pre)>", cut, re.I)
    for tag in opening[len(closing):]:
        cut += f"</{tag}>"
    return cut.rstrip() + "…"


def send_message(
    cfg: NotifyConfig,
    text: str,
    timeout: int = 12,
    proxy: ProxyConfig | None = None,
    retries: int = 3,
) -> dict[str, Any]:
    """Send one HTML message through a Telegram bot.

    Returns {"ok": True, "message_id": ...} on success. Disabled/incomplete
    configuration returns {"ok": False, "skipped": True, "error": ...} instead
    of raising, so callers can log it without breaking an organize job.

    Proxy tunnels to Telegram can drop mid-handshake with SSL EOF errors; a
    small number of retries makes that transient failure recover itself.
    """
    if not cfg.tg_bot_status:
        return {"ok": False, "skipped": True, "error": "通知未启用"}
    token = str(cfg.tg_bot_token or "").strip()
    chat_id = str(cfg.tg_bot_chat_id or "").strip()
    if not token or not chat_id:
        return {"ok": False, "skipped": True, "error": "机器人 token 或用户 ID 未填写"}
    url = f"{API_BASE}/bot{token}/sendMessage"
    payload = json.dumps(
        {"chat_id": chat_id, "text": truncate_html(text, 4000), "parse_mode": "HTML"},
        ensure_ascii=False,
    ).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "115share-organizer/1.0",
        },
        method="POST",
    )
    attempts = max(1, int(retries or 1))
    last_error: Exception | None = None
    body: dict[str, Any] = {}
    for attempt in range(attempts):
        try:
            with _opener(proxy).open(request, timeout=timeout) as response:
                body = json.loads(response.read().decode("utf-8", "replace"))
            last_error = None
            break
        except Exception as exc:
            last_error = exc
            if attempt + 1 < attempts:
                time.sleep(0.5 * (attempt + 1))
    if last_error is not None:
        return {"ok": False, "error": _http_error(last_error), "attempts": attempts}
    if not body.get("ok"):
        return {"ok": False, "error": str(body.get("description") or "Telegram 返回失败")}
    result = body.get("result") or {}
    return {"ok": True, "message_id": result.get("message_id")}


def send_photo(
    cfg: NotifyConfig,
    image: bytes,
    caption: str,
    timeout: int = 20,
    proxy: ProxyConfig | None = None,
    retries: int = 3,
) -> dict[str, Any]:
    """Send a Telegram photo with an HTML caption (same proxy as text)."""
    if not cfg.tg_bot_status:
        return {"ok": False, "skipped": True, "error": "通知未启用"}
    token = str(cfg.tg_bot_token or "").strip()
    chat_id = str(cfg.tg_bot_chat_id or "").strip()
    if not token or not chat_id or not image:
        return {"ok": False, "skipped": True, "error": "机器人配置或图片缺失"}
    boundary = "----115share" + uuid.uuid4().hex

    def field(name: str, value: str) -> bytes:
        return (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n"
            f"{value}\r\n"
        ).encode("utf-8")

    payload = b"".join([
        field("chat_id", chat_id),
        field("parse_mode", "HTML"),
        field("caption", truncate_html(caption, 1000)),
        (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"photo\"; "
            "filename=\"poster.jpg\"\r\nContent-Type: image/jpeg\r\n\r\n"
        ).encode("utf-8"),
        image,
        f"\r\n--{boundary}--\r\n".encode("utf-8"),
    ])
    request = urllib.request.Request(
        f"{API_BASE}/bot{token}/sendPhoto",
        data=payload,
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "User-Agent": "115share-organizer/1.0",
        },
        method="POST",
    )
    attempts = max(1, int(retries or 1))
    last_error: Exception | None = None
    body: dict[str, Any] = {}
    for attempt in range(attempts):
        try:
            with _opener(proxy).open(request, timeout=timeout) as response:
                body = json.loads(response.read().decode("utf-8", "replace"))
            last_error = None
            break
        except Exception as exc:
            last_error = exc
            if attempt + 1 < attempts:
                time.sleep(0.5 * (attempt + 1))
    if last_error is not None:
        return {"ok": False, "error": _http_error(last_error), "attempts": attempts}
    if not body.get("ok"):
        return {"ok": False, "error": str(body.get("description") or "Telegram 返回失败")}
    result = body.get("result") or {}
    return {"ok": True, "message_id": result.get("message_id")}


def fetch_emby_image(
    payload: dict[str, Any],
    base_url: str,
    api_key: str = "",
    timeout: int = 8,
) -> bytes | None:
    """Fetch an Emby backdrop/poster directly (never through the proxy)."""
    base = _text(base_url).rstrip("/")
    if not base:
        return None
    item = _as_dict(payload.get("Item"))
    item_id = _text(item.get("Id"))
    series_id = _text(item.get("SeriesId"))
    tags = _as_dict(item.get("ImageTags"))
    backdrops = item.get("BackdropImageTags")
    backdrop_tag = _text(backdrops[0]) if isinstance(backdrops, list) and backdrops else ""
    primary_tag = _text(tags.get("Primary"))
    candidates: list[tuple[str, str, str]] = []

    def add(media_id: str, kind: str, tag: str) -> None:
        candidate = (media_id, kind, tag)
        if media_id and candidate not in candidates:
            candidates.append(candidate)

    # item.added payloads often ship without ImageTags; asking Emby for the
    # current image anyway still yields a poster/backdrop in most versions.
    if item_id:
        add(item_id, "Backdrop", backdrop_tag)
        add(item_id, "Primary", primary_tag)
        add(item_id, "Primary", "")
        add(item_id, "Backdrop", "")
    if series_id:
        add(series_id, "Backdrop", "")
        add(series_id, "Primary", "")

    max_size = 5 * 1024 * 1024
    for media_id, kind, tag in candidates:
        query = {}
        if tag:
            query["tag"] = tag
        if api_key:
            query["api_key"] = api_key
        url = f"{base}/emby/Items/{urllib.parse.quote(media_id)}/Images/{kind}"
        if query:
            url += "?" + urllib.parse.urlencode(query)
        try:
            request = urllib.request.Request(
                url, headers={"User-Agent": "115share-organizer/1.0"}
            )
            # _opener(None) blocks process proxy variables: Emby is local.
            with _opener(None).open(request, timeout=timeout) as response:
                if not str(response.headers.get("Content-Type") or "").startswith("image/"):
                    continue
                data = response.read(max_size + 1)
            if data and len(data) <= max_size:
                return data
        except Exception:
            continue
    return None


def job_summary_text(job: dict[str, Any], aggregate: dict[str, Any]) -> str:
    """Build the HTML notification body for a finished organize job."""
    def number(key: str) -> int:
        try:
            return int(aggregate.get(key) or 0)
        except (TypeError, ValueError):
            return 0

    lines = [
        "<b>115share Organizer · 整理完成</b>",
        f"任务：{html.escape(str(job.get('id') or ''))}",
        f"模式：{'执行' if job.get('apply') else '预览'}",
        f"链接：{number('total')} 条",
        "成功：%d · 待纠正：%d · 已淘汰：%d · 失败：%d" % (
            number("success"), number("unrecognized"),
            number("unqualified"), number("failed"),
        ),
        f"生成 strm：{number('strm_created')}",
    ]
    if number("media_downloaded") or number("media_failed"):
        lines.append("伴生文件：下载 %d · 失败 %d" % (
            number("media_downloaded"), number("media_failed"),
        ))
    errors = [
        str(line) for line in (job.get("log") or [])
        if "错误：" in str(line) or "失效" in str(line)
    ][:3]
    if errors:
        lines.append("异常：" + html.escape(" / ".join(errors)))
    return "\n".join(lines)


# --- Emby webhook events ---------------------------------------------------
# Emby 4.8+ uses library.new / library.deleted; older versions (and some
# plugins) emit item.added / item.deleted. Both are accepted here.
EMBY_PLAY_START = "play_start"
EMBY_PLAY_STOP = "play_stop"
EMBY_INGEST = "ingest"
EMBY_DELETE = "delete"
EMBY_AUTH_OK = "auth_ok"
EMBY_AUTH_FAIL = "auth_fail"
EMBY_TEST = "test"

EMBY_EVENT_LABELS = {
    EMBY_PLAY_START: "开始播放",
    EMBY_PLAY_STOP: "停止播放",
    EMBY_INGEST: "媒体入库",
    EMBY_DELETE: "媒体删除",
    EMBY_AUTH_OK: "用户认证成功",
    EMBY_AUTH_FAIL: "用户认证失败",
}

_EVENT_ALIASES = {
    "playback.start": EMBY_PLAY_START, "media.play": EMBY_PLAY_START,
    "playback.stop": EMBY_PLAY_STOP, "media.stop": EMBY_PLAY_STOP,
    "library.new": EMBY_INGEST, "item.added": EMBY_INGEST,
    "item.add": EMBY_INGEST, "media.added": EMBY_INGEST,
    "library.deleted": EMBY_DELETE, "item.deleted": EMBY_DELETE,
    "item.removed": EMBY_DELETE, "library.removed": EMBY_DELETE,
    "user.authenticated": EMBY_AUTH_OK,
    "user.authentication.success": EMBY_AUTH_OK,
    "authentication.success": EMBY_AUTH_OK,
    "user.authenticationfailed": EMBY_AUTH_FAIL,
    "user.authentication.failed": EMBY_AUTH_FAIL,
    "authentication.failure": EMBY_AUTH_FAIL,
    "system.webhooktest": EMBY_TEST,
    "system.notificationtest": EMBY_TEST,
}


def emby_event_key(payload: dict[str, Any]) -> str | None:
    """Map an Emby Event field to one of the supported notification keys."""
    if not isinstance(payload, dict):
        return None
    raw = payload.get("Event") or payload.get("event") or payload.get("Type") or ""
    raw = str(raw).strip().lower().replace("_", ".")
    return _EVENT_ALIASES.get(raw)


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _as_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _server_name(payload: dict[str, Any]) -> str:
    return _text(_as_dict(payload.get("Server")).get("Name"))


def _stamp(payload: dict[str, Any]) -> str:
    raw = _text(payload.get("Date") or payload.get("Timestamp"))
    return raw[:19].replace("T", " ") if raw else datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _session(payload: dict[str, Any]) -> dict[str, Any]:
    return _as_dict(payload.get("Session"))


def _user_name(payload: dict[str, Any]) -> str:
    user = payload.get("User")
    if isinstance(user, dict):
        return _text(user.get("Name") or user.get("ConnectUserName"))
    if isinstance(user, str):
        return _text(user)
    for key in ("UserName", "user_name", "username", "Name"):
        if payload.get(key):
            return _text(payload.get(key))
    return ""


def _remote_ip(payload: dict[str, Any]) -> str:
    user = _as_dict(payload.get("User"))
    for value in (
        _session(payload).get("RemoteEndPoint"),
        payload.get("RemoteEndPoint"),
        user.get("RemoteEndPoint"),
        payload.get("IP"),
        payload.get("IpAddress"),
    ):
        if _text(value):
            return _text(value)
    return ""


def _media_title(item: dict[str, Any], payload: dict[str, Any] | None = None) -> str:
    name = _text(item.get("Name"))
    series = _text(item.get("SeriesName"))
    media_type = _text(item.get("Type"))
    season = _as_int(item.get("SeasonNumber"))
    episode = _as_int(item.get("IndexNumber") or item.get("EpisodeNumber"))
    title = name or series or _text((payload or {}).get("Title")) or "未知媒体"
    if media_type == "Episode" and series and season is not None and episode is not None:
        return f"{series} S{season:02d}E{episode:02d} · {name}"
    if series and media_type not in ("Episode", "Series"):
        return f"{series} · {name}"
    return title


def _media_lines(payload: dict[str, Any]) -> list[str]:
    item = _as_dict(payload.get("Item"))
    lines = ["标题：" + html.escape(_media_title(item, payload))]
    media_type = _text(item.get("Type"))
    lines.append("类型：" + html.escape(media_type or "未知"))
    year = _as_int(item.get("ProductionYear"))
    if year:
        lines.append(f"年份：{year}")
    path = _text(item.get("Path"))
    if path:
        lines.append("路径：" + html.escape(path))
    return lines


def _tail(payload: dict[str, Any], lines: list[str]) -> list[str]:
    server = _server_name(payload)
    if server:
        lines.append("服务器：" + html.escape(server))
    lines.append("时间：" + html.escape(_stamp(payload)))
    return lines


def _playback_progress(payload: dict[str, Any]) -> float | None:
    info = _as_dict(payload.get("PlaybackInfo"))
    session = _session(payload)
    item = _as_dict(payload.get("Item"))
    position = _as_int(
        info.get("PositionTicks")
        if info.get("PositionTicks") is not None
        else session.get("PositionTicks")
    )
    runtime = _as_int(item.get("RunTimeTicks"))
    if position is None or not runtime:
        return None
    return round(max(0.0, min(100.0, position * 100 / runtime)), 2)


# --- IP location labels ---------------------------------------------------
# A LAN address is labelled "本地局域网"; a public address is resolved to its
# geographic location through a lightweight domestic HTTP API. Lookups are
# cached in-process (locations rarely change) and never use the web proxy:
# the console proxy is reserved for TMDB and Telegram by design.
_IP_LOCATION_CACHE: dict[str, str] = {}
_IP_CACHE_LOCK = threading.Lock()
_IP_LOOKUP_TIMEOUT = 3


def _clean_ip(value: Any) -> str:
    """Strip an optional port from Emby's RemoteEndPoint (e.g. '1.2.3.4:8096')."""
    text = _text(value)
    if not text:
        return ""
    if text.startswith("[") and "]" in text:  # [IPv6]:port
        return text[1:text.index("]")].strip()
    if text.count(":") == 1:  # IPv4:port
        return text.rsplit(":", 1)[0].strip()
    return text


def _is_lan(ip: str) -> bool:
    host = _clean_ip(ip)
    if not host:
        return True
    try:
        addr = ipaddress.ip_address(host)
        return bool(
            addr.is_private or addr.is_loopback or addr.is_link_local
            or addr.is_reserved or addr.is_multicast or not addr.is_global
        )
    except ValueError:
        return host.startswith(("192.168.", "10.", "172.", "127.", "169.254."))


def _ip_lookup(url: str) -> dict[str, Any] | None:
    """GET one location API with a direct (proxy-free) opener."""
    try:
        request = urllib.request.Request(
            url, headers={"User-Agent": "115share-organizer/1.0"}
        )
        # Low-cost public endpoints; failures simply omit the location suffix.
        with _opener(None).open(request, timeout=_IP_LOOKUP_TIMEOUT) as response:
            raw = response.read()
        try:
            text = raw.decode("utf-8")
            if "\ufffd" in text:  # pconline answers in GBK, not UTF-8
                raise UnicodeDecodeError("utf-8", raw, 0, len(raw), "invalid")
            return json.loads(text)
        except UnicodeDecodeError:
            return json.loads(raw.decode("gbk", "replace"))
    except Exception:
        return None


def _parse_pconline(data: dict[str, Any] | None) -> str:
    if not isinstance(data, dict) or data.get("err"):
        return ""
    return _text(data.get("addr"))


def _parse_baidu(data: dict[str, Any] | None) -> str:
    rows = data.get("data") if isinstance(data, dict) else None
    if isinstance(rows, list) and rows and isinstance(rows[0], dict):
        return _text(rows[0].get("location"))
    return ""


def _parse_ip9(data: dict[str, Any] | None) -> str:
    if not isinstance(data, dict) or _text(data.get("ret")) != "200":
        return ""
    info = _as_dict(data.get("data"))
    parts: list[str] = []
    for key in ("country", "prov", "city"):
        value = _text(info.get(key))
        if value and value not in parts:
            parts.append(value)
    isp = _text(info.get("isp"))
    if isp:
        parts.append(isp)
    return " ".join(parts)


def _ip_location(ip: str) -> str:
    """Suffix for a playback IP: LAN label or public-IP location (may be '')."""
    host = _clean_ip(ip)
    if not host:
        return ""
    if _is_lan(host):
        return "本地局域网"
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return ""  # hostname, not an IP address
    with _IP_CACHE_LOCK:
        cached = _IP_LOCATION_CACHE.get(host)
    if cached is not None:
        return cached
    quoted = urllib.parse.quote(host)
    providers = (
        (f"https://whois.pconline.com.cn/ipJson.jsp?ip={quoted}&json=true", _parse_pconline),
        (f"https://opendata.baidu.com/api.php?query={quoted}&co=&resource_id=6006&oe=utf8", _parse_baidu),
        (f"https://ip9.com.cn/get?ip={quoted}", _parse_ip9),
    )
    for url, parser in providers:
        location = parser(_ip_lookup(url))
        if location:
            with _IP_CACHE_LOCK:
                _IP_LOCATION_CACHE[host] = location
            return location
    return ""


def _ip_display(ip: Any) -> str:
    """'1.2.3.4 浙江省杭州市 电信' or '192.168.50.18 本地局域网'."""
    host = _clean_ip(ip)
    if not host:
        return ""
    label = _ip_location(host)
    return host + (" " + label if label else "")


def emby_play_caption(payload: dict[str, Any], stopped: bool = False) -> str:
    """Caption for the photo message, styled after the reference screenshots."""
    item = _as_dict(payload.get("Item"))
    name = _text(item.get("Name"))
    series = _text(item.get("SeriesName"))
    media_type = _text(item.get("Type"))
    season = _as_int(item.get("SeasonNumber"))
    episode = _as_int(item.get("IndexNumber") or item.get("EpisodeNumber"))
    year = _as_int(item.get("ProductionYear"))
    verb = "停止播放" if stopped else "开始播放"
    if media_type == "Episode" and series:
        suffix = f" S{season}E{episode}" if season is not None and episode is not None else ""
        heading = f"{verb}剧集 {series}{suffix} {name}".strip()
    else:
        year_text = f" ({year})" if year else ""
        heading = f"{verb}电影 {name}{year_text}".strip()

    lines = [f"<b>{html.escape(heading)}</b>"]
    user = _user_name(payload)
    if user:
        lines.append("用户：" + html.escape(user))
    session = _session(payload)
    client = _text(session.get("Client"))
    device = _text(session.get("DeviceName"))
    machine = " ".join(x for x in (client, device) if x)
    if machine:
        lines.append("设备：" + html.escape(machine))
    ip = _remote_ip(payload)
    if ip:
        lines.append("IP地址：" + html.escape(_ip_display(ip)))
    progress = _playback_progress(payload)
    if progress is not None:
        lines.append(f"进度：{progress:.2f}%")
    overview = _text(item.get("Overview"))
    if overview:
        short = overview[:110] + ("…" if len(overview) > 110 else "")
        lines.append("剧情：" + html.escape(short))
    lines.append("时间：" + html.escape(_stamp(payload)))
    return "\n".join(lines)


def group_ingest_items(items: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Group buffered ingest events the same way the caption does.

    A batch may contain many movies. Sending one photo with a caption for all
    of them both produces a Telegram 400 (caption too long) and leaves all but
    the first movie without an image. One notification per group fixes both.
    """
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for item in items:
        if item.get("type") == "Episode":
            key = ("episode", f"{item.get('series') or ''}|{item.get('season')}")
        else:
            key = ("single", str(item.get("title") or "") + str(item.get("path") or ""))
        groups.setdefault(key, []).append(item)
    return list(groups.values())


def emby_ingest_caption_for_group(group: list[dict[str, Any]]) -> str:
    """Caption for one show/movie group; each group gets its own photo."""
    if not group:
        return ""
    first = group[0]
    year = _as_int(first.get("year"))
    year_text = f" ({year})" if year else ""
    if first.get("type") == "Episode":
        series = _text(first.get("series")) or _text(first.get("title")) or "未知剧集"
        heading = f"{series}{year_text} 入库成功"
        season = _as_int(first.get("season"))
        numbers = sorted({n for n in (_as_int(i.get("episode")) for i in group) if n is not None})
        if numbers:
            ep_text = f"E{numbers[0]:02d}"
            if len(numbers) > 1:
                ep_text += f"-E{numbers[-1]:02d}"
            season_text = f"S{season:02d} " if season is not None else ""
            detail = f"集数：{season_text}{ep_text}，共 {len(group)} 集" if len(group) > 1 else f"集数：{season_text}{ep_text}"
        else:
            detail = ""
    else:
        heading = f"{_text(first.get('title')) or '未知媒体'}{year_text} 入库成功"
        detail = ""
    block = [f"<b>{html.escape(heading)}</b>"]
    if detail:
        block.append(html.escape(detail))
    block.append("时间：" + html.escape(_text(first.get("date")) or _stamp({})))
    overview = _text(next((i.get("overview") for i in group if i.get("overview")), ""))
    if overview:
        short = overview[:110] + ("…" if len(overview) > 110 else "")
        block.append("剧情：" + html.escape(short))
    return "\n".join(block)


def emby_ingest_caption(items: list[dict[str, Any]]) -> str:
    """Ingest caption: 'Show (year) 入库成功' + episode range + time + plot."""
    return "\n\n".join(
        text for text in (
            emby_ingest_caption_for_group(group)
            for group in group_ingest_items(items)
        ) if text
    )


def emby_delete_caption(payload: dict[str, Any]) -> str:
    """Delete notice in the same layout as the ingest notice, with a photo."""
    item = _as_dict(payload.get("Item"))
    title = _media_title(item, payload)
    year = _as_int(item.get("ProductionYear"))
    year_text = f" ({year})" if year else ""
    lines = [f"<b>{html.escape(title)}{html.escape(year_text)} 已删除</b>"]
    if _text(item.get("Type")) == "Episode":
        season = _as_int(item.get("SeasonNumber"))
        episode = _as_int(item.get("IndexNumber") or item.get("EpisodeNumber"))
        if season is not None or episode is not None:
            detail = "集数："
            if season is not None:
                detail += f"S{season:02d} "
            if episode is not None:
                detail += f"E{episode:02d}"
            lines.append(html.escape(detail))
    path = _text(item.get("Path"))
    if path:
        lines.append("路径：" + html.escape(path))
    user = _user_name(payload)
    if user:
        lines.append("用户：" + html.escape(user))
    return "\n".join(_tail(payload, lines))


def emby_event_text(payload: dict[str, Any]) -> str | None:
    """Build an immediate Telegram message for a non-ingest Emby event."""
    key = emby_event_key(payload)
    if not key or key == EMBY_INGEST:
        return None
    if key == EMBY_TEST:
        return "<b>Emby Webhook 测试</b>\n已收到 Emby 发来的测试事件。"

    if key in (EMBY_PLAY_START, EMBY_PLAY_STOP):
        label = EMBY_EVENT_LABELS[key]
        lines = [f"<b>Emby {label}</b>"] + _media_lines(payload)
        user = _user_name(payload)
        if user:
            lines.append("用户：" + html.escape(user))
        session = _session(payload)
        device = _text(session.get("DeviceName") or session.get("Client"))
        client = _text(session.get("Client") or session.get("ApplicationVersion"))
        if device:
            detail = f"{device} · {client}" if client and client != device else device
            lines.append("设备：" + html.escape(detail))
        ip = _remote_ip(payload)
        if ip:
            lines.append("IP：" + html.escape(_ip_display(ip)))
        if key == EMBY_PLAY_STOP:
            progress = _playback_progress(payload)
            if progress is not None:
                lines.append(f"播放进度：{progress:.2f}%")
        overview = _text(_as_dict(payload.get("Item")).get("Overview"))
        if overview:
            short = overview[:120] + ("…" if len(overview) > 120 else "")
            lines.append("简介：" + html.escape(short))
        return "\n".join(_tail(payload, lines))

    if key == EMBY_DELETE:
        lines = ["<b>Emby 媒体删除</b>"] + _media_lines(payload)
        user = _user_name(payload)
        if user:
            lines.append("用户：" + html.escape(user))
        return "\n".join(_tail(payload, lines))

    label = EMBY_EVENT_LABELS[key]
    lines = [f"<b>Emby {label}</b>"]
    user = _user_name(payload)
    if user:
        lines.append("用户：" + html.escape(user))
    ip = _remote_ip(payload)
    if ip:
        lines.append("IP：" + html.escape(_ip_display(ip)))
    client = _text(_session(payload).get("Client"))
    if client:
        lines.append("客户端：" + html.escape(client))
    return "\n".join(_tail(payload, lines))


def emby_ingest_item(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Extract a comparable item from an Emby ingest webhook."""
    if emby_event_key(payload) != EMBY_INGEST:
        return None
    item = _as_dict(payload.get("Item"))
    tags = _as_dict(item.get("ImageTags"))
    backdrops = item.get("BackdropImageTags")
    return {
        "series": _text(item.get("SeriesName")),
        "season": _as_int(item.get("SeasonNumber")),
        "episode": _as_int(item.get("IndexNumber") or item.get("EpisodeNumber")),
        "name": _text(item.get("Name")),
        "title": _media_title(item, payload),
        "type": _text(item.get("Type")),
        "year": _as_int(item.get("ProductionYear")),
        "path": _text(item.get("Path")),
        "overview": _text(item.get("Overview")),
        "item_id": _text(item.get("Id")),
        "series_id": _text(item.get("SeriesId")),
        "backdrop_tag": _text(backdrops[0]) if isinstance(backdrops, list) and backdrops else "",
        "primary_tag": _text(tags.get("Primary")),
        "server": _server_name(payload),
        "date": _stamp(payload),
    }


def emby_ingest_text(items: list[dict[str, Any]]) -> str | None:
    """Build one ingest message, collapsing episodes of the same show/season."""
    if not items:
        return None
    lines = ["<b>Emby 入库通知</b>"]
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for item in items:
        if item.get("type") == "Episode":
            key = ("episode", f"{item.get('series') or ''}|{item.get('season')}")
        else:
            key = ("single", str(item.get("title") or "") + str(item.get("path") or ""))
        groups.setdefault(key, []).append(item)

    for group in groups.values():
        if len(group) > 1 and group[0].get("type") == "Episode":
            series = _text(group[0].get("series")) or "未知剧集"
            season = _as_int(group[0].get("season"))
            label = f"{series} S{season:02d}" if season is not None else series
            episodes = []
            for item in group:
                number = _as_int(item.get("episode"))
                episodes.append(
                    f"E{number:02d} {item.get('name') or ''}".strip()
                    if number is not None else str(item.get("name") or "")
                )
            shown = "、".join(episodes[:12])
            if len(episodes) > 12:
                shown += f" 等 {len(episodes)} 集"
            lines.append(
                f"📺 {html.escape(label)} 新增 {len(group)} 集：{html.escape(shown)}"
            )
            continue
        for item in group:
            lines.append("标题：" + html.escape(str(item.get("title") or "未知媒体")))
            if item.get("type"):
                lines.append("类型：" + html.escape(str(item["type"])))
            if item.get("year"):
                lines.append(f"年份：{int(item['year'])}")
            if item.get("path"):
                lines.append("路径：" + html.escape(str(item["path"])))

    if len(items) > 1:
        lines.append(f"共 {len(items)} 项")
    server = _text(next((i.get("server") for i in items if i.get("server")), ""))
    if server:
        lines.append("服务器：" + html.escape(server))
    lines.append("时间：" + html.escape(_text(items[-1].get("date")) or _stamp({})))
    return "\n".join(lines)


def emby_webhook_text(payload: dict[str, Any]) -> str | None:
    """Single-item ingest message (kept for callers that do not buffer)."""
    item = emby_ingest_item(payload)
    return emby_ingest_text([item]) if item else None


def error_text(job: dict[str, Any], error: str) -> str:
    return "\n".join([
        "<b>115share Organizer · 整理失败</b>",
        f"任务：{html.escape(str(job.get('id') or ''))}",
        "错误：" + html.escape(str(error or "")),
    ])


def test_message_text() -> str:
    return "<b>115share Organizer</b>\n测试消息发送成功。"

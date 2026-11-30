"""Lightweight HTTP reverse proxy for Emby, written with the stdlib only.

The container has no nginx/socat, so this implements the equivalent of a
plain ``proxy_pass``: method/path/query/headers/body passthrough, streaming
responses (no full buffering — essential for video playback and Range
requests), and a raw WebSocket tunnel for Emby's realtime/socket endpoints.

It deliberately does NOT do njs-style PlaybackInfo rewriting; that is a
separate concern. This is a plain port forward.
"""
from __future__ import annotations

import http.client
import json
import re
import select
import socket
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

# Callback used to turn an Emby playback request into a direct 115 CDN URL.
# Signature: (item_id, media_source_id, api_key, user_agent) -> url | None
# Returning None (or raising) makes the proxy fall back to plain passthrough.
StreamResolver = Callable[[str, str, str, str], str | None]

# /emby/videos/<itemId>/stream.mp4  (also /original, /stream/<name>)
_STREAM_PATH_RE = re.compile(r"/videos/(?P<item>[^/]+)/(?:stream|original)", re.I)


def check_upstream(upstream: str, timeout: float = 5.0) -> dict[str, Any]:
    """Ping an Emby upstream's public info endpoint (direct, no proxy).

    Returns a small dict always: ok/name/version/latency_ms/error. Never raises.
    """
    base = (upstream or "").strip().rstrip("/")
    if not base:
        return {"ok": False, "error": "未填写上游地址"}
    url = base + "/emby/System/Info/Public"
    started = time.monotonic()
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8", "replace"))
        return {
            "ok": True,
            "name": str(payload.get("ServerName") or payload.get("Name") or ""),
            "version": str(payload.get("Version") or ""),
            "latency_ms": int((time.monotonic() - started) * 1000),
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc) or exc.__class__.__name__}


def pick_media_path(payload: Any, media_source_id: str = "") -> str:
    """Extract the MediaSource.Path (the strm's inner URL) from an Items reply.

    ``media_source_id`` selects the matching source when Emby exposes several;
    otherwise the first source's Path is used. Never raises on malformed data.
    """
    if not isinstance(payload, dict):
        return ""
    items = payload.get("Items")
    if not isinstance(items, list) or not items or not isinstance(items[0], dict):
        return ""
    item = items[0]
    sources = item.get("MediaSources")
    chosen: dict[str, Any] = {}
    if isinstance(sources, list):
        if media_source_id:
            for source in sources:
                if isinstance(source, dict) and str(source.get("Id") or "").lower() \
                        == str(media_source_id).lower():
                    chosen = source
                    break
        if not chosen and sources and isinstance(sources[0], dict):
            chosen = sources[0]
    return str(chosen.get("Path") or item.get("Path") or "").strip()


def pickcode_from_media_path(path: str) -> tuple[str, str]:
    """Return (route, value) parsed from an Emby MediaSource.Path.

    Handles the strm content address, e.g.
    ``http://host:port/d/dcbg4sre3l9rhxyao?/NAME.mp4`` -> ("d", "dcbg4...").
    The host/port in front of /d/ is deliberately ignored: only the route and
    the pickcode/share parameter are relevant to 115 link resolution.
    """
    raw = (path or "").strip()
    if not raw:
        return "", ""
    if "://" not in raw:
        raw = "http://" + raw
    split = urllib.parse.urlsplit(raw)
    segment = (split.path or "").strip()
    for suffix in (".mkv", ".mp4", ".ts", ".avi", ".iso", ".m2ts", ".flv", ".rmvb", ".wmv"):
        if segment.lower().endswith(suffix):
            segment = segment[: -len(suffix)]
            break
    lowered = segment.lower()
    if "/d/" in lowered:
        return "d", segment[lowered.index("/d/") + 3:].strip("/")
    if "/s/" in lowered:
        return "s", segment[lowered.index("/s/") + 3:].strip("/")
    return "", ""

# Hop-by-hop headers must not be forwarded (RFC 7230 6.1).
_HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "transfer-encoding", "upgrade", "proxy-connection",
}

# Request headers we add/override so Emby logs the real client address.
_FORWARD_HEADERS = ("X-Forwarded-For", "X-Forwarded-Proto", "X-Forwarded-Host", "X-Real-IP")

_CHUNK = 64 * 1024


def parse_upstream(url: str) -> tuple[str, int, bool, str]:
    """Return (host, port, is_https, base_path) from an upstream URL."""
    raw = (url or "").strip()
    if not raw:
        raise ValueError("上游地址为空")
    if "://" not in raw:
        raw = "http://" + raw
    parsed = urllib.parse.urlsplit(raw)
    scheme = (parsed.scheme or "http").lower()
    if scheme not in ("http", "https"):
        raise ValueError("不支持的上游协议：%s" % scheme)
    port = parsed.port or (443 if scheme == "https" else 80)
    return parsed.hostname or "", port, scheme == "https", (parsed.path or "").rstrip("/")


def _clean_headers(headers: Any) -> dict[str, str]:
    result: dict[str, str] = {}
    # Accept both email.message.Message (HTTPMessage) and a list of pairs,
    # since http.client.getheaders() returns the latter.
    pairs = headers.items() if hasattr(headers, "items") else list(headers)
    for key, value in pairs:
        low = str(key).lower()
        if low in _HOP_BY_HOP or low == "host":
            continue
        result[key] = value
    return result


def make_proxy_handler(
    upstream_url: str,
    logger: Any = None,
    stream_resolver: StreamResolver | None = None,
) -> type[BaseHTTPRequestHandler]:
    host, port, is_https, base_path = parse_upstream(upstream_url)

    class ProxyHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        # No buffering: for the WebSocket tunnel we must own every raw byte.
        rbufsize = 0
        wbufsize = 0

        def log_message(self, fmt: str, *args: Any) -> None:
            if logger is not None:
                logger.info("Emby 反代 %s - %s", self.address_string(), fmt % args)

        def _upstream(self, timeout: float) -> http.client.HTTPConnection:
            if is_https:
                return http.client.HTTPSConnection(host, port, timeout=timeout)
            return http.client.HTTPConnection(host, port, timeout=timeout)

        def _forward_headers(self) -> dict[str, str]:
            headers = _clean_headers(self.headers)
            client_ip = self.client_address[0] if self.client_address else ""
            headers.setdefault("X-Forwarded-For", client_ip)
            headers.setdefault("X-Forwarded-Proto", "http")
            headers.setdefault("X-Forwarded-Host", self.headers.get("Host", ""))
            headers.setdefault("X-Real-IP", client_ip)
            return headers

        def _try_resolve_playback(self) -> bool:
            """Intercept an Emby stream request and 302 to the resolved 115 URL.

            Returns True when a response was sent, False to continue normal
            passthrough. Only GET/HEAD are considered (the ones a player uses).
            """
            if stream_resolver is None or self.command not in ("GET", "HEAD"):
                return False
            parsed = urllib.parse.urlsplit(self.path)
            match = _STREAM_PATH_RE.search(parsed.path)
            if not match:
                return False
            query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            api_key = (
                (query.get("api_key") or [""])[0]
                or (self.headers.get("X-Emby-Token") or "").strip()
                or (self.headers.get("X-MediaBrowser-Token") or "").strip()
            )
            media_source_id = (
                (query.get("MediaSourceId") or query.get("mediaSourceId") or [""])[0]
            )
            item_id = match.group("item")
            ua = (self.headers.get("User-Agent") or "").strip()
            try:
                url = stream_resolver(item_id, media_source_id, api_key, ua)
            except Exception as exc:  # resolver failure must not break playback
                if logger is not None:
                    logger.warning("Emby 播放换链失败，回退原样反代：%s", exc)
                return False
            if not url or not str(url).startswith(("http://", "https://")):
                return False
            if logger is not None:
                logger.info("Emby 播放换链 302：item=%s -> %s", item_id, str(url)[:120])
            self.send_response_only(302, "Found")
            self.send_header("Location", str(url))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return True

        def _do_proxy(self) -> None:
            # WebSocket upgrade arrives as a normal GET with an Upgrade header;
            # switch to the raw tunnel before any HTTP response is emitted.
            if "websocket" in (self.headers.get("Upgrade") or "").lower():
                return self._tunnel_websocket()
            if self._try_resolve_playback():
                return
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else None
            target = base_path + self.path
            headers = self._forward_headers()
            # Streaming media needs a generous read timeout; Range is passed
            # through untouched, so the upstream can seek normally.
            conn = self._upstream(timeout=300)
            try:
                conn.request(self.command, target, body=body, headers=headers)
                resp = conn.getresponse()
                out_headers = _clean_headers(resp.getheaders())
                # Emby may send chunked responses; http.client decodes them, so
                # we re-chunk to the client when no Content-Length is present.
                has_length = any(k.lower() == "content-length" for k in out_headers)
                self.send_response_only(resp.status, resp.reason)
                for key, value in out_headers.items():
                    self.send_header(key, value)
                if not has_length and resp.status not in (204, 304):
                    self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                if resp.status in (204, 304) or self.command == "HEAD":
                    return
                while True:
                    chunk = resp.read(_CHUNK)
                    if not chunk:
                        break
                    if has_length:
                        self.wfile.write(chunk)
                    else:
                        self.wfile.write(("%X\r\n" % len(chunk)).encode() + chunk + b"\r\n")
                if not has_length and resp.status not in (204, 304):
                    self.wfile.write(b"0\r\n\r\n")
            except (BrokenPipeError, ConnectionResetError):
                # Player closed the stream (e.g. seek) — normal for media proxying.
                return
            except Exception as exc:
                message = ("Emby 反代失败：%s" % exc).encode("utf-8")
                try:
                    self.send_response_only(502, "Bad Gateway")
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.send_header("Content-Length", str(len(message)))
                    self.end_headers()
                    self.wfile.write(message)
                except Exception:
                    pass
            finally:
                conn.close()

        def _tunnel_websocket(self) -> None:
            """Raw bidirectional relay after an HTTP 101 upgrade."""
            sock: socket.socket | None = None
            try:
                sock = socket.create_connection((host, port), timeout=10)
                request_line = "%s %s%s HTTP/1.1\r\n" % (
                    self.command, base_path, self.path
                )
                # Upgrade requests must keep their hop-by-hop headers intact.
                headers = dict(self.headers.items())
                headers["Host"] = "%s:%d" % (host, port)
                raw = request_line + "".join(
                    "%s: %s\r\n" % (k, v) for k, v in headers.items()
                ) + "\r\n"
                sock.sendall(raw.encode("latin-1"))
                # Read the upstream response headers and relay verbatim.
                response = b""
                while b"\r\n\r\n" not in response:
                    part = sock.recv(4096)
                    if not part:
                        break
                    response += part
                head, _, rest = response.partition(b"\r\n\r\n")
                self.wfile.write(head + b"\r\n\r\n")
                if rest:
                    self.wfile.write(rest)
                self.wfile.flush()
                sock.settimeout(None)
                self.connection.settimeout(None)
                endpoints = [self.connection, sock]
                while True:
                    readable, _, _ = select.select(endpoints, [], endpoints)
                    if not readable:
                        break
                    for src in readable:
                        data = src.recv(_CHUNK)
                        if not data:
                            return
                        (sock if src is self.connection else self.connection).sendall(data)
            except (BrokenPipeError, ConnectionResetError, OSError):
                return
            finally:
                if sock is not None:
                    sock.close()

        do_GET = _do_proxy
        do_POST = _do_proxy
        do_PUT = _do_proxy
        do_DELETE = _do_proxy
        do_HEAD = _do_proxy
        do_PATCH = _do_proxy
        do_OPTIONS = _do_proxy

    return ProxyHandler


def start_proxy(upstream_url: str, host: str = "0.0.0.0", port: int = 9121,
                logger: Any = None,
                stream_resolver: StreamResolver | None = None,
                ) -> tuple[ThreadingHTTPServer, threading.Thread]:
    """Start the reverse proxy in a daemon thread; return (server, thread)."""
    server = ThreadingHTTPServer(
        (host, port), make_proxy_handler(upstream_url, logger, stream_resolver)
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True, name="emby-proxy")
    thread.start()
    return server, thread

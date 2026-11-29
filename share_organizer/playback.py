"""Self-contained 302 playback: resolve 115 share files to CDN URLs.

This replaces external ``/s/`` and ``/d/`` 302 endpoints. The 115
API ``share_download_url`` (app=chrome) returns the CDN URL directly and,
crucially, reports expired shares explicitly
(errno 4100018 "链接已过期"), which the enumeration API never does.

A logged-in 115 cookie is required, because 115 only issues the signed CDN
URL to an authenticated account. Generated strm files themselves stay free
of any cookie; only this server-side resolver needs it.
"""
from __future__ import annotations

from dataclasses import dataclass

PLAYABLE = "playable"
EXPIRED = "expired"
NEED_LOGIN = "need_login"
NEED_PASSWORD = "need_password"
UNKNOWN = "unknown"

_EXPIRED_MARKERS = ("4100018", "链接已过期", "已过期", "分享不存在", "已删除")
_PASSWORD_MARKERS = ("提取码", "密码", "recvcode", "4100019", "4100026")
_LOGIN_MARKERS = ("990001", "登录超时", "请重新登录", "未登录")


@dataclass
class Resolved:
    url: str = ""
    state: str = UNKNOWN
    message: str = ""


def classify_error(exc: Exception | str) -> str:
    """Classify a 115 download error without ever guessing 'playable'."""
    text = str(exc)
    low = text.lower()
    for marker in _LOGIN_MARKERS:
        if marker.lower() in low:
            return NEED_LOGIN
    for marker in _EXPIRED_MARKERS:
        if marker in text:
            return EXPIRED
    for marker in _PASSWORD_MARKERS:
        if marker.lower() in low or marker in text:
            return NEED_PASSWORD
    return UNKNOWN


def _client(cookie: str):
    if not (cookie or "").strip():
        raise PermissionError("115 未登录：请在「115 账号」页扫码授权后再生成/播放 strm")
    try:
        from p115client import P115Client  # type: ignore
    except ImportError as exc:
        raise RuntimeError("缺少 p115client，请先执行 pip install p115client") from exc
    return P115Client(cookie.strip())


def resolve_share(cookie: str, share_code: str, receive_code: str,
                  file_id: str, user_agent: str = "") -> Resolved:
    """Resolve a share file to its CDN download URL (share-direct route).

    ``user_agent`` is accepted for route symmetry. Share links' CDN signatures
    do not require UA matching (verified: the /s/ route plays fine), so it is
    intentionally not forwarded to the 115 API.
    """
    try:
        client = _client(cookie)
    except Exception as exc:
        return Resolved(state=classify_error(exc), message=str(exc))
    try:
        url = client.share_download_url(
            {
                "share_code": str(share_code or "").strip(),
                "receive_code": str(receive_code or "").strip(),
                "file_id": str(file_id or "").strip(),
            },
            app="chrome",
        )
        url = str(url or "").strip()
        if not url.startswith(("http://", "https://")):
            return Resolved(state=UNKNOWN, message="115 未返回有效的下载地址：%s" % url[:160])
        return Resolved(url=url, state=PLAYABLE, message="HTTP 302")
    except Exception as exc:
        return Resolved(state=classify_error(exc), message=str(exc)[:300])


# 115 signs the CDN URL with the User-Agent used to obtain it (the URL carries
# ``f=1`` meaning "request must send the same UA"). A 302 only redirects the
# player, which keeps its OWN UA — so we must resolve with the player's UA
# (read from the incoming request) or 115 returns 403 invalid signature.
DEFAULT_PLAYER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


def resolve_route(cookie: str, route: str, value: str,
                  user_agent: str = DEFAULT_PLAYER_UA) -> Resolved:
    """Resolve a /d/ pickcode or /s/ share link to a 115 CDN URL."""
    ua = (user_agent or "").strip() or DEFAULT_PLAYER_UA
    if route == "s":
        parts = (value or "").split("_")
        if len(parts) < 3:
            return Resolved(state=UNKNOWN, message="302 地址格式错误")
        file_id, receive_code = parts[-1], parts[-2]
        share_code = "_".join(parts[:-2])
        return resolve_share(cookie, share_code, receive_code, file_id, user_agent=ua)
    if route == "d":
        if not (value or "").strip():
            return Resolved(state=UNKNOWN, message="302 地址缺少 pickcode")
        return resolve_pickcode(cookie, value, user_agent=ua)
    return Resolved(state=UNKNOWN, message="无法识别的播放地址")


def resolve_pickcode(cookie: str, pickcode: str,
                     user_agent: str = DEFAULT_PLAYER_UA) -> Resolved:
    """Resolve an owned file by pick_code (account-direct route).

    ``user_agent`` must be the UA the player will use when following the 302;
    115 embeds it in the CDN signature (``f=1``), so a mismatch yields 403.
    """
    try:
        client = _client(cookie)
    except Exception as exc:
        return Resolved(state=classify_error(exc), message=str(exc))
    try:
        url = client.download_url(
            str(pickcode or "").strip(),
            app="chrome",
            user_agent=(user_agent or DEFAULT_PLAYER_UA),
        )
        url = str(url or "").strip()
        if not url.startswith(("http://", "https://")):
            return Resolved(state=UNKNOWN, message="115 未返回有效的下载地址：%s" % url[:160])
        return Resolved(url=url, state=PLAYABLE, message="HTTP 302")
    except Exception as exc:
        return Resolved(state=classify_error(exc), message=str(exc)[:300])

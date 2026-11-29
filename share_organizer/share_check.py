"""Share-link validity checks and cleanup of the strm files they produced.

A share is only treated as expired when the 115 API explicitly says the share
is gone / deleted / invalid. Password and network problems must never trigger
deletion: they are transient and the files may still be perfectly reachable.
"""
from __future__ import annotations

import http.client
import os
import urllib.parse
from dataclasses import dataclass, replace
from typing import Any, Callable

from . import playback
from .config import AppConfig
from .share_source import P115ShareSource

VALID = "valid"
EXPIRED = "expired"
NEED_PASSWORD = "need_password"
UNKNOWN = "unknown"

# 302 探测结果
PLAYABLE = "playable"
DEAD = "dead"

_REDIRECT_CODES = (301, 302, 303, 307, 308)
_DEAD_CODES = (400, 403, 404, 410, 500, 502, 503, 504)


def probe_playback(url: str, timeout: float = 10.0) -> tuple[str, str]:
    """探测 strm 的 302 播放链路是否可用。

    115 的分享枚举接口在分享过期后仍会返回完整文件列表，因此「枚举成功」
    不能证明分享有效。可靠信号是 302 播放链路能否给出重定向：有效
    分享返回 302，过期分享返回 500。只发一次 GET（Range 限制）且不跟随
    重定向，几乎不消耗流量。

    返回 ``(PLAYABLE|DEAD|UNKNOWN, 说明)``。网络错误/超时一律 UNKNOWN，
    避免因播放链路临时不可达而误删 strm。
    """
    try:
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return UNKNOWN, "302 地址无效：%s" % url[:120]
        target = parsed.path or "/"
        if parsed.query:
            target += "?" + parsed.query
        if parsed.scheme == "https":
            conn = http.client.HTTPSConnection(
                parsed.hostname, parsed.port or 443, timeout=timeout
            )
        else:
            conn = http.client.HTTPConnection(
                parsed.hostname, parsed.port or 80, timeout=timeout
            )
        try:
            conn.request(
                "GET", target,
                headers={"User-Agent": "share115-organizer/1.0", "Range": "bytes=0-0"},
            )
            resp = conn.getresponse()
            code = int(resp.status)
            location = resp.getheader("Location") or ""
        finally:
            conn.close()
        if code in _REDIRECT_CODES and location:
            return PLAYABLE, "HTTP %d" % code
        if code in _DEAD_CODES:
            return DEAD, "HTTP %d" % code
        return UNKNOWN, "HTTP %d" % code
    except Exception as exc:
        return UNKNOWN, "探测失败：%s" % str(exc)[:120]


def verify_files_playable(share_config: Any, files: list[Any]) -> tuple[str, str]:
    """用枚举到的首个文件验证整个分享的播放链路。

    直接调用 115 的分享下载接口（与本项目内置 302 播放完全同源），不再依赖
    任何外部依赖。115 会明确报出 ``链接已过期``，这正是枚举接口缺失的信号。
    """
    if not files:
        return UNKNOWN, "没有可验证的视频文件"
    file = files[0]
    result = playback.resolve_share(
        str(getattr(share_config, "cookie", "") or ""),
        str(getattr(file, "share_code", "") or ""),
        str(getattr(file, "receive_code", "") or ""),
        str(getattr(file, "file_id", "") or ""),
    )
    if result.state == playback.PLAYABLE:
        return PLAYABLE, "115 下载链路验证通过（HTTP 302）"
    if result.state == playback.EXPIRED:
        return DEAD, "链接已过期（%s）" % result.message[:160]
    return UNKNOWN, "无法确认分享是否有效：%s" % result.message[:160]


# 供整理入口复用的统一结论：返回 (是否过期, 说明)
def share_is_dead(share_config: Any, files: list[Any]) -> tuple[bool, str]:
    state, detail = verify_files_playable(share_config, files)
    return state == DEAD, detail

# Checked first: "提取码不存在" contains "不存在" but is a code problem, not a
# dead share, so we must not delete anything on that signal.
PASSWORD_MARKERS = (
    "提取码", "密码", "需要登录", "请先登录", "password", "recvcode", "login",
    "990001", "分享需要提取码",
)
INVALID_MARKERS = (
    "分享不存在", "分享已失效", "分享失效", "已删除", "已被删除", "已过期",
    "分享已取消", "链接不存在", "链接已失效", "4100026", "not found",
    "file not exist", "404",
)


@dataclass
class ShareCheckResult:
    status: str
    message: str
    file_count: int = 0

    @property
    def expired(self) -> bool:
        return self.status == EXPIRED


@dataclass
class ShareCleanup:
    """Result of removing strm files produced by one share link.

    Iterating yields the first two fields for backward compatibility with
    callers written as ``deleted, skipped = delete_share_strms(...)``.
    """
    record_ids: list[int]
    skipped: int = 0
    dirs_removed: int = 0

    def __iter__(self):
        yield self.record_ids
        yield self.skipped


def classify_error(text: str) -> str:
    """Map an enumeration error to a share-check status (conservative)."""
    low = (text or "").lower()
    for marker in PASSWORD_MARKERS:
        if marker.lower() in low or marker in (text or ""):
            return NEED_PASSWORD
    for marker in INVALID_MARKERS:
        if marker.lower() in low or marker in (text or ""):
            return EXPIRED
    return UNKNOWN


class ShareChecker:
    """Check a share link: enumeration + 302 playback verification.

    115's enumeration API still returns the full file list for cancelled /
    expired shares, so enumeration alone is not proof of validity. After a
    successful enumeration we probe the 302 route with the first file.
    ``verifier`` can be injected for offline tests.
    """

    def __init__(
        self, config: AppConfig,
        enumerator: Callable[[str], list[Any]] | None = None,
        verifier: Callable[[list[Any]], tuple[str, str]] | None = None,
    ):
        self.config = config
        self._enumerator = enumerator
        self._verifier = verifier

    def check(self, share_url: str) -> ShareCheckResult:
        share_url = (share_url or "").strip()
        if not share_url:
            return ShareCheckResult(UNKNOWN, "历史记录里没有分享链接")
        try:
            files = self._enumerate(share_url)
        except Exception as exc:
            text = str(exc)
            status = classify_error(text)
            prefix = {
                EXPIRED: "分享已失效",
                NEED_PASSWORD: "无法确认分享是否有效",
                UNKNOWN: "无法确认分享是否有效",
            }[status]
            return ShareCheckResult(status, "%s：%s" % (prefix, text[:300]))
        if not files:
            return ShareCheckResult(
                UNKNOWN, "枚举到 0 个视频文件，无法确认分享是否有效", 0
            )
        state, detail = (
            self._verifier(files) if self._verifier is not None
            else verify_files_playable(self.config.share, files)
        )
        if state == DEAD:
            return ShareCheckResult(
                EXPIRED,
                "分享已失效：枚举仍返回 %d 个文件，但 302 播放链路返回 %s"
                % (len(files), detail),
                len(files),
            )
        if state == PLAYABLE:
            return ShareCheckResult(
                VALID,
                "分享有效，枚举到 %d 个视频文件，302 播放验证通过（%s）"
                % (len(files), detail),
                len(files),
            )
        return ShareCheckResult(
            UNKNOWN,
            "枚举到 %d 个视频文件，但无法完成 302 播放验证（%s）"
            % (len(files), detail),
            len(files),
        )

    def _enumerate(self, share_url: str) -> list[Any]:
        if self._enumerator is not None:
            return self._enumerator(share_url)
        cfg = replace(self.config.share, code=share_url)
        return P115ShareSource(cfg).enumerate()


def prune_empty_dirs(root: str, file_paths: list[str]) -> int:
    """Remove directories left empty after deleting strm files.

    Only directories strictly below ``root`` are removed; the root itself and
    any non-empty parent are always kept.
    """
    root_real = os.path.realpath(root) if root else ""
    if not root_real:
        return 0
    removed = 0
    seen: set[str] = set()
    for path in file_paths:
        parent = os.path.dirname(os.path.realpath(path))
        while True:
            real = os.path.realpath(parent)
            if real == root_real or not real.startswith(root_real + os.sep) or real in seen:
                break
            seen.add(real)
            try:
                os.rmdir(real)
            except OSError:
                break
            removed += 1
            parent = os.path.dirname(real)
    return removed


def delete_share_strms(config: AppConfig, records: list[Any]) -> ShareCleanup:
    """Delete strm files belonging to the given records, inside the strm root.

    Empty parent directories created by the organizer are pruned as well.
    Paths outside the configured strm directory are never touched.
    """
    root = os.path.realpath(config.share.local_path or "")
    deleted: list[int] = []
    removed_files: list[str] = []
    skipped = 0
    for rec in records:
        path = str(getattr(rec, "strm_path", "") or "")
        rid = getattr(rec, "id", None)
        if rid is None or not path:
            continue
        real = os.path.realpath(path)
        if not root or not real.startswith(root + os.sep) or not os.path.isfile(real):
            skipped += 1
            continue
        try:
            os.remove(real)
        except OSError:
            skipped += 1
            continue
        deleted.append(int(rid))
        removed_files.append(real)
    dirs_removed = prune_empty_dirs(root, removed_files)
    return ShareCleanup(deleted, skipped, dirs_removed)

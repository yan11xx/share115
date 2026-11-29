"""STRM generation using playable 302 routes.

Two routes are supported:

* ``/s/<share_code>_<receive_code>_<file_id>.<ext>?/<name>`` — share direct
  link. Needs only the share code, its receive code and the file id. No 115
  account, no pick_code.
* ``/d/<pickcode>.<ext>?/<name>`` — account direct link. Needs the pick_code,
  which requires a logged-in 115 account to derive from the file id.

The route is selected by ``config.strm_route`` (``/s`` by default).
"""
from __future__ import annotations

import os
import re
import urllib.parse
from dataclasses import dataclass

from .config import ShareConfig
from .models import MediaInfo, ShareFile


@dataclass
class StrmResult:
    path: str
    content: str
    created: bool


def parse_share_identity(code_or_link: str, password: str = "") -> tuple[str, str]:
    """从分享码或完整链接解析 (分享码, 提取码)，不依赖第三方库。

    支持 ``https://115.com/s/abc?password=heb7``、``115cdn.com/s/abc?password=heb7``、
    纯分享码 ``abc``（提取码取 password 参数）。
    """
    raw = str(code_or_link or "").strip()
    share_code = ""
    receive_code = str(password or "").strip()
    if raw:
        path_part = raw.split("?", 1)[0].rstrip("/")
        match = re.search(r"/s/([^/]+)$", path_part)
        share_code = match.group(1) if match else path_part.rsplit("/", 1)[-1]
        query = raw.split("?", 1)[1] if "?" in raw else ""
        for key in ("password", "pwd", "p"):
            found = re.search(r"(?:^|&)%s=([^&#]+)" % key, query)
            if found:
                receive_code = urllib.parse.unquote(found.group(1))
                break
    return share_code.strip(), receive_code.strip()


def _route(config: ShareConfig) -> str:
    """Normalized 302 route: 's' (share direct) or 'd' (account pickcode)."""
    raw = str(getattr(config, "strm_route", "") or "").strip().strip("/").lower()
    return raw if raw in ("s", "d") else "s"


def build_url(config: ShareConfig, file: ShareFile) -> str:
    """Build the playable 302 URL.

    ``/s`` (default) writes ``<base>/s/<share>_<receive>_<fileid>.<ext>?/<name>``
    — share-direct route, no pick_code / login required. ``/d`` writes
    ``<base>/d/<pickcode>.<ext>?/<name>`` — account-direct, pick_code required.
    Missing identifiers are allowed here for dry-run previews; ``write_strm``
    refuses to persist a broken link when actually writing files.
    """
    base = config.strm_base_url.rstrip("/")
    ext = _ext(file.name)
    name = urllib.parse.quote(file.name, safe="")
    if _route(config) == "s":
        share = str(getattr(file, "share_code", "") or "").strip()
        receive = str(getattr(file, "receive_code", "") or "").strip()
        fid = str(getattr(file, "file_id", "") or "").strip()
        target = "%s_%s_%s.%s" % (share, receive, fid, ext)
        return "%s/s/%s?/%s" % (base, target, name)
    pickcode = str(getattr(file, "pick_code", "") or "").strip()
    target = "%s.%s" % (pickcode, ext)
    return "%s/d/%s?/%s" % (base, target, name)


def missing_for_write(config: ShareConfig, file: ShareFile) -> str:
    """Return a human-readable reason why this file cannot be written, or ''."""
    if _route(config) == "s":
        parts = {
            "分享码": getattr(file, "share_code", ""),
            "提取码": getattr(file, "receive_code", ""),
            "文件ID": getattr(file, "file_id", ""),
        }
        missing = [label for label, value in parts.items() if not str(value or "").strip()]
        return (
            "缺少%s：分享直连 strm 需要「分享码_提取码_文件ID」三段齐全；"
            "请填带 ?password= 的完整分享链接后重试" % "、".join(missing)
        ) if missing else ""
    if not str(getattr(config, "cookie", "") or "").strip():
        return ("115 账号未登录：/d 账号直连需要登录态推算提取码。"
                "请到「115 账号」页扫码授权，或改用 /s 分享直连")
    if not str(getattr(file, "pick_code", "") or "").strip():
        return "缺少提取码(pick_code)：/d 账号直连需要提取码，请重新枚举分享或改用 /s 分享直连"
    return ""


def _ext(name: str) -> str:
    tail = name.rsplit(".", 1)
    return tail[-1].lower() if len(tail) == 2 and 1 <= len(tail[-1]) <= 5 else "mp4"


def build_strm_path(
    base_dir: str,
    info: MediaInfo,
    file_name: str,
    category_name: str = "",
    dry_run: bool = True,
    show_dir: str = "",
    season_dir: str = "",
) -> str:
    """Directory layout: <base>/<category>/<show_dir>/[season_dir/]<file>.strm.

    show_dir / season_dir come from the configured naming rules. When absent,
    a default fallback is used.
    """
    parts: list[str] = [base_dir]
    if category_name:
        # 目标目录支持多级写法（如 "电视剧/国产剧"），按路径分隔符拆成独立层级，
        # 避免把整串当作单一段落导致 macOS/Linux 下分隔符处理不一致。
        for segment in re.split(r"[/\\]", category_name):
            if segment and segment not in (".", ""):
                parts.append(segment)
    if not show_dir:
        show_dir = info.title
        if info.year:
            show_dir = "%s (%s)" % (show_dir, info.year)
        if info.tmdb_id:
            show_dir = "%s {tmdb-%s}" % (show_dir, info.tmdb_id)
    parts.append(show_dir)
    if info.is_tv and info.season_num is not None:
        parts.append(season_dir or "Season %02d" % info.season_num)
    # Only strip real video extensions. A rendered name may legitimately end
    # in ".1080p" / ".BluRay" / ".HDR" — splitext would eat those as suffixes.
    stem = file_name
    for ext in (".mp4", ".mkv", ".avi", ".mov", ".m2ts", ".ts", ".flv",
                ".wmv", ".rmvb", ".webm", ".vob", ".m4v"):
        if stem.lower().endswith(ext):
            stem = stem[:-len(ext)]
            break
    return os.path.join(*parts, stem + ".strm")


def write_strm(
    config: ShareConfig,
    file: ShareFile,
    info: MediaInfo,
    target_path: str,
    category_name: str = "",
    dry_run: bool = True,
) -> StrmResult:
    content = build_url(config, file) + "\n"
    created = False
    if not dry_run:
        # 门禁：只写可播放的 strm。/s 分享直连免登录，只需三段 ID；
        # /d 账号直连才需要 115 登录态 + pick_code。
        reason = missing_for_write(config, file)
        if reason:
            raise ValueError(reason)
        os.makedirs(os.path.dirname(target_path), exist_ok=True)
        with open(target_path, "w", encoding="utf-8") as handle:
            handle.write(content)
        created = True
    return StrmResult(path=target_path, content=content.rstrip("\n"), created=created)

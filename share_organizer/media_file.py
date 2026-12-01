"""Download companion image/subtitle files that live next to a shared video.

CMS-style behaviour: pictures (poster.jpg, fanart.png, ...) keep the name they
have inside the share; media data files (subtitles / nfo / lrc) are renamed to
the generated strm stem so Emby picks them up automatically.

Nothing here uses the web proxy: 115 CDN downloads are always direct.
"""
from __future__ import annotations

import os
import urllib.request
from typing import Iterable

from . import playback
from .config import ShareConfig
from .models import ShareFile

_DOWNLOAD_UA = playback.DEFAULT_PLAYER_UA
_CHUNK = 64 * 1024


def is_video(file: ShareFile) -> bool:
    return str(getattr(file, "suffix_group", "video") or "video") == "video"


def _norm_path(path: str) -> str:
    return str(path or "").replace("\\", "/").strip("/").lower()


def _stem(name: str) -> str:
    return os.path.splitext(str(name or ""))[0]


def companion_files(files: Iterable[ShareFile], video: ShareFile) -> list[ShareFile]:
    """Find image/data files belonging to this video (same folder + stem)."""
    video_stem = _stem(video.name).lower()
    folder = _norm_path(video.path)
    found: list[ShareFile] = []
    for file in files:
        if file is video or is_video(file):
            continue
        if _norm_path(file.path) != folder:
            continue
        group = str(getattr(file, "suffix_group", "") or "")
        if group == "image":
            # Posters/fanart/clearlogo don't share the video's stem; CMS keeps
            # them as-is, so every image in the same folder is a companion.
            found.append(file)
            continue
        stem = _stem(file.name).lower()
        if stem == video_stem or stem.startswith(video_stem + ".") or video_stem.startswith(stem + "."):
            found.append(file)
    return found


def companion_target(companion: ShareFile, video: ShareFile, strm_path: str) -> str:
    """Destination beside the strm. Images keep their name; data follows it."""
    directory = os.path.dirname(strm_path)
    name = os.path.basename(str(companion.name or ""))
    if not name:
        raise ValueError("伴生文件缺少文件名")
    group = str(getattr(companion, "suffix_group", "") or "")
    if group == "image":
        return os.path.join(directory, name)
    stem = os.path.splitext(os.path.basename(strm_path))[0]
    video_stem = _stem(video.name).lower()
    companion_stem = _stem(name).lower()
    tail = ""
    if companion_stem.startswith(video_stem):
        tail = companion_stem[len(video_stem):]
    extension = os.path.splitext(name)[1]
    return os.path.join(directory, stem + tail + extension)


def download_media_file(
    config: ShareConfig, file: ShareFile, target_path: str,
    timeout: int = 60,
) -> int:
    """Resolve the 115 CDN URL and stream it to disk. Returns byte count."""
    cookie = str(config.cookie or "").strip()
    if str(config.strm_route or "/s").strip("/").lower() == "d":
        result = playback.resolve_pickcode(cookie, file.pick_code, _DOWNLOAD_UA)
    else:
        result = playback.resolve_share(
            cookie, file.share_code, file.receive_code, file.file_id,
            user_agent=_DOWNLOAD_UA,
        )
    if result.state != playback.PLAYABLE or not result.url:
        raise RuntimeError(result.message or "115 未返回可用的下载地址")
    request = urllib.request.Request(
        result.url, headers={"User-Agent": _DOWNLOAD_UA}
    )
    # Same rule as playback: local CDN traffic must never pass the web proxy.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    os.makedirs(os.path.dirname(target_path) or ".", exist_ok=True)
    temporary = target_path + ".part"
    written = 0
    try:
        with opener.open(request, timeout=timeout) as response, open(temporary, "wb") as handle:
            while True:
                chunk = response.read(_CHUNK)
                if not chunk:
                    break
                handle.write(chunk)
                written += len(chunk)
        os.replace(temporary, target_path)
    finally:
        if os.path.exists(temporary):
            try:
                os.remove(temporary)
            except OSError:
                pass
    return written

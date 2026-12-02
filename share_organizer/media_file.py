"""Download companion image/subtitle files that live next to a shared video.

CMS-style behaviour: pictures (poster.jpg, fanart.png, ...) keep the name they
have inside the share; media data files (subtitles / nfo / lrc) are renamed to
the generated strm stem so Emby picks them up automatically.

Nothing here uses the web proxy: 115 CDN downloads are always direct.
"""
from __future__ import annotations

import os
import re
import urllib.request
from typing import Iterable

from . import playback
from .config import ShareConfig
from .models import ShareFile

_DOWNLOAD_UA = playback.DEFAULT_PLAYER_UA
_CHUNK = 64 * 1024

# Version markers that differ between releases of the same movie but must not
# prevent a subtitle from following the winning version into the library.
_VERSION_TOKENS = re.compile(
    r"\.(proper|extended|theatrical|dc|unrated|directors?\.?cut|remastered|limited|"
    r"imax|open\.matte|internal|repack|hdr|sdr|remux|bluray|bdrip|webrip|web\.dl)\b",
    re.IGNORECASE,
)
_LANG_SUFFIX = re.compile(
    r"\.(zh|zh[-_.]?(hans|hant|cn|tw|sg)|chi|chs|cht|cn|en|eng|english|jp|jpn|"
    r"ko|kor|fr|fre|de|ger|es|spa|pt|rus|thai|vi|id|ms|ar|hi|tr|nl|it|pl|sv|da|no|fi|"
    r"简体|繁体|中文|双语|国语|粤语)\b$",
    re.IGNORECASE,
)
_SKIP_KEY_TOKENS = {
    "proper", "extended", "theatrical", "dc", "unrated", "remux", "bluray",
    "bdrip", "webrip", "web", "internal", "repack", "imax", "limited",
    "remastered", "hdr", "sdr", "directors", "director", "cut", "open", "matte",
}


def is_video(file: ShareFile) -> bool:
    return str(getattr(file, "suffix_group", "video") or "video") == "video"


def _norm_path(path: str) -> str:
    return str(path or "").replace("\\", "/").strip("/").lower()


def _stem(name: str) -> str:
    return os.path.splitext(str(name or ""))[0]


def _movie_key(stem: str) -> str:
    """Core identity of a release: title + year, ignoring version tags.

    ``Movie.2024.PROPER.2160p-BluRay`` and ``Movie.2024.2160p-BluRay`` reduce
    to the same key, so a subtitle shipped for one release still follows the
    version that wins the wash.
    """
    tokens = re.split(r"[.\s_\-]+", str(stem or "").lower())
    kept: list[str] = []
    for token in tokens:
        if not token or token in _SKIP_KEY_TOKENS:
            continue
        kept.append(token)
        # Stop at the year (or episode marker) so quality/codec/group tags
        # don't leak into the identity.
        if re.fullmatch(r"(19|20)\d{2}", token) or re.fullmatch(r"s\d{1,2}e\d{2,4}", token):
            break
    return ".".join(kept)


def _share_root(path: str) -> str:
    """Parent of a release folder: files of the same movie live under it."""
    normalized = _norm_path(path)
    return normalized.rsplit("/", 1)[0] if "/" in normalized else ""


def companion_files(files: Iterable[ShareFile], video: ShareFile) -> list[ShareFile]:
    """Find image/data files belonging to this video (same folder + stem)."""
    video_stem = _stem(video.name).lower()
    video_key = _movie_key(video_stem)
    folder = _norm_path(video.path)
    share_root = _share_root(video.path)
    found: list[ShareFile] = []
    for file in files:
        if file is video or is_video(file):
            continue
        file_folder = _norm_path(file.path)
        group = str(getattr(file, "suffix_group", "") or "")
        if group == "image":
            # Posters/fanart/clearlogo don't share the video's stem; CMS keeps
            # them as-is, so every image in the same folder is a companion.
            if file_folder == folder:
                found.append(file)
            continue
        stem = _stem(file.name).lower()
        strict = (
            file_folder == folder
            and (
                stem == video_stem
                or stem.startswith(video_stem + ".")
                or video_stem.startswith(stem + ".")
            )
        )
        # Cross-release fallback: the share has one folder per edition, and the
        # subtitle may sit in the folder of a version that loses the wash.
        # Match by title+year within the same share root so it follows the
        # winning version instead of being orphaned on the 115 share.
        loose = (
            bool(video_key)
            and video_key == _movie_key(stem)
            and (
                file_folder == folder
                or bool(share_root) and _share_root(file.path) == share_root
            )
        )
        if strict or loose:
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
    else:
        # Cross-release match: keep the language tag (zh/en/简体…) but drop
        # the old release's version/codec noise so the subtitle reads as a
        # companion of the new, renamed video.
        match = _LANG_SUFFIX.search(companion_stem)
        if match:
            tail = match.group(0) if match.group(0).startswith(".") else "." + match.group(0)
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

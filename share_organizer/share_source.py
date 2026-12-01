"""Enumeration of files from a 115 share.

Real share enumeration uses p115client's ``share_iterdir`` with ``client=None``,
which calls the public web API without login (no QR-code scan required). A JSON
fixture source is kept for offline tests.
"""
from __future__ import annotations

import json
import random
import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Iterable

from .config import ShareConfig
from .models import ShareFile

# Per-request timeout (seconds) for 115 share enumeration. Without it a stalled
# webapi.115.com call can hang the organize thread forever, leaving a zombie
# "running" sync record in the database.
_ENUM_TIMEOUT = 30
# A single share may contain hundreds of directories (a 1000-film share was
# observed). Walking them one by one, with a 1-second sleep after every call,
# took well over 15 minutes and looked like a hung job. Enumerate directories
# concurrently instead; 8 workers handled 20 directories in ~0.5s with no
# errors from 115.
_ENUM_WORKERS = 4
# Keep api_interval as a polite throttle for ordinary shares, but never let the
# accumulated sleeps dominate a large share: 2 minutes total is enough to be
# gentle on 115 without turning a directory walk into a 17-minute ordeal.
_MAX_TOTAL_SLEEP = 120.0
# 115 rate-limits heavy enumeration with HTTP 405/429. A short backoff and
# retry recovers instead of failing the whole job after thousands of calls.
_RETRYABLE_ERRORS = ("405", "429", "500", "502", "503", "504",
                     "timed out", "timeout", "temporarily")
_MAX_RETRIES = 4
# Hard ceiling for the whole enumeration, so a stalled API cannot leave an
# endless "running" record even if every individual request has a timeout.
_ENUM_TOTAL_TIMEOUT = 15 * 60

# 115 share links pasted from the app usually come with a title, an access-code
# line and an "open in app" instruction. Only the URL / bare share code is a
# usable target; everything else would be sent to 115 as a share_code and fail
# with errno 990002 (参数错误).
_SHARE_URL_RE = re.compile(
    r"https?://[^\s<>\"'，。！？；：、（）()\[\]【】]+/s/[A-Za-z0-9]+(?:\?[^\s<>\"'，。！？；：、（）()\[\]【】]+)?",
    re.I,
)
_LABELED_CODE_RE = re.compile(
    r"(?:分享码|share[_\s-]?code)\s*[:：]\s*([A-Za-z0-9]{3,40})", re.I
)
_BARE_CODE_RE = re.compile(r"(?=.*[A-Za-z])[A-Za-z0-9]{3,40}")


def extract_share_inputs(values: Iterable[object]) -> tuple[list[str], list[str]]:
    """Split pasted share text into usable links/codes and ignored lines.

    A line containing a full ``/s/`` URL yields that URL (query kept); a bare
    alphanumeric share code with at least one letter is also accepted. Title,
    access-code labels and app instructions are returned as ``ignored`` so the
    caller can report them instead of asking 115 to enumerate nonsense.
    """
    links: list[str] = []
    ignored: list[str] = []
    for raw in values or []:
        text = str(raw or "").strip()
        if not text:
            continue
        urls = [
            match.group(0).rstrip(".,;:!?")
            for match in _SHARE_URL_RE.finditer(text)
        ]
        if urls:
            links.extend(urls)
            continue
        labeled = _LABELED_CODE_RE.search(text)
        if labeled:
            links.append(labeled.group(1))
            continue
        token = text.strip("`\"'“”‘’ ")
        if _BARE_CODE_RE.fullmatch(token):
            links.append(token)
        else:
            ignored.append(text)
    return links, ignored


def file_suffix_group(config: ShareConfig, name: str) -> tuple[str, str]:
    """Return (group, ext) for a share file name; ext is lowercase, no dot."""
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext and ext in config.video_suffix:
        return "video", ext
    if ext and ext in config.image_suffix:
        return "image", ext
    if ext and ext in config.data_suffix:
        return "data", ext
    return "other", ext


class ShareSource:
    def __init__(self, config: ShareConfig):
        self.config = config

    def enumerate(self) -> list[ShareFile]:
        raise NotImplementedError

    def _identity(self) -> tuple[str, str]:
        """分享码 + 提取码，供 /s 分享直连 strm 使用（无需登录 / pick_code）。"""
        from .strm import parse_share_identity
        return parse_share_identity(
            self.config.code, self.config.password
        )


class JsonShareSource(ShareSource):
    """Read a pre-exported JSON list of share files (offline / testing)."""

    def __init__(self, config: ShareConfig, path: str):
        super().__init__(config)
        self.path = path

    def enumerate(self) -> list[ShareFile]:
        with open(self.path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        share_code, receive_code = self._identity()
        files: list[ShareFile] = []
        for item in data:
            name = item.get("name") or ""
            if item.get("is_dir"):
                continue
            suffix_group, ext = file_suffix_group(self.config, name)
            if not ext or suffix_group == "other":
                continue
            if (suffix_group == "video" and
                    (item.get("size") or 0) < self.config.min_video_size_mb * 1024 * 1024):
                continue
            files.append(
                ShareFile(
                    file_id=str(item.get("fid") or item.get("file_id") or item.get("id") or ""),
                    name=name,
                    size=int(item.get("size") or 0),
                    path=str(item.get("path") or "/"),
                    pick_code=str(
                        item.get("pick_code") or item.get("pickcode") or item.get("pc") or ""
                    ),
                    sha1=str(item.get("sha1") or ""),
                    share_code=str(item.get("share_code") or share_code),
                    receive_code=str(item.get("receive_code") or item.get("password") or receive_code),
                    suffix_group=suffix_group,
                )
            )
        return files


class P115ShareSource(ShareSource):
    """Enumerate a real 115 share without login via p115client share_iterdir.

    ``code`` may be a full share link (``https://115.com/s/xxx?password=yyy``)
    or a bare share code. ``password`` is used as the receive code when the
    link has no ``password`` query parameter. ``progress``, when given, is
    called with short Chinese status messages while directories are scanned.
    """

    def __init__(
        self, config: ShareConfig, progress: Callable[[str], None] | None = None
    ):
        super().__init__(config)
        self.progress = progress
        self._slept_total = 0.0
        self._progress_mark = 0

    def _payload(self) -> dict[str, str]:
        raw = (self.config.code or "").strip()
        if not raw:
            raise ValueError(
                "分享链接/分享码为空：请先在“115 分享与 strm”里填写分享码或完整分享链接"
            )
        from p115client.util import share_extract_payload  # type: ignore

        try:
            payload = dict(share_extract_payload(raw))
        except Exception as exc:
            raise ValueError("无法从输入解析分享码：%s" % exc) from exc
        if not payload.get("share_code"):
            raise ValueError("无法从输入解析分享码：%s" % raw)
        if not payload.get("receive_code"):
            password = (self.config.password or "").strip()
            if password:
                payload["receive_code"] = password
        return payload

    def enumerate(self) -> list[ShareFile]:
        try:
            from p115client.tool import share_iterdir, share_iter_files  # type: ignore
            from p115client import P115Client  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "p115client is required for live share enumeration. "
                "Install it with `pip install p115client` or use a JSON file."
            ) from exc

        payload = self._payload()
        share_code = payload["share_code"]
        receive_code = payload.get("receive_code", "")
        # 若输入是纯码未带提取码，使用统一提取码配置，保证 /s 三段齐全
        if not receive_code:
            receive_code = (self.config.password or "").strip()
        # 115 的 share/snap 接口带登录态 Cookie 时会稳定返回 HTTP 405，
        # 而匿名请求同一分享正常。因此逐目录回退路径永远走匿名（client=None）。
        # Cookie 有两个用途：本地推算 pick_code（不联网），以及批量枚举接口
        # share_iter_files（Android share_downlist，必须登录态，但不受 snap 限流）。
        cookie = (self.config.cookie or "").strip()
        pickcode_client = None
        if cookie:
            try:
                pickcode_client = P115Client(cookie)
            except Exception as exc:
                raise RuntimeError("115 Cookie 无效，请在「115 账号」页重新登录授权：%s" % exc) from exc

        # 大分享（实测 1000 个子目录）用 downlist 一次拿整棵树，避免逐个
        # share/snap 请求触发 405；任何异常都回退到匿名逐目录枚举。
        if pickcode_client is not None:
            try:
                bulk = self._enumerate_bulk(
                    share_iter_files, share_iterdir, share_code, receive_code,
                    client=pickcode_client, pickcode_client=pickcode_client,
                )
                if bulk is not None:
                    return bulk
            except Exception as exc:
                self._report_message("批量枚举不可用，回退逐目录扫描：%s" % exc)

        return list(self._walk(
            share_iterdir, share_code, receive_code,
            client=None, pickcode_client=pickcode_client,
        ))

    def _report_message(self, text: str) -> None:
        if not self.progress:
            return
        try:
            self.progress(text)
        except Exception:
            pass

    def _build_share_file(
        self, node: dict[str, Any], path: str, share_code: str,
        receive_code: str, pickcode_client: object | None,
    ) -> ShareFile | None:
        """Convert one enumeration entry into a ShareFile, or None if filtered.

        Shared by the bulk (share_downlist) and recursive (share/snap) paths so
        suffix filtering, minimum size and pick_code derivation behave the same
        regardless of which 115 API produced the entry.
        """
        fid = str(node.get("id") or node.get("fid") or node.get("file_id") or "")
        name = str(node.get("name") or "")
        if not name or not fid:
            return None
        suffix_group, ext = file_suffix_group(self.config, name)
        if not ext or suffix_group == "other":
            return None
        size = int(node.get("size") or 0)
        # 最小体积只约束视频；图片/字幕文件本来就很小。
        if suffix_group == "video" and size < self.config.min_video_size_mb * 1024 * 1024:
            return None
        pick_code = str(node.get("pick_code") or node.get("pickcode") or node.get("pc") or "")
        # /d 路由的图片/字幕也需要 pick_code；/s 路由只靠三段 ID。
        needs_pickcode = (suffix_group == "video" or
                          str(self.config.strm_route).strip("/").lower() == "d")
        if not pick_code and fid and pickcode_client is not None and needs_pickcode:
            try:
                pick_code = str(pickcode_client.to_pickcode(fid) or "")
            except Exception:
                pick_code = ""
        return ShareFile(
            file_id=fid,
            name=name,
            size=size,
            path=path,
            pick_code=pick_code,
            sha1=str(node.get("sha1") or ""),
            share_code=share_code,
            receive_code=receive_code,
            suffix_group=suffix_group,
        )

    def _enumerate_bulk(
        self, share_iter_files: object, share_iterdir: object,
        share_code: str, receive_code: str,
        client: object, pickcode_client: object,
    ) -> list[ShareFile] | None:
        """Fetch the whole share tree with one downlist call per top-level dir.

        ``share_iter_files`` (Android ``share_downlist``) returns every file
        under a directory in a single request, including its full ``path``.
        That avoids hundreds of ``share/snap`` calls, which 115 rate-limits
        with HTTP 405. Returns None only when the bulk API is unusable, so the
        caller falls back to the anonymous recursive walk.
        """
        # Root is snapped anonymously: snap with a cookie returns 405.
        root_nodes = self._fetch_nodes(
            share_iterdir, None, share_code, receive_code, 0
        )
        files: list[ShareFile] = []
        top_dirs: list[tuple[str, str]] = []
        for node in root_nodes:
            if not isinstance(node, dict):
                continue
            fid = str(node.get("id") or node.get("fid") or node.get("file_id") or "")
            name = str(node.get("name") or "")
            is_dir = bool(node.get("is_dir")) or node.get("type") == "directory"
            if is_dir and fid.isdigit():
                top_dirs.append((fid, name))
                continue
            item = self._build_share_file(
                node, "/", share_code, receive_code, pickcode_client
            )
            if item is not None:
                files.append(item)

        for top_id, top_name in top_dirs:
            try:
                bulk_nodes = list(share_iter_files(  # type: ignore[operator]
                    client, share_code, receive_code,
                    cid=int(top_id), app="android", timeout=_ENUM_TIMEOUT,
                ))
            except Exception as exc:
                raise RuntimeError("批量枚举分享文件失败：%s" % exc) from exc
            if not bulk_nodes:
                # An empty subtree is suspicious: a mock/permission issue would
                # otherwise silently drop every file in that directory.
                raise RuntimeError("批量枚举返回空结果，改用逐目录扫描")
            for node in bulk_nodes:
                if not isinstance(node, dict):
                    continue
                full_path = str(node.get("path") or "")
                # downlist returns a full file path; records store the
                # containing directory so parent-folder recognition stays
                # identical to the recursive (share/snap) enumeration.
                dir_path = full_path.rsplit("/", 1)[0] if "/" in full_path else ""
                dir_path = dir_path or ("/" + top_name)
                item = self._build_share_file(
                    node, dir_path, share_code, receive_code, pickcode_client
                )
                if item is not None:
                    files.append(item)

        self._report_message(
            "批量获取 %d 个媒体文件（%d 个顶层目录）…" % (len(files), len(top_dirs))
        )
        return files

    def _fetch_nodes(
        self, share_iterdir: object, client: object,
        share_code: str, receive_code: str, cid: int,
    ) -> list[dict[str, Any]]:
        """One directory listing; safe to call from a worker thread.

        115 answers heavy enumeration with transient HTTP 405/429. Retry those
        with a jittered backoff so one throttled call does not kill a job that
        has already walked hundreds of directories.
        """
        last_exc: Exception | None = None
        for attempt in range(_MAX_RETRIES):
            try:
                return list(
                    share_iterdir(  # type: ignore[operator]
                        client, share_code, receive_code,
                        cid=cid, app="web", timeout=_ENUM_TIMEOUT,
                    )
                )
            except Exception as exc:
                last_exc = exc
                text = str(exc)
                low = text.lower()
                if ("登录" in text or "login" in low or "990001" in text or
                        "password" in low or "提取码" in text or "recvcode" in low):
                    raise RuntimeError(
                        "分享需要提取码才能免登录访问，请在“分享密码 / 接收码”里填写提取码"
                        "（或使用带 ?password= 的完整分享链接）。原始错误：%s" % text
                    ) from exc
                retryable = any(marker in low for marker in _RETRYABLE_ERRORS)
                if retryable and attempt < _MAX_RETRIES - 1:
                    time.sleep(min(2 ** attempt, 8) + random.uniform(0, 1))
                    continue
                raise RuntimeError("枚举分享文件失败：%s" % text) from exc
        raise RuntimeError("枚举分享文件失败：%s" % last_exc)

    def _report_progress(self, dirs_done: int, files_found: int) -> None:
        if not self.progress or dirs_done - self._progress_mark < 25:
            return
        self._progress_mark = dirs_done
        try:
            self.progress(
                "已扫描 %d 个目录，发现 %d 个媒体文件…" % (dirs_done, files_found)
            )
        except Exception:
            pass

    def _walk(
        self, share_iterdir: object, share_code: str, receive_code: str,
        client: object = None, pickcode_client: object = None,
    ) -> Iterable[ShareFile]:
        # Each element: (cid, display path). cid=0 is the share root.
        stack: list[tuple[int, str]] = [(0, "/")]
        seen_dirs: set[int] = set()
        dirs_done = 0
        files_found = 0
        deadline = time.monotonic() + _ENUM_TOTAL_TIMEOUT

        while stack:
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    "枚举分享文件超时（超过 %d 分钟）：目录过多或 115 接口响应缓慢，"
                    "请稍后重试或改用更小的分享" % (_ENUM_TOTAL_TIMEOUT // 60)
                )
            batch: list[tuple[int, str]] = []
            while stack and len(batch) < _ENUM_WORKERS:
                cid, path = stack.pop()
                if cid in seen_dirs:
                    continue
                seen_dirs.add(cid)
                batch.append((cid, path))
            if not batch:
                break

            # Fetch a whole batch concurrently, then process results in the
            # original discovery order so the strm output stays deterministic.
            with ThreadPoolExecutor(max_workers=len(batch)) as pool:
                futures = [
                    (ctx, pool.submit(
                        self._fetch_nodes, share_iterdir, client,
                        share_code, receive_code, ctx[0],
                    ))
                    for ctx in batch
                ]
                scanned = [(ctx, future.result()) for ctx, future in futures]

            for (cid, path), nodes in scanned:
                dirs_done += 1
                for node in nodes:
                    if not isinstance(node, dict):
                        continue
                    fid = str(node.get("id") or node.get("fid") or node.get("file_id") or "")
                    name = str(node.get("name") or "")
                    is_dir = bool(node.get("is_dir")) or node.get("type") == "directory"
                    if is_dir:
                        if fid and fid.isdigit():
                            stack.append((int(fid), path.rstrip("/") + "/" + name))
                        continue

                    item = self._build_share_file(
                        node, path, share_code, receive_code, pickcode_client
                    )
                    if item is not None:
                        files_found += 1
                        yield item

            interval = float(self.config.api_interval or 0)
            if interval > 0 and self._slept_total < _MAX_TOTAL_SLEEP:
                nap = min(interval, _MAX_TOTAL_SLEEP - self._slept_total)
                time.sleep(nap)
                self._slept_total += nap
            self._report_progress(dirs_done, files_found)

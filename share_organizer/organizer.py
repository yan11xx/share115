"""Main organize workflow: share files -> recognize -> name -> generate strm.

Key requirement: unrecognized files do NOT get a strm, but are kept as records
with status 'unrecognized' so a human can correct them later.
"""
from __future__ import annotations

import copy
import json
import os
import re
import urllib.parse
from dataclasses import dataclass, field, replace
from typing import Any, Callable

from . import media_file, naming
from .classifier import category_dir, classify
from .config import AppConfig
from .db import RecordStore
from .models import (
    STATUS_FAILED,
    STATUS_SUCCESS,
    STATUS_UNQUALIFIED,
    STATUS_UNRECOGNIZED,
    MediaInfo,
    OrganizeRecord,
    ShareFile,
)
from .naming import render, sanitize
from .recognizer import Recognizer
from .strm import (
    _route as strm_route, build_strm_path, parse_share_identity, write_strm,
)
from .washing import has_replace_policy, select_winners, select_with_history
from . import yaml_lite as yaml_load

# 写入记录快照的识别字段，供后续跨批次洗版直接比较，无需重新解析文件名。
_WASH_INFO_FIELDS = (
    "title", "year", "tmdb_id", "media_type", "season_num", "episode_num",
    "resolution", "video_format", "video_codec", "audio_codec", "audio_count",
    "group", "resource_effect", "resource_type", "resource_pix",
    "resource_team", "resource_version",
)


def _share_url(code: str) -> str:
    """Build a canonical 115 share URL from a code or a full link."""
    raw = (code or "").strip()
    if not raw:
        return ""
    if raw.startswith("http://") or raw.startswith("https://"):
        return raw
    return "https://115.com/s/" + raw


def _parent_folder(path: str) -> str:
    """Last non-empty segment of a path inside the share."""
    parts = [p for p in (path or "").replace("\\", "/").split("/") if p]
    return parts[-1] if parts else ""


@dataclass
class OrganizeReport:
    total: int = 0
    success: int = 0
    unrecognized: int = 0
    unqualified: int = 0
    failed: int = 0
    strm_created: int = 0
    media_downloaded: int = 0
    media_failed: int = 0
    records: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "total": self.total,
            "success": self.success,
            "unrecognized": self.unrecognized,
            "unqualified": self.unqualified,
            "failed": self.failed,
            "strm_created": self.strm_created,
            "media_downloaded": self.media_downloaded,
            "media_failed": self.media_failed,
            "records": self.records,
        }


class Organizer:
    def __init__(
        self, config: AppConfig, store: RecordStore | None = None,
        recognizer: Recognizer | None = None, skip_existing: bool = True,
        progress: Callable[[str], None] | None = None,
    ):
        self.config = config
        self.store = store or RecordStore(config.db_path)
        self.recognizer = recognizer or Recognizer(config.recognize, proxy=config.proxy)
        # Cross-batch guard: a file that already produced a strm is skipped.
        self.skip_existing = skip_existing
        # Optional progress callback, used by the web job log so a long TMDB
        # recognition pass shows activity instead of looking like a hung job.
        self.progress = progress
        # Cache of share enumerations used to backfill pick_code on old records.
        self._pick_lookup: dict[str, dict[str, Any]] = {}

        def load_policy(path: str, content: str = "") -> dict:
            # web-edited content wins; otherwise fall back to files
            if content and content.strip():
                try:
                    return yaml_load.loads(content) or {}
                except Exception:
                    pass
            for candidate in (path, path + ".example"):
                if os.path.exists(candidate):
                    return yaml_load.load(candidate) or {}
            return {}

        self.policy = load_policy(config.category_file, config.category_yaml)
        self.wash = load_policy(config.tidy_file, config.tidy_yaml)

    # ---- cross-batch washing helpers ----

    def _rebuild_info_from_record(self, record: Any) -> MediaInfo | None:
        """从历史记录还原识别信息，用于和新版本比较洗版优先级。

        新记录快照里直接存了识别字段，优先使用；旧记录回退到文件名解析
        （new_name 按命名规则渲染，默认带齐画质标签，original_name + 原始
        路径作为补充）。身份字段用记录里的权威值覆盖（可能经过人工纠正）。
        """
        saved = (record.result_snapshot or {}).get("wash_info") or {}
        if isinstance(saved, dict) and saved:
            info = MediaInfo(**{
                k: v for k, v in saved.items()
                if k in MediaInfo.__dataclass_fields__
            })
            if record.tmdb_id:
                info.tmdb_id = record.tmdb_id
            if record.media_type:
                info.media_type = record.media_type
            if record.season_number is not None:
                info.season_num = record.season_number
            if record.episode_number is not None:
                info.episode_num = record.episode_number
            return info

        parser = getattr(self.recognizer, "_parse_hints", None)
        if not callable(parser):
            return None
        snapshot = record.source_snapshot or {}
        path = str(snapshot.get("path") or "")
        parsed: list[MediaInfo] = []
        for name, hint_path in (
            (record.new_name, ""),
            (record.original_name, path),
        ):
            if not name:
                continue
            parsed.append(parser(name, hint_path))
        if not parsed:
            return None
        info = copy.deepcopy(parsed[0])
        tech_fields = (
            "resolution", "video_format", "video_codec", "audio_codec",
            "audio_count", "group", "resource_effect", "resource_type",
            "resource_pix", "resource_team", "resource_version",
        )
        for other in parsed[1:]:
            for key in tech_fields:
                if not getattr(info, key, "") and getattr(other, key, ""):
                    setattr(info, key, getattr(other, key))
            if not info.title and other.title:
                info.title = other.title
            if not info.year and other.year:
                info.year = other.year
        if record.tmdb_id:
            info.tmdb_id = record.tmdb_id
        if record.media_type:
            info.media_type = record.media_type
        if record.season_number is not None:
            info.season_num = record.season_number
        if record.episode_number is not None:
            info.episode_num = record.episode_number
        return info

    def _history_candidates(self) -> list[tuple[str, MediaInfo, int, str, int]]:
        """历史已生成且 strm 仍有效的版本，供跨批次洗版比较。"""
        getter = getattr(self.store, "living_strm_records", None)
        if not callable(getter):
            return []
        items: list[tuple[str, MediaInfo, int, str, int]] = []
        for record in getter():
            if record.id is None:
                continue
            info = self._rebuild_info_from_record(record)
            if info is None:
                continue
            try:
                size = int((record.source_snapshot or {}).get("size") or 0)
            except (TypeError, ValueError):
                size = 0
            items.append((
                record.external_file_id, info, size,
                record.strm_path, record.id,
            ))
        return items

    def plan(self, files: list[ShareFile]) -> list[dict[str, Any]]:
        """Build and return an actionable plan without writing anything."""
        planned: list[dict[str, Any]] = []
        total = len(files)
        for index, file in enumerate(files, 1):
            info = self.recognizer.recognize(file)
            category = classify(self.policy or {}, info) if self.policy else None
            planned.append({
                "file": file,
                "info": info,
                "category": category or {},
            })
            if self.progress and (index % 100 == 0 or index == total):
                try:
                    self.progress("TMDB 识别进度：%d/%d，命中 %d 个…" % (
                        index, total,
                        sum(1 for p in planned if self.recognizer.is_recognized(p["info"])),
                    ))
                except Exception:
                    pass

        # washing: only among recognized candidates
        candidates = [
            (p["file"].file_id, p["info"], p["file"].size)
            for p in planned
            if self.recognizer.is_recognized(p["info"])
        ]
        keep = select_winners(candidates, self.wash or {})
        washout: dict[str, list[int]] = {}
        wash_reasons: dict[str, str] = {}
        if candidates and has_replace_policy(self.wash or {}):
            history = self._history_candidates()
            if history:
                keep, washout, wash_reasons = select_with_history(
                    candidates, history, self.wash or {}, batch_keep=keep
                )
        for item in planned:
            fid = item["file"].file_id
            item["keep"] = keep.get(fid, True)
            item["washout_ids"] = washout.get(fid, [])
            item["wash_reason"] = wash_reasons.get(fid, "")
        return planned

    def _sync_companions(
        self, video: ShareFile, strm_path: str, companions: list[ShareFile],
        record: OrganizeRecord, report: OrganizeReport,
    ) -> None:
        """Save companion pictures/subtitles next to the generated strm."""
        if not companions:
            return
        if self.config.dry_run:
            record.reason += "；预览同步 %d 个图片/数据文件" % len(companions)
            return
        done = 0
        errors: list[str] = []
        for companion in companions:
            try:
                target = media_file.companion_target(companion, video, strm_path)
                if os.path.exists(target) and os.path.getsize(target) > 0:
                    done += 1
                    continue
                media_file.download_media_file(self.config.share, companion, target)
                done += 1
            except Exception as exc:
                errors.append("%s：%s" % (companion.name, str(exc)[:120]))
        report.media_downloaded += done
        report.media_failed += len(errors)
        record.reason += "；伴生文件已下载 %d 个" % done
        if errors:
            record.reason += "（失败 %d：%s）" % (
                len(errors), "、".join(errors[:2])[:180]
            )

    def run(self, files: list[ShareFile], persist: bool = True) -> OrganizeReport:
        videos = [file for file in files if media_file.is_video(file)]
        report = OrganizeReport(total=len(videos))
        existing_ids = (
            self.store.synced_file_ids()
            if self.skip_existing and hasattr(self.store, "synced_file_ids")
            else set()
        )
        planned = self.plan(videos)

        for item in planned:
            file: ShareFile = item["file"]
            info: MediaInfo = item["info"]
            category: dict[str, Any] = item["category"]
            record = OrganizeRecord(
                external_file_id=file.file_id,
                ingest_method="share",
                original_name=file.name,
                current_name=file.name,
                status=STATUS_UNRECOGNIZED,
                tmdb_id=info.tmdb_id,
                media_type=info.media_type,
                season_number=info.season_num,
                episode_number=info.episode_num,
                category_name=str(category.get("name") or ""),
                category_cid=str(category.get("cid") or ""),
                target_cid=str(category.get("target") or category.get("cid123") or ""),
                source_snapshot={
                    "file_id": file.file_id, "name": file.name, "size": file.size,
                    "path": file.path, "pick_code": file.pick_code, "sha1": file.sha1,
                    "share_code": getattr(file, "share_code", "") or self.config.share.code,
                    "receive_code": getattr(file, "receive_code", "") or self.config.share.password,
                    "share_url": _share_url(self.config.share.code),
                    "parent_folder": _parent_folder(file.path),
                },
            )

            if file.file_id and file.file_id in existing_ids:
                record.status = STATUS_UNQUALIFIED
                record.reason = "重复文件：该资源已生成过 strm，跳过（强制同步可重跑）"
                report.unqualified += 1
            elif not self.recognizer.is_recognized(info):
                record.reason = "识别失败：%s" % (
                    info.recognize_error or "缺少标题/TMDB ID/媒体类型"
                )
                report.unrecognized += 1
            elif not item["keep"]:
                record.status = STATUS_UNQUALIFIED
                record.reason = item.get("wash_reason") or "洗版策略判定为不保留"
                report.unqualified += 1
            else:
                try:
                    variables = info.as_vars()
                    if info.is_tv:
                        dir_name = sanitize(render(self.config.tv_dir_rule, variables))
                        season_dir = sanitize(render(self.config.tv_season_rule, variables))
                        new_name = sanitize(render(self.config.tv_file_rule, variables))
                    else:
                        dir_name = sanitize(render(self.config.movie_dir_rule, variables))
                        season_dir = ""
                        new_name = sanitize(render(self.config.movie_file_rule, variables))
                    target = build_strm_path(
                        self.config.share.local_path, info,
                        new_name if self.config.share.keep_suffix else new_name + ".mp4",
                        category_dir(category),
                        show_dir=dir_name,
                        season_dir=season_dir,
                    )
                    result = write_strm(
                        self.config.share, file, info, target,
                        category_name=category_dir(category),
                        dry_run=self.config.dry_run,
                    )
                    record.status = STATUS_SUCCESS
                    record.new_name = new_name
                    record.new_dir = os.path.dirname(target)
                    record.new_season_dir = season_dir
                    record.media_version_path = target
                    record.strm_path = target
                    folder_hint = "（上级文件夹识别）" if info.recognize_hint == "parent_folder" else ""
                    record.reason = (
                        ("整理成功，strm 已生成" if result.created else "dry-run：预览生成 strm")
                        + folder_hint
                    )
                    record.result_snapshot = {
                        "new_name": new_name, "target": target,
                        "url": result.content, "created": result.created,
                        "wash_info": {
                            k: getattr(info, k, "") for k in _WASH_INFO_FIELDS
                        },
                    }
                    self._sync_companions(
                        file, target,
                        media_file.companion_files(files, file),
                        record, report,
                    )
                    wash_ids = item.get("washout_ids") or []
                    if wash_ids:
                        marked = 0
                        delete_errors: list[str] = []
                        new_abs = os.path.abspath(target)
                        for rid in wash_ids:
                            old_rec = self.store.get(rid)
                            if old_rec is None:
                                continue
                            old_path = old_rec.strm_path
                            # 新旧路径相同意味着只是覆盖；删掉会把刚写好的新 strm 一起删掉
                            if (
                                old_path and not self.config.dry_run
                                and os.path.abspath(old_path) != new_abs
                            ):
                                try:
                                    if os.path.exists(old_path):
                                        os.remove(old_path)
                                except OSError as exc:
                                    delete_errors.append(str(exc))
                            if not self.config.dry_run:
                                self.store.mark_washed_out(
                                    [rid],
                                    "已被新版本洗掉：%s" % (file.name or file.file_id),
                                    by_file_id=file.file_id,
                                )
                            marked += 1
                        if self.config.dry_run:
                            record.reason += "；预览将洗掉 %d 个旧版本" % len(wash_ids)
                        else:
                            record.reason += "；已洗掉 %d 个旧版本" % marked
                        if delete_errors:
                            record.reason += "（旧文件删除失败：%s）" % "、".join(delete_errors[:2])
                    report.success += 1
                    if file.file_id:
                        existing_ids.add(file.file_id)
                    if result.created:
                        report.strm_created += 1
                except Exception as exc:
                    record.status = STATUS_FAILED
                    record.reason = "整理失败：%s" % exc
                    report.failed += 1

            if persist:
                record.id = self.store.upsert(record)
            report.records.append(json.loads(json.dumps(record.__dict__, default=str)))

        return report

    def _lookup_share_file(
        self,
        file_id: str,
        name: str,
        share_override: str = "",
        snap: dict[str, Any] | None = None,
    ) -> ShareFile | None:
        """用登录态重新枚举分享，按 file_id 找回旧记录缺失的提取码。"""
        snap = snap or {}
        ref = str(
            share_override or snap.get("share_url") or snap.get("share_code") or ""
        ).strip()
        if not ref or not (self.config.share.cookie or "").strip():
            return None
        if ref not in self._pick_lookup:
            from .share_source import P115ShareSource

            share_cfg = replace(
                self.config.share,
                code=ref,
                password=str(snap.get("password") or self.config.share.password or ""),
            )
            try:
                files = P115ShareSource(share_cfg).enumerate()
            except Exception as exc:
                self._pick_lookup[ref] = {"error": str(exc)}
            else:
                self._pick_lookup[ref] = {f.file_id: f for f in files if f.file_id}
        entry = self._pick_lookup[ref]
        if "error" in entry:
            raise RuntimeError("重新枚举分享补全提取码失败：%s" % entry["error"])
        hit = entry.get(str(file_id or ""))
        if hit is None and name:
            hit = next((f for f in entry.values() if f.name == name), None)
        return hit

    def _pickcode_from_id(self, file_id: str) -> str:
        """用登录态按 file_id 推算提取码，无需分享链接。

        115 分享枚举接口不返回 pick_code，但 file_id 可用登录用户的
        stable_point 无损转换成可播放提取码（已验证可生成可播放链接）。
        """
        fid = str(file_id or "").strip()
        cookie = (self.config.share.cookie or "").strip()
        if not fid or not cookie:
            return ""
        try:
            from p115client import P115Client  # type: ignore
            return str(P115Client(cookie).to_pickcode(fid) or "")
        except Exception:
            return ""

    def reorganize(
        self, rec: OrganizeRecord, share_override: str = ""
    ) -> dict[str, Any]:
        """Re-run TMDB enrichment, classification, naming and strm generation.

        Used after a manual correction: the corrected TMDb identity is
        authoritative, while the original filename supplies technical variables
        (4K / HDR / codec / group) that TMDB cannot know.

        Records created before login authorization have no pick_code in their
        snapshot. When a share link is supplied (or was saved in the snapshot),
        re-enumerate it with the logged-in cookie and backfill the pick_code.
        """
        snap = rec.source_snapshot or {}
        pick_code = str(snap.get("pick_code") or snap.get("pickcode") or "")
        path = str(snap.get("path") or "")
        sha1 = str(snap.get("sha1") or "")
        share_code = str(
            snap.get("share_code") or self.config.share.code or ""
        ).strip()
        receive_code = str(
            snap.get("receive_code") or self.config.share.password or ""
        ).strip()

        if strm_route(self.config.share) == "s":
            # 分享直连 /s：只需分享码 + 提取码 + 文件ID，三段齐全即可生成可播放 strm。
            # 登录态 / pick_code 都不是必需，历史记录无需重新扫码即可重生成。
            ref = str(share_override or snap.get("share_url") or "").strip()
            if ref and (not share_code or not receive_code):
                # 从用户新填的完整链接里解析三段（带 ?password= 的分享链接）
                ref_code, ref_receive = parse_share_identity(ref)
                share_code = ref_code or share_code
                receive_code = ref_receive or receive_code
            missing = [
                label for label, value in (
                    ("分享码", share_code), ("提取码", receive_code),
                    ("文件ID", rec.external_file_id),
                ) if not str(value or "").strip()
            ]
            if missing:
                raise RuntimeError(
                    "无法生成分享直连 strm：缺少%s。"
                    "请在「整理记录」页填写带 ?password= 的完整分享链接后重生成"
                    "（分享直连无需 115 登录）" % "、".join(missing)
                )
            snap["share_code"] = share_code
            snap["receive_code"] = receive_code
            if ref:
                snap["share_url"] = ref
            rec.source_snapshot = snap
        else:
            # 账号直连 /d：必须登录态推算 pick_code（维持原有行为）。
            if not pick_code:
                pick_code = self._pickcode_from_id(rec.external_file_id)
                if pick_code:
                    snap["pick_code"] = pick_code
                    rec.source_snapshot = snap
                else:
                    refreshed = self._lookup_share_file(
                        rec.external_file_id, rec.original_name, share_override, snap
                    )
                    if refreshed is not None and refreshed.pick_code:
                        pick_code = refreshed.pick_code
                        path = refreshed.path or path
                        sha1 = refreshed.sha1 or sha1
                        snap["pick_code"] = pick_code
                        snap["path"] = path
                        snap["sha1"] = sha1
                        snap["share_url"] = str(
                            share_override or snap.get("share_url") or snap.get("share_code") or ""
                        )
                        rec.source_snapshot = snap
                    elif not (
                        share_override or snap.get("share_url") or snap.get("share_code")
                    ):
                        raise RuntimeError(
                            "无法补全提取码(pick_code)：115 登录态不可用，且历史记录未保存分享链接；"
                            "请在「115 账号」页确认已扫码授权，或到「整理记录」页填写原分享链接后重生成"
                        )
        file = ShareFile(
            file_id=rec.external_file_id,
            name=rec.original_name,
            path=path,
            pick_code=pick_code,
            sha1=sha1,
            share_code=share_code,
            receive_code=receive_code,
        )
        stem = re.sub(r"\.[^.]+$", "", self.recognizer.apply_replacements(file.name))
        info = MediaInfo(
            title=rec.new_name or rec.original_name or "",
            tmdb_id=str(rec.tmdb_id or ""),
            media_type=str(rec.media_type or ""),
            season_num=rec.season_number,
            episode_num=rec.episode_number,
            recognize_source="tmdb",
        )
        self.recognizer.parse_technical(info, stem)
        self.recognizer.enrich_technical_from_path(info, path)

        details = None
        if self.recognizer.tmdb is not None and info.tmdb_id:
            details = self.recognizer.tmdb.details(info.tmdb_id, info.media_type or None)
        if not details:
            raise RuntimeError("TMDB 未返回该 ID 的详情，无法按命名规则生成文件名")
        info.title = str(details.get("title") or details.get("name") or info.title)
        date = str(details.get("release_date") or details.get("first_air_date") or "")
        if date:
            info.year = date[:4]
        info.genre_ids = [int(x) for x in (details.get("genre_ids") or []) if str(x).isdigit()]
        info.origin_country = [str(x) for x in (details.get("origin_country") or [])]
        info.original_language = str(details.get("original_language") or "")
        info.tmdb_verified = True
        info.recognize_source = "tmdb"

        category = classify(self.policy or {}, info) if self.policy else {}
        variables = info.as_vars()
        if info.is_tv:
            dir_name = sanitize(render(self.config.tv_dir_rule, variables))
            season_dir = sanitize(render(self.config.tv_season_rule, variables))
            new_name = sanitize(render(self.config.tv_file_rule, variables))
        else:
            dir_name = sanitize(render(self.config.movie_dir_rule, variables))
            season_dir = ""
            new_name = sanitize(render(self.config.movie_file_rule, variables))
        if not new_name:
            raise RuntimeError("命名规则渲染为空，请检查重命名规则配置")

        category_name = str(category.get("name") or "")
        strm_category = category_dir(category)
        target = build_strm_path(
            self.config.share.local_path, info,
            new_name if self.config.share.keep_suffix else new_name + ".mp4",
            strm_category, show_dir=dir_name, season_dir=season_dir,
        )
        old_path = rec.strm_path or ""
        result = write_strm(
            self.config.share, file, info, target,
            category_name=strm_category, dry_run=False,
        )

        rec.new_name = new_name
        rec.new_dir = os.path.dirname(target)
        rec.new_season_dir = season_dir
        rec.media_version_path = target
        rec.strm_path = target
        rec.category_name = category_name
        rec.category_cid = str(category.get("cid") or "")
        rec.target_cid = str(category.get("target") or category.get("cid123") or "")
        rec.status = STATUS_SUCCESS
        prior_reason = str(rec.reason or "").strip()
        rec.reason = (
            (prior_reason + "；" if prior_reason else "")
            + "按命名规则重新生成 strm"
        )
        rec.result_snapshot = {
            "new_name": new_name, "target": target,
            "url": result.content, "created": result.created, "old_path": old_path,
        }
        if rec.id is not None:
            self.store.upsert(rec)
            self.store.add_event(rec.id, "corrected", "按命名规则重新生成：" + target)
        return {
            "new_name": new_name, "strm_path": target,
            "old_path": old_path, "content": result.content,
            "created": result.created,
        }

    def plan_json(self, files: list[ShareFile]) -> str:
        planned = self.plan(files)
        data = []
        for item in planned:
            info = item["info"]
            data.append({
                "file": item["file"].__dict__,
                "info": info.as_vars(),
                "category": item["category"].get("name", ""),
                "keep": item["keep"],
                "recognized": self.recognizer.is_recognized(info),
                "recognize_source": info.recognize_source,
                "recognize_hint": info.recognize_hint,
                "recognize_error": info.recognize_error,
            })
        return json.dumps(data, ensure_ascii=False, indent=2)

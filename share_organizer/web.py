"""Web console and HTTP API for share-organizer.

Runs on the standard library only. The container starts this by default:
open http://<host>:9120 to edit settings, run organize jobs and correct records.

API:
  GET  /api/config                  current settings from SQLite
  POST /api/config                  save settings from the web form
  GET  /api/rules                   editable category/tidy rule text
  POST /api/rules                   save rule text into SQLite
  POST /api/tmdb/check              verify TMDB credentials
  GET  /api/tmdb/search?q=&year=&type=&page=   list candidates for correction
  GET  /api/tmdb/image?path=/x.jpg  poster proxy (honors configured proxy)
  POST /api/proxy/check             verify outbound proxy connectivity
  POST /api/emby/proxy/check        verify one Emby upstream (direct, no proxy)
  POST /api/container/restart       restart the running container (Emby proxy settings)
  POST /api/notify/test             send a Telegram test message
  POST /api/emby/webhook?token=...  Emby webhook (play/ingest/delete/auth) -> Telegram
  POST /api/organize                start job  {apply, json_path, links, password, force}
  POST /api/sync/history/<id>/check  verify share; delete strm when expired
  POST /api/sync/history/check-all   verify every history link in background
  GET  /api/sync/check/<id>          progress of a check-all run
  POST /api/sync/history/batch-delete  delete links and their strm files
  GET  /api/logs?level=&keyword=&limit=&offset=   persistent application log
  GET  /api/logs/download           download the full log file
  GET  /api/organize/<id>           job status + log + report
  GET  /api/jobs                    recent jobs
  GET  /api/stats
  GET  /api/version                  current + latest published version
  GET  /api/records?status=&type=&category=&keyword=&limit=&offset=
  GET  /api/categories                distinct category names for filters
  GET  /api/records/<id>
  GET  /api/records/<id>/events
  POST /api/records/<id>/correct
  POST /api/records/batch-correct      {ids:[...], mode:merge|keep, ...}
  POST /api/records/<id>/delete        delete one record (not the strm file)
  POST /api/records/batch-delete       {ids:[...]} delete many records
  GET  /api/sync/history?limit=        share-link sync history
"""
from __future__ import annotations

import json
import os
import re
import secrets
import threading
import time
import urllib.request
import uuid
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

from . import app_log, container, notify, version as version_mod
from .auth import SESSION_COOKIE, AuthManager
from .classifier import category_option_view, validate_category_values
from .config import AppConfig, config_from_dict, config_to_dict
from .db import RecordStore
from .media_file import is_video as is_video_file
from .models import STATUS_FAILED
from .organizer import Organizer, _share_url
from .settings import ConfigStore
from . import share_check, playback
from .share_source import JsonShareSource, P115ShareSource, extract_share_inputs
from .share_login import APP_CHOICES, DEFAULT_APP, STATUS_LOGGED_IN, ShareLogin
from .tmdb import TmdbClient, build_opener
from .washing import (
    WASH_FIELD_OPTIONS, normalize_policy_keys, normalize_tidy_text,
    validate_priority_values,
)
from .yaml_lite import loads as yaml_loads

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")


def _record_view(rec: Any) -> dict[str, Any]:
    """Serialize a record with share source fields for the records table."""
    data = dict(rec.__dict__)
    snap = data.get("source_snapshot") or {}
    if not isinstance(snap, dict):
        snap = {}
    data["share_url"] = snap.get("share_url") or ""
    # Records table "来源" shows the share's root folder, i.e. the first path
    # segment (e.g. /2026.12.1分享电影/电影目录/文件 → 2026.12.1分享电影).
    # Older records stored the movie directory here; recompute from path so
    # every row shows a short, consistent source label.
    parts = [p for p in str(snap.get("path") or "").replace("\\", "/").split("/") if p]
    name = str(snap.get("name") or "")
    root = parts[0] if parts and parts[0] != name else ""
    data["parent_folder"] = root or (snap.get("parent_folder") or "")
    return data


class WebApp:
    def __init__(self, store: RecordStore, config: AppConfig):
        self.store = store
        self.settings = ConfigStore(config.db_path)
        loaded = self.settings.load_or(config)
        clean_tidy = normalize_tidy_text(loaded.tidy_yaml)
        if clean_tidy != loaded.tidy_yaml:
            loaded = replace(loaded, tidy_yaml=clean_tidy)
            self.settings.save(loaded)
        self.config = loaded
        self.jobs: dict[str, dict[str, Any]] = {}
        self.check_jobs: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()
        # Emby ingest events are grouped in a short quiet window so a season
        # that is imported episode by episode produces one Telegram message.
        self._ingest_items: list[dict[str, Any]] = []
        self._ingest_timer: threading.Timer | None = None
        self.data_dir = os.path.dirname(os.path.abspath(config.db_path)) or "."
        self.log_path = app_log.log_path(self.data_dir)
        self.log = app_log.logger_for(self.data_dir)
        self.share_login = ShareLogin()
        self.auth = AuthManager(config.db_path)
        # 上次进程遗留的 running 同步记录在重启后不可能再完成，标记为中断，
        # 避免页面长期显示“进行中”。测试也通过这里构造 WebApp，故只做 DB 更新。
        try:
            store = getattr(self, "store", None)
            abandoned = store.abandon_running_syncs() if store else 0
            if abandoned:
                self._logger().warning(
                    "已清理 %d 条上次进程遗留的进行中任务记录", abandoned
                )
        except Exception as exc:
            self._logger().warning("清理遗留任务记录失败：%s", exc)
        self._logger().info(
            "服务启动：数据库=%s，日志=%s",
            os.path.abspath(config.db_path), self.log_path,
        )

    def _logger(self):
        """Lazy logger init, so tests that build WebApp via __new__ still work."""
        log = getattr(self, "log", None)
        if log is None:
            data_dir = os.path.dirname(
                os.path.abspath(getattr(self, "config", AppConfig()).db_path)
            ) or "."
            self.data_dir = data_dir
            self.log_path = app_log.log_path(data_dir)
            log = app_log.logger_for(data_dir)
            self.log = log
        return log

    def save_config(self, raw: dict[str, Any]) -> dict[str, Any]:
        cfg = config_from_dict(raw)
        if cfg.notify.emby_notify_status and not cfg.notify.emby_webhook_token:
            cfg.notify.emby_webhook_token = secrets.token_urlsafe(16)
        # 统一洗版字段写法；画质/特效/来源只能取已识别的固定值，避免乱填。
        cfg = replace(cfg, tidy_yaml=normalize_tidy_text(cfg.tidy_yaml))
        if cfg.tidy_yaml and cfg.tidy_yaml.strip():
            try:
                parsed = yaml_loads(cfg.tidy_yaml) or {}
            except (ValueError, TypeError, AttributeError) as exc:
                raise ValueError("tidy.yaml 格式无法解析：%s" % exc) from exc
            errors = validate_priority_values(normalize_policy_keys(parsed))
            if errors:
                raise ValueError("；".join(errors[:3]))
        if cfg.category_yaml and cfg.category_yaml.strip():
            try:
                category = yaml_loads(cfg.category_yaml) or {}
            except (ValueError, TypeError, AttributeError) as exc:
                raise ValueError("category.yaml 格式无法解析：%s" % exc) from exc
            errors = validate_category_values(category if isinstance(category, dict) else {})
            if errors:
                raise ValueError("；".join(errors[:3]))
        with self._lock:
            payload = self.settings.save(cfg)
            self.config = cfg
            self._emby_server_ids = None  # upstreams may have changed
        self._logger().info(
            "配置已保存：代理=%s，TMDB严格模式=%s，strm目录=%s",
            "启用" if cfg.proxy.enabled else "关闭",
            bool(cfg.recognize.tmdb_require), cfg.share.local_path,
        )
        return payload

    def send_test_notification(self, raw: dict[str, Any] | None = None) -> dict[str, Any]:
        """Send a test message with the form values, before or after saving."""
        cfg = self.config.notify
        proxy = self.config.proxy
        if raw and isinstance(raw.get("notify"), dict):
            cfg = config_from_dict({"notify": raw.get("notify")}).notify
        if raw and isinstance(raw.get("proxy"), dict):
            proxy = config_from_dict({"proxy": raw.get("proxy")}).proxy
        result = notify.send_message(
            cfg, notify.test_message_text(), proxy=proxy
        )
        if result.get("ok"):
            self._logger().info("Telegram 测试消息发送成功")
        else:
            self._logger().warning(
                "Telegram 测试消息未发送：%s", result.get("error") or "未启用"
            )
        return result

    def _send_emby_notification(
        self, cfg: Any, text: str, label: str
    ) -> dict[str, Any]:
        """Send one Emby notification and log the outcome."""
        result = notify.send_message(cfg, text, proxy=self.config.proxy)
        if result.get("ok"):
            self._logger().info("Emby %s通知已发送", label)
        elif not result.get("skipped"):
            self._logger().warning(
                "Emby %s通知发送失败：%s", label, result.get("error")
            )
        return result

    def resolve_emby_stream(
        self, upstream: str, item_id: str, media_source_id: str,
        api_key: str, user_agent: str,
    ) -> str | None:
        """Resolve one Emby playback request to a direct 115 CDN URL.

        Flow mirrors emby2Alist: ask Emby for the MediaSource.Path (the strm's
        inner URL), pull the /d/ pickcode (or /s/ share link) out of it, and
        resolve with the PLAYER's User-Agent so 115's CDN signature matches.
        The host/port in front of /d is never used or modified. All calls are
        direct: the TMDB/TG proxy must not leak into Emby or 115 traffic.
        """
        if not item_id or not api_key:
            return None
        base = (upstream or "").strip().rstrip("/")
        if not base:
            return None
        query = urllib.parse.urlencode({
            "Ids": item_id, "Fields": "Path,MediaSources", "Limit": "1",
            "api_key": api_key,
        })
        api_url = base + "/emby/Items?" + query
        try:
            # Explicitly direct: never reuse the scoped TMDB/TG proxy opener.
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({})
            )
            with opener.open(api_url, timeout=10) as response:
                payload = json.loads(response.read().decode("utf-8", "replace"))
        except Exception as exc:
            self._logger().warning("Emby 播放换链：读取 item %s 失败：%s", item_id, exc)
            return None
        from .emby_proxy import pick_media_path, pickcode_from_media_path
        path = pick_media_path(payload, media_source_id)
        route, value = pickcode_from_media_path(path)
        if not route:
            self._logger().warning(
                "Emby 播放换链：item %s 的 Path 不是 /d 或 /s 路由：%s",
                item_id, path[:160],
            )
            return None
        cookie = (self.config.share.cookie or "").strip()
        ua = (user_agent or "").strip() or playback.DEFAULT_PLAYER_UA
        result = playback.resolve_route(cookie, route, value, user_agent=ua)
        if result.state != playback.PLAYABLE:
            self._logger().warning(
                "Emby 播放换链失败：item=%s route=%s state=%s error=%s",
                item_id, route, result.state, result.message,
            )
            return None
        return result.url

    def _emby_server_id_map(self) -> dict[str, str]:
        """Cache {Emby Server.Id: upstream base}; one lightweight query each."""
        if getattr(self, "_emby_server_ids", None) is None:
            self._emby_server_ids: dict[str, str] = {}
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({})
            )
            for proxy in (getattr(self.config, "emby_proxies", None) or []):
                if not getattr(proxy, "enabled", False):
                    continue
                base = str(getattr(proxy, "upstream", "") or "").strip().rstrip("/")
                if not base:
                    continue
                try:
                    with opener.open(
                        base + "/emby/System/Info/Public", timeout=5
                    ) as response:
                        info = json.loads(response.read().decode("utf-8", "replace"))
                    server_id = str(info.get("Id") or "").strip()
                    if server_id:
                        self._emby_server_ids[server_id] = base
                except Exception as exc:
                    self._logger().warning(
                        "Emby Server.Id 读取失败 %s：%s", base, exc
                    )
        return self._emby_server_ids

    def _emby_media_target_for(
        self, payload: dict[str, Any], source_ip: str = ""
    ) -> tuple[str, str]:
        """Return (upstream base, that Emby's API key) for this webhook.

        Pick exactly one Emby, never guess/iterate: source IP (only when it
        maps to a single upstream) > payload Server.Id > the sole upstream.
        The API key comes from the matching reverse-proxy entry, not from a
        global notification setting, because different Emby servers may use
        different keys.
        """
        proxies = [
            p for p in (getattr(self.config, "emby_proxies", None) or [])
            if getattr(p, "enabled", False)
            and str(getattr(p, "upstream", "") or "").strip()
        ]
        if not proxies:
            return "", ""

        def target(proxy: Any) -> tuple[str, str]:
            base = str(proxy.upstream).strip().rstrip("/")
            return base, str(getattr(proxy, "api_key", "") or "").strip()

        by_base = {target(p)[0]: p for p in proxies}
        ip = (source_ip or "").strip()
        ip_matches = []
        if ip:
            for proxy in proxies:
                host = urlparse(str(proxy.upstream).strip()).hostname or ""
                if host and host == ip:
                    ip_matches.append(proxy)
        # Bridge/NAT 模式下多个 Emby 可能同 IP、靠不同端口区分；
        # webhook 的来源 IP 不带目标端口，此时 IP 无法消歧，必须走 Server.Id，
        # 否则会固定命中第一个上游、把别的服务器的图片发出来。
        if len(ip_matches) == 1:
            return target(ip_matches[0])
        if len(ip_matches) > 1:
            self._logger().warning(
                "Emby 取图：来源 IP %s 对应多个上游（同 IP 不同端口），改用 Server.Id 判定",
                ip,
            )
        server_id = str((payload.get("Server") or {}).get("Id") or "").strip() \
            if isinstance(payload.get("Server"), dict) else ""
        if server_id:
            mapped = self._emby_server_id_map().get(server_id)
            if mapped:
                proxy = by_base.get(mapped)
                return target(proxy) if proxy else (mapped, "")
        if len(proxies) == 1:
            return target(proxies[0])
        self._logger().warning(
            "Emby 取图：无法确定来源服务器（来源 IP=%s，Server.Id=%s），回退纯文本",
            ip or "-", server_id or "-",
        )
        return "", ""

    def _emby_media_base_for(
        self, payload: dict[str, Any], source_ip: str = ""
    ) -> str:
        """Base-only helper kept for callers that do not need the API key."""
        return self._emby_media_target_for(payload, source_ip)[0]

    def _emby_media_base(self) -> str:
        """First enabled upstream (kept for legacy callers)."""
        for proxy in (getattr(self.config, "emby_proxies", None) or []):
            if getattr(proxy, "enabled", False) and getattr(proxy, "upstream", ""):
                return str(proxy.upstream).strip().rstrip("/")
        return ""

    @staticmethod
    def _ingest_image_payload(items: list[dict[str, Any]]) -> dict[str, Any]:
        first = items[0] if items else {}
        image_tags = {}
        if first.get("primary_tag"):
            image_tags["Primary"] = first["primary_tag"]
        backdrops = [first["backdrop_tag"]] if first.get("backdrop_tag") else []
        payload: dict[str, Any] = {"Item": {
            "Id": first.get("item_id") or "",
            "SeriesId": first.get("series_id") or "",
            "ImageTags": image_tags,
            "BackdropImageTags": backdrops,
        }}
        if first.get("server_id"):
            payload["Server"] = {"Id": first["server_id"]}
        return payload

    @staticmethod
    def _emby_tmdb_hint(item: dict[str, Any]) -> dict[str, str]:
        """Minimal identity used to fall back to a TMDB poster."""
        kind = str(item.get("Type") or "")
        media_type = ""
        if kind in ("Episode", "Series", "Season"):
            media_type = "tv"
        elif kind in ("Movie", "Video"):
            media_type = "movie"
        year = item.get("ProductionYear")
        return {
            "title": str(item.get("SeriesName") or item.get("Name") or "").strip(),
            "year": str(year).strip() if year else "",
            "media_type": media_type,
        }

    def _tmdb_photo(self, hint: dict[str, str]) -> bytes | None:
        """Last-resort poster when Emby has no usable image for the item."""
        title = str((hint or {}).get("title") or "").strip()
        if not title:
            return None
        cfg = self.config.recognize
        if not getattr(cfg, "tmdb_api_key", "") and not getattr(cfg, "tmdb_bearer_token", ""):
            return None
        try:
            client = TmdbClient(cfg, proxy=self.config.proxy)
            details = client.search_best(
                title, (hint or {}).get("year") or None,
                (hint or {}).get("media_type") or None,
            ) or {}
            for key in ("poster_path", "backdrop_path"):
                path = str(details.get(key) or "")
                image = client.fetch_image(path) if path else None
                if image:
                    return image
        except Exception as exc:
            self._logger().warning("Emby 通知 TMDB 取图失败：%s", exc)
        return None

    def _send_emby_photo(
        self, cfg: Any, payload: dict[str, Any], caption: str, label: str,
        source_ip: str = "", tmdb_hint: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Send a photo notification; fall back to plain text when no image."""
        if not caption:
            return {"ok": True, "notified": False, "skipped": True}
        base, api_key = self._emby_media_target_for(payload, source_ip)
        image = notify.fetch_emby_image(payload, base, api_key) if base else None
        if not image:
            image = self._tmdb_photo(tmdb_hint or {})
            if image:
                self._logger().info("Emby %s已改用 TMDB 海报", label)
            else:
                self._logger().warning(
                    "Emby %s未取到图片（来源 IP=%s，Server.Id=%s），回退文本",
                    label, source_ip or "-",
                    str((payload.get("Server") or {}).get("Id") or "-")
                    if isinstance(payload.get("Server"), dict) else "-",
                )
        if image:
            result = notify.send_photo(cfg, image, caption, proxy=self.config.proxy)
            if result.get("ok"):
                self._logger().info("Emby %s图文通知已发送", label)
                return result
            self._logger().warning(
                "Emby %s图文通知发送失败，回退文本：%s", label, result.get("error")
            )
        return self._send_emby_notification(cfg, caption, label)

    def _flush_emby_ingest(self) -> None:
        """Send one photo notification per show/movie group in the buffer."""
        with self._lock:
            items = self._ingest_items
            self._ingest_items = []
            self._ingest_timer = None
        if not items:
            return
        source_ip = items[0].get("source_ip", "") if items else ""
        for group in notify.group_ingest_items(items):
            caption = notify.emby_ingest_caption_for_group(group)
            first = group[0] if group else {}
            hint = {
                "title": str(first.get("title") or first.get("series") or ""),
                "year": str(first.get("year") or ""),
                "media_type": "tv" if first.get("type") == "Episode" else (
                    "movie" if first.get("type") else ""
                ),
            }
            self._send_emby_photo(
                self.config.notify, self._ingest_image_payload(group), caption,
                notify.EMBY_EVENT_LABELS[notify.EMBY_INGEST],
                source_ip=source_ip, tmdb_hint=hint,
            )

    def queue_emby_ingest(self, item: dict[str, Any]) -> dict[str, Any]:
        """Buffer an ingest event; each new event restarts the quiet window."""
        try:
            window = max(0, min(300, int(getattr(
                self.config.notify, "emby_ingest_window", 10
            ) or 0)))
        except (TypeError, ValueError):
            window = 10
        with self._lock:
            self._ingest_items.append(item)
            if self._ingest_timer is not None:
                self._ingest_timer.cancel()
            self._ingest_timer = None
            if window:
                self._ingest_timer = threading.Timer(window, self._flush_emby_ingest)
                self._ingest_timer.daemon = True
                self._ingest_timer.start()
        if not window:
            self._flush_emby_ingest()
        return {"ok": True, "notified": False, "queued": True, "window": window}

    def handle_emby_webhook(
        self, token: str, payload: dict[str, Any], source_ip: str = ""
    ) -> dict[str, Any]:
        """Receive an Emby webhook and forward selected events to Telegram.

        ``source_ip`` is the peer address of the POST; for an Emby container on
        ipvlan it equals that server's own IP, so it identifies which Emby sent
        the event and hence where its poster must be fetched from.
        """
        cfg = self.config.notify
        expected = str(cfg.emby_webhook_token or "").strip()
        if not expected or str(token or "").strip() != expected:
            return {"ok": False, "error": "Webhook token 无效"}
        if not cfg.emby_notify_status:
            return {"ok": True, "notified": False, "error": "Emby 通知未启用"}

        key = notify.emby_event_key(payload)
        # The console's "send test notification" button must reply immediately;
        # it is not part of the user-selectable event list.
        if key == notify.EMBY_TEST:
            text = notify.emby_event_text(payload)
            result = self._send_emby_notification(cfg, text, "测试")
            return {"ok": bool(result.get("ok")), "notified": bool(result.get("ok")),
                    "error": result.get("error"), "skipped": result.get("skipped", False),
                    "event": key}

        enabled = getattr(cfg, "emby_events", None)
        if enabled is None:  # legacy config without per-event switches
            enabled = list(getattr(notify, "EMBY_EVENT_KEYS", ()))
        if not key or key not in enabled:
            return {"ok": True, "notified": False, "skipped": True, "event": key}

        if key == notify.EMBY_INGEST:
            item = notify.emby_ingest_item(payload)
            if not item:
                return {"ok": True, "notified": False, "skipped": True, "event": key}
            server = payload.get("Server")
            item["server_id"] = str(server.get("Id") or "").strip() \
                if isinstance(server, dict) else ""
            item["source_ip"] = (source_ip or "").strip()
            return self.queue_emby_ingest(item)

        if key in (notify.EMBY_PLAY_START, notify.EMBY_PLAY_STOP):
            caption = notify.emby_play_caption(
                payload, stopped=(key == notify.EMBY_PLAY_STOP)
            )
            result = self._send_emby_photo(
                cfg, payload, caption, notify.EMBY_EVENT_LABELS[key],
                source_ip=source_ip,
                tmdb_hint=self._emby_tmdb_hint(payload.get("Item") if isinstance(payload.get("Item"), dict) else {}),
            )
        elif key == notify.EMBY_DELETE:
            caption = notify.emby_delete_caption(payload)
            item = payload.get("Item") if isinstance(payload.get("Item"), dict) else {}
            result = self._send_emby_photo(
                cfg, payload, caption, notify.EMBY_EVENT_LABELS[key],
                source_ip=source_ip, tmdb_hint=self._emby_tmdb_hint(item),
            )
        else:
            text = notify.emby_event_text(payload)
            if not text:
                return {"ok": True, "notified": False, "skipped": True, "event": key}
            result = self._send_emby_notification(
                cfg, text, notify.EMBY_EVENT_LABELS.get(key, "")
            )
        return {"ok": bool(result.get("ok")), "notified": bool(result.get("ok")),
                "error": result.get("error"), "skipped": result.get("skipped", False),
                "event": key}

    def check_tmdb(self) -> dict[str, Any]:
        result = TmdbClient(self.config.recognize, proxy=self.config.proxy).check()
        if result.get("ok"):
            self._logger().info("TMDB 连通性检测通过")
        else:
            self._logger().warning("TMDB 连通性检测失败：%s", str(result.get("error") or "")[:200])
        return result

    # ---------- 115 扫码登录授权 ----------
    def login_115_qrcode(self, app: str | None = None) -> dict[str, Any]:
        """创建扫码会话，返回二维码供页面展示。app 为页面选择的 115 客户端。"""
        try:
            result = self.share_login.start(app)
        except Exception as exc:
            self._logger().warning("115 二维码获取失败：%s", exc)
            return {"ok": False, "error": str(exc)}
        self._logger().info(
            "115 扫码登录二维码已生成：client=%s session=%s",
            result.get("app"), result["session_id"],
        )
        return {"ok": True, **result}

    def login_115_apps(self) -> dict[str, Any]:
        """返回可选的 115 扫码客户端及推荐默认值。"""
        return {"ok": True, "apps": APP_CHOICES, "default": DEFAULT_APP}

    def login_115_status(self, session_id: str) -> dict[str, Any]:
        """轮询扫码状态。登录成功后由前端调 confirm 换取 Cookie。"""
        try:
            result = self.share_login.status(session_id)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, **result}

    def login_115_confirm(self, session_id: str) -> dict[str, Any]:
        """登录成功后换取 Cookie 并保存到配置。"""
        try:
            result = self.share_login.fetch_cookie(session_id)
            cookie = result["cookie"]
            # 保存到配置
            cfg = replace(self.config, share=replace(self.config.share, cookie=cookie))
            with self._lock:
                self.settings.save(cfg)
                self.config = cfg
            self._logger().info("115 登录授权成功，Cookie 已保存（长度 %s）", len(cookie))
            return {"ok": True, "cookie_saved": True, "cookie": cookie}
        except Exception as exc:
            self._logger().error("115 登录确认失败：%s", exc)
            return {"ok": False, "error": str(exc)}

    def check_115(self) -> dict[str, Any]:
        """用当前 Cookie 验证 115 登录态是否有效。"""
        cookie = (self.config.share.cookie or "").strip()
        if not cookie:
            return {"ok": False, "error": "尚未配置 115 Cookie，请先扫码登录授权"}
        try:
            from p115client import P115Client  # type: ignore
            client = P115Client(cookie)
            info = client.login_info()
            uid = ""
            if isinstance(info, dict):
                data = info.get("data", info)
                if isinstance(data, dict):
                    uid = str(data.get("uid") or data.get("user_id") or "")
            self._logger().info("115 登录态检测通过：uid=%s", uid or "?")
            return {"ok": True, "uid": uid}
        except Exception as exc:
            self._logger().warning("115 登录态检测失败：%s", str(exc)[:200])
            return {"ok": False, "error": "Cookie 无效或已过期，请重新扫码登录：%s" % str(exc)[:160]}

    def set_115_cookie(self, cookie: str) -> dict[str, Any]:
        """保存手动粘贴的 Cookie。"""
        cookie = (cookie or "").strip().rstrip(";").strip()
        if not cookie:
            return {"ok": False, "error": "Cookie 不能为空"}
        cfg = replace(self.config, share=replace(self.config.share, cookie=cookie))
        with self._lock:
            self.settings.save(cfg)
            self.config = cfg
        self._logger().info("115 Cookie 已保存（长度 %s）", len(cookie))
        return {"ok": True, "cookie_saved": True}

    def require_115_login(self) -> str:
        """生成 strm 的门禁：仅 /d 账号直连需要 115 登录。

        /s 分享直连（默认）用「分享码_提取码_文件ID」即可生成可播放 strm，
        无需登录 / pick_code，直接放行。
        返回空串表示放行，否则返回给页面展示的拒绝原因。预览（dry-run）
        不写文件，所以不经过这里。
        """
        from .strm import _route as strm_route
        if strm_route(self.config.share) == "s":
            return ""
        if not (self.config.share.cookie or "").strip():
            return (
                "115 账号未登录：请先在「115 账号」页扫码登录授权后再执行。"
                "本项目只生成可播放的 strm，未登录不会写入任何 strm 文件（预览整理不受限）"
            )
        status = self.check_115()
        if status.get("ok"):
            return ""
        return "115 登录态无效：%s。请到「115 账号」页重新扫码授权" % (
            status.get("error") or "Cookie 已失效"
        )

    def search_tmdb(
        self, query: str, year: str = "", media_type: str = "", page: Any = 1
    ) -> dict[str, Any]:
        return TmdbClient(self.config.recognize, proxy=self.config.proxy).search(
            query, year or None, media_type or None, page
        )

    def tmdb_opener(self) -> Any:
        """Opener for TMDB image CDN, honoring the same web proxy settings."""
        return build_opener(self.config.proxy)

    def version_info(self) -> dict[str, Any]:
        """Current version plus a best-effort check for a newer published tag."""
        return version_mod.version_info(version_mod.check_latest(self.tmdb_opener()))

    def _remove_stale_strm(self, old_path: str, new_path: str) -> int:
        """Delete the previous strm file when regeneration moved it to a new
        path, and prune directories left empty. Returns removed dir count.
        """
        old = str(old_path or "")
        new = str(new_path or "")
        if not old or os.path.realpath(old) == os.path.realpath(new):
            return 0
        root = os.path.realpath(self.config.share.local_path or "")
        real = os.path.realpath(old)
        if not root or not real.startswith(root + os.sep) or not os.path.isfile(real):
            return 0
        try:
            os.remove(real)
        except OSError:
            return 0
        return share_check.prune_empty_dirs(root, [real])

    def reorganize_records(
        self, ids: list[Any], cleanup_old: bool = True, share_override: str = ""
    ) -> list[dict[str, Any]]:
        """Re-render names and regenerate strm for corrected records.

        When ``cleanup_old`` is set, a strm whose path changed is removed from
        its old location (and empty parent dirs pruned) so rule changes such as
        a new multi-level category directory do not leave orphan files behind.
        """
        organizer = Organizer(self.config, self.store)
        results: list[dict[str, Any]] = []
        for raw in ids:
            try:
                rid = int(raw)
            except (TypeError, ValueError):
                continue
            item: dict[str, Any] = {"id": rid}
            old_path = ""
            try:
                rec = self.store.get(rid)
                if rec is None:
                    item["error"] = "not found"
                else:
                    old_path = str(rec.strm_path or "")
                    result = organizer.reorganize(rec, share_override=share_override)
                    item.update(result)
                    if cleanup_old:
                        new_path = str(result.get("strm_path") or "")
                        dirs = self._remove_stale_strm(old_path, new_path)
                        item["old_strm_removed"] = bool(
                            old_path and os.path.realpath(old_path) != os.path.realpath(new_path)
                        )
                        item["dirs_removed"] = dirs
            except Exception as exc:
                item["error"] = str(exc)
                self._logger().error("记录 #%s 纠正后重新生成失败：%s", rid, exc)
                rec = self.store.get(rid)
                if rec is not None:
                    rec.status = STATUS_FAILED
                    rec.reason = "纠正后重新生成失败：%s" % exc
                    self.store.upsert(rec)
                    self.store.add_event(rid, "correct_failed", str(exc))
            results.append(item)
        failed = [r for r in results if r.get("error")]
        self._logger().info(
            "纠正后重生成完成：成功 %s 条，失败 %s 条",
            len(results) - len(failed), len(failed),
        )
        return results

    def batch_correct(self, ids: list[Any], payload: dict[str, Any]) -> dict[str, Any]:
        """Apply one correction to many records, with batch modes.

        mode=merge  -> overwrite every selected record with the same TMDb identity
        mode=keep   -> keep each record's own identity, only mark reviewed/reason
        """
        updated = 0
        failed: list[dict[str, Any]] = []
        merge = str(payload.get("mode") or "merge") == "merge"
        common: dict[str, Any] = {
            "status": payload.get("status") or "success",
            "reason": str(payload.get("reason") or ""),
        }
        if merge:
            common.update({
                "tmdb_id": payload.get("tmdb_id"),
                "media_type": payload.get("media_type"),
                "season_number": payload.get("season_number"),
                "episode_number": payload.get("episode_number"),
                "new_dir": payload.get("new_dir") or None,
            })
        for raw in ids:
            try:
                rid = int(raw)
            except (TypeError, ValueError):
                failed.append({"id": raw, "error": "invalid id"})
                continue
            rec = self.store.correct(rid, **common)
            if rec is None:
                failed.append({"id": rid, "error": "not found"})
            else:
                updated += 1
        self._logger().info(
            "批量纠正完成：模式=%s，更新 %s 条，失败 %s 条",
            "merge" if merge else "keep", updated, len(failed),
        )
        return {
            "ok": not failed, "updated": updated, "failed": failed,
            "mode": "merge" if merge else "keep",
        }

    def rules(self) -> dict[str, Any]:
        """Return editable rule text plus a structured view of tidy policies.

        The structured view powers the form editor; raw YAML stays
        available for advanced editing.
        """
        def fallback(path: str) -> str:
            for candidate in (path, path + ".example"):
                if os.path.exists(candidate):
                    try:
                        with open(candidate, encoding="utf-8") as handle:
                            return handle.read()
                    except OSError:
                        pass
            return ""
        category_yaml = self.config.category_yaml or fallback(self.config.category_file)
        tidy_yaml = normalize_tidy_text(self.config.tidy_yaml or fallback(self.config.tidy_file))
        return {
            "category_yaml": category_yaml,
            "tidy_yaml": tidy_yaml,
            "category_rules": self.parse_category_rules(category_yaml),
            "tidy_policies": self.parse_tidy_policies(tidy_yaml),
            "wash_field_options": WASH_FIELD_OPTIONS,
            "category_options": category_option_view(),
        }

    @staticmethod
    def parse_category_rules(text: str) -> dict[str, list[dict[str, Any]]]:
        """Turn category.yaml into the list used by the visual rule editor."""
        try:
            parsed = yaml_loads(text or "") or {}
        except (ValueError, TypeError, AttributeError):
            return {"movie": [], "tv": []}
        if not isinstance(parsed, dict):
            return {"movie": [], "tv": []}
        result: dict[str, list[dict[str, Any]]] = {"movie": [], "tv": []}
        for media_type in ("movie", "tv"):
            group = parsed.get(media_type)
            if not isinstance(group, dict):
                continue
            for name, rule in group.items():
                if not isinstance(rule, dict):
                    continue
                conditions = {
                    str(k): str(v)
                    for k, v in rule.items()
                    if k not in ("path", "cid", "cid123", "name")
                }
                result[media_type].append({
                    "name": str(name),
                    "path": str(rule.get("path") or name),
                    "conditions": conditions,
                })
        return result

    @staticmethod
    def parse_tidy_policies(text: str) -> list[dict[str, Any]]:
        """Turn tidy.yaml into the list used by the visual rule editor."""
        try:
            parsed = yaml_loads(text or "") or {}
        except (ValueError, TypeError, AttributeError):
            return []
        parsed = normalize_policy_keys(parsed)
        if not isinstance(parsed, dict):
            return []
        policies: list[dict[str, Any]] = []
        for name, policy in parsed.items():
            if not isinstance(policy, dict):
                continue
            levels: list[dict[str, str]] = []
            raw_levels = policy.get("priority_level")
            if isinstance(raw_levels, list):
                for level in raw_levels:
                    if isinstance(level, dict):
                        levels.append({str(k): str(v) for k, v in level.items()})
            policies.append({
                "name": str(name),
                "mode": str(policy.get("mode") or "coexist"),
                "scope": str(policy.get("scope") or "all"),
                "media_type": str(policy.get("media_type") or "all"),
                "priority_level": levels,
            })
        return policies

    def check_proxy(self) -> dict[str, Any]:
        """Probe outbound connectivity through the configured proxy."""
        from .tmdb import build_opener
        target = "https://api.themoviedb.org/3/movie/535167?api_key=invalid"
        opener = build_opener(self.config.proxy)
        try:
            # a 401 means we reached TMDB (bad key) => network/proxy works
            with opener.open(target, timeout=max(5, self.config.recognize.tmdb_timeout)) as response:
                self._logger().info("代理连通性检测通过：HTTP %s", response.status)
                return {"ok": True, "status": response.status, "note": "网络可达"}
        except Exception as exc:
            text = str(exc)
            if "401" in text or "HTTP Error 401" in text:
                self._logger().info("代理连通性检测通过（TMDB 返回 401）")
                return {"ok": True, "status": 401, "note": "网络可达（密钥无效属正常）"}
            self._logger().warning("代理连通性检测失败：%s", text[:200])
            return {"ok": False, "error": text}

    def check_emby_proxy(self, body: dict[str, Any]) -> dict[str, Any]:
        """Ping one configured Emby upstream directly (never via the proxy)."""
        from .emby_proxy import check_upstream
        return check_upstream(str(body.get("upstream") or "").strip())

    def start_job(
        self, apply: bool, json_path: str = "", links: list[str] | None = None,
        force: bool = False, password: str = "",
        ignored: list[str] | None = None, source: str = "",
    ) -> str:
        job_id = uuid.uuid4().hex[:8]
        job: dict[str, Any] = {
            "id": job_id,
            "status": "running",
            "apply": bool(apply),
            "force": bool(force),
            "source": str(source or ""),
            "password": str(password or ""),
            "links": [str(x).strip() for x in (links or []) if str(x).strip()],
            "ignored": [str(x).strip() for x in (ignored or []) if str(x).strip()],
            "log": [],
            "report": None,
            "error": "",
            "created": time.time(),
        }
        with self._lock:
            self.jobs[job_id] = job
            if len(self.jobs) > 20:
                old = sorted(self.jobs, key=lambda k: self.jobs[k]["created"])[:-20]
                for key in old:
                    self.jobs.pop(key, None)
        self._logger().info(
            "整理任务已创建：id=%s，模式=%s，链接=%s条，强制=%s",
            job_id, "执行" if apply else "预览", len(job["links"]), bool(force),
        )
        threading.Thread(
            target=self._run_job,
            args=(job, json_path, job["links"], job["password"]),
            daemon=True,
        ).start()
        return job_id

    def _log(self, job: dict[str, Any], message: str) -> None:
        with self._lock:
            job["log"].append(message)

    def _notify_job(self, job: dict[str, Any], text: str) -> None:
        """Send a Telegram message only for real (non-preview) jobs."""
        if not job.get("apply"):
            return
        try:
            result = notify.send_message(
                self.config.notify, text, proxy=self.config.proxy
            )
            if result.get("ok"):
                self._logger().info("整理通知已发送：任务=%s", job.get("id"))
            elif not result.get("skipped"):
                self._logger().warning(
                    "整理通知发送失败：任务=%s，错误=%s",
                    job.get("id"), result.get("error"),
                )
        except Exception as exc:
            self._logger().warning("整理通知异常：任务=%s，错误=%s", job.get("id"), exc)

    @staticmethod
    def _first_folder(files: list[Any]) -> str:
        """First non-empty folder segment from enumerated share files."""
        for file in files:
            parts = [p for p in str(getattr(file, "path", "") or "").split("/") if p]
            if parts:
                return parts[0]
        return ""

    @staticmethod
    def _derive_sync_status(report: dict[str, Any]) -> str:
        """Reflect the actual organize result, not just 'done'."""
        if int(report.get("failed") or 0):
            return "failed"
        if int(report.get("unrecognized") or 0):
            return "unrecognized"
        if int(report.get("unqualified") or 0):
            return "unqualified"
        return "done"

    def _run_job(
        self, job: dict[str, Any], json_path: str, links: list[str],
        password: str = "",
    ) -> None:
        try:
            cfg = replace(self.config, dry_run=not job["apply"])
            if links:
                targets = [(link, "") for link in links]
            elif json_path:
                targets = [("", json_path)]
            else:
                self._logger().error("整理任务 %s 无分享链接且无 JSON 清单", job["id"])
                job["status"] = "error"
                job["error"] = "请至少填写一个分享链接或文件清单 JSON 路径"
                return

            # Ignore repeated links within the same batch.
            seen_targets: set[str] = set()
            unique_targets = []
            for target in targets:
                key = target[0] or target[1]
                if key in seen_targets:
                    continue
                seen_targets.add(key)
                unique_targets.append(target)
            targets = unique_targets

            ignored = [str(x).strip() for x in (job.get("ignored") or []) if str(x).strip()]
            if ignored:
                preview = "；".join(ignored[:5])
                if len(ignored) > 5:
                    preview += "；…"
                self._log(job, "已忽略 %d 行非分享内容：%s" % (len(ignored), preview))
                self._logger().info(
                    "整理任务 %s 忽略 %d 行非分享内容", job["id"], len(ignored)
                )

            aggregate = {
                "total": 0, "success": 0, "unrecognized": 0,
                "unqualified": 0, "failed": 0, "strm_created": 0,
                "media_downloaded": 0, "media_failed": 0,
            }
            total = len(targets)
            for index, (code, jpath) in enumerate(targets, 1):
                label = code or ("JSON: " + jpath if jpath else "（未填写分享链接）")
                self._log(job, "[%d/%d] %s" % (index, total, label))
                self._logger().info("整理任务 %s [%d/%d] 开始：%s", job["id"], index, total, label)
                sync_id = self.store.add_sync(label, job["apply"], job["id"])
                if (
                    job["apply"] and not job.get("force") and code
                    and hasattr(self.store, "is_link_synced")
                    and self.store.is_link_synced(code)
                ):
                    self.store.finish_sync(
                        sync_id, "duplicate",
                        {"total": 0, "success": 0, "unrecognized": 0,
                         "unqualified": 0, "failed": 0, "strm_created": 0,
                         "media_downloaded": 0, "media_failed": 0},
                        error="该链接已生成过 strm，跳过；如需重跑请勾选强制同步",
                    )
                    self._log(job, "  跳过：该链接已同步过并生成过 strm（强制同步可重跑）")
                    self._logger().info("整理任务 %s 跳过重复链接：%s", job["id"], label)
                    continue
                folder_name = ""
                try:
                    run_cfg = replace(
                        cfg,
                        share=replace(cfg.share, code=code, password=password or ""),
                    )
                    self._log(job, "  开始枚举分享文件…")

                    def on_progress(text: str) -> None:
                        self._log(job, "  " + text)
                        self._logger().info("整理任务 %s %s", job["id"], text)
                        if job.get("source") == "tg" and not progress_notice[0]:
                            progress_notice[0] = True
                            self._notify_job(
                                job,
                                "任务 %s 已进入整理流程，目录较多时可能需要几分钟。"
                                % job["id"],
                            )

                    progress_notice = [False]
                    if jpath:
                        files = JsonShareSource(run_cfg.share, jpath).enumerate()
                    else:
                        files = P115ShareSource(
                            run_cfg.share, progress=on_progress,
                        ).enumerate()
                    folder_name = self._first_folder(files)
                    self._log(job, "  枚举到 %d 个文件（文件夹：%s）" % (
                        len(files), folder_name or "分享根目录"))
                    # 115 分享过期后枚举 API 仍返回文件列表；必须验证 302 播放链路，
                    # 否则会为一个已失效的分享写出一堆坏 strm。
                    video_files = [f for f in files if is_video_file(f)]
                    if job["apply"] and not jpath and video_files:
                        dead, detail = share_check.share_is_dead(run_cfg.share, video_files)
                        if dead:
                            message = (
                                "分享已失效：枚举仍返回 %d 个文件，但 302 播放链路返回 %s；"
                                "已跳过，未写入任何 strm" % (len(files), detail)
                            )
                            self._log(job, "  " + message)
                            self._logger().warning("整理任务 %s 拦截失效分享：%s", job["id"], message)
                            self.store.finish_sync(
                                sync_id, "failed",
                                {"total": len(files), "success": 0, "unrecognized": 0,
                                 "unqualified": 0, "failed": 0, "strm_created": 0,
                         "media_downloaded": 0, "media_failed": 0},
                                error=message,
                            )
                            continue
                    self._log(job, "  TMDB 识别与整理开始…")

                    def on_recognize(text: str) -> None:
                        self._log(job, "  " + text)
                        self._logger().info("整理任务 %s %s", job["id"], text)

                    report = Organizer(
                        run_cfg, self.store, skip_existing=not job.get("force"),
                        progress=on_recognize,
                    ).run(files)
                    data = report.as_dict()
                    self.store.finish_sync(
                        sync_id, self._derive_sync_status(data), data,
                        folder_name=folder_name,
                    )
                    for key in aggregate:
                        aggregate[key] += int(data.get(key) or 0)
                    summary = {k: v for k, v in data.items() if k != "records"}
                    self._log(job, "  完成：" + json.dumps(summary, ensure_ascii=False))
                    self._logger().info(
                        "整理任务 %s 完成：%s，状态=%s",
                        job["id"], json.dumps(summary, ensure_ascii=False), data.get("status"),
                    )
                except Exception as exc:
                    self.store.finish_sync(
                        sync_id, "error", error=str(exc), folder_name=folder_name
                    )
                    self._log(job, "  错误：%s" % exc)
                    self._logger().error("整理任务 %s 处理 %s 出错：%s", job["id"], label, exc)

            job["report"] = aggregate
            self._log(job, "全部完成：" + json.dumps(aggregate, ensure_ascii=False))
            self._logger().info(
                "整理任务 %s 全部完成：%s",
                job["id"], json.dumps(aggregate, ensure_ascii=False),
            )
            job["status"] = "done"
            self._notify_job(job, notify.job_summary_text(job, aggregate))
        except Exception as exc:
            job["status"] = "error"
            job["error"] = str(exc)
            self._log(job, "错误：%s" % exc)
            self._logger().error("整理任务 %s 失败：%s", job["id"], exc)
            self._notify_job(job, notify.error_text(job, str(exc)))

    @staticmethod
    def _share_key(url: str) -> str:
        """Normalize a history label to the canonical URL stored on records."""
        text = (url or "").strip()
        if not text or text.startswith("JSON:") or re.match(r"^https?://", text, re.I):
            return text
        return _share_url(text)

    def check_sync(self, sync_id: int) -> dict[str, Any]:
        """Check one historical share link; only an explicit expiry deletes strm."""
        sync = self.store.get_sync(sync_id)
        if sync is None:
            return {"ok": False, "error": "历史记录不存在"}
        url = str(sync.get("share_url") or "")
        result = share_check.ShareChecker(self.config).check(url)
        deleted: list[int] = []
        skipped = 0
        dirs_removed = 0
        if result.expired:
            records = self.store.records_for_share(self._share_key(url))
            cleanup = share_check.delete_share_strms(self.config, records)
            deleted, skipped = cleanup.record_ids, cleanup.skipped
            dirs_removed = cleanup.dirs_removed
            if deleted:
                self.store.mark_strm_removed(
                    deleted, "分享已失效，自动删除 strm：%s" % result.message[:160]
                )
        note = result.message
        if result.expired:
            note += "；已删除 %d 个 strm" % len(deleted)
            if dirs_removed:
                note += "，清理 %d 个空目录" % dirs_removed
            if skipped:
                note += "，跳过 %d 个（文件不存在或不在 strm 目录内）" % skipped
        self.store.set_sync_check(sync_id, result.status, note)
        self._logger().info(
            "分享检测 #%s：%s，删除 strm %s 个、空目录 %s 个；%s",
            sync_id, result.status, len(deleted), dirs_removed, result.message[:160],
        )
        return {
            "ok": True,
            "status": result.status,
            "message": note,
            "deleted": len(deleted),
            "skipped": skipped,
            "dirs_removed": dirs_removed,
            "file_count": result.file_count,
        }

    def start_check_all(self, only_unchecked: bool = False) -> str:
        """Start a background pass over all history links (deduped by URL)."""
        check_id = uuid.uuid4().hex[:8]
        job: dict[str, Any] = {
            "id": check_id,
            "status": "running",
            "only_unchecked": bool(only_unchecked),
            "total": 0,
            "done": 0,
            "valid": 0,
            "expired": 0,
            "need_password": 0,
            "unknown": 0,
            "deleted": 0,
            "results": [],
            "error": "",
            "created": time.time(),
        }
        with self._lock:
            self.check_jobs[check_id] = job
            if len(self.check_jobs) > 10:
                old = sorted(self.check_jobs, key=lambda k: self.check_jobs[k]["created"])[:-10]
                for key in old:
                    self.check_jobs.pop(key, None)
        self._logger().info(
            "一键检测任务已创建：id=%s，仅检测未检测=%s", check_id, bool(only_unchecked)
        )
        threading.Thread(target=self._run_check_all, args=(job,), daemon=True).start()
        return check_id

    def _run_check_all(self, job: dict[str, Any]) -> None:
        try:
            items, _ = self.store.list_syncs(limit=10000)
            if job.get("only_unchecked"):
                items = [i for i in items if not str(i.get("check_status") or "")]
            seen: set[str] = set()
            targets: list[dict[str, Any]] = []
            for item in items:
                url = str(item.get("share_url") or "").strip()
                if not url or url in seen:
                    continue
                seen.add(url)
                targets.append(item)
            with self._lock:
                job["total"] = len(targets)
            for item in targets:
                sid = int(item["id"])
                url = str(item.get("share_url") or "")
                try:
                    result = self.check_sync(sid)
                    status = result.get("status") or "unknown"
                    message = str(result.get("message") or "")
                    deleted = int(result.get("deleted") or 0)
                except Exception as exc:
                    status, message, deleted = "unknown", str(exc), 0
                    self.store.set_sync_check(sid, status, message)
                # Duplicate history rows for the same link share the result.
                for other in items:
                    if int(other["id"]) != sid and str(other.get("share_url") or "") == url:
                        self.store.set_sync_check(int(other["id"]), status, message)
                self._logger().info(
                    "一键检测 %s [%d/%d] #%s：%s，删除 strm %s 个",
                    job["id"], job["done"] + 1, job["total"], sid, status, deleted,
                )
                with self._lock:
                    job["done"] += 1
                    if status in job:
                        job[status] += 1
                    else:
                        job["unknown"] += 1
                    job["deleted"] += deleted
                    job["results"].append({
                        "id": sid, "share_url": url,
                        "folder_name": item.get("folder_name") or "",
                        "status": status, "deleted": deleted,
                    })
                    if len(job["results"]) > 100:
                        job["results"] = job["results"][-100:]
            with self._lock:
                job["status"] = "done"
            self._logger().info(
                "一键检测 %s 完成：有效 %s、失效 %s、需提取码 %s、未知 %s、删除 strm %s",
                job["id"], job["valid"], job["expired"], job["need_password"],
                job["unknown"], job["deleted"],
            )
        except Exception as exc:
            with self._lock:
                job["status"] = "error"
                job["error"] = str(exc)
            self._logger().error("一键检测 %s 失败：%s", job["id"], exc)

    def check_job(self, check_id: str) -> dict[str, Any] | None:
        with self._lock:
            item = self.check_jobs.get(check_id)
            return dict(item) if item else None

    def delete_syncs(self, ids: list[Any]) -> dict[str, Any]:
        """Delete history rows and every strm file those share links produced."""
        cleaned: list[int] = []
        for raw in ids:
            try:
                cleaned.append(int(raw))
            except (TypeError, ValueError):
                continue
        cleaned = sorted(set(cleaned))
        if not cleaned:
            return {"ok": False, "error": "ids 无效", "deleted": 0, "files_removed": 0}
        syncs = [self.store.get_sync(sid) for sid in cleaned]
        urls: list[str] = []
        for sync in syncs:
            if not sync:
                continue
            url = self._share_key(str(sync.get("share_url") or ""))
            if url and url not in urls:
                urls.append(url)

        removed_ids: list[int] = []
        missing_ids: list[int] = []
        stale_paths: list[str] = []
        skipped = 0
        dirs_removed = 0
        for url in urls:
            records = self.store.records_for_share(url)
            cleanup = share_check.delete_share_strms(self.config, records)
            removed_ids.extend(cleanup.record_ids)
            skipped += cleanup.skipped
            dirs_removed += cleanup.dirs_removed
            for rec in records:
                path = str(getattr(rec, "strm_path", "") or "")
                if rec.id not in cleanup.record_ids and path:
                    missing_ids.append(int(rec.id))
                    stale_paths.append(path)
        if stale_paths:
            dirs_removed += share_check.prune_empty_dirs(
                os.path.realpath(self.config.share.local_path or ""), stale_paths
            )
        affected = sorted(set(removed_ids) | set(missing_ids))
        if affected:
            self.store.mark_strm_removed(affected, "分享链接历史已删除，关联 strm 已清理")
        deleted = self.store.delete_syncs(cleaned)
        self._logger().info(
            "删除分享链接：请求 %s 条，实际删除 %s 条；清理 strm %s 个、空目录 %s 个，更新记录 %s 条，跳过 %s 个",
            len(cleaned), deleted, len(removed_ids), dirs_removed, len(affected), skipped,
        )
        return {
            "ok": True,
            "deleted": deleted,
            "files_removed": len(removed_ids),
            "dirs_removed": dirs_removed,
            "strm_records": len(affected),
            "skipped": skipped,
        }

    def job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            item = self.jobs.get(job_id)
            return dict(item) if item else None

    def recent_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                {k: v for k, v in j.items() if k != "report"}
                for j in sorted(self.jobs.values(), key=lambda x: x["created"], reverse=True)
            ]

    def recent_logs(
        self, level: str = "", keyword: str = "", limit: int = 200, offset: int = 0
    ) -> dict[str, object]:
        self._logger()
        return app_log.read_logs(self.log_path, level, keyword, limit, offset)

def make_handler(app: WebApp, require_auth: bool = True) -> type[BaseHTTPRequestHandler]:
    """Build the request handler.

    ``require_auth=False`` is only for unit tests that exercise business logic
    without going through the login flow; the production server always uses the
    default (authentication enforced).
    """
    class Handler(BaseHTTPRequestHandler):
        def _send(
            self, status: int, payload: Any, extra_headers: dict[str, str] | None = None
        ) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store, must-revalidate")
            for key, value in (extra_headers or {}).items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        # -- authentication helpers ---------------------------------------
        def _cookie(self, name: str) -> str:
            raw = self.headers.get("Cookie") or ""
            for part in raw.split(";"):
                key, sep, value = part.strip().partition("=")
                if sep and key == name:
                    return value
            return ""

        def _auth(self) -> AuthManager | None:
            return getattr(app, "auth", None)

        def _session_user(self) -> str | None:
            auth = self._auth()
            return auth.session_user(self._cookie(SESSION_COOKIE)) if auth else None

        def _authorized(self, route: str) -> bool:
            if not require_auth:
                return True
            if route in ("/login.html", "/icon.svg", "/logo.svg", "/favicon.ico"):
                return True
            if route in ("/api/auth/status", "/api/auth/login"):
                return True
            if route == "/api/emby/webhook":
                return True  # protected by its own webhook token, not the admin session
            if self._auth() is None:
                return True  # WebApp built without auth (legacy unit-test helper)
            return self._session_user() is not None

        def _unauthorized(self) -> None:
            self._send(401, {"error": "未登录或会话已过期，请重新登录", "auth_required": True})

        def _redirect_login(self) -> None:
            self.send_response(302)
            self.send_header("Location", "/login.html")
            self.send_header("Cache-Control", "no-store, must-revalidate")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _send_login_page(self) -> None:
            path = os.path.join(STATIC_DIR, "login.html")
            if os.path.exists(path):
                with open(path, "rb") as handle:
                    return self._send_html(handle.read())
            return self._send_html(b"<h1>login.html missing</h1>")

        @staticmethod
        def _cookie_header(token: str) -> str:
            if token:
                return "%s=%s; Path=/; HttpOnly; SameSite=Lax; Max-Age=%d" % (
                    SESSION_COOKIE, token, 24 * 3600,
                )
            return "%s=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0" % SESSION_COOKIE

        def _client_ip(self) -> str:
            return (self.client_address[0] if self.client_address else "local") or "local"

        def _send_html(self, body: bytes) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            # 页面每次都取最新版本，避免前端改动后被浏览器/预览面板缓存
            self.send_header("Cache-Control", "no-store, must-revalidate")
            self.send_header("Pragma", "no-cache")
            self.send_header("Expires", "0")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_binary(self, body: bytes, content_type: str, no_store: bool = False) -> None:
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            if no_store:
                self.send_header("Cache-Control", "no-store, must-revalidate")
                self.send_header("Pragma", "no-cache")
                self.send_header("Expires", "0")
            else:
                self.send_header("Cache-Control", "public, max-age=86400")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_log_file(self, path: str) -> None:
            body = b""
            if path and os.path.isfile(path):
                try:
                    with open(path, "rb") as handle:
                        body = handle.read()
                except OSError:
                    body = b""
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Disposition", 'attachment; filename="share-organizer.log"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            if not length:
                return {}
            try:
                data = json.loads(self.rfile.read(length).decode("utf-8"))
                return data if isinstance(data, dict) else {}
            except Exception:
                return {}

        def _playback_failure(self, status: int, state: str, message: str) -> None:
            body = json.dumps(
                {"error": message, "state": state}, ensure_ascii=False
            ).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _serve_playback(self, route: str) -> None:
            """Resolve a strm URL to a real 115 CDN URL (self-contained 302)."""
            stem = route.split("?", 1)[0].rstrip("/")
            if stem.endswith(".mkv") or stem.endswith(".mp4") or stem.endswith(".ts"):
                stem = stem.rsplit(".", 1)[0]
            cookie = app.config.share.cookie
            # 115 signs CDN URLs with the requesting UA (f=1). The player
            # keeps its own UA when following our 302, so resolve with the
            # player's UA to avoid 403 invalid signature.
            player_ua = (self.headers.get("User-Agent") or "").strip() \
                or playback.DEFAULT_PLAYER_UA
            if stem.startswith("/s/"):
                parts = stem[3:].split("_")
                if len(parts) < 3:
                    return self._playback_failure(400, playback.UNKNOWN, "302 地址格式错误")
                file_id, receive_code = parts[-1], parts[-2]
                share_code = "_".join(parts[:-2])
                result = playback.resolve_share(
                    cookie, share_code, receive_code, file_id, user_agent=player_ua
                )
            else:
                result = playback.resolve_pickcode(cookie, stem[3:], user_agent=player_ua)
            if result.state == playback.PLAYABLE:
                self.send_response(302)
                self.send_header("Location", result.url)
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return
            status = {
                playback.EXPIRED: 410,
                playback.NEED_LOGIN: 403,
                playback.NEED_PASSWORD: 400,
            }.get(result.state, 502)
            self._playback_failure(status, result.state, result.message)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            route = parsed.path
            # 302 playback endpoints are used by video players, which never
            # carry the console session cookie. Keep them outside auth.
            if route.startswith("/s/") or route.startswith("/d/"):
                return self._serve_playback(route)
            if route == "/login.html":
                return self._send_login_page()
            if not self._authorized(route):
                return (
                    self._unauthorized() if route.startswith("/api/")
                    else self._redirect_login()
                )
            if route == "/api/version":
                return self._send(200, app.version_info())
            if route == "/api/auth/status":
                user = self._session_user()
                auth = self._auth()
                return self._send(200, {
                    "ok": True,
                    "configured": bool(auth and auth.is_configured()),
                    "authenticated": bool(user),
                    "username": user or "",
                })
            if route in ("/icon.svg", "/logo.svg", "/favicon.ico"):
                name = route.lstrip("/")
                path = os.path.join(STATIC_DIR, name)
                if os.path.exists(path):
                    with open(path, "rb") as handle:
                        ctype = "image/svg+xml" if name.endswith(".svg") else "image/x-icon"
                        return self._send_binary(handle.read(), ctype, no_store=True)
                return self._send(404, {"error": "icon missing"})
            if route in ("/", "/index.html"):
                path = os.path.join(STATIC_DIR, "index.html")
                if os.path.exists(path):
                    with open(path, "rb") as handle:
                        return self._send_html(handle.read())
                return self._send_html(b"<h1>index.html missing</h1>")
            if route == "/api/config":
                return self._send(200, config_to_dict(app.config))
            if route == "/api/115/status":
                return self._send(200, app.check_115())
            if route == "/api/115/apps":
                return self._send(200, app.login_115_apps())
            if route.startswith("/api/115/qrcode/status/"):
                sid = route.rsplit("/", 1)[-1]
                return self._send(200, app.login_115_status(sid))
            if route == "/api/rules":
                return self._send(200, app.rules())
            if route == "/api/tmdb/search":
                query = parse_qs(parsed.query)
                return self._send(200, app.search_tmdb(
                    (query.get("q") or [""])[0].strip(),
                    (query.get("year") or [""])[0].strip(),
                    (query.get("type") or [""])[0].strip(),
                    (query.get("page") or ["1"])[0],
                ))
            if route == "/api/tmdb/image":
                query = parse_qs(parsed.query)
                poster = (query.get("path") or [""])[0]
                # fixed CDN host + strict path whitelist prevents SSRF
                if not re.fullmatch(r"/[A-Za-z0-9_./-]+", poster) or ".." in poster:
                    return self._send(400, {"error": "invalid poster path"})
                try:
                    url = "https://image.tmdb.org/t/p/w185" + poster
                    request = urllib.request.Request(
                        url, headers={"User-Agent": "Mozilla/5.0"}
                    )
                    with app.tmdb_opener().open(request, timeout=10) as response:
                        image = response.read()
                    return self._send_binary(image, "image/jpeg")
                except Exception:
                    return self._send(404, {"error": "poster unavailable"})
            if route == "/api/stats":
                return self._send(200, app.store.stats())
            if route == "/api/sync/history":
                query = parse_qs(parsed.query)
                items, total = app.store.list_syncs(
                    limit=int((query.get("limit") or ["100"])[0]),
                    offset=int((query.get("offset") or ["0"])[0]),
                )
                return self._send(200, {"total": total, "items": items})
            if route.startswith("/api/sync/check/"):
                check_id = route.rsplit("/", 1)[-1]
                job = app.check_job(check_id)
                return self._send(200, job) if job else self._send(404, {"error": "not found"})
            if route == "/api/logs":
                query = parse_qs(parsed.query)
                return self._send(200, app.recent_logs(
                    level=(query.get("level") or [""])[0].strip(),
                    keyword=(query.get("keyword") or [""])[0].strip(),
                    limit=int((query.get("limit") or ["200"])[0]),
                    offset=int((query.get("offset") or ["0"])[0]),
                ))
            if route == "/api/logs/download":
                return self._send_log_file(app.log_path)
            if route == "/api/jobs":
                return self._send(200, app.recent_jobs())
            if route.startswith("/api/organize/"):
                job_id = route.rsplit("/", 1)[-1]
                job = app.job(job_id)
                return self._send(200, job) if job else self._send(404, {"error": "not found"})
            if route == "/api/categories":
                return self._send(200, {"items": app.store.categories()})
            if route == "/api/records":
                query = parse_qs(parsed.query)
                records, total = app.store.list(
                    status=(query.get("status") or [None])[0],
                    keyword=(query.get("keyword") or [""])[0],
                    limit=int((query.get("limit") or ["100"])[0]),
                    offset=int((query.get("offset") or ["0"])[0]),
                    media_type=(query.get("type") or [None])[0],
                    category_name=(query.get("category") or [None])[0],
                )
                return self._send(200, {
                    "total": total,
                    "items": [_record_view(r) for r in records],
                })
            if route.startswith("/api/records/") and route.endswith("/events"):
                rid = int(route.split("/")[3])
                return self._send(200, app.store.events(rid))
            if route.startswith("/api/records/"):
                rid = int(route.split("/")[3])
                rec = app.store.get(rid)
                return self._send(200, _record_view(rec)) if rec else self._send(404, {"error": "not found"})
            self._send(404, {"error": "unknown endpoint"})

        def do_POST(self) -> None:
            route = urlparse(self.path).path
            if not self._authorized(route):
                return self._unauthorized()
            body = self._body()
            auth = self._auth()
            if route == "/api/auth/login":
                if not auth:
                    return self._send(500, {"error": "认证模块未初始化"})
                client = self._client_ip()
                locked, remain = auth.failures_for(client)
                if locked:
                    return self._send(429, {"error": "尝试次数过多，请 %d 秒后重试" % remain})
                username = str(body.get("username") or "").strip()
                if not auth.verify(username, str(body.get("password") or "")):
                    auth.record_failure(client)
                    return self._send(401, {"error": "账号或密码错误"})
                auth.clear_failures(client)
                token = auth.create_session(username)
                app._logger().info("控制台登录成功：用户=%s，来源=%s", auth.username, client)
                return self._send(200, {
                    "ok": True, "username": auth.username,
                    "authenticated": True,
                }, extra_headers={"Set-Cookie": self._cookie_header(token)})
            if route == "/api/auth/logout":
                if auth:
                    auth.invalidate(self._cookie(SESSION_COOKIE))
                return self._send(200, {"ok": True}, extra_headers={
                    "Set-Cookie": self._cookie_header(""),
                })
            if route == "/api/auth/username":
                new_name = str(body.get("new_username") or "").strip()
                if not 1 <= len(new_name) <= 64:
                    return self._send(400, {"error": "账号不能为空且不超过 64 个字符"})
                if not auth or not auth.change_username(
                    str(body.get("password") or ""), new_name
                ):
                    return self._send(401, {"error": "当前密码错误"})
                app._logger().info("控制台管理员账号已修改为：%s", new_name)
                return self._send(200, {"ok": True, "username": new_name}, extra_headers={
                    "Set-Cookie": self._cookie_header(""),
                })
            if route == "/api/auth/password":
                new = str(body.get("new_password") or "")
                if len(new) < 8:
                    return self._send(400, {"error": "新密码至少 8 位"})
                if not auth or not auth.change_password(
                    str(body.get("old_password") or ""), new
                ):
                    return self._send(401, {"error": "当前密码错误"})
                app._logger().info("控制台管理员密码已修改")
                return self._send(200, {"ok": True}, extra_headers={
                    "Set-Cookie": self._cookie_header(""),
                })
            if route == "/api/config":
                try:
                    return self._send(200, {"ok": True, "config": app.save_config(body)})
                except ValueError as exc:
                    return self._send(400, {"error": str(exc)})
            if route == "/api/115/qrcode":
                return self._send(200, app.login_115_qrcode(str(body.get("app") or "")))
            if route.startswith("/api/115/qrcode/confirm/"):
                sid = route.rsplit("/", 1)[-1]
                return self._send(200, app.login_115_confirm(sid))
            if route == "/api/115/cookie":
                return self._send(200, app.set_115_cookie(str(body.get("cookie") or "")))
            if route == "/api/rules":
                # merge rule text into current config and persist
                current = config_to_dict(app.config)
                if "category_yaml" in body:
                    current["category_yaml"] = str(body.get("category_yaml") or "")
                if "tidy_yaml" in body:
                    current["tidy_yaml"] = str(body.get("tidy_yaml") or "")
                try:
                    saved = app.save_config(current)
                except ValueError as exc:
                    return self._send(400, {"error": str(exc)})
                app._logger().info(
                    "规则已保存：category=%s 字符，tidy=%s 字符",
                    len(str(saved.get("category_yaml") or "")),
                    len(str(saved.get("tidy_yaml") or "")),
                )
                return self._send(200, {"ok": True, "rules": {
                    "category_yaml": saved.get("category_yaml", ""),
                    "tidy_yaml": saved.get("tidy_yaml", ""),
                }})
            if route == "/api/tmdb/check":
                return self._send(200, app.check_tmdb())
            if route == "/api/proxy/check":
                return self._send(200, app.check_proxy())
            if route == "/api/emby/proxy/check":
                return self._send(200, app.check_emby_proxy(body))
            if route == "/api/notify/test":
                return self._send(200, app.send_test_notification(body))
            if route == "/api/emby/webhook":
                query = parse_qs(urlparse(self.path).query)
                token = (query.get("token") or [""])[0]
                source_ip = self.client_address[0] if self.client_address else ""
                result = app.handle_emby_webhook(token, body, source_ip=source_ip)
                return self._send(200 if result.get("ok") else 401, result)
            if route == "/api/container/restart":
                result = container.restart_container(app._logger())
                return self._send(200 if result.get("ok") else 400, result)
            if route == "/api/organize":
                apply = bool(body.get("apply"))
                if apply:
                    error = app.require_115_login()
                    if error:
                        return self._send(403, {"error": error, "login_required": True})
                json_path = str(body.get("json_path") or "")
                raw_links = body.get("links") or []
                if isinstance(raw_links, str):
                    raw_links = re.split(r"[\r\n]+", raw_links)
                links, ignored = extract_share_inputs(raw_links) if isinstance(raw_links, list) else ([], [])
                force = bool(body.get("force", False))
                password = str(body.get("password") or "")
                if not links and not json_path:
                    return self._send(400, {"error": "请填写分享链接或文件清单 JSON 路径"})
                return self._send(200, {
                    "job_id": app.start_job(
                        apply, json_path, links, force, password, ignored=ignored
                    )
                })
            if route == "/api/sync/history/check-all":
                return self._send(200, {
                    "check_id": app.start_check_all(bool(body.get("only_unchecked")))
                })
            if route == "/api/sync/history/batch-delete":
                ids = body.get("ids") or []
                if not isinstance(ids, list) or not ids:
                    return self._send(400, {"error": "ids 不能为空"})
                return self._send(200, app.delete_syncs(ids))
            if route.startswith("/api/sync/history/") and route.endswith("/check"):
                sid = int(route.rsplit("/", 2)[-2])
                return self._send(200, app.check_sync(sid))
            if route.startswith("/api/sync/history/"):
                sid = int(route.rsplit("/", 1)[-1])
                return self._send(200, app.delete_syncs([sid]))
            if route == "/api/records/batch-delete":
                ids = body.get("ids") or []
                if not isinstance(ids, list) or not ids:
                    return self._send(400, {"error": "ids 不能为空"})
                cleaned = []
                for value in ids:
                    try:
                        cleaned.append(int(value))
                    except (TypeError, ValueError):
                        continue
                if not cleaned:
                    return self._send(400, {"error": "ids 无效"})
                deleted = app.store.delete_records(cleaned)
                app._logger().info("删除整理记录：请求 %s 条，实际删除 %s 条", len(cleaned), deleted)
                return self._send(200, {"ok": True, "deleted": deleted})
            if route == "/api/records/batch-correct":
                error = app.require_115_login()
                if error:
                    return self._send(403, {"error": error, "login_required": True})
                ids = body.get("ids") or []
                if not isinstance(ids, list) or not ids:
                    return self._send(400, {"error": "ids 不能为空"})
                result = app.batch_correct(ids, body)
                result["reorganized"] = app.reorganize_records(
                    ids, share_override=str(body.get("share_url") or "")
                )
                return self._send(200, result)
            if route == "/api/records/batch-regenerate":
                error = app.require_115_login()
                if error:
                    return self._send(403, {"error": error, "login_required": True})
                all_records = bool(body.get("all"))
                if all_records:
                    records, _ = app.store.list(limit=100000, offset=0)
                    ids = [rec.id for rec in records if rec.id is not None]
                else:
                    raw_ids = body.get("ids") or []
                    if not isinstance(raw_ids, list) or not raw_ids:
                        return self._send(400, {"error": "ids 不能为空，或传 all=true"})
                    ids = []
                    for value in raw_ids:
                        try:
                            ids.append(int(value))
                        except (TypeError, ValueError):
                            continue
                if not ids:
                    return self._send(200, {
                        "ok": True, "total": 0, "success": 0, "failed": 0,
                        "old_removed": 0, "dirs_removed": 0, "results": [],
                    })
                app._logger().info("批量重生成历史记录：共 %s 条", len(ids))
                results = app.reorganize_records(
                    ids, cleanup_old=True,
                    share_override=str(body.get("share_url") or ""),
                )
                failed = [r for r in results if r.get("error")]
                old_removed = sum(1 for r in results if r.get("old_strm_removed"))
                dirs_removed = sum(int(r.get("dirs_removed") or 0) for r in results)
                app._logger().info(
                    "批量重生成完成：成功 %s 条，失败 %s 条，旧 strm 清理 %s，空目录 %s",
                    len(results) - len(failed), len(failed), old_removed, dirs_removed,
                )
                return self._send(200, {
                    "ok": not failed,
                    "total": len(results),
                    "success": len(results) - len(failed),
                    "failed": len(failed),
                    "old_removed": old_removed,
                    "dirs_removed": dirs_removed,
                    "results": results,
                })
            if route.startswith("/api/records/") and route.endswith("/correct"):
                error = app.require_115_login()
                if error:
                    return self._send(403, {"error": error, "login_required": True})
                rid = int(route.split("/")[3])
                rec = app.store.correct(
                    rid,
                    tmdb_id=body.get("tmdb_id"),
                    media_type=body.get("media_type"),
                    season_number=body.get("season_number"),
                    episode_number=body.get("episode_number"),
                    category_name=body.get("category_name"),
                    new_name=body.get("new_name"),
                    new_dir=body.get("new_dir"),
                    status=body.get("status"),
                    reason=str(body.get("reason") or ""),
                )
                if not rec:
                    return self._send(404, {"error": "not found"})
                app._logger().info(
                    "记录 #%s 已纠正：TMDB=%s，类型=%s，原因=%s",
                    rid, body.get("tmdb_id") or rec.tmdb_id,
                    body.get("media_type") or rec.media_type,
                    str(body.get("reason") or "")[:120],
                )
                app.reorganize_records(
                    [rid], share_override=str(body.get("share_url") or "")
                )
                fresh = app.store.get(rid) or rec
                return self._send(200, fresh.__dict__)
            if route.startswith("/api/records/") and route.endswith("/delete"):
                rid = int(route.split("/")[3])
                deleted = app.store.delete_records([rid])
                app._logger().info("删除整理记录 #%s：%s", rid, "成功" if deleted else "未找到")
                return self._send(200, {"ok": bool(deleted), "deleted": deleted})
            self._send(404, {"error": "unknown endpoint"})

        def log_message(self, fmt: str, *args: Any) -> None:
            pass

    return Handler


def serve(store: RecordStore, config: AppConfig, host: str = "0.0.0.0", port: int = 9120) -> None:
    app = WebApp(store, config)
    if app.auth.initial_password:
        notice = (
            "管理员账号已初始化：用户名=%s，初始密码=%s。"
            "请登录后立即在顶栏修改密码。" % (app.auth.username, app.auth.initial_password)
        )
        app._logger().warning(notice)
        print(notice, flush=True)
    server = ThreadingHTTPServer((host, port), make_handler(app))
    app._logger().info("Web 控制台已监听 %s:%s", host, port)
    print("115share Organizer console listening on http://%s:%d" % (host, port))

    # Inbound Telegram: share links from the configured admin chat can start
    # organize jobs. The loop re-reads config every round, so enabling it in
    # the web console takes effect without a restart.
    from .tg_poller import start_poller
    start_poller(app)

    # Optional pure-port Emby reverse proxies.
    # Use the DB-backed config so settings saved in the web console take effect
    # after a restart; the YAML file is only the initial fallback.
    # Each entry listens on its own port and forwards to its own Emby upstream.
    proxy_entries = app.config.emby_proxies or [app.config.emby_proxy]
    if any(entry.enabled for entry in proxy_entries):
        from .emby_proxy import start_proxy
    for proxy_cfg in proxy_entries:
        if not proxy_cfg.enabled:
            continue
        label = proxy_cfg.name or ("端口 %s" % proxy_cfg.port)
        try:
            # Playback replacement resolves the strm's /d/ pickcode to a 115
            # CDN URL and 302s the player, so Emby never fetches the (often
            # unreachable) address written inside the strm file.
            resolver = None
            if getattr(proxy_cfg, "replace_playback", True):
                upstream = proxy_cfg.upstream
                resolver = lambda item, source, api_key, ua, up=upstream: \
                    app.resolve_emby_stream(up, item, source, api_key, ua)
            _, proxy_thread = start_proxy(
                proxy_cfg.upstream, host, proxy_cfg.port, app._logger(),
                stream_resolver=resolver,
            )
            app._logger().info(
                "Emby 反代[%s] 已监听 %s:%s -> %s（播放换链=%s，来源：数据库配置）",
                label, host, proxy_cfg.port, proxy_cfg.upstream,
                "启用" if resolver else "关闭",
            )
            print("Emby reverse proxy [%s] listening on http://%s:%d -> %s"
                  % (label, host, proxy_cfg.port, proxy_cfg.upstream), flush=True)
        except Exception as exc:
            app._logger().error("Emby 反代[%s] 启动失败：%s", label, exc)

    server.serve_forever()

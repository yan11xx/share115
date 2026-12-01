"""Configuration loading with defaults."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

from .yaml_lite import load


@dataclass
class ShareConfig:
    code: str = ""
    password: str = ""
    # Local directory where strm files are written
    local_path: str = "./strm"
    video_suffix: list[str] = field(default_factory=lambda: ["mp4", "mkv", "ts", "avi", "iso"])
    image_suffix: list[str] = field(default_factory=lambda: ["jpg", "png", "webp"])
    data_suffix: list[str] = field(default_factory=lambda: ["srt", "ass", "ssa", "nfo", "lrc"])
    min_video_size_mb: int = 0
    api_interval: float = 1.0
    strm_base_url: str = ""
    # 302 检测专用地址（可选）：为空时用 strm_base_url。服务器与客户端网络
    # 不通时（如生成地址给局域网设备用、服务端访问不到），单独填一个服务端
    strm_check_base_url: str = ""
    # /s = 分享直连（默认）：/s/<分享码>_<提取码>_<文件ID>.<ext>?/<name>，免登录、无需 pick_code
    # /d = 账号直连：/d/<pickcode>.<ext>?/<name>，需 115 登录态推算 pick_code
    strm_route: str = "/s"
    keep_suffix: bool = True
    # 115 登录 Cookie：仅 /d 账号直连必需；/s 分享直连无需登录
    cookie: str = ""


@dataclass
class ProxyConfig:
    """Outbound HTTP proxy used ONLY for TMDB requests.

    115 share/pickcode resolution and playback always connect directly; the
    proxy here must never leak into those code paths. Empty values mean direct
    connection. Values here take precedence over process environment variables.
    """
    enabled: bool = False
    http_proxy: str = ""
    https_proxy: str = ""
    no_proxy: str = "localhost,127.0.0.1"


@dataclass
class EmbyProxyConfig:
    """Pure HTTP reverse proxy for Emby."""
    name: str = ""
    enabled: bool = False
    port: int = 9121
    upstream: str = ""
    # Intercept /videos/<id>/stream requests, resolve the strm's /d/ pickcode
    # (or /s/ share link) to a 115 CDN URL and 302 the player there directly.
    # Default on: old configs without this field gain the behaviour.
    replace_playback: bool = True
    # Used only for fetching posters/backdrops for Emby photo notifications.
    # One key per Emby, because different Emby servers may require different keys.
    api_key: str = ""


# Emby webhook event keys exposed in the web console. Defaults keep every
# requested notification on; existing configs without this field stay intact.
EMBY_EVENT_KEYS: tuple[str, ...] = (
    "play_start", "play_stop", "ingest", "delete", "auth_ok", "auth_fail",
)
DEFAULT_EMBY_EVENTS: list[str] = list(EMBY_EVENT_KEYS)


@dataclass
class NotifyConfig:
    """Telegram bot notification settings."""
    tg_bot_status: bool = False
    tg_bot_token: str = ""
    tg_bot_chat_id: str = ""
    # Allow share links sent by the configured chat id to start organize jobs
    tg_bot_control: bool = False
    # Emby webhook -> Telegram notification (the webhook URL is protected by token)
    emby_notify_status: bool = False
    emby_webhook_token: str = ""
    # Which Emby events are forwarded to Telegram, and the ingest grouping window.
    emby_events: list[str] = field(default_factory=lambda: list(DEFAULT_EMBY_EVENTS))
    emby_ingest_window: int = 10


@dataclass
class RecognizeConfig:
    # tmdb (default) | moviepilot | none (filename only, for offline tests)
    mode: str = "tmdb"
    tmdb_api_domain: str = "https://api.themoviedb.org"
    tmdb_img_domain: str = "https://image.tmdb.org"
    # v3 API key or v4 read access token; bearer takes precedence when both are set
    tmdb_api_key: str = ""
    tmdb_bearer_token: str = ""
    tmdb_language: str = "zh-CN"
    # true: TMDB has no match -> unrecognized, no strm is generated
    tmdb_require: bool = True
    tmdb_cache_path: str = "./data/tmdb_cache.json"
    tmdb_timeout: int = 10
    tmdb_retries: int = 2
    moviepilot_url: str = ""
    moviepilot_token: str = ""
    # 原文本=>替换后文本, one per line, supports "tmdb=1234"
    words_replace: list[str] = field(default_factory=list)
    use_llm_fallback: bool = False


@dataclass
class AppConfig:
    db_path: str = "./data/share_organizer.db"
    share: ShareConfig = field(default_factory=ShareConfig)
    recognize: RecognizeConfig = field(default_factory=RecognizeConfig)
    movie_dir_rule: str = "{title}-{year}-[tmdb={tmdb_id}]"
    movie_file_rule: str = (
        "{title}.{year}<.{resolution}><.{videoCodec.replace(' ', '.')}><.{videoFormat}>"
        "<.{audioCodec.replace(' ', '.')}><.{effect.replace(' ', '.')}><.{releaseGroup}>"
    )
    tv_dir_rule: str = "{title} ({year})"
    tv_season_rule: str = "Season {season_num:02d}"
    tv_file_rule: str = (
        "{title}.{year}.{season_episode}<.{resolution}><.{videoCodec.replace(' ', '.')}>"
        "<.{videoFormat}><.{audioCodec.replace(' ', '.')}><.{effect.replace(' ', '.')}><.{releaseGroup}>"
    )
    category_file: str = "./config/category.yaml"
    tidy_file: str = "./config/tidy.yaml"
    # rule contents edited in the web page take precedence over the files above
    category_yaml: str = ""
    tidy_yaml: str = ""
    proxy: ProxyConfig = field(default_factory=ProxyConfig)
    notify: NotifyConfig = field(default_factory=NotifyConfig)
    emby_proxy: EmbyProxyConfig = field(default_factory=EmbyProxyConfig)
    # Multiple independent port -> upstream Emby reverse proxies.
    # emby_proxy always mirrors the first entry for backward compatibility.
    emby_proxies: list[EmbyProxyConfig] = field(default_factory=list)
    # if false, no file is written
    dry_run: bool = True


def _as_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(v) for v in value]
    if value in (None, ""):
        return []
    return [x.strip() for x in str(value).replace(",", "\n").splitlines() if x.strip()]


def _as_suffix_list(value: Any, default: list[str]) -> list[str]:
    """Normalize suffixes; an explicitly empty list disables that group."""
    if value is None:
        return list(default)
    return [
        item.lstrip(".").lower()
        for item in _as_list(value)
        if item.lstrip(".").strip()
    ]


def config_from_dict(raw: dict[str, Any] | None = None) -> AppConfig:
    """Build an AppConfig from a plain dict (used by the web settings form)."""
    raw = raw or {}
    cfg = AppConfig()
    cfg.db_path = str(raw.get("db_path", cfg.db_path))
    cfg.dry_run = bool(raw.get("dry_run", True))

    share = raw.get("share") or {}
    s = ShareConfig()
    s.code = str(share.get("code", s.code))
    s.password = str(share.get("password", s.password))
    s.local_path = str(share.get("local_path", s.local_path))
    s.video_suffix = _as_suffix_list(share.get("video_suffix"), s.video_suffix) or s.video_suffix
    s.image_suffix = _as_suffix_list(share.get("image_suffix"), s.image_suffix)
    s.data_suffix = _as_suffix_list(share.get("data_suffix"), s.data_suffix)
    s.min_video_size_mb = int(share.get("min_video_size_mb", 0))
    s.api_interval = float(share.get("api_interval", 1.0))
    s.strm_base_url = str(share.get("strm_base_url", s.strm_base_url)).rstrip("/")
    s.strm_check_base_url = str(
        share.get("strm_check_base_url", s.strm_check_base_url)
    ).strip().rstrip("/")
    s.strm_route = str(share.get("strm_route", s.strm_route))
    s.keep_suffix = bool(share.get("keep_suffix", True))
    s.cookie = str(share.get("cookie", s.cookie)).strip()
    cfg.share = s

    rec = raw.get("recognize") or {}
    r = RecognizeConfig()
    r.mode = str(rec.get("mode", r.mode))
    r.tmdb_api_domain = str(rec.get("tmdb_api_domain", r.tmdb_api_domain)).rstrip("/")
    r.tmdb_img_domain = str(rec.get("tmdb_img_domain", r.tmdb_img_domain)).rstrip("/")
    r.tmdb_api_key = str(rec.get("tmdb_api_key", ""))
    r.tmdb_bearer_token = str(rec.get("tmdb_bearer_token", ""))
    r.tmdb_language = str(rec.get("tmdb_language", r.tmdb_language))
    r.tmdb_require = bool(rec.get("tmdb_require", True))
    r.tmdb_cache_path = str(rec.get("tmdb_cache_path", r.tmdb_cache_path))
    r.tmdb_timeout = int(rec.get("tmdb_timeout", r.tmdb_timeout))
    r.tmdb_retries = int(rec.get("tmdb_retries", r.tmdb_retries))
    r.moviepilot_url = str(rec.get("moviepilot_url", ""))
    r.moviepilot_token = str(rec.get("moviepilot_token", ""))
    r.words_replace = [str(x) for x in (rec.get("words_replace") or [])]
    r.use_llm_fallback = bool(rec.get("use_llm_fallback", False))
    cfg.recognize = r

    proxy = raw.get("proxy") or {}
    p = ProxyConfig()
    p.enabled = bool(proxy.get("enabled", False))
    p.http_proxy = str(proxy.get("http_proxy", p.http_proxy))
    p.https_proxy = str(proxy.get("https_proxy", p.https_proxy))
    p.no_proxy = str(proxy.get("no_proxy", p.no_proxy))
    cfg.proxy = p

    notify = raw.get("notify") or {}
    n = NotifyConfig()
    n.tg_bot_status = bool(notify.get("tg_bot_status", False))
    n.tg_bot_token = str(notify.get("tg_bot_token", "")).strip()
    n.tg_bot_chat_id = str(notify.get("tg_bot_chat_id", "")).strip()
    n.tg_bot_control = bool(notify.get("tg_bot_control", False))
    n.emby_notify_status = bool(notify.get("emby_notify_status", False))
    n.emby_webhook_token = str(notify.get("emby_webhook_token", "")).strip()
    raw_events = notify.get("emby_events")
    if raw_events is None:
        # Old configs predate the per-event switch: keep every event enabled.
        n.emby_events = list(DEFAULT_EMBY_EVENTS)
    else:
        values = raw_events if isinstance(raw_events, list) else str(raw_events).split(",")
        filtered = [
            str(x) for x in values if str(x).strip() in EMBY_EVENT_KEYS
        ]
        # An explicitly empty list means "notify me about nothing"; only
        # malformed non-empty input falls back to the defaults.
        n.emby_events = filtered or (
            [] if not values else list(DEFAULT_EMBY_EVENTS)
        )
    try:
        n.emby_ingest_window = max(0, min(300, int(notify.get("emby_ingest_window", 10))))
    except (TypeError, ValueError):
        n.emby_ingest_window = 10
    cfg.notify = n

    # New: a list of independent proxies. Old single emby_proxy is migrated as
    # the first (and initially only) entry so existing deployments keep working.
    entries = raw.get("emby_proxies")
    proxies: list[EmbyProxyConfig] = []
    if isinstance(entries, list):
        for item in entries:
            if not isinstance(item, dict):
                continue
            e = EmbyProxyConfig()
            e.name = str(item.get("name", "")).strip()
            e.enabled = bool(item.get("enabled", e.enabled))
            e.port = int(item.get("port", e.port))
            e.upstream = str(item.get("upstream", e.upstream)).strip().rstrip("/")
            e.replace_playback = bool(item.get("replace_playback", e.replace_playback))
            e.api_key = str(item.get("api_key", "")).strip()
            proxies.append(e)
    if not proxies:
        ep = raw.get("emby_proxy") or {}
        e = EmbyProxyConfig()
        e.name = str(ep.get("name", "")).strip()
        e.enabled = bool(ep.get("enabled", e.enabled))
        e.port = int(ep.get("port", e.port))
        e.upstream = str(ep.get("upstream", e.upstream)).strip().rstrip("/")
        e.replace_playback = bool(ep.get("replace_playback", e.replace_playback))
        e.api_key = str(ep.get("api_key", "")).strip()
        proxies = [e]
    # 旧版「消息通知」页里的全局 API Key 迁到每条反代；单独填过的值优先。
    legacy_api_key = str(notify.get("emby_api_key", "")).strip()
    if legacy_api_key:
        for e in proxies:
            if not e.api_key:
                e.api_key = legacy_api_key
    cfg.emby_proxies = proxies
    cfg.emby_proxy = proxies[0]

    for key, attr in (
        ("movie_dir_rule", "movie_dir_rule"),
        ("movie_file_rule", "movie_file_rule"),
        ("tv_dir_rule", "tv_dir_rule"),
        ("tv_season_rule", "tv_season_rule"),
        ("tv_file_rule", "tv_file_rule"),
        ("category_file", "category_file"),
        ("tidy_file", "tidy_file"),
        ("category_yaml", "category_yaml"),
        ("tidy_yaml", "tidy_yaml"),
    ):
        if key in raw:
            setattr(cfg, attr, str(raw[key]))

    # Expand env placeholder such as ${HOME}/config/category.yaml
    for attr in ("db_path", "category_file", "tidy_file"):
        setattr(cfg, attr, os.path.expandvars(os.path.expanduser(getattr(cfg, attr))))
    cfg.recognize.tmdb_cache_path = os.path.expandvars(
        os.path.expanduser(cfg.recognize.tmdb_cache_path)
    )
    cfg.share.local_path = os.path.expandvars(os.path.expanduser(cfg.share.local_path))
    return cfg


def load_config(path: str) -> AppConfig:
    return config_from_dict(load(path) or {})


def config_to_dict(cfg: AppConfig) -> dict[str, Any]:
    """Serialize config for the web form (secrets included, shown as password inputs)."""
    return {
        "db_path": cfg.db_path,
        "dry_run": cfg.dry_run,
        "share": {
            "code": cfg.share.code,
            "password": cfg.share.password,
            "local_path": cfg.share.local_path,
            "video_suffix": cfg.share.video_suffix,
            "image_suffix": cfg.share.image_suffix,
            "data_suffix": cfg.share.data_suffix,
            "min_video_size_mb": cfg.share.min_video_size_mb,
            "api_interval": cfg.share.api_interval,
            "strm_base_url": cfg.share.strm_base_url,
            "strm_check_base_url": cfg.share.strm_check_base_url,
            "strm_route": cfg.share.strm_route,
            "keep_suffix": cfg.share.keep_suffix,
            "cookie": cfg.share.cookie,
        },
        "recognize": {
            "mode": cfg.recognize.mode,
            "tmdb_api_domain": cfg.recognize.tmdb_api_domain,
            "tmdb_img_domain": cfg.recognize.tmdb_img_domain,
            "tmdb_api_key": cfg.recognize.tmdb_api_key,
            "tmdb_bearer_token": cfg.recognize.tmdb_bearer_token,
            "tmdb_language": cfg.recognize.tmdb_language,
            "tmdb_require": cfg.recognize.tmdb_require,
            "tmdb_cache_path": cfg.recognize.tmdb_cache_path,
            "tmdb_timeout": cfg.recognize.tmdb_timeout,
            "tmdb_retries": cfg.recognize.tmdb_retries,
            "moviepilot_url": cfg.recognize.moviepilot_url,
            "moviepilot_token": cfg.recognize.moviepilot_token,
            "words_replace": cfg.recognize.words_replace,
            "use_llm_fallback": cfg.recognize.use_llm_fallback,
        },
        "proxy": {
            "enabled": cfg.proxy.enabled,
            "http_proxy": cfg.proxy.http_proxy,
            "https_proxy": cfg.proxy.https_proxy,
            "no_proxy": cfg.proxy.no_proxy,
        },
        "notify": {
            "tg_bot_status": cfg.notify.tg_bot_status,
            "tg_bot_token": cfg.notify.tg_bot_token,
            "tg_bot_chat_id": cfg.notify.tg_bot_chat_id,
            "tg_bot_control": cfg.notify.tg_bot_control,
            "emby_notify_status": cfg.notify.emby_notify_status,
            "emby_webhook_token": cfg.notify.emby_webhook_token,
            "emby_events": list(cfg.notify.emby_events),
            "emby_ingest_window": cfg.notify.emby_ingest_window,
        },
        "emby_proxy": {
            "name": cfg.emby_proxy.name,
            "enabled": cfg.emby_proxy.enabled,
            "port": cfg.emby_proxy.port,
            "upstream": cfg.emby_proxy.upstream,
            "api_key": cfg.emby_proxy.api_key,
        },
        "emby_proxies": [
            {
                "name": e.name,
                "enabled": e.enabled,
                "port": e.port,
                "upstream": e.upstream,
                "replace_playback": e.replace_playback,
                "api_key": e.api_key,
            }
            for e in (cfg.emby_proxies or [cfg.emby_proxy])
        ],
        "movie_dir_rule": cfg.movie_dir_rule,
        "movie_file_rule": cfg.movie_file_rule,
        "tv_dir_rule": cfg.tv_dir_rule,
        "tv_season_rule": cfg.tv_season_rule,
        "tv_file_rule": cfg.tv_file_rule,
        "category_file": cfg.category_file,
        "tidy_file": cfg.tidy_file,
        "category_yaml": cfg.category_yaml,
        "tidy_yaml": cfg.tidy_yaml,
    }

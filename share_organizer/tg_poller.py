"""Inbound Telegram messages: turn pasted 115 shares into organize jobs.

Outbound notifications live in ``notify.py``. This module is the read side:
a single daemon thread polls ``getUpdates`` and accepts share links only from
the configured admin chat id. It reuses the exact same parser and job runner
as the web console, so TG-triggered jobs are indistinguishable from jobs
started on the page.
"""
from __future__ import annotations

import json
import re
import threading
import time
import urllib.parse
import urllib.request
from typing import Any

from . import notify
from .share_source import extract_share_inputs

POLL_TIMEOUT = 10
_HELP = (
    "直接发 115 分享链接即可执行整理（可粘贴 115 App 整段文本）。\n"
    "/preview 链接 — 只预览不写文件\n"
    "/force 链接 — 强制重新同步（不跳过已生成记录）\n"
    "/start — 查看本说明\n"
    "仅响应已配置用户 ID 的私聊消息。"
)

_COMMAND_RE = re.compile(
    r"^\s*/(start|help|preview|force|run)(?:@[A-Za-z0-9_]+)?\s*(.*)$",
    re.IGNORECASE,
)
# Negative lookbehind keeps a URL's own "?password=" out of the global
# password: the share URL parser already handles that one per link.
_PASSWORD_RE = re.compile(
    r"(?:提取码|访问码|密码|(?<![?&])password)\s*[:：=]?\s*([A-Za-z0-9]{3,20})",
    re.IGNORECASE,
)
_LABELED_PASSWORD_RE = re.compile(
    r"(?:提取码|访问码|密码|(?<![?&])password)\s*[:：=]?\s*[A-Za-z0-9]{3,20}",
    re.IGNORECASE,
)


def parse_message(text: str) -> tuple[str, str, bool, str]:
    """Return ``(mode, body, force, password)`` for one incoming message.

    mode is ``help``, ``preview`` or ``run``. A command is only recognised on
    the first line so a link is free to contain slash characters in its query.
    """
    text = str(text or "")
    first, newline, rest = text.partition("\n")
    mode, body, force = "run", text, False
    match = _COMMAND_RE.match(first)
    if match:
        command = match.group(1).lower()
        if command in ("start", "help"):
            return "help", "", False, ""
        mode = "preview" if command == "preview" else "run"
        force = command == "force"
        body = match.group(2).strip()
        if newline:
            body = (body + "\n" + rest).strip()
    password_match = _PASSWORD_RE.search(text)
    password = password_match.group(1) if password_match else ""
    return mode, body, force, password


def fetch_updates(token: str, offset: int, proxy: Any) -> list[dict[str, Any]]:
    """One (long) getUpdates call using the same scoped proxy as notifications."""
    params = {
        "offset": offset,
        "timeout": POLL_TIMEOUT,
        "allowed_updates": '["message"]',
    }
    url = "%s/bot%s/getUpdates?%s" % (
        notify.API_BASE, token, urllib.parse.urlencode(params)
    )
    request = urllib.request.Request(
        url, headers={"User-Agent": "115share-organizer/1.0"}
    )
    with notify._opener(proxy).open(request, timeout=POLL_TIMEOUT + 10) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not payload.get("ok"):
        raise RuntimeError(str(payload.get("description") or "getUpdates failed"))
    return [x for x in (payload.get("result") or []) if isinstance(x, dict)]


def handle_update(app: Any, update: dict[str, Any]) -> bool:
    """Process one update. Returns True when a job was actually started."""
    message = update.get("message") or update.get("edited_message") or {}
    if not isinstance(message, dict):
        return False
    chat = message.get("chat") or {}
    # Private chats only; group messages are ignored so the bot never acts on
    # somebody else's link in a shared group.
    if str(chat.get("type") or "") != "private":
        return False
    cfg = app.config
    allowed = str(cfg.notify.tg_bot_chat_id or "").strip()
    if not allowed or str(chat.get("id") or "") != allowed:
        return False
    if not cfg.notify.tg_bot_control:
        return False

    text = str(message.get("text") or message.get("caption") or "")
    mode, body, force, password = parse_message(text)
    if mode == "help" or not body.strip():
        notify.send_message(cfg.notify, _HELP, proxy=cfg.proxy)
        return False

    # "abc123 提取码：1128" on one line must still yield the bare code;
    # strip the label first, but never touch a URL's own ?password= query.
    clean_body = _LABELED_PASSWORD_RE.sub(" ", body) if password else body
    links, ignored = extract_share_inputs(re.split(r"[\r\n]+", clean_body))
    if not links:
        notify.send_message(
            cfg.notify, "没识别到分享链接。\n" + _HELP, proxy=cfg.proxy
        )
        return False

    apply = mode != "preview"
    if apply:
        error = app.require_115_login()
        if error:
            notify.send_message(cfg.notify, "无法执行整理：" + error, proxy=cfg.proxy)
            return False

    job_id = app.start_job(
        apply=apply, links=links, force=force, password=password,
        ignored=ignored, source="tg",
    )
    label = "预览" if not apply else ("强制整理" if force else "整理")
    reply = "已创建%s任务 %s：%d 条分享" % (label, job_id, len(links))
    if ignored:
        reply += "；已忽略 %d 行非分享内容" % len(ignored)
    reply += "，完成后会在此推送结果。" if apply else "，可在控制台查看预览结果。"
    notify.send_message(cfg.notify, reply, proxy=cfg.proxy)
    return True


def poll_loop(app: Any, sleep_fn: Any = None) -> None:
    """Run forever; re-read config every round so page changes take effect."""
    sleep = sleep_fn or time.sleep
    offset = 0
    failures = 0
    while True:
        cfg = app.config
        notice = cfg.notify
        enabled = (
            getattr(notice, "tg_bot_status", False)
            and getattr(notice, "tg_bot_control", False)
            and bool(notice.tg_bot_token)
            and bool(notice.tg_bot_chat_id)
        )
        if not enabled:
            failures = 0
            sleep(2)
            continue
        try:
            updates = fetch_updates(notice.tg_bot_token, offset, cfg.proxy)
            for update in updates:
                uid = update.get("update_id")
                if isinstance(uid, int):
                    offset = max(offset, uid + 1)
                try:
                    handle_update(app, update)
                except Exception as exc:
                    app._logger().warning("TG 消息处理失败：%s", exc)
            failures = 0
        except Exception as exc:
            failures += 1
            app._logger().warning("TG getUpdates 失败（第 %d 次）：%s", failures, exc)
            sleep(min(30, 2 * failures))


def start_poller(app: Any) -> threading.Thread:
    """Start the daemon poller from serve(); never from WebApp.__init__."""
    thread = threading.Thread(
        target=poll_loop, args=(app,), name="tg-poller", daemon=True,
    )
    thread.start()
    return thread

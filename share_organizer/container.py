"""Restart the running share-organizer container from the web console.

Two strategies, automatically selected:

1. Docker Engine API over ``/var/run/docker.sock`` (when the socket is mounted).
2. Otherwise exit the server process shortly after the HTTP response is sent;
   Docker's ``restart: unless-stopped`` policy brings the container back.

Only used by ``POST /api/container/restart``; no third-party dependency.
"""
from __future__ import annotations

import http.client
import os
import re
import socket
import threading
from typing import Any, Callable

DOCKER_SOCKET = "/var/run/docker.sock"
_CONTAINER_ID_RE = re.compile(r"^[0-9a-f]{12}(?:[0-9a-f]{52})?$")


class _UnixHTTPConnection(http.client.HTTPConnection):
    """HTTPConnection speaking to a Unix domain socket instead of TCP."""

    def __init__(self, path: str, timeout: float = 5.0) -> None:
        super().__init__("localhost", timeout=timeout)
        self.unix_path = path

    def connect(self) -> None:  # noqa: D102 - stdlib hook
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self.unix_path)
        self.sock = sock


def _container_id() -> str:
    """Docker sets the container short ID as hostname by default."""
    return (os.environ.get("HOSTNAME") or socket.gethostname() or "").strip().lower()


def _docker_restart(sock_path: str = DOCKER_SOCKET) -> str | None:
    """Restart via Docker Engine API; return method name or None if unavailable."""
    cid = _container_id()
    if not os.path.exists(sock_path) or not _CONTAINER_ID_RE.match(cid):
        return None
    try:
        conn = _UnixHTTPConnection(sock_path, timeout=5.0)
        # t=2: give the in-flight HTTP response a moment to reach the browser.
        conn.request(
            "POST", "/containers/%s/restart?t=2" % cid,
            body=b"", headers={"Content-Length": "0"},
        )
        response = conn.getresponse()
        response.read()
        status = response.status
        conn.close()
        if 200 <= status < 300:
            return "docker-api"
    except Exception:
        return None
    return None


def restart_container(
    logger: Any = None,
    delay: float = 1.0,
    sock_path: str = DOCKER_SOCKET,
    exit_fn: Callable[[int], None] | None = None,
) -> dict[str, Any]:
    """Ask Docker to restart this container (or self-exit as fallback).

    The HTTP handler sends its JSON response before ``delay`` elapses, so the
    browser receives the acknowledgement even when the process is replaced.
    """
    via = _docker_restart(sock_path)
    if via:
        if logger:
            logger.info("容器重启指令已发送（%s）", via)
        return {
            "ok": True, "method": via,
            "message": "容器重启指令已发送，请稍候…",
        }

    # A plain Python process on the host must not be killed by this endpoint.
    if not os.path.exists("/.dockerenv"):
        return {
            "ok": False,
            "error": "未检测到容器环境或 docker.sock，请在宿主机执行 docker restart share-organizer",
        }

    if logger:
        logger.warning(
            "未挂载 docker.sock，将通过退出进程触发容器自动重启"
            "（需 restart: unless-stopped）"
        )

    def _exit_later() -> None:
        (exit_fn or os._exit)(0)

    timer = threading.Timer(delay, _exit_later)
    timer.daemon = True
    timer.start()
    return {
        "ok": True, "method": "process-exit",
        "message": "已提交重启请求，服务将短暂中断并自动恢复",
    }

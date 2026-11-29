"""Persistent application logging.

One logger per data directory writes to ``share-organizer.log`` with daily
rotation (14 backups) and mirrors to stdout so ``docker logs`` stays useful.
The log file lives next to the SQLite database, which is a mounted volume in
the Docker deployment and therefore survives container recreation.
"""
from __future__ import annotations

import logging
import os
from logging.handlers import TimedRotatingFileHandler

LOG_NAME = "share-organizer.log"
_FORMAT = logging.Formatter(
    "%(asctime)s %(levelname)s [%(name)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
_loggers: dict[str, logging.Logger] = {}


def log_path(data_dir: str) -> str:
    """Absolute path of the active log file for a data directory."""
    return os.path.join(os.path.realpath(data_dir or "."), LOG_NAME)


def logger_for(data_dir: str) -> logging.Logger:
    """Return a logger that writes into ``data_dir`` and to stdout."""
    key = os.path.realpath(data_dir or ".")
    existing = _loggers.get(key)
    if existing is not None:
        return existing
    logger = logging.getLogger("share115.%x" % (abs(hash(key)) & 0xFFFFFFFF))
    if not logger.handlers:
        os.makedirs(key, exist_ok=True)
        file_handler = TimedRotatingFileHandler(
            log_path(key), when="midnight", interval=1, backupCount=14, encoding="utf-8"
        )
        file_handler.setFormatter(_FORMAT)
        logger.addHandler(file_handler)
        stream = logging.StreamHandler()
        stream.setFormatter(_FORMAT)
        logger.addHandler(stream)
        logger.setLevel(logging.INFO)
        logger.propagate = False
    _loggers[key] = logger
    return logger


def close_logger(data_dir: str) -> None:
    """Close file handlers for a data directory (used by tests)."""
    key = os.path.realpath(data_dir or ".")
    logger = _loggers.pop(key, None)
    if logger is None:
        return
    for handler in list(logger.handlers):
        handler.close()
        logger.removeHandler(handler)


def read_logs(
    path: str, level: str = "", keyword: str = "", limit: int = 200, offset: int = 0
) -> dict[str, object]:
    """Read the newest matching lines from a log file."""
    lines: list[str] = []
    if path and os.path.isfile(path):
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                lines = [line.rstrip("\r\n") for line in handle]
        except OSError:
            lines = []
    if level:
        token = " %s " % level.upper()
        lines = [line for line in lines if token in line]
    if keyword:
        needle = keyword.lower()
        lines = [line for line in lines if needle in line.lower()]
    total = len(lines)
    if offset > 0:
        lines = lines[:-offset] if offset < len(lines) else []
    if limit > 0:
        lines = lines[-limit:]
    return {"total": total, "items": lines, "path": path}

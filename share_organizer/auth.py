"""Local administrator authentication for the web console.

The console holds a logged-in 115 account (Cookie) and TMDB credentials, so
every page and API must be protected by a local username/password.

Storage: the password is never saved in plain text. We store a PBKDF2-HMAC-SHA256
hash with a random salt in the same SQLite file as the rest of the settings.
Sessions are in-memory opaque tokens handed out as HttpOnly cookies; restarting
the service invalidates all sessions.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import threading
import time
from typing import Any

SETTINGS_KEY = "admin_auth"
SESSION_COOKIE = "so_session"
SESSION_TTL = 24 * 3600
MAX_FAILURES = 5
LOCK_SECONDS = 60
ITERATIONS = 180_000

SCHEMA = """
CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""

_PASSWORD_ALPHABET = "abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def generate_password(length: int = 16) -> str:
    return "".join(secrets.choice(_PASSWORD_ALPHABET) for _ in range(length))


def _digest(password: str, salt_hex: str) -> str:
    return hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), ITERATIONS
    ).hex()


def _new_record(username: str, password: str) -> dict[str, Any]:
    salt = secrets.token_hex(16)
    return {
        "username": username,
        "salt": salt,
        "password_hash": _digest(password, salt),
        "iterations": ITERATIONS,
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


class AuthManager:
    """Administrator accounts, sessions and login throttling."""

    def __init__(self, db_path: str):
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()
        self._lock = threading.RLock()
        self.sessions: dict[str, dict[str, Any]] = {}
        self.failures: dict[str, tuple[int, float]] = {}
        # Filled on first boot; serve() prints it once so the operator can log in.
        self.initial_password: str | None = None
        self._record = self._load()
        if self._record is None:
            self._record = self._bootstrap()

    def _load(self) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT value FROM app_settings WHERE key=?", (SETTINGS_KEY,)
        ).fetchone()
        if not row:
            return None
        try:
            data = json.loads(row["value"])
        except Exception:
            return None
        return data if isinstance(data, dict) and data.get("password_hash") else None

    def _bootstrap(self) -> dict[str, Any]:
        username = (os.environ.get("SHARE115_ADMIN_USER") or "admin").strip() or "admin"
        password = (os.environ.get("SHARE115_ADMIN_PASSWORD") or "").strip()
        if not password:
            password = generate_password()
            self.initial_password = password
        record = _new_record(username, password)
        self._save(record)
        return record

    def _save(self, record: dict[str, Any]) -> None:
        self.conn.execute(
            "INSERT INTO app_settings (key,value,updated_at) VALUES (?,?,datetime('now')) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (SETTINGS_KEY, json.dumps(record, ensure_ascii=False)),
        )
        self.conn.commit()

    @property
    def username(self) -> str:
        return str(self._record.get("username") or "admin")

    def is_configured(self) -> bool:
        return bool(self._record and self._record.get("password_hash"))

    def verify(self, username: str, password: str) -> bool:
        if not self._record:
            return False
        user_ok = hmac.compare_digest(str(username).strip(), self.username)
        digest = _digest(str(password), str(self._record.get("salt") or ""))
        hash_ok = hmac.compare_digest(digest, str(self._record.get("password_hash") or ""))
        return user_ok and hash_ok

    # -- login throttling -------------------------------------------------
    def failures_for(self, client: str) -> tuple[bool, int]:
        """Return (is_locked, seconds_remaining)."""
        with self._lock:
            count, until = self.failures.get(client, (0, 0.0))
            if until and time.time() >= until:
                self.failures.pop(client, None)
                return False, 0
            return (count >= MAX_FAILURES, max(0, int(until - time.time())))

    def record_failure(self, client: str) -> None:
        with self._lock:
            count, until = self.failures.get(client, (0, 0.0))
            if until and time.time() >= until:
                count = 0
            count += 1
            self.failures[client] = (count, time.time() + LOCK_SECONDS if count >= MAX_FAILURES else 0)

    def clear_failures(self, client: str) -> None:
        with self._lock:
            self.failures.pop(client, None)

    # -- sessions ---------------------------------------------------------
    def create_session(self, username: str | None = None) -> str:
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._prune()
            self.sessions[token] = {
                "username": username or self.username,
                "expires": time.time() + SESSION_TTL,
            }
        return token

    def session_user(self, token: str) -> str | None:
        if not token:
            return None
        with self._lock:
            entry = self.sessions.get(token)
            if not entry:
                return None
            if entry["expires"] <= time.time():
                self.sessions.pop(token, None)
                return None
            return str(entry.get("username") or self.username)

    def invalidate(self, token: str) -> None:
        with self._lock:
            self.sessions.pop(token, None)

    def invalidate_all(self) -> None:
        with self._lock:
            self.sessions.clear()

    def _prune(self) -> None:
        now = time.time()
        stale = [k for k, v in self.sessions.items() if v["expires"] <= now]
        for key in stale:
            self.sessions.pop(key, None)

    # -- account management ----------------------------------------------
    @staticmethod
    def _clean_username(value: Any) -> str:
        name = str(value or "").strip()
        return name if 1 <= len(name) <= 64 else ""

    def change_username(self, password: str, new_username: str) -> bool:
        """Change the login name after verifying the current password."""
        name = self._clean_username(new_username)
        if not name or not self.verify(self.username, password):
            return False
        record = dict(self._record)
        record["username"] = name
        self._record = record
        self._save(record)
        self.invalidate_all()
        return True

    def reset_username(self, new_username: str) -> bool:
        """Operator-initiated rename (CLI), does not require the old password."""
        name = self._clean_username(new_username)
        if not name:
            return False
        record = dict(self._record)
        record["username"] = name
        self._record = record
        self._save(record)
        self.invalidate_all()
        return True

    # -- password management ---------------------------------------------
    def change_password(self, old: str, new: str) -> bool:
        if not self.verify(self.username, old):
            return False
        self._record = _new_record(self.username, str(new))
        self._save(self._record)
        self.invalidate_all()
        return True

    def reset_password(self, new: str, username: str | None = None) -> None:
        """Operator-initiated reset (CLI), does not require the old password."""
        name = (username or self.username or "admin").strip() or "admin"
        self._record = _new_record(name, str(new))
        self._save(self._record)
        self.invalidate_all()

    def close(self) -> None:
        self.conn.close()

"""Web-editable settings persisted in the same SQLite database as records."""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from .config import AppConfig, config_from_dict, config_to_dict

SCHEMA = """
CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""

KEY = "app_config"


class ConfigStore:
    def __init__(self, path: str):
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def raw(self) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT value FROM app_settings WHERE key=?", (KEY,)).fetchone()
        if not row:
            return None
        try:
            data = json.loads(row["value"])
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def load_or(self, default: AppConfig) -> AppConfig:
        saved = self.raw()
        return config_from_dict(saved) if saved is not None else default

    def save(self, cfg: AppConfig) -> dict[str, Any]:
        payload = config_to_dict(cfg)
        self.conn.execute(
            "INSERT INTO app_settings (key,value,updated_at) VALUES (?,?,datetime('now')) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (KEY, json.dumps(payload, ensure_ascii=False, indent=2)),
        )
        self.conn.commit()
        return payload

    def close(self) -> None:
        self.conn.close()

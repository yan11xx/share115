"""SQLite persistence for organize records and correction events."""
from __future__ import annotations

import json
import sqlite3
import threading
from typing import Any

from .models import OrganizeRecord, STATUSES, STATUS_SUCCESS, STATUS_UNQUALIFIED

SCHEMA = """
CREATE TABLE IF NOT EXISTS organize_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    external_file_id TEXT NOT NULL,
    ingest_method TEXT NOT NULL DEFAULT 'share',
    status TEXT NOT NULL,
    original_name TEXT NOT NULL DEFAULT '',
    current_name TEXT NOT NULL DEFAULT '',
    new_name TEXT NOT NULL DEFAULT '',
    new_dir TEXT NOT NULL DEFAULT '',
    new_season_dir TEXT NOT NULL DEFAULT '',
    tmdb_id TEXT,
    media_type TEXT,
    season_number INTEGER,
    episode_number INTEGER,
    category_name TEXT,
    category_cid TEXT,
    target_cid TEXT,
    media_version_path TEXT,
    reason TEXT,
    washing_level INTEGER,
    washing_slot_id TEXT,
    source_snapshot TEXT NOT NULL DEFAULT '{}',
    result_snapshot TEXT NOT NULL DEFAULT '{}',
    strm_path TEXT,
    corrected INTEGER NOT NULL DEFAULT 0,
    processed_at TEXT,
    updated_at TEXT,
    UNIQUE (external_file_id, ingest_method)
);
CREATE INDEX IF NOT EXISTS idx_records_status ON organize_records(status, processed_at DESC);
CREATE INDEX IF NOT EXISTS idx_records_tmdb ON organize_records(tmdb_id, media_type);
CREATE INDEX IF NOT EXISTS idx_records_path ON organize_records(media_version_path);

CREATE TABLE IF NOT EXISTS record_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    record_id INTEGER NOT NULL REFERENCES organize_records(id) ON DELETE CASCADE,
    event_type TEXT NOT NULL,
    message TEXT NOT NULL DEFAULT '',
    before_snapshot TEXT NOT NULL DEFAULT '{}',
    after_snapshot TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_events_record ON record_events(record_id, created_at DESC);

CREATE TABLE IF NOT EXISTS share_sync_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    share_url TEXT NOT NULL DEFAULT '',
    folder_name TEXT NOT NULL DEFAULT '',
    apply INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'running',
    total INTEGER NOT NULL DEFAULT 0,
    success INTEGER NOT NULL DEFAULT 0,
    unrecognized INTEGER NOT NULL DEFAULT 0,
    unqualified INTEGER NOT NULL DEFAULT 0,
    failed INTEGER NOT NULL DEFAULT 0,
    strm_created INTEGER NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT '',
    job_id TEXT NOT NULL DEFAULT '',
    check_status TEXT NOT NULL DEFAULT '',
    check_at TEXT,
    check_note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_sync_created ON share_sync_history(id DESC);
"""

_COLUMNS = [
    "external_file_id", "ingest_method", "status", "original_name", "current_name",
    "new_name", "new_dir", "new_season_dir", "tmdb_id", "media_type",
    "season_number", "episode_number", "category_name", "category_cid", "target_cid",
    "media_version_path", "reason", "washing_level", "washing_slot_id",
    "source_snapshot", "result_snapshot", "strm_path", "corrected",
    "processed_at", "updated_at",
]


class RecordStore:
    def __init__(self, path: str):
        self.path = path
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self.conn.executescript(SCHEMA)
        # Lightweight migration: older DBs lack folder_name on share_sync_history.
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(share_sync_history)")}
        if "folder_name" not in cols:
            self.conn.execute(
                "ALTER TABLE share_sync_history ADD COLUMN folder_name TEXT NOT NULL DEFAULT ''"
            )
        # Older databases predate share-validity checks.
        if "check_status" not in cols:
            self.conn.execute(
                "ALTER TABLE share_sync_history ADD COLUMN check_status TEXT NOT NULL DEFAULT ''"
            )
            self.conn.execute(
                "ALTER TABLE share_sync_history ADD COLUMN check_at TEXT"
            )
            self.conn.execute(
                "ALTER TABLE share_sync_history ADD COLUMN check_note TEXT NOT NULL DEFAULT ''"
            )
        self.conn.commit()
        # HTTP handler threads and the background organizer thread share this
        # connection; serialize every public DB operation.
        for name in ("upsert", "add_event", "get", "list", "events", "stats", "correct",
                     "add_sync", "finish_sync", "list_syncs", "delete_sync",
                     "is_link_synced", "synced_file_ids", "delete_records",
                     "set_sync_check", "records_for_share", "mark_strm_removed",
                     "living_strm_records", "mark_washed_out",
                     "get_sync", "delete_syncs"):
            original = getattr(self, name)

            def wrapped(*args, _original=original, **kwargs):
                with self._lock:
                    return _original(*args, **kwargs)

            setattr(self, name, wrapped)

    def close(self) -> None:
        self.conn.close()

    def upsert(self, record: OrganizeRecord) -> int:
        existing = self.conn.execute(
            "SELECT id, source_snapshot, result_snapshot FROM organize_records "
            "WHERE external_file_id=? AND ingest_method=?",
            (record.external_file_id, record.ingest_method),
        ).fetchone()
        values: dict[str, Any] = {
            "external_file_id": record.external_file_id,
            "ingest_method": record.ingest_method,
            "status": record.status if record.status in STATUSES else "failed",
            "original_name": record.original_name,
            "current_name": record.current_name or record.original_name,
            "new_name": record.new_name,
            "new_dir": record.new_dir,
            "new_season_dir": record.new_season_dir,
            "tmdb_id": record.tmdb_id,
            "media_type": record.media_type,
            "season_number": record.season_number,
            "episode_number": record.episode_number,
            "category_name": record.category_name,
            "category_cid": record.category_cid,
            "target_cid": record.target_cid,
            "media_version_path": record.media_version_path,
            "reason": record.reason,
            "washing_level": record.washing_level,
            "washing_slot_id": record.washing_slot_id,
            "source_snapshot": json.dumps(record.source_snapshot, ensure_ascii=False),
            "result_snapshot": json.dumps(record.result_snapshot, ensure_ascii=False),
            "strm_path": record.strm_path,
            "corrected": int(record.corrected),
            "processed_at": record.processed_at,
            "updated_at": record.updated_at,
        }
        if existing:
            rid = existing["id"]
            sets = ",".join("%s=?" % col for col in _COLUMNS)
            self.conn.execute(
                "UPDATE organize_records SET %s WHERE id=?" % sets,
                [values[c] for c in _COLUMNS] + [rid],
            )
        else:
            cols = ",".join(_COLUMNS)
            marks = ",".join("?" for _ in _COLUMNS)
            cur = self.conn.execute(
                "INSERT INTO organize_records (%s) VALUES (%s)" % (cols, marks),
                [values[c] for c in _COLUMNS],
            )
            rid = cur.lastrowid
        self.conn.commit()
        self.add_event(rid, "upsert", "status=%s" % record.status)
        return int(rid)

    def add_event(
        self, record_id: int, event_type: str, message: str,
        before: dict[str, Any] | None = None, after: dict[str, Any] | None = None,
    ) -> None:
        self.conn.execute(
            "INSERT INTO record_events (record_id,event_type,message,before_snapshot,after_snapshot) "
            "VALUES (?,?,?,?,?)",
            (record_id, event_type, message,
             json.dumps(before or {}, ensure_ascii=False),
             json.dumps(after or {}, ensure_ascii=False)),
        )
        self.conn.commit()

    @staticmethod
    def _to_record(row: sqlite3.Row) -> OrganizeRecord:
        data = dict(row)
        data["source_snapshot"] = json.loads(data.get("source_snapshot") or "{}")
        data["result_snapshot"] = json.loads(data.get("result_snapshot") or "{}")
        data["corrected"] = bool(data.get("corrected"))
        data.pop("id", None)
        rec = OrganizeRecord(**{k: data[k] for k in OrganizeRecord.__dataclass_fields__ if k in data})
        rec.id = row["id"]
        return rec

    def get(self, record_id: int) -> OrganizeRecord | None:
        row = self.conn.execute("SELECT * FROM organize_records WHERE id=?", (record_id,)).fetchone()
        return self._to_record(row) if row else None

    def list(
        self,
        status: str | None = None,
        keyword: str = "",
        limit: int = 100,
        offset: int = 0,
        media_type: str | None = None,
        category_name: str | None = None,
    ) -> tuple[list[OrganizeRecord], int]:
        where, params = [], []
        if status:
            where.append("status=?")
            params.append(status)
        if media_type:
            where.append("LOWER(media_type)=LOWER(?)")
            params.append(media_type)
        if category_name:
            where.append("category_name=?")
            params.append(category_name)
        if keyword:
            where.append("(original_name LIKE ? OR current_name LIKE ? OR new_name LIKE ? OR tmdb_id LIKE ?)")
            params.extend(["%%%s%%" % keyword] * 4)
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        total = self.conn.execute(
            "SELECT COUNT(*) FROM organize_records" + clause, params
        ).fetchone()[0]
        rows = self.conn.execute(
            "SELECT * FROM organize_records" + clause + " ORDER BY processed_at DESC LIMIT ? OFFSET ?",
            params + [limit, offset],
        ).fetchall()
        return [self._to_record(r) for r in rows], total

    def events(self, record_id: int) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM record_events WHERE record_id=? ORDER BY created_at", (record_id,)
        ).fetchall()
        return [
            {
                "id": row["id"],
                "event_type": row["event_type"],
                "message": row["message"],
                "before": json.loads(row["before_snapshot"] or "{}"),
                "after": json.loads(row["after_snapshot"] or "{}"),
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    def stats(self) -> dict[str, int]:
        rows = self.conn.execute(
            "SELECT status, COUNT(*) AS n FROM organize_records GROUP BY status"
        ).fetchall()
        return {r["status"]: r["n"] for r in rows}

    def categories(self) -> list[str]:
        """Distinct non-empty category names, ordered for use in filter dropdowns."""
        rows = self.conn.execute(
            "SELECT DISTINCT category_name FROM organize_records "
            "WHERE category_name IS NOT NULL AND category_name <> '' "
            "ORDER BY category_name"
        ).fetchall()
        return [r["category_name"] for r in rows]

    def correct(
        self,
        record_id: int,
        *,
        tmdb_id: str | None = None,
        media_type: str | None = None,
        season_number: int | None = None,
        episode_number: int | None = None,
        category_name: str | None = None,
        new_name: str | None = None,
        new_dir: str | None = None,
        status: str | None = None,
        reason: str = "",
    ) -> OrganizeRecord | None:
        rec = self.get(record_id)
        if rec is None:
            return None
        before = {
            "tmdb_id": rec.tmdb_id, "media_type": rec.media_type,
            "season_number": rec.season_number, "episode_number": rec.episode_number,
            "category_name": rec.category_name, "new_name": rec.new_name,
            "new_dir": rec.new_dir, "status": rec.status,
        }
        for key, value in (
            ("tmdb_id", tmdb_id), ("media_type", media_type),
            ("season_number", season_number), ("episode_number", episode_number),
            ("category_name", category_name), ("new_name", new_name),
            ("new_dir", new_dir),
        ):
            if value is not None:
                setattr(rec, key, value)
        if status:
            rec.status = status
        rec.corrected = True
        rec.reason = reason or rec.reason
        from datetime import datetime
        rec.updated_at = datetime.now().isoformat(timespec="seconds")
        self.upsert(rec)
        self.add_event(
            record_id, "correct", reason or "人工纠正",
            before,
            {
                "tmdb_id": rec.tmdb_id, "media_type": rec.media_type,
                "season_number": rec.season_number, "episode_number": rec.episode_number,
                "category_name": rec.category_name, "new_name": rec.new_name,
                "new_dir": rec.new_dir, "status": rec.status,
            },
        )
        return rec

    # ---- share-link sync history ----

    def add_sync(
        self, share_url: str, apply: bool, job_id: str = "", folder_name: str = ""
    ) -> int:
        from datetime import datetime
        cur = self.conn.execute(
            "INSERT INTO share_sync_history "
            "(share_url, folder_name, apply, status, job_id, created_at) VALUES (?,?,?,?,?,?)",
            (share_url, folder_name or "", int(bool(apply)), "running", job_id,
             datetime.now().isoformat(timespec="seconds")),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def finish_sync(
        self, sync_id: int, status: str, report: dict[str, Any] | None = None,
        error: str = "", folder_name: str = "",
    ) -> None:
        from datetime import datetime
        report = report or {}
        sets = "status=?, total=?, success=?, unrecognized=?, unqualified=?, failed=?, strm_created=?, error=?, finished_at=?"
        params: list[Any] = [
            status, int(report.get("total") or 0), int(report.get("success") or 0),
            int(report.get("unrecognized") or 0), int(report.get("unqualified") or 0),
            int(report.get("failed") or 0), int(report.get("strm_created") or 0),
            error or "", datetime.now().isoformat(timespec="seconds"),
        ]
        if folder_name:
            sets += ", folder_name=?"
            params.append(folder_name)
        params.append(sync_id)
        self.conn.execute(
            "UPDATE share_sync_history SET " + sets + " WHERE id=?", params
        )
        self.conn.commit()

    def abandon_running_syncs(self, reason: str = "服务重启，任务已中断") -> int:
        """标记上次进程遗留的 running 同步记录为失败。

        整理任务线程随进程退出而消失，但数据库里的 ``running`` 状态不会自动
        更新，页面会一直显示“进行中”。服务启动时调用本方法清理这些僵尸记录。
        """
        from datetime import datetime
        cur = self.conn.execute(
            "UPDATE share_sync_history SET status='error', error=?, "
            "finished_at=? WHERE status='running'",
            (reason, datetime.now().isoformat(timespec="seconds")),
        )
        self.conn.commit()
        return int(cur.rowcount)

    def list_syncs(self, limit: int = 100, offset: int = 0) -> tuple[list[dict[str, Any]], int]:
        total = self.conn.execute(
            "SELECT COUNT(*) FROM share_sync_history"
        ).fetchone()[0]
        rows = self.conn.execute(
            "SELECT * FROM share_sync_history ORDER BY id DESC LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
        items = []
        for row in rows:
            data = dict(row)
            data["apply"] = bool(data.get("apply"))
            items.append(data)
        return items, total

    def delete_sync(self, sync_id: int) -> bool:
        cur = self.conn.execute(
            "DELETE FROM share_sync_history WHERE id=?", (sync_id,)
        )
        self.conn.commit()
        return cur.rowcount > 0

    def delete_syncs(self, sync_ids: list[int]) -> int:
        """Delete several history rows in one transaction."""
        cleaned = sorted({int(x) for x in sync_ids})
        if not cleaned:
            return 0
        marks = ",".join("?" for _ in cleaned)
        cur = self.conn.execute(
            "DELETE FROM share_sync_history WHERE id IN (%s)" % marks, cleaned
        )
        self.conn.commit()
        return int(cur.rowcount)

    def is_link_synced(self, share_url: str) -> bool:
        """True when this link has already produced strm in a real (apply) run.

        Preview runs and failed/unrecognized links are deliberately not counted:
        they never wrote strm, so re-running them is still useful.
        """
        if not share_url:
            return False
        row = self.conn.execute(
            "SELECT 1 FROM share_sync_history "
            "WHERE share_url=? AND apply=1 AND strm_created>0 LIMIT 1",
            (share_url,),
        ).fetchone()
        return row is not None

    def synced_file_ids(self) -> set[str]:
        """File IDs that actually produced a strm file (dry-run excluded)."""
        rows = self.conn.execute(
            "SELECT external_file_id, result_snapshot FROM organize_records "
            "WHERE status='success' AND strm_path IS NOT NULL AND strm_path<>''"
        ).fetchall()
        ids: set[str] = set()
        for row in rows:
            try:
                snapshot = json.loads(row["result_snapshot"] or "{}")
            except Exception:
                continue
            if snapshot.get("created"):
                ids.add(row["external_file_id"])
        return ids

    def living_strm_records(self) -> list[OrganizeRecord]:
        """历史记录里 strm 仍在、可用于跨批次洗版比较的成功记录。"""
        rows = self.conn.execute(
            "SELECT * FROM organize_records WHERE status=? "
            "AND strm_path IS NOT NULL AND strm_path<>''",
            (STATUS_SUCCESS,),
        ).fetchall()
        items: list[OrganizeRecord] = []
        for row in rows:
            try:
                snapshot = json.loads(row["result_snapshot"] or "{}")
            except Exception:
                continue
            if not snapshot.get("created"):
                continue
            if snapshot.get("strm_removed") or snapshot.get("washed_out"):
                continue
            items.append(self._to_record(row))
        return items

    def delete_records(self, ids: list[int]) -> int:
        """Delete records and their events. Never touches strm or share files."""
        cleaned = [int(x) for x in ids]
        if not cleaned:
            return 0
        marks = ",".join("?" for _ in cleaned)
        # SQLite foreign_keys is off by default, so cascade must be explicit.
        self.conn.execute(
            "DELETE FROM record_events WHERE record_id IN (%s)" % marks, cleaned
        )
        cur = self.conn.execute(
            "DELETE FROM organize_records WHERE id IN (%s)" % marks, cleaned
        )
        self.conn.commit()
        return int(cur.rowcount)

    # ---- share validity checks ----

    def get_sync(self, sync_id: int) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM share_sync_history WHERE id=?", (sync_id,)
        ).fetchone()
        if not row:
            return None
        data = dict(row)
        data["apply"] = bool(data.get("apply"))
        return data

    def set_sync_check(self, sync_id: int, status: str, note: str = "") -> None:
        from datetime import datetime
        self.conn.execute(
            "UPDATE share_sync_history SET check_status=?, check_at=?, check_note=? WHERE id=?",
            (status or "", datetime.now().isoformat(timespec="seconds"), note or "", sync_id),
        )
        self.conn.commit()

    def records_for_share(self, share_url: str) -> list[OrganizeRecord]:
        """All organize records produced from one share link."""
        if not share_url:
            return []
        try:
            rows = self.conn.execute(
                "SELECT * FROM organize_records "
                "WHERE json_extract(source_snapshot, '$.share_url')=?",
                (share_url,),
            ).fetchall()
        except sqlite3.OperationalError:
            # SQLite builds without JSON1: fall back to an exact JSON substring.
            needle = '"share_url":' + json.dumps(share_url, ensure_ascii=False)
            rows = self.conn.execute(
                "SELECT * FROM organize_records WHERE source_snapshot LIKE ?",
                ("%" + needle + "%",),
            ).fetchall()
        return [self._to_record(row) for row in rows]

    def mark_strm_removed(self, record_ids: list[int], reason: str = "") -> None:
        """Mark records whose strm file was deleted after the share expired."""
        from datetime import datetime
        message = reason or "分享已失效，strm 已删除"
        for rid in record_ids:
            rec = self.get(rid)
            if rec is None:
                continue
            snapshot = dict(rec.result_snapshot or {})
            snapshot["created"] = False
            snapshot["strm_removed"] = True
            rec.result_snapshot = snapshot
            rec.strm_path = ""
            rec.status = STATUS_UNQUALIFIED
            rec.reason = message
            rec.updated_at = datetime.now().isoformat(timespec="seconds")
            self.upsert(rec)
            self.add_event(rid, "share_expired", message)

    def mark_washed_out(
        self, record_ids: list[int], reason: str = "", by_file_id: str = "",
    ) -> None:
        """把旧版本记录标记为已被新版本洗掉（strm 文件由调用方删除）。

        被洗掉后不再参与后续洗版比较，也不再算作已生成 strm 的重复文件。
        """
        from datetime import datetime
        message = reason or "已被更高优先级版本洗掉"
        for rid in record_ids:
            rec = self.get(rid)
            if rec is None:
                continue
            snapshot = dict(rec.result_snapshot or {})
            snapshot["created"] = False
            snapshot["washed_out"] = True
            if by_file_id:
                snapshot["washed_out_by"] = by_file_id
            rec.result_snapshot = snapshot
            rec.strm_path = ""
            rec.status = STATUS_UNQUALIFIED
            rec.reason = message
            rec.updated_at = datetime.now().isoformat(timespec="seconds")
            self.upsert(rec)
            self.add_event(rid, "washed_out", message)

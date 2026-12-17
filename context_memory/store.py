"""SQLite + FTS5 storage layer for context-memory.

Single-file storage, fully offline. External-content FTS5 table mirrors
``entries`` so BM25 keyword search stays in sync via triggers. A semantic
(vector) index can be layered on top later without changing this schema.
"""

from __future__ import annotations

import functools
import json
import logging
import os
import sqlite3
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

logger = logging.getLogger("context-memory.store")

DEFAULT_DB_PATH = Path(
    os.environ.get(
        "CONTEXT_DB_PATH",
        Path.home() / ".local" / "share" / "context-memory" / "memory.db",
    )
)

SCHEMA_VERSION = 1


def _utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class Entry:
    id: int
    scope: str
    category: str
    title: str
    content: str
    tags: list[str] = field(default_factory=list)
    always_on: bool = False
    created_at: str = ""
    updated_at: str = ""
    status: str = "active"

    def summary(self) -> dict[str, Any]:
        """Compact dict for list views (no long content)."""
        return {
            "id": self.id,
            "scope": self.scope,
            "category": self.category,
            "title": self.title,
            "tags": self.tags,
            "always_on": self.always_on,
            "updated_at": self.updated_at,
            "status": self.status,
            "preview": self.content[:120] + ("…" if len(self.content) > 120 else ""),
        }

    def full(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "scope": self.scope,
            "category": self.category,
            "title": self.title,
            "content": self.content,
            "tags": self.tags,
            "always_on": self.always_on,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "status": self.status,
        }


def _row_to_entry(row: sqlite3.Row) -> Entry:
    return Entry(
        id=row["id"],
        scope=row["scope"],
        category=row["category"],
        title=row["title"],
        content=row["content"],
        tags=json.loads(row["tags_json"]) if row["tags_json"] else [],
        always_on=bool(row["always_on"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        status=row["status"],
    )


def _locked(method):
    """Serialize Store public methods across threads (RLock-guarded)."""

    @functools.wraps(method)
    def wrapper(self: "Store", *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)

    return wrapper


class Store:
    """All persistence operations. Public methods are wrapped with a lock:
    MCP servers dispatch sync tools on worker threads, so the shared SQLite
    connection must be serialized."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        self.db_path = Path(db_path) if db_path else DEFAULT_DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        # MCP servers may dispatch sync tools on worker threads; serialize all
        # access to the shared connection ourselves.
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            self.db_path, timeout=10.0, check_same_thread=False
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._migrate()

    # ------------------------------------------------------------------ setup

    def _migrate(self) -> None:
        c = self._conn
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS meta (
                key   TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS entries (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                scope      TEXT NOT NULL,             -- 'global' | project name
                category   TEXT NOT NULL,             -- e.g. 'environment', 'style'
                title      TEXT NOT NULL,
                content    TEXT NOT NULL,
                tags_json  TEXT NOT NULL DEFAULT '[]',
                always_on  INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                status     TEXT NOT NULL DEFAULT 'active'  -- 'active' | 'deleted'
            );
            CREATE UNIQUE INDEX IF NOT EXISTS idx_entries_identity
                ON entries(scope, category, title) WHERE status = 'active';
            CREATE INDEX IF NOT EXISTS idx_entries_scope
                ON entries(scope, status);
            CREATE INDEX IF NOT EXISTS idx_entries_alwayson
                ON entries(always_on) WHERE status = 'active' AND always_on = 1;

            CREATE VIRTUAL TABLE IF NOT EXISTS entries_fts USING fts5(
                title, content, tags,
                content='entries', content_rowid='id'
            );

            CREATE TRIGGER IF NOT EXISTS entries_ai AFTER INSERT ON entries BEGIN
                INSERT INTO entries_fts(rowid, title, content, tags)
                VALUES (new.id, new.title, new.content, new.tags_json);
            END;
            CREATE TRIGGER IF NOT EXISTS entries_au AFTER UPDATE ON entries BEGIN
                INSERT INTO entries_fts(entries_fts, rowid, title, content, tags)
                VALUES ('delete', old.id, old.title, old.content, old.tags_json);
                INSERT INTO entries_fts(rowid, title, content, tags)
                VALUES (new.id, new.title, new.content, new.tags_json);
            END;
            CREATE TRIGGER IF NOT EXISTS entries_ad AFTER DELETE ON entries BEGIN
                INSERT INTO entries_fts(entries_fts, rowid, title, content, tags)
                VALUES ('delete', old.id, old.title, old.content, old.tags_json);
            END;
            """
        )
        row = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        if row is None:
            c.execute(
                "INSERT INTO meta(key, value) VALUES ('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )
        elif int(row["value"]) < SCHEMA_VERSION:
            # Future migrations go here, gated by version.
            c.execute(
                "UPDATE meta SET value=? WHERE key='schema_version'",
                (str(SCHEMA_VERSION),),
            )
        c.commit()

    def close(self) -> None:
        self._conn.close()

    # ------------------------------------------------------------- mutations

    @_locked
    def upsert(
        self,
        *,
        scope: str,
        category: str,
        title: str,
        content: str,
        tags: list[str] | None = None,
        always_on: bool = False,
    ) -> tuple[Entry, bool]:
        """Create an entry, or update an existing active entry identified by
        (scope, category, title). Returns (entry, created)."""
        if not title.strip():
            raise ValueError("title must not be empty")
        if not content.strip():
            raise ValueError("content must not be empty")
        tags = [t.strip() for t in (tags or []) if t.strip()]
        now = _utcnow()
        c = self._conn

        existing = c.execute(
            "SELECT * FROM entries WHERE scope=? AND category=? AND title=? AND status='active'",
            (scope, category, title),
        ).fetchone()
        if existing:
            c.execute(
                """UPDATE entries SET content=?, tags_json=?, always_on=?, updated_at=?
                   WHERE id=?""",
                (content, json.dumps(tags), int(always_on), now, existing["id"]),
            )
            c.commit()
            return self.get(existing["id"]), False  # type: ignore[return-value]

        cur = c.execute(
            """INSERT INTO entries(scope, category, title, content, tags_json,
                                   always_on, created_at, updated_at, status)
               VALUES (?,?,?,?,?,?,?,?,'active')""",
            (scope, category, title, content, json.dumps(tags), int(always_on), now, now),
        )
        c.commit()
        return self.get(cur.lastrowid), True  # type: ignore[return-value]

    @_locked
    def update(self, entry_id: int, **fields: Any) -> Entry:
        """Patch editable fields: content, tags, always_on, category, scope, title."""
        allowed = {"content", "tags", "always_on", "category", "scope", "title"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"cannot update fields: {sorted(unknown)}")
        sets: list[str] = []
        params: list[Any] = []
        if "content" in fields:
            if not str(fields["content"]).strip():
                raise ValueError("content must not be empty")
            sets.append("content=?")
            params.append(str(fields["content"]))
        if "tags" in fields:
            tags = [t.strip() for t in (fields["tags"] or []) if t.strip()]
            sets.append("tags_json=?")
            params.append(json.dumps(tags))
        if "always_on" in fields:
            sets.append("always_on=?")
            params.append(int(bool(fields["always_on"])))
        for plain in ("category", "scope", "title"):
            if plain in fields:
                if not str(fields[plain]).strip():
                    raise ValueError(f"{plain} must not be empty")
                sets.append(f"{plain}=?")
                params.append(str(fields[plain]))
        if not sets:
            raise ValueError("nothing to update")
        sets.append("updated_at=?")
        params.append(_utcnow())
        params.append(entry_id)
        cur = self._conn.execute(
            f"UPDATE entries SET {', '.join(sets)} WHERE id=? AND status='active'",
            params,
        )
        self._conn.commit()
        if cur.rowcount == 0:
            raise KeyError(f"no active entry with id={entry_id}")
        return self.get(entry_id)  # type: ignore[return-value]

    @_locked
    def delete(self, entry_id: int, *, hard: bool = False) -> bool:
        """Soft-delete by default (keeps history row, hides from all queries)."""
        if hard:
            cur = self._conn.execute("DELETE FROM entries WHERE id=?", (entry_id,))
        else:
            cur = self._conn.execute(
                "UPDATE entries SET status='deleted', updated_at=? WHERE id=? AND status='active'",
                (_utcnow(), entry_id),
            )
        self._conn.commit()
        return cur.rowcount > 0

    # ------------------------------------------------------------ retrieval

    @_locked
    def get(self, entry_id: int) -> Entry | None:
        row = self._conn.execute(
            "SELECT * FROM entries WHERE id=? AND status='active'", (entry_id,)
        ).fetchone()
        return _row_to_entry(row) if row else None

    @_locked
    def get_core_profile(self) -> list[Entry]:
        rows = self._conn.execute(
            "SELECT * FROM entries WHERE status='active' AND always_on=1 ORDER BY scope, category, title"
        ).fetchall()
        return [_row_to_entry(r) for r in rows]

    @_locked
    def search(
        self,
        query: str,
        *,
        scope: str | None = None,
        category: str | None = None,
        limit: int = 10,
    ) -> list[Entry]:
        """FTS5 BM25 search. Query is an FTS5 expression; plain words are ANDed."""
        if not query.strip():
            return []
        sql = (
            "SELECT e.* FROM entries_fts f "
            "JOIN entries e ON e.id = f.rowid "
            "WHERE entries_fts MATCH ? AND e.status='active'"
        )
        params: list[Any] = [query.strip()]
        if scope:
            sql += " AND e.scope=?"
            params.append(scope)
        if category:
            sql += " AND e.category=?"
            params.append(category)
        sql += " ORDER BY bm25(entries_fts) LIMIT ?"
        params.append(max(1, min(int(limit), 50)))
        rows = self._conn.execute(sql, params).fetchall()
        return [_row_to_entry(r) for r in rows]

    @_locked
    def list_entries(
        self,
        *,
        scope: str | None = None,
        category: str | None = None,
        include_deleted: bool = False,
    ) -> list[Entry]:
        sql = "SELECT * FROM entries WHERE 1=1"
        params: list[Any] = []
        if not include_deleted:
            sql += " AND status='active'"
        if scope:
            sql += " AND scope=?"
            params.append(scope)
        if category:
            sql += " AND category=?"
            params.append(category)
        sql += " ORDER BY scope, category, title"
        return [_row_to_entry(r) for r in self._conn.execute(sql, params).fetchall()]

    # ------------------------------------------------------------- inspect

    @_locked
    def stats(self) -> dict[str, Any]:
        c = self._conn
        active = c.execute("SELECT COUNT(*) n FROM entries WHERE status='active'").fetchone()["n"]
        deleted = c.execute("SELECT COUNT(*) n FROM entries WHERE status='deleted'").fetchone()["n"]
        scopes = [
            r["scope"]
            for r in c.execute(
                "SELECT DISTINCT scope FROM entries WHERE status='active' ORDER BY scope"
            ).fetchall()
        ]
        return {
            "db_path": str(self.db_path),
            "active": active,
            "deleted": deleted,
            "scopes": scopes,
            "schema_version": SCHEMA_VERSION,
        }

    @_locked
    def raw_query(self, sql: str, params: tuple = ()) -> Iterator[sqlite3.Row]:
        """Escape hatch for debugging (read-only intent; caller's responsibility)."""
        yield from self._conn.execute(sql, params)

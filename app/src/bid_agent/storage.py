"""SQLite WAL persistent project store (adapted from ClaimLedger JobStore pattern)."""

from __future__ import annotations

import os
import sqlite3
import threading
from pathlib import Path
from typing import Optional

from .models import ProjectState, utc_now

DEFAULT_DB_PATH = Path(__file__).resolve().parents[2] / ".runtime" / "bid_agent.sqlite3"


class ProjectStore:
    SCHEMA_VERSION = 1

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = db_path or DEFAULT_DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS metadata (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS projects (
                    project_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    template_id TEXT NOT NULL,
                    current_stage TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    payload TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "INSERT INTO metadata(key, value) VALUES ('schema_version', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(self.SCHEMA_VERSION),),
            )

    def save(self, state: ProjectState) -> ProjectState:
        with self._lock, self._connect() as conn:
            state.updated_at = utc_now()
            state.version += 1
            conn.execute(
                """
                INSERT INTO projects(project_id, name, template_id, current_stage, version, payload, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(project_id) DO UPDATE SET
                    name = excluded.name,
                    template_id = excluded.template_id,
                    current_stage = excluded.current_stage,
                    version = excluded.version,
                    payload = excluded.payload,
                    updated_at = excluded.updated_at
                """,
                (
                    state.project_id,
                    state.name,
                    state.template_id,
                    state.current_stage.value,
                    state.version,
                    state.model_dump_json(),
                    state.updated_at,
                ),
            )
            return state

    def load(self, project_id: str) -> Optional[ProjectState]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT payload FROM projects WHERE project_id = ?", (project_id,)
            ).fetchone()
            if not row:
                return None
            return ProjectState.model_validate_json(row[0])

    def list_projects(self) -> list[dict]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT project_id, name, template_id, current_stage, version, updated_at "
                "FROM projects ORDER BY updated_at DESC"
            ).fetchall()
            return [
                {
                    "project_id": r[0],
                    "name": r[1],
                    "template_id": r[2],
                    "current_stage": r[3],
                    "version": r[4],
                    "updated_at": r[5],
                }
                for r in rows
            ]

    def delete(self, project_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM projects WHERE project_id = ?", (project_id,))
            return cur.rowcount > 0

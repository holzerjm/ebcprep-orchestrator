from __future__ import annotations

import hashlib
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator


# Match Google Doc / Sheet / Slides URLs and pull the canonical doc ID.
_DOC_ID_RE = re.compile(r"/(?:document|spreadsheets|presentation)/d/([a-zA-Z0-9_-]+)")


def normalize_doc_url(url: str) -> str:
    """Canonicalize a Google Doc/Sheet/Slides URL so dedup hashing is stable
    across query-string and trailing-path variations."""
    url = (url or "").strip()
    m = _DOC_ID_RE.search(url)
    if m:
        doc_id = m.group(1)
        if "/spreadsheets/" in url:
            return f"https://docs.google.com/spreadsheets/d/{doc_id}/edit"
        if "/presentation/" in url:
            return f"https://docs.google.com/presentation/d/{doc_id}/edit"
        return f"https://docs.google.com/document/d/{doc_id}/edit"
    return url


def compute_row_id(exec_name: str, doc_url: str) -> str:
    """Stable 16-char hash of (exec, doc URL). Same row → same id across runs."""
    norm_url = normalize_doc_url(doc_url)
    norm_name = (exec_name or "").strip().lower()
    return hashlib.sha256(f"{norm_name}|{norm_url}".encode()).hexdigest()[:16]


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


_SCHEMA = """
CREATE TABLE IF NOT EXISTS executives (
    name                  TEXT PRIMARY KEY,
    email                 TEXT,
    ea_email              TEXT,
    cos_email             TEXT,
    notebook_id           TEXT,
    notebook_title        TEXT,
    created_at            TEXT,
    shared_at             TEXT,
    last_seen_at          TEXT,
    mind_map_artifact_id  TEXT,
    mind_map_generated_at TEXT
);

CREATE TABLE IF NOT EXISTS meetings (
    row_id        TEXT PRIMARY KEY,
    exec_name     TEXT NOT NULL,
    company       TEXT,
    doc_url       TEXT NOT NULL,
    meeting_date  TEXT,
    start_time    TEXT,
    end_time      TEXT,
    notebook_id   TEXT,
    source_id     TEXT,
    source_title  TEXT,
    added_at      TEXT
);
CREATE INDEX IF NOT EXISTS idx_meetings_exec ON meetings(exec_name);
CREATE INDEX IF NOT EXISTS idx_meetings_date ON meetings(meeting_date);

CREATE TABLE IF NOT EXISTS sync_runs (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at        TEXT,
    finished_at       TEXT,
    rows_processed    INTEGER DEFAULT 0,
    sources_added     INTEGER DEFAULT 0,
    notebooks_created INTEGER DEFAULT 0,
    invites_sent      INTEGER DEFAULT 0,
    errors_count      INTEGER DEFAULT 0,
    notes             TEXT
);

CREATE TABLE IF NOT EXISTS default_sources (
    notebook_id   TEXT NOT NULL,
    norm_doc_url  TEXT NOT NULL,  -- normalized for stable dedup
    doc_url       TEXT NOT NULL,  -- original URL as configured
    source_id     TEXT,
    source_title  TEXT,
    added_at      TEXT,
    PRIMARY KEY (notebook_id, norm_doc_url)
);
"""


class State:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _init_schema(self) -> None:
        with self._conn() as conn:
            conn.executescript(_SCHEMA)
            # Migration: add mind-map columns to pre-existing `executives` tables.
            # Safe to run unconditionally — we check first to avoid the duplicate-column error.
            existing_cols = {
                row["name"] for row in conn.execute("PRAGMA table_info(executives)")
            }
            if "mind_map_artifact_id" not in existing_cols:
                conn.execute(
                    "ALTER TABLE executives ADD COLUMN mind_map_artifact_id TEXT"
                )
            if "mind_map_generated_at" not in existing_cols:
                conn.execute(
                    "ALTER TABLE executives ADD COLUMN mind_map_generated_at TEXT"
                )
            if "ea_email" not in existing_cols:
                conn.execute("ALTER TABLE executives ADD COLUMN ea_email TEXT")
            if "cos_email" not in existing_cols:
                conn.execute("ALTER TABLE executives ADD COLUMN cos_email TEXT")

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    # ---- executives ---------------------------------------------------------

    def get_executive(self, name: str) -> dict | None:
        with self._conn() as conn:
            r = conn.execute("SELECT * FROM executives WHERE name = ?", (name,)).fetchone()
            return dict(r) if r else None

    def upsert_executive(
        self,
        name: str,
        *,
        email: str | None = None,
        ea_email: str | None = None,
        cos_email: str | None = None,
        notebook_id: str | None = None,
        notebook_title: str | None = None,
        shared_at: str | None = None,
    ) -> None:
        existing = self.get_executive(name)
        ts = now_iso()
        with self._conn() as conn:
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO executives
                        (name, email, ea_email, cos_email, notebook_id, notebook_title,
                         created_at, shared_at, last_seen_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        name, email, ea_email, cos_email,
                        notebook_id, notebook_title, ts, shared_at, ts,
                    ),
                )
            else:
                conn.execute(
                    """
                    UPDATE executives
                       SET email          = COALESCE(?, email),
                           ea_email       = COALESCE(?, ea_email),
                           cos_email      = COALESCE(?, cos_email),
                           notebook_id    = COALESCE(?, notebook_id),
                           notebook_title = COALESCE(?, notebook_title),
                           shared_at      = COALESCE(?, shared_at),
                           last_seen_at   = ?
                     WHERE name = ?
                    """,
                    (
                        email, ea_email, cos_email,
                        notebook_id, notebook_title, shared_at, ts, name,
                    ),
                )

    def list_executives(self) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM executives ORDER BY name COLLATE NOCASE"
            ).fetchall()
            return [dict(r) for r in rows]

    def set_mind_map(self, exec_name: str, artifact_id: str | None) -> None:
        """Record (or clear) the mind-map artifact id for an executive."""
        ts = now_iso() if artifact_id else None
        with self._conn() as conn:
            conn.execute(
                """
                UPDATE executives
                   SET mind_map_artifact_id  = ?,
                       mind_map_generated_at = ?,
                       last_seen_at          = ?
                 WHERE name = ?
                """,
                (artifact_id, ts, now_iso(), exec_name),
            )

    # ---- meetings -----------------------------------------------------------

    def has_meeting(self, row_id: str) -> bool:
        with self._conn() as conn:
            r = conn.execute("SELECT 1 FROM meetings WHERE row_id = ?", (row_id,)).fetchone()
            return r is not None

    def insert_meeting(
        self,
        *,
        row_id: str,
        exec_name: str,
        company: str,
        doc_url: str,
        meeting_date: str,
        start_time: str,
        end_time: str,
        notebook_id: str,
        source_id: str | None,
        source_title: str | None,
    ) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO meetings
                    (row_id, exec_name, company, doc_url, meeting_date,
                     start_time, end_time, notebook_id, source_id, source_title, added_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row_id, exec_name, company, doc_url, meeting_date,
                    start_time, end_time, notebook_id, source_id, source_title, now_iso(),
                ),
            )

    def list_meetings_for_exec(self, exec_name: str) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM meetings WHERE exec_name = ? "
                "ORDER BY meeting_date, start_time",
                (exec_name,),
            ).fetchall()
            return [dict(r) for r in rows]

    def count_meetings_for_exec(self, exec_name: str) -> int:
        with self._conn() as conn:
            r = conn.execute(
                "SELECT COUNT(*) AS n FROM meetings WHERE exec_name = ?",
                (exec_name,),
            ).fetchone()
            return int(r["n"]) if r else 0

    # ---- sync runs ----------------------------------------------------------

    def start_run(self) -> int:
        with self._conn() as conn:
            cur = conn.execute(
                "INSERT INTO sync_runs (started_at) VALUES (?)", (now_iso(),)
            )
            return int(cur.lastrowid)

    def finish_run(
        self,
        run_id: int,
        *,
        rows_processed: int,
        sources_added: int,
        notebooks_created: int,
        invites_sent: int,
        errors_count: int,
        notes: str = "",
    ) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                UPDATE sync_runs SET
                    finished_at       = ?,
                    rows_processed    = ?,
                    sources_added     = ?,
                    notebooks_created = ?,
                    invites_sent      = ?,
                    errors_count      = ?,
                    notes             = ?
                 WHERE id = ?
                """,
                (
                    now_iso(), rows_processed, sources_added, notebooks_created,
                    invites_sent, errors_count, notes, run_id,
                ),
            )

    def latest_run(self) -> dict | None:
        with self._conn() as conn:
            r = conn.execute("SELECT * FROM sync_runs ORDER BY id DESC LIMIT 1").fetchone()
            return dict(r) if r else None

    # ---- default sources ----------------------------------------------------

    def has_default_source(self, notebook_id: str, doc_url: str) -> bool:
        norm = normalize_doc_url(doc_url)
        with self._conn() as conn:
            r = conn.execute(
                "SELECT 1 FROM default_sources WHERE notebook_id = ? AND norm_doc_url = ?",
                (notebook_id, norm),
            ).fetchone()
            return r is not None

    def insert_default_source(
        self,
        *,
        notebook_id: str,
        doc_url: str,
        source_id: str | None,
        source_title: str | None,
    ) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO default_sources
                    (notebook_id, norm_doc_url, doc_url, source_id, source_title, added_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    notebook_id,
                    normalize_doc_url(doc_url),
                    doc_url,
                    source_id,
                    source_title,
                    now_iso(),
                ),
            )

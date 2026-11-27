"""
FRIDAY - database/sqlite_store.py
KPI logging, session event tracking, and export for judge verification.
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from typing import Optional

logger = logging.getLogger("friday.db.sqlite")

# ──────────────────────────────────────────────────────────────────────────────
# DDL
# ──────────────────────────────────────────────────────────────────────────────

_CREATE_KPI_LOGS = """
CREATE TABLE IF NOT EXISTS kpi_logs (
    log_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp       DATETIME DEFAULT (datetime('now')),
    user_id         TEXT     NOT NULL,
    stress_score    REAL     NOT NULL,          -- 0–100
    suggested_action TEXT    NOT NULL,
    response_score  REAL     NOT NULL,          -- 0–100
    user_reaction   TEXT,                       -- 'helpful' / 'dismissed' / 'ignored' / NULL
    agent_type      TEXT     NOT NULL
);
"""

_CREATE_SESSION_EVENTS = """
CREATE TABLE IF NOT EXISTS session_events (
    event_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp   DATETIME DEFAULT (datetime('now')),
    session_id  TEXT    NOT NULL,
    device_id   TEXT    NOT NULL,
    event_type  TEXT    NOT NULL,    -- 'context_received' / 'response_sent'
    is_offline  INTEGER NOT NULL DEFAULT 0,   -- BOOLEAN (0/1)
    latency_ms  INTEGER NOT NULL DEFAULT 0
);
"""

_CREATE_STRESS_HISTORY = """
CREATE TABLE IF NOT EXISTS stress_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp   DATETIME DEFAULT (datetime('now')),
    user_id     TEXT    NOT NULL,
    stress_score REAL   NOT NULL    -- 0–100
);
"""

_CREATE_RECENT_APPS = """
CREATE TABLE IF NOT EXISTS recent_apps (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT    NOT NULL,
    icon        TEXT    NOT NULL DEFAULT 'category',
    color       TEXT    NOT NULL DEFAULT '#757575',
    updated_at  REAL    NOT NULL
);
"""

_CREATE_RECENT_TABS = """
CREATE TABLE IF NOT EXISTS recent_tabs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    title       TEXT    NOT NULL,
    url         TEXT    NOT NULL,
    link        TEXT    NOT NULL,
    updated_at  REAL    NOT NULL
);
"""

_CREATE_CONTEXT_SNAPSHOTS = """
CREATE TABLE IF NOT EXISTS context_snapshots (
    session_id  TEXT    PRIMARY KEY,
    payload     TEXT    NOT NULL,
    updated_at  REAL    NOT NULL
);
"""

_CREATE_DEVICES = """
CREATE TABLE IF NOT EXISTS devices (
    device_id   TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    secret      TEXT NOT NULL,     -- encrypted with the storage key
    created_at  REAL NOT NULL,
    revoked     INTEGER NOT NULL DEFAULT 0
);
"""

_CREATE_STUDY_EVENTS = """
CREATE TABLE IF NOT EXISTS study_events (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    ts              REAL    NOT NULL,   -- server clock, unix seconds
    participant_id  TEXT    NOT NULL,
    condition       TEXT    NOT NULL,   -- 'baseline' / 'friday'
    task            TEXT    NOT NULL,
    event           TEXT    NOT NULL,   -- start/step/done/fail/stress_pre/stress_post/satisfaction/wtp
    value           REAL,
    note            TEXT
);
"""

_INDICES = [
    "CREATE INDEX IF NOT EXISTS idx_kpi_user     ON kpi_logs (user_id, timestamp);",
    "CREATE INDEX IF NOT EXISTS idx_kpi_reaction ON kpi_logs (user_reaction);",
    "CREATE INDEX IF NOT EXISTS idx_sess_session ON session_events (session_id, timestamp);",
    "CREATE INDEX IF NOT EXISTS idx_stress_user  ON stress_history (user_id, timestamp);",
    "CREATE INDEX IF NOT EXISTS idx_recent_apps_name ON recent_apps (name);",
    "CREATE INDEX IF NOT EXISTS idx_recent_tabs_link ON recent_tabs (link);",
    "CREATE INDEX IF NOT EXISTS idx_study_participant ON study_events (participant_id, ts);",
]


class SQLiteStore:
    """Thread-safe SQLite wrapper using row_factory for dict-like access."""

    def __init__(self, db_path: str = "data/friday.db"):
        import base64
        import hashlib
        from cryptography.fernet import Fernet
        from config import settings

        self._path = str(Path(db_path).expanduser())
        Path(self._path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self._init_schema()

        # Random storage key (owner-only file), separate from any signing key. The old key —
        # derived from the shared HMAC secret — is kept for reading data stored before pairing.
        from cryptography.fernet import MultiFernet
        from pairing import storage_key
        legacy = Fernet(base64.urlsafe_b64encode(hashlib.sha256(settings.LEGACY_HMAC_SECRET.encode()).digest()))
        self._fernet = MultiFernet([Fernet(storage_key(Path(settings.DATA_DIR))), legacy])

        logger.info(f"SQLiteStore initialised: {self._path}")

    # ──────────────────────────────────────────────────────────────────────────
    # Schema init
    # ──────────────────────────────────────────────────────────────────────────

    def _init_schema(self):
        cur = self._conn.cursor()
        cur.executescript(
            _CREATE_KPI_LOGS
            + _CREATE_SESSION_EVENTS
            + _CREATE_STRESS_HISTORY
            + _CREATE_RECENT_APPS
            + _CREATE_RECENT_TABS
            + _CREATE_CONTEXT_SNAPSHOTS
            + _CREATE_STUDY_EVENTS
            + _CREATE_DEVICES
            + "".join(_INDICES)
        )
        self._conn.commit()

    # ──────────────────────────────────────────────────────────────────────────
    # KPI logs
    # ──────────────────────────────────────────────────────────────────────────

    def log_kpi(
        self,
        user_id: str,
        stress_score: float,
        suggested_action: str,
        response_score: float,
        user_reaction: Optional[str],
        agent_type: str,
    ) -> int:
        """Insert a KPI log row. Returns the new log_id."""
        cur = self._conn.execute(
            """
            INSERT INTO kpi_logs
                (user_id, stress_score, suggested_action, response_score, user_reaction, agent_type)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (user_id, stress_score, suggested_action, response_score, user_reaction, agent_type),
        )
        self._conn.commit()
        # (stress_history gets every live snapshot via log_stress; not duplicated per card)
        return cur.lastrowid

    def update_reaction(self, log_id: int, reaction: str):
        """Update user_reaction for a previously logged decision."""
        self._conn.execute(
            "UPDATE kpi_logs SET user_reaction = ? WHERE log_id = ?",
            (reaction, log_id),
        )
        self._conn.commit()

    def export_logs(
        self,
        start_date: Optional[str] = None,
        limit: int = 1000,
    ) -> list[dict]:
        """Return kpi_logs rows as list of dicts."""
        query  = "SELECT * FROM kpi_logs"
        params: list = []

        if start_date:
            query  += " WHERE timestamp >= ?"
            params.append(start_date)

        query += f" ORDER BY timestamp DESC LIMIT {int(limit)}"
        cur = self._conn.execute(query, params)
        return [dict(row) for row in cur.fetchall()]

    def count_logs(self) -> int:
        row = self._conn.execute("SELECT COUNT(*) FROM kpi_logs").fetchone()
        return row[0] if row else 0

    # ──────────────────────────────────────────────────────────────────────────
    # Session events
    # ──────────────────────────────────────────────────────────────────────────

    def log_session_event(
        self,
        session_id: str,
        device_id: str,
        event_type: str,
        is_offline: bool,
        latency_ms: int,
    ):
        self._conn.execute(
            """
            INSERT INTO session_events
                (session_id, device_id, event_type, is_offline, latency_ms)
            VALUES (?, ?, ?, ?, ?)
            """,
            (session_id, device_id, event_type, int(is_offline), latency_ms),
        )
        self._conn.commit()

    # ──────────────────────────────────────────────────────────────────────────
    # Stress history
    # ──────────────────────────────────────────────────────────────────────────

    def log_stress(self, user_id: str, stress_score: float):
        self._conn.execute(
            "INSERT INTO stress_history (user_id, stress_score) VALUES (?, ?)", (user_id, stress_score)
        )
        self._conn.commit()

    def stress_readings(self) -> list[tuple[float, float]]:
        """(unix seconds, score) for every logged reading — used to validate the score in the study."""
        rows = self._conn.execute(
            "SELECT CAST(strftime('%s', timestamp) AS REAL), stress_score FROM stress_history ORDER BY id"
        ).fetchall()
        return [(r[0], r[1]) for r in rows]

    def recent_stress_logs(self, user_id: str, limit: int = 20) -> list[dict]:
        """Return the most recent stress scores for a user."""
        cur = self._conn.execute(
            """
            SELECT stress_score, timestamp
            FROM stress_history
            WHERE user_id = ?
            ORDER BY timestamp DESC
            LIMIT ?
            """,
            (user_id, limit),
        )
        return [dict(row) for row in cur.fetchall()]

    # ──────────────────────────────────────────────────────────────────────────────
    # Persistent state: recent apps
    # ──────────────────────────────────────────────────────────────────────────────

    def upsert_recent_app(self, name: str, icon: str, color: str, timestamp: float):
        """Insert or update a recent app entry. Keeps at most 4 entries."""
        self._conn.execute(
            "DELETE FROM recent_apps WHERE name = ?", (name,)
        )
        self._conn.execute(
            "INSERT INTO recent_apps (name, icon, color, updated_at) VALUES (?, ?, ?, ?)",
            (name, icon, color, timestamp),
        )
        # Prune to latest 4
        self._conn.execute(
            "DELETE FROM recent_apps WHERE id NOT IN "
            "(SELECT id FROM recent_apps ORDER BY updated_at DESC LIMIT 4)"
        )
        self._conn.commit()

    def get_recent_apps(self, limit: int = 4) -> list[dict]:
        """Return recent apps ordered by most recent first."""
        cur = self._conn.execute(
            "SELECT name, icon, color, updated_at FROM recent_apps ORDER BY updated_at DESC LIMIT ?",
            (limit,),
        )
        return [{"name": r[0], "icon": r[1], "color": r[2], "timestamp": r[3]} for r in cur.fetchall()]

    # ──────────────────────────────────────────────────────────────────────────────
    # Persistent state: recent tabs
    # ──────────────────────────────────────────────────────────────────────────────

    def upsert_recent_tab(self, title: str, url: str, link: str, timestamp: float):
        """Insert or update a recent tab entry. Keeps at most 3 entries.
        Browsing history is encrypted at rest, so de-duplication happens after decrypting."""
        for row_id, stored_link in self._conn.execute("SELECT id, link FROM recent_tabs").fetchall():
            if self._decrypt_payload(stored_link) == link:
                self._conn.execute("DELETE FROM recent_tabs WHERE id = ?", (row_id,))
        self._conn.execute(
            "INSERT INTO recent_tabs (title, url, link, updated_at) VALUES (?, ?, ?, ?)",
            (self._encrypt(title), self._encrypt(url), self._encrypt(link), timestamp),
        )
        # Prune to latest 3
        self._conn.execute(
            "DELETE FROM recent_tabs WHERE id NOT IN "
            "(SELECT id FROM recent_tabs ORDER BY updated_at DESC LIMIT 3)"
        )
        self._conn.commit()

    def get_recent_tabs(self, limit: int = 3) -> list[dict]:
        """Return recent tabs ordered by most recent first."""
        cur = self._conn.execute(
            "SELECT title, url, link, updated_at FROM recent_tabs ORDER BY updated_at DESC LIMIT ?",
            (limit,),
        )
        d = self._decrypt_payload
        return [{"title": d(r[0]), "url": d(r[1]), "link": d(r[2]), "timestamp": r[3]} for r in cur.fetchall()]

    # ──────────────────────────────────────────────────────────────────────────────
    # Persistent state: context snapshots
    # ──────────────────────────────────────────────────────────────────────────────

    def _decrypt_payload(self, db_payload: Optional[str]) -> Optional[str]:
        if not db_payload:
            return None
        if not db_payload.startswith("[ENC]"):
            return db_payload
        try:
            encrypted_data = db_payload[5:]
            decrypted_bytes = self._fernet.decrypt(encrypted_data.encode())
            return decrypted_bytes.decode()
        except Exception as e:
            logger.error(f"Failed to decrypt context snapshot: {e}")
            return db_payload

    def _encrypt(self, text: str) -> str:
        return "[ENC]" + self._fernet.encrypt(text.encode()).decode()

    def save_context_snapshot(self, session_id: str, payload_json: str, timestamp: float):
        """Upsert the latest context object for a session, encrypting the payload."""
        try:
            encrypted_payload = self._fernet.encrypt(payload_json.encode()).decode()
            db_payload = f"[ENC]{encrypted_payload}"
        except Exception as e:
            logger.error(f"Failed to encrypt context snapshot: {e}")
            db_payload = payload_json

        self._conn.execute(
            "INSERT OR REPLACE INTO context_snapshots (session_id, payload, updated_at) VALUES (?, ?, ?)",
            (session_id, db_payload, timestamp),
        )
        self._conn.commit()

    def get_context_snapshot(self, session_id: str) -> Optional[str]:
        """Return the latest context JSON for a session, decrypting if necessary."""
        cur = self._conn.execute(
            "SELECT payload FROM context_snapshots WHERE session_id = ?",
            (session_id,),
        )
        row = cur.fetchone()
        return self._decrypt_payload(row[0]) if row else None

    def get_all_context_snapshots(self, limit: int = 10) -> list[tuple[str, Optional[str]]]:
        """Return (session_id, decrypted payload) for the most recent snapshots."""
        cur = self._conn.execute(
            "SELECT session_id, payload FROM context_snapshots ORDER BY updated_at DESC LIMIT ?",
            (limit,),
        )
        return [(r[0], self._decrypt_payload(r[1])) for r in cur.fetchall()]

    def get_latest_context_snapshot(self) -> Optional[str]:
        """Return the most recently updated context snapshot across all sessions, decrypting if necessary."""
        cur = self._conn.execute(
            "SELECT payload FROM context_snapshots ORDER BY updated_at DESC LIMIT 1"
        )
        row = cur.fetchone()
        return self._decrypt_payload(row[0]) if row else None

    # ──────────────────────────────────────────────────────────────────────────────
    # Daily brief + user study
    # ──────────────────────────────────────────────────────────────────────────────

    # ── paired devices ──
    def add_device(self, device_id: str, name: str, secret: bytes, created_at: float):
        self._conn.execute(
            "INSERT INTO devices (device_id, name, secret, created_at) VALUES (?, ?, ?, ?)",
            (device_id, name[:64], self._encrypt(secret.hex()), created_at),
        )
        self._conn.commit()

    def device_secret(self, device_id: str) -> Optional[bytes]:
        if not isinstance(device_id, str):
            return None
        row = self._conn.execute(
            "SELECT secret FROM devices WHERE device_id = ? AND revoked = 0", (device_id,)
        ).fetchone()
        return bytes.fromhex(self._decrypt_payload(row[0])) if row else None

    def list_devices(self) -> list[dict]:
        rows = self._conn.execute("SELECT device_id, name, created_at, revoked FROM devices ORDER BY created_at").fetchall()
        return [{"device_id": r[0], "name": r[1], "created_at": r[2], "revoked": bool(r[3])} for r in rows]

    def revoke_device(self, device_id: str) -> bool:
        cur = self._conn.execute("UPDATE devices SET revoked = 1 WHERE device_id = ?", (device_id,))
        self._conn.commit()
        return cur.rowcount > 0

    def daily_brief_stats(self) -> dict:
        """Today's (UTC) stress and suggestion counts, straight from the logs."""
        avg, n = self._conn.execute(
            "SELECT AVG(stress_score), COUNT(*) FROM stress_history WHERE date(timestamp) = date('now')"
        ).fetchone()
        shown, silenced, helpful = self._conn.execute(
            "SELECT COALESCE(SUM(suggested_action != '[SILENCED]'), 0), "
            "COALESCE(SUM(suggested_action = '[SILENCED]'), 0), "
            "COALESCE(SUM(user_reaction = 'helpful'), 0) "
            "FROM kpi_logs WHERE date(timestamp) = date('now')"
        ).fetchone()
        return {"avg_stress": avg or 0.0, "stress_samples": n, "cards_shown": shown,
                "silenced": silenced, "helpful": helpful}

    def add_study_event(self, ts: float, participant_id: str, condition: str, task: str,
                        event: str, value: Optional[float], note: Optional[str]) -> int:
        cur = self._conn.execute(
            "INSERT INTO study_events (ts, participant_id, condition, task, event, value, note) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (ts, participant_id, condition, task, event, value, note),
        )
        self._conn.commit()
        return cur.lastrowid

    def get_study_events(self) -> list[dict]:
        cur = self._conn.execute("SELECT * FROM study_events ORDER BY ts, id")
        return [dict(r) for r in cur.fetchall()]

    def delete_study_event(self, event_id: int) -> bool:
        """Undo a mis-click from the facilitator console."""
        cur = self._conn.execute("DELETE FROM study_events WHERE id = ?", (event_id,))
        self._conn.commit()
        return cur.rowcount > 0

    _PERSONAL_TABLES = ("kpi_logs", "session_events", "stress_history",
                        "recent_apps", "recent_tabs", "context_snapshots")

    def data_counts(self) -> dict:
        return {t: self._conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                for t in self._PERSONAL_TABLES}

    def delete_personal_data(self) -> dict:
        """Erase everything FRIDAY learned about the user. Study events are kept (consented research data)."""
        counts = self.data_counts()
        for t in self._PERSONAL_TABLES:
            self._conn.execute(f"DELETE FROM {t}")
        self._conn.commit()
        self._conn.execute("VACUUM")  # don't leave deleted rows recoverable in free pages
        return counts

    def reaction_counts(self) -> dict:
        """Counts of user reactions to FRIDAY cards (excludes silenced decisions)."""
        rows = self._conn.execute(
            "SELECT COALESCE(user_reaction, 'no_reaction'), COUNT(*) FROM kpi_logs "
            "WHERE suggested_action != '[SILENCED]' GROUP BY 1"
        ).fetchall()
        return {r[0]: r[1] for r in rows}

    # ──────────────────────────────────────────────────────────────────────────────
    # Utilities
    # ──────────────────────────────────────────────────────────────────────────────

    def close(self):
        self._conn.close()
        logger.info("SQLiteStore connection closed.")

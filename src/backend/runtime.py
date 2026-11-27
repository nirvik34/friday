"""
FRIDAY - runtime.py
Process-wide runtime state: live connections, caches and the stores (set at startup).
"""

from __future__ import annotations

import asyncio
import json
import logging
from fastapi import WebSocket
from typing import Optional

logger = logging.getLogger("friday.runtime")


class ConnectionManager:
    """
    Singleton that wraps all active WebSocket connections and shared session
    state behind asyncio.Lock() guards.  Persistent state (recent apps, tabs,
    context snapshots) is backed by SQLite so nothing is lost on restart.
    """

    _instance: Optional["ConnectionManager"] = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        if self._initialized:
            return
        self._initialized = True

        # Live connection maps (inherently ephemeral — websockets die on restart)
        self.android_connections: dict[str, WebSocket] = {}
        self.laptop_connections: dict[str, WebSocket] = {}
        self._conn_lock = asyncio.Lock()

        # In-memory caches (hydrated from SQLite on startup)
        self.latest_contexts: dict[str, dict] = {}
        self.recent_apps_history: list[dict] = []
        self.recent_tabs_history: list[dict] = []

        self.last_notified_laptop_url: Optional[str] = None
        self.last_notified_laptop_timestamp: float = 0

    def hydrate_from_db(self, db_store):
        """Load persisted state from SQLite on startup."""
        # Slice-assign so the module-level aliases keep pointing at the same lists
        self.recent_apps_history[:] = db_store.get_recent_apps(limit=4)
        self.recent_tabs_history[:] = db_store.get_recent_tabs(limit=3)
        # Hydrate latest contexts from persisted (encrypted) snapshots, oldest first
        # so the most recent ends up last in insertion order
        for session_id, payload in reversed(db_store.get_all_context_snapshots(limit=10)):
            try:
                self.latest_contexts[session_id] = json.loads(payload)
            except Exception:
                logger.warning(f"Skipping unreadable context snapshot for {session_id}")
        logger.info(
            f"ConnectionManager hydrated: {len(self.recent_apps_history)} apps, "
            f"{len(self.recent_tabs_history)} tabs, {len(self.latest_contexts)} contexts"
        )

    async def add_android(self, device_id: str, ws: WebSocket):
        async with self._conn_lock:
            self.android_connections[device_id] = ws

    async def remove_android(self, device_id: str):
        async with self._conn_lock:
            self.android_connections.pop(device_id, None)

    async def add_laptop(self, session_id: str, ws: WebSocket):
        async with self._conn_lock:
            self.laptop_connections[session_id] = ws

    async def remove_laptop(self, session_id: str):
        async with self._conn_lock:
            self.laptop_connections.pop(session_id, None)


conn_mgr = ConnectionManager()


# Backward-compatible module-level aliases so existing code keeps working
android_connections = conn_mgr.android_connections


laptop_connections = conn_mgr.laptop_connections


latest_contexts = conn_mgr.latest_contexts


recent_apps_history = conn_mgr.recent_apps_history


recent_tabs_history = conn_mgr.recent_tabs_history



class Runtime:
    """Stores and engines created at startup (main.lifespan); None until then."""
    db = None           # database.sqlite_store.SQLiteStore
    chroma = None       # database.chroma_store.ChromaStore
    voice_agent = None  # agents.voice.VoiceAgent, None if whisper.cpp isn't built
    pairing = None      # pairing.Pairing (hub identity + current PIN window)


rt = Runtime()

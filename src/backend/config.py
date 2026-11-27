"""
FRIDAY - config.py
Environment config for the hub. Decision rules, thresholds and weights live on the
phone (android rules/LocalRules.kt); the hub only stores, relays and transcribes.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


# ──────────────────────────────────────────────────────────────────────────────
# Settings
# ──────────────────────────────────────────────────────────────────────────────


@dataclass
class Settings:
    # Server
    PORT: int = int(os.getenv("PORT", "8000"))
    DEBUG: bool = os.getenv("DEBUG", "false").lower() == "true"

    # Security: phones pair once (pairing.py) and sign every message with their own key
    ENFORCE_HMAC: bool = os.getenv("ENFORCE_HMAC", "true").lower() == "true"
    # Only used to read data stored before pairing existed (legacy derived storage key)
    LEGACY_HMAC_SECRET: str = os.getenv("FRIDAY_HMAC_SECRET", "friday-dev-secret-change-in-prod")
    DATA_DIR: str = os.getenv(
        "FRIDAY_DATA_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
    )

    # Storage paths
    SQLITE_PATH: str = os.getenv(
        "SQLITE_PATH",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "friday.db"),
    )
    CHROMA_PATH: str = os.getenv(
        "CHROMA_PATH",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "chroma"),
    )

    # No LLM runs on the hub: text generation is on the phone (Gemma 3 1B via MediaPipe)

    def __post_init__(self):
        # Resolve relative storage paths relative to config.py's directory
        base_dir = os.path.dirname(os.path.abspath(__file__))
        if not os.path.isabs(self.SQLITE_PATH):
            self.SQLITE_PATH = os.path.abspath(os.path.join(base_dir, self.SQLITE_PATH))
        if not os.path.isabs(self.CHROMA_PATH):
            self.CHROMA_PATH = os.path.abspath(os.path.join(base_dir, self.CHROMA_PATH))


settings = Settings()

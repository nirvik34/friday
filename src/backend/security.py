"""
FRIDAY - security.py
Who may talk to the hub: origin/locality checks, message signatures, the ContextObject schema.
"""

from __future__ import annotations

import json
import jsonschema
import logging
from fastapi import HTTPException, Request as FastAPIRequest, WebSocket
from pathlib import Path
from pairing import sign_ok
from runtime import rt

logger = logging.getLogger("friday.security")


def ws_origin_allowed(websocket: WebSocket) -> bool:
    """Native clients (Android/OkHttp) send no Origin; browsers must be the extension."""
    origin = websocket.headers.get("origin")
    return origin is None or origin.startswith("chrome-extension://")


def verify_device(device_id, payload_bytes: bytes, signature) -> bool:
    """HMAC-SHA256 with the paired device's own key (unknown or revoked devices fail)."""
    secret = rt.db.device_secret(device_id) if rt.db else None
    return sign_ok(secret, payload_bytes, signature)


_CONTEXT_SCHEMA = jsonschema.Draft7Validator(
    json.loads((Path(__file__).resolve().parent.parent / "schema" / "context_object.schema.json").read_text())
)


def validate_context_object(data: dict) -> tuple[bool, str]:
    """Validate against the shared schema (src/schema/context_object.schema.json)."""
    errors = sorted(_CONTEXT_SCHEMA.iter_errors(data), key=lambda e: list(e.path))
    if errors:
        e = errors[0]
        return False, f"{'/'.join(map(str, e.path)) or '(root)'}: {e.message}"
    return True, "ok"


def is_local_client(conn) -> bool:
    """True only for direct connections from the hub machine itself."""
    # Tunnels like ngrok connect from localhost but add forwarding headers
    forwarded = any(h in conn.headers for h in ("x-forwarded-for", "forwarded", "x-real-ip"))
    return not forwarded and conn.client is not None and conn.client.host in ("127.0.0.1", "::1")


def require_local(request: FastAPIRequest):
    if not is_local_client(request):
        raise HTTPException(status_code=403, detail="Only available on the hub machine")
    if rt.db is None:
        raise HTTPException(status_code=503, detail="Database not ready")

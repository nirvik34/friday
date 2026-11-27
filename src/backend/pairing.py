"""
FRIDAY - pairing.py
Per-device keys. The hub has a long-term P-256 identity key; a phone pairs once with a
short-lived 6-digit PIN (typed, or read from a QR code that also pins the hub's key
fingerprint). Both sides derive the same 32-byte device secret by ECDH + HKDF, so the
secret never crosses the network. Every phone message is then signed with its own key.

Threat model: a passive listener on the Wi-Fi learns nothing. An active attacker who can
intercept the PIN path could impersonate the hub; the QR path prevents that because the
phone checks the hub key fingerprint. PINs expire after 5 minutes and burn after 5 misses.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
import uuid
from pathlib import Path
from typing import Optional

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

PIN_TTL_S = 300
PIN_MAX_ATTEMPTS = 5
HKDF_SALT = b"friday-pair-v1"


def _owner_only_file(path: Path, make: callable) -> bytes:
    """Read a key file, creating it (mode 0600) on first use."""
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(make())
    return path.read_bytes()


def storage_key(data_dir: Path) -> bytes:
    """Random Fernet key for data at rest — independent of any signing key."""
    return _owner_only_file(data_dir / "storage.key", Fernet.generate_key)


class HubIdentity:
    def __init__(self, data_dir: Path):
        pem = _owner_only_file(data_dir / "hub_identity.pem", lambda: ec.generate_private_key(ec.SECP256R1())
                               .private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                              serialization.NoEncryption()))
        self._key = serialization.load_pem_private_key(pem, password=None)
        self.public_der = self._key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        self.fingerprint = hashlib.sha256(self.public_der).hexdigest()[:32]

    def derive_device_secret(self, phone_public_der: bytes, pin: str) -> bytes:
        phone_pub = serialization.load_der_public_key(phone_public_der)
        if not isinstance(phone_pub, ec.EllipticCurvePublicKey) or not isinstance(phone_pub.curve, ec.SECP256R1):
            raise ValueError("expected a P-256 public key")
        shared = self._key.exchange(ec.ECDH(), phone_pub)
        return HKDF(algorithm=hashes.SHA256(), length=32, salt=HKDF_SALT, info=pin.encode()).derive(shared)


class Pairing:
    """At most one pairing window at a time, started from the hub machine."""

    def __init__(self, identity: HubIdentity):
        self.identity = identity
        self._pin: Optional[str] = None
        self._expires = 0.0
        self._attempts = 0

    def start(self, hub_ws_url: str) -> dict:
        self._pin = f"{secrets.randbelow(1_000_000):06d}"
        self._expires = time.time() + PIN_TTL_S
        self._attempts = 0
        payload = json.dumps({"v": 1, "hub": hub_ws_url, "pin": self._pin, "fp": self.identity.fingerprint},
                             separators=(",", ":"))
        return {"pin": self._pin, "expires_in": PIN_TTL_S, "qr_payload": payload, "fingerprint": self.identity.fingerprint}

    def complete(self, pin: str, phone_public_b64: str) -> Optional[tuple[str, bytes]]:
        """Returns (device_id, secret) on success; None means refused (wrong/expired/burnt PIN)."""
        if not self._pin or time.time() > self._expires:
            self._pin = None
            return None
        if not isinstance(pin, str) or not hmac.compare_digest(pin, self._pin):
            self._attempts += 1
            if self._attempts >= PIN_MAX_ATTEMPTS:
                self._pin = None  # burn it: no brute-forcing a 6-digit PIN
            return None
        self._pin = None  # single use
        try:
            secret = self.identity.derive_device_secret(base64.b64decode(phone_public_b64), pin)
        except Exception:
            return None
        return f"dev_{uuid.uuid4().hex[:16]}", secret

    @staticmethod
    def confirm(secret: bytes, device_id: str) -> str:
        return hmac.new(secret, f"hub-confirm:{device_id}".encode(), hashlib.sha256).hexdigest()


def sign_ok(secret: Optional[bytes], payload: bytes, signature) -> bool:
    if not secret or not isinstance(signature, str) or not signature:
        return False
    return hmac.compare_digest(hmac.new(secret, payload, hashlib.sha256).hexdigest(), signature)

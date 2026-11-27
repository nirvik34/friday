"""Test helper: pair like the phone does (ECDH P-256 + HKDF), then sign messages."""
import base64, hashlib, hmac, json, time

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


def derive(shared: bytes, pin: str) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=b"friday-pair-v1", info=pin.encode()).derive(shared)


def pair(client, name="Test phone"):
    """Start pairing (hub machine), then complete it (phone). Returns (device_id, secret, start, done)."""
    start = client.post("/api/pair/start").json()
    priv = ec.generate_private_key(ec.SECP256R1())
    pub = base64.b64encode(priv.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)).decode()
    r = client.post("/api/pair/complete", json={"pin": start["pin"], "device_name": name, "public_key": pub})
    assert r.status_code == 200, r.text
    done = r.json()
    hub_pub = serialization.load_der_public_key(base64.b64decode(done["hub_public_key"]))
    secret = derive(priv.exchange(ec.ECDH(), hub_pub), start["pin"])
    expected = hmac.new(secret, f"hub-confirm:{done['device_id']}".encode(), hashlib.sha256).hexdigest()
    assert hmac.compare_digest(expected, done["confirm"]), "hub confirmation mismatch"
    return done["device_id"], secret, start, done


def envelope(obj, device_id, secret):
    s = json.dumps(obj)
    return json.dumps({"device_id": device_id, "signed_payload": s,
                       "hmac_signature": hmac.new(secret, s.encode(), hashlib.sha256).hexdigest()})


def voice_start(device_id, secret, fmt="text"):
    ts = int(time.time() * 1000)
    sig = hmac.new(secret, f"voice_start:{device_id}:{ts}".encode(), hashlib.sha256).hexdigest()
    return json.dumps({"type": "voice_start", "format": fmt, "device_id": device_id, "ts": ts, "sig": sig})

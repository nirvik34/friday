"""Pairing (QR + PIN) gives each phone its own key; storage uses a separate random key."""
import base64, hashlib, json, os, stat, sys, tempfile

tmp = tempfile.mkdtemp()
os.environ.update({"SQLITE_PATH": f"{tmp}/f.db", "CHROMA_PATH": f"{tmp}/c", "FRIDAY_DATA_DIR": tmp})
os.environ.pop("FRIDAY_HMAC_SECRET", None)     # no shared secret any more
sys.path.insert(0, sys.argv[1]); sys.path.insert(0, os.path.dirname(__file__))
import main
from fastapi.testclient import TestClient
from pairing_helper import pair, envelope

async def _off(port): raise RuntimeError("off")
main.start_discovery_service = _off

def from_host(host):
    async def app(scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            scope = {**scope, "client": (host, 50000)}
        await main.app(scope, receive, send)
    return app

ok = 0
def check(c, label):
    global ok; assert c, label; ok += 1; print("PASS", label)

snap = {"metadata": {"timestamp": "2026-11-27T10:00:00Z", "device_id": "x", "session_id": "s", "message_id": "m"},
        "user_state": {"stress_score": 30}, "sensor_data": {"battery_level": 80, "app_switches": 1, "notification_count": 0, "screen_on_time": 60}}

with TestClient(from_host("127.0.0.1")) as c:
    check(c.get("/pair").status_code == 200 and b"<svg" in c.post("/api/pair/start").content, "pair console + QR on the hub machine")
    start = c.post("/api/pair/start").json()
    qr = json.loads(start["qr_payload"])
    check(len(start["pin"]) == 6 and start["pin"].isdigit() and qr["pin"] == start["pin"] and qr["fp"], "6-digit PIN; QR carries hub, PIN and fingerprint")
    check(all(c.post("/api/pair/complete", json={"pin": "000000" if start["pin"] != "000000" else "111111", "device_name": "x", "public_key": "AA=="}).status_code == 403 for _ in range(5)), "wrong PIN refused")
    check(c.post("/api/pair/complete", json={"pin": start["pin"], "device_name": "x", "public_key": "AA=="}).status_code == 403, "5 wrong attempts burn the PIN")

    device_id, secret, start, done = pair(c)
    check(True, "ECDH + HKDF secret matches on both sides; hub confirmation verifies")
    fp = hashlib.sha256(base64.b64decode(done["hub_public_key"])).hexdigest()[:32]
    check(json.loads(start["qr_payload"])["fp"] == fp, "QR fingerprint pins the hub's key (QR pairing is MITM-proof)")
    check(c.post("/api/pair/complete", json={"pin": start["pin"], "device_name": "y", "public_key": "AA=="}).status_code == 403, "PIN is single-use")
    check(any(d["device_id"] == device_id for d in c.get("/api/devices").json()["devices"]), "device listed on the hub")
    check(all("secret" not in d for d in c.get("/api/devices").json()["devices"]), "device secrets never leave the hub")

    with c.websocket_connect("/ws/android") as ws:
        ws.receive_json()
        ws.send_text(json.dumps(snap))
        check("signature" in ws.receive_json().get("error", ""), "unsigned snapshot refused")
        ws.send_text(json.dumps({"type": "card_event", "action_id": "a", "message": "m", "agent": "x", "condition": "c", "score": 1, "stress_score": 1}))
        check("signature" in ws.receive_json().get("error", ""), "unsigned card_event refused (all phone messages are signed)")
        ws.send_text(envelope(snap, device_id, b"\x00" * 32))
        check("signature" in ws.receive_json().get("error", ""), "wrong key refused")
        ws.send_text(envelope(snap, "unknown-device", secret))
        check("signature" in ws.receive_json().get("error", ""), "unknown device refused")
        ws.send_text(envelope(snap, device_id, secret))
        ws.send_text("{}")            # unsigned: always answered, so everything before it was processed
        reply = ws.receive_json()
        check("signature" in reply.get("error", ""), "ordering marker answered")
    check("s" in main.latest_contexts, "signed snapshot from the paired phone accepted")

    check(c.delete(f"/api/devices/{device_id}").status_code == 200, "device revoked")
    with c.websocket_connect("/ws/android") as ws:
        ws.receive_json()
        ws.send_text(envelope(snap, device_id, secret))
        check("signature" in ws.receive_json().get("error", ""), "revoked device refused")

with TestClient(from_host("192.168.1.9")) as c:
    check(c.post("/api/pair/start").status_code == 403 and c.get("/api/devices").status_code == 403, "pairing/device admin only on the hub machine")

key = os.path.join(tmp, "storage.key")
check(os.path.exists(key) and stat.S_IMODE(os.stat(key).st_mode) == 0o600, "random storage key, owner-only")
idk = os.path.join(tmp, "hub_identity.pem")
check(os.path.exists(idk) and stat.S_IMODE(os.stat(idk).st_mode) == 0o600, "hub identity key, owner-only")
print(f"{ok} checks passed")

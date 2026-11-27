import hashlib, hmac, json, os, sys, tempfile, time
tmp = tempfile.mkdtemp()
os.environ.update({"FRIDAY_DATA_DIR": tempfile.mkdtemp(), "SQLITE_PATH": f"{tmp}/f.db", "CHROMA_PATH": f"{tmp}/c"})
sys.path.insert(0, sys.argv[1]); sys.path.insert(0, os.path.dirname(__file__))
import main
from fastapi.testclient import TestClient
from pairing_helper import pair, envelope

def from_host(host):
    async def app(scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            scope = {**scope, "client": (host, 50000)}
        await main.app(scope, receive, send)
    return app
async def _off(port): raise RuntimeError("off")
main.start_discovery_service = _off
def ctx(**kw):
    return {"metadata": {"timestamp": "2026-11-27T10:00:00Z", "device_id": "d", "session_id": "s", "message_id": f"m{time.time_ns()}"},
            "user_state": {"stress_score": 90}, "sensor_data": {"battery_level": 90, "notification_count": 15, "app_switches": 2, "screen_on_time": 600}, **kw}
with TestClient(from_host("127.0.0.1")) as c:
  DEV, KEY = pair(c)[:2]
  signed = lambda o: envelope(o, DEV, KEY)
  with c.websocket_connect("/ws/android") as ws:
    ws.receive_json()
    for _ in range(50):
        ws.send_text(signed(ctx(is_offline_replay=True)))
    ws.send_text(signed(ctx()))           # one live snapshot after the replay burst
    ws.send_text(signed({"type": "sync_request"}))  # round-trip marker: everything before is processed
    deadline = time.time() + 5
    while time.time() < deadline:
        n_live = main.db._conn.execute("SELECT COUNT(*) FROM session_events WHERE event_type='context_received'").fetchone()[0]
        if n_live: break
    n = main.db._conn.execute("SELECT COUNT(*) FROM session_events WHERE event_type='context_replayed'").fetchone()[0]
    assert n == 50, n
    assert n_live == 1, n_live
    assert "s" in main.latest_contexts and not main.latest_contexts["s"].get("is_offline_replay")
print("PASS replays recorded (50), not treated as live; the live snapshot updates state")

"""The phone is the brain: the hub records, relays and remembers, but never decides."""
import hashlib, hmac, importlib.util, json, os, sys, tempfile, time

tmp = tempfile.mkdtemp()
os.environ.update({"FRIDAY_DATA_DIR": tempfile.mkdtemp(), "SQLITE_PATH": f"{tmp}/f.db", "CHROMA_PATH": f"{tmp}/c"})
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


snapshot = {"metadata": {"timestamp": "2026-11-27T10:00:00Z", "device_id": "dev", "session_id": "s", "message_id": "m1"},
            "user_state": {"stress_score": 88.5},
            "sensor_data": {"battery_level": 90, "app_switches": 30, "notification_count": 20, "screen_on_time": 9000}}

check(importlib.util.find_spec("validation") is None and importlib.util.find_spec("injection") is None, "hub has no decision pipeline (orchestrator removed)")
check(not hasattr(main, "orchestrator"), "main has no orchestrator")

with TestClient(from_host("127.0.0.1")) as c, c.websocket_connect("/ws/laptop") as laptop:
    DEV, KEY = pair(c)[:2]
    signed = lambda o: envelope(o, DEV, KEY)
    laptop.send_text(json.dumps({"session_id": "laptop_1"}))
    assert laptop.receive_json()["type"] == "REGISTERED"
    with c.websocket_connect("/ws/android") as phone:
        phone.receive_json()  # LAPTOP_STATUS on connect
        phone.send_text(signed(snapshot))
        shield = laptop.receive_json()
        while shield["type"] != "INTERRUPTION_SHIELD":
            shield = laptop.receive_json()
        check(shield["stress_score"] == 88.5, "live snapshot relayed to the laptop (interruption shield)")
        check(main.db.stress_readings()[-1][1] == 88.5, "live stress reading logged for the study")

        card = {"type": "card_event", "action_id": "act_1", "message": "Take a short break.", "agent": "burnout",
                "condition": "burnout_risk", "score": 61.2, "stress_score": 88.5, "tier": "rules"}
        phone.send_text(signed(card))
        shown = laptop.receive_json()
        while shown["type"] != "SHOW_CONTINUITY":
            shown = laptop.receive_json()
        check(shown["content"]["message"] == "Take a short break." and shown["action_id"] == "act_1",
              "phone's card is shown on the laptop")
        row = main.db._conn.execute("SELECT suggested_action, agent_type, response_score FROM kpi_logs").fetchall()[-1]
        check(tuple(row) == ("Take a short break.", "burnout", 61.2), "phone's card logged for KPIs")

        phone.send_text(signed({"type": "feedback", "action_id": "act_1", "user_reaction": "helpful"}))
        phone.send_text(signed({"type": "sync_request"}))
        deadline = time.time() + 5
        while time.time() < deadline and main.db.reaction_counts().get("helpful") != 1:
            pass
        check(main.db.reaction_counts().get("helpful") == 1, "reaction recorded against the phone's card")
        bad = dict(card, score="lots")
        phone.send_text(signed(bad))
        check(phone.receive_json().get("error", "").startswith("invalid card_event"), "malformed card_event rejected")

print(f"{ok} checks passed")

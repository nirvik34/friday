"""Self-check for the empathy / safety / privacy fixes."""
import asyncio, hashlib, hmac, json, logging, os, sqlite3, sys, tempfile, time

tmp = tempfile.mkdtemp()
os.environ.update({"FRIDAY_DATA_DIR": tempfile.mkdtemp(), "SQLITE_PATH": os.path.join(tmp, "f.db"), "CHROMA_PATH": os.path.join(tmp, "c"),
                   "OLLAMA_BASE_URL": "http://127.0.0.1:9", "LLM_TIMEOUT": "2"})
os.environ.pop("ENFORCE_HMAC", None)  # exercise the new secure default
sys.path.insert(0, sys.argv[1]); sys.path.insert(0, os.path.dirname(__file__))

import main
from crisis import detect_crisis, CRISIS_MESSAGE
from fastapi.testclient import TestClient
from pairing_helper import pair, voice_start
from starlette.websockets import WebSocketDisconnect

async def _no_discovery(port): raise RuntimeError("off")
main.start_discovery_service = _no_discovery

def from_host(host, app=None):
    async def wrapped(scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            scope = {**scope, "client": (host, 50000)}
        await (app or main.app)(scope, receive, send)
    return wrapped

ok = 0
def check(cond, label):
    global ok
    assert cond, label
    ok += 1; print("PASS", label)

logs = []
class Grab(logging.Handler):
    def emit(self, r): logs.append(r.getMessage())
logging.getLogger().addHandler(Grab())

check(main.settings.ENFORCE_HMAC, "#12 signature enforcement on by default")

# ── #5 crisis matching ──
for t in ["I want to kill myself", "honestly i don't want to live anymore", "thinking about suicide",
          "there's no point in living", "I've been self-harming", "everyone is better off without me"]:
    check(detect_crisis(t), f"#5 detects: {t!r}")
for t in ["there's no point in this meeting", "this bug is killing me", "I could kill for a coffee", "", "let's end it here, meeting over"]:
    check(not detect_crisis(t), f"#5 ignores: {t!r}")
check("14416" in CRISIS_MESSAGE and "24/7" in CRISIS_MESSAGE, "#4 helpline is Tele-MANAS 24/7")

def ctx(stress=50, battery=90, **extra):
    return {"metadata": {"timestamp": int(time.time() * 1000), "device_id": "dev1",
                         "session_id": "android_1", "message_id": f"m{time.time_ns()}"},
            "user_state": {"stress_score": stress}, "sensor_data": {"battery_level": battery}, **extra}

with TestClient(from_host("127.0.0.1")) as c:
    DEV, KEY = pair(c)[:2]
    # ── #1 voice transcripts hit the crisis check and reach the phone ──
    class FakeWS:
        def __init__(self): self.sent = []
        async def send_json(self, m): self.sent.append(m)
    phone = FakeWS(); main.android_connections.clear(); main.android_connections["dev1"] = phone
    reply = asyncio.run(main.generate_voice_response("i don't want to be here anymore"))[0]
    check(reply == CRISIS_MESSAGE, "#1 voice reply is the crisis message")
    check(any(m.get("condition") == "crisis" for m in phone.sent), "#1 crisis card pushed to phone")
    main.android_connections.clear()

    # ── #12 voice must be signed ──
    with c.websocket_connect("/ws/voice") as ws:
        ws.send_text(json.dumps({"type": "voice_start", "format": "text"}))
        check(ws.receive_json()["error"] == "Unauthorized", "#12 unsigned voice_start refused")
        ws.send_text(json.dumps({"type": "voice_end", "text": "mute everything"}))
        check(ws.receive_json()["error"] == "Unauthorized", "#12 command without auth refused")
        ws.send_text(voice_start(DEV, KEY))
        ws.send_text(json.dumps({"type": "voice_end", "text": "give me my brief"}))
        resp = ws.receive_json()
        check(resp["type"] == "VOICE_TRANSCRIPTION" and resp["response"], "#12 signed text query answered (no whisper needed)")
    old = int(time.time() * 1000) - 120_000
    with c.websocket_connect("/ws/voice") as ws:
        stale = json.loads(voice_start(DEV, KEY)); stale["ts"] = old
        stale["sig"] = hmac.new(KEY, f"voice_start:{DEV}:{old}".encode(), hashlib.sha256).hexdigest()
        ws.send_text(json.dumps(stale))
        check(ws.receive_json()["error"] == "Unauthorized", "#12 stale (replayed) signature refused")

    # ── #9/#11 browsing history encrypted at rest, data controls ──
    main.update_recent_tabs("Private doc", "https://example.com/secret?x=1")
    main.update_recent_tabs("Private doc", "https://example.com/secret?x=1")
    raw = sqlite3.connect(os.environ["SQLITE_PATH"]).execute("SELECT title, link FROM recent_tabs").fetchall()
    check(len(raw) == 1 and all(v.startswith("[ENC]") for v in raw[0]), "#9 recent tabs encrypted + de-duplicated")
    check(main.db.get_recent_tabs()[0]["link"] == "https://example.com/secret?x=1", "#9 tabs decrypt on read")
    counts = c.get("/api/my-data").json()["sqlite"]
    check(counts["kpi_logs"] > 0 and counts["recent_tabs"] == 1, "#11 my-data shows what is stored")
    d = c.delete("/api/my-data").json()["deleted"]
    after = c.get("/api/my-data").json()["sqlite"]
    check(d["kpi_logs"] > 0 and all(v == 0 for v in after.values()), "#11 delete erases everything")
    check(main.recent_tabs_history == [] and main.latest_contexts == {}, "#11 in-memory caches cleared too")

    # ── logs don't carry what the user said/read ──
    logs.clear()
    with c.websocket_connect("/ws/voice") as ws:
        ws.send_text(voice_start(DEV, KEY))
        ws.send_text(json.dumps({"type": "voice_end", "text": "my secret diary entry"}))
        ws.receive_json()
    check(not any("secret diary" in m for m in logs), "privacy: transcript not written to logs")

# ── #12 LAN devices can't read telemetry or pose as the laptop ──
with TestClient(from_host("192.168.1.50")) as c:
    check(c.get("/api/telemetry").status_code == 403, "#12 LAN telemetry read refused")
    check(c.get("/api/my-data").status_code == 403, "#12 LAN my-data refused")
    try:
        with c.websocket_connect("/ws/laptop") as ws:
            ws.send_text("{}"); ws.receive_text()
        refused = False
    except WebSocketDisconnect:
        refused = True
    check(refused, "#12 LAN laptop impersonation refused")
    check(c.get("/health").status_code == 200, "#12 phone can still reach the hub (health)")

# ── weak secret refused when enforcing ──
# ── no shared secret needed any more: the hub starts and asks for pairing ──
with TestClient(from_host("127.0.0.1")) as c:
    check(c.get("/health").status_code == 200, "#12 starts without a shared secret (phones pair instead)")

print(f"\n{ok} checks passed")

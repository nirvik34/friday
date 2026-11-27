"""Self-check for study mode, voice commands and the daily brief."""
import asyncio, os, sys, tempfile, time

tmp = tempfile.mkdtemp()
os.environ.update({"FRIDAY_DATA_DIR": tempfile.mkdtemp(), "SQLITE_PATH": os.path.join(tmp, "f.db"), "CHROMA_PATH": os.path.join(tmp, "c"),
                   "OLLAMA_BASE_URL": "http://127.0.0.1:9", "LLM_TIMEOUT": "2"})
sys.path.insert(0, sys.argv[1])

import main, study
from fastapi.testclient import TestClient

async def _no_discovery(port): raise RuntimeError("off")
main.start_discovery_service = _no_discovery

def from_host(host):
    # Old Starlette TestClient can't set the client address; patch it into the ASGI scope
    async def app(scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            scope = {**scope, "client": (host, 50000)}
        await main.app(scope, receive, send)
    return app

ok = 0
def check(cond, label):
    global ok
    assert cond, label
    ok += 1; print("PASS", label)

# ── pure KPI maths on a hand-computable dataset ──
def ev(i, ts, pid, cond, task, event, value=None):
    return {"id": i, "ts": ts, "participant_id": pid, "condition": cond, "task": task, "event": event, "value": value}
E = [
    ev(1, 0, "P1", "baseline", "resume_video", "start"), ev(2, 1, "P1", "baseline", "resume_video", "step"),
    ev(3, 2, "P1", "baseline", "resume_video", "step"), ev(4, 3, "P1", "baseline", "resume_video", "step"),
    ev(5, 40, "P1", "baseline", "resume_video", "step"), ev(6, 40, "P1", "baseline", "resume_video", "done"),  # 40s, 4 steps
    ev(7, 100, "P1", "friday", "resume_video", "start"), ev(8, 105, "P1", "friday", "resume_video", "step"),
    ev(9, 110, "P1", "friday", "resume_video", "done"),                                                         # 10s, 1 step
    ev(10, 200, "P1", "friday", "resume_page", "start"), ev(11, 230, "P1", "friday", "resume_page", "fail"),  # failed
    ev(12, 300, "P1", "friday", "session", "stress_pre", 4), ev(13, 301, "P1", "friday", "session", "stress_post", 2),
    ev(14, 302, "P1", "friday", "session", "satisfaction", 5), ev(15, 303, "P1", "friday", "session", "wtp", 1),
    ev(16, 304, "P2", "friday", "session", "wtp", 0),
    ev(17, 305, "P1", "baseline", "resume_video", "step"),  # stray step outside an attempt: ignored
]
k = study.compute_kpis(E, {"helpful": 9, "dismissed": 1, "no_reaction": 5})
check(k["per_task"]["resume_video"]["time_reduction_pct"] == 75.0, "time reduction 40s→10s = 75%")
check(k["per_task"]["resume_video"]["steps_reduction_pct"] == 75.0, "step reduction 4→1 = 75% (stray step ignored)")
check(k["kpis"]["task_completion_pct"] == 50.0, "FRIDAY completion 1 done / 2 attempts = 50%")
check(k["kpis"]["ai_autonomy_pct"] == 90.0, "autonomy 9 helpful / 10 reacted = 90%")
check(k["kpis"]["willingness_to_pay_pct"] == 50.0, "WTP 1 of 2 = 50%")
check(k["supporting"]["stress_change_friday"] == -2, "stress change 4→2 = -2")
check(k["meets_target"]["effort_reduction_pct"] and not k["meets_target"]["task_completion_pct"], "target flags")
check(study.compute_kpis([], {})["kpis"]["effort_reduction_pct"] is None, "empty study gives no fake numbers")

# Stress validity: does the phone's score track what participants report? (Spearman, 10-min window)
ratings = [ev(100 + i, 1000 * (i + 1), "P1", "friday", "session", "stress_pre", v) for i, v in enumerate([1, 2, 3, 4, 5])]
readings = [(1000 * (i + 1) - 60, s) for i, s in enumerate([10, 30, 50, 70, 90])]   # 1 min before each rating
check(study.compute_kpis(ratings, {}, readings)["supporting"]["stress_validity"] == {"spearman": 1.0, "pairs": 5},
      "stress validity: perfectly monotone → spearman 1.0")
inverse = [(t, 100 - s) for t, s in readings]
check(study.compute_kpis(ratings, {}, inverse)["supporting"]["stress_validity"]["spearman"] == -1.0, "inverse → -1.0")
check(study.compute_kpis(ratings[:2], {}, readings)["supporting"]["stress_validity"] is None, "fewer than 3 pairs → no number")
far = [(t - 3600, s) for t, s in readings]   # readings an hour before: outside the window
check(study.compute_kpis(ratings, {}, far)["supporting"]["stress_validity"] is None, "readings outside the window are ignored")

bad = [{"participant_id": "P 1", "condition": "friday", "event": "start", "task": "resume_video"},
       {"participant_id": "P1", "condition": "maybe", "event": "start", "task": "resume_video"},
       {"participant_id": "P1", "condition": "friday", "event": "start", "task": "nope"},
       {"participant_id": "P1", "condition": "friday", "event": "satisfaction", "value": 9},
       {"participant_id": "P1", "condition": "friday", "event": "wtp", "value": True},
       {"participant_id": "P1", "condition": "friday", "event": "hack"}]
check(all(study.validate_event(b)[1] for b in bad), "validation rejects bad input")

# ── HTTP: localhost-only + full flow ──
with TestClient(from_host("127.0.0.1")) as c:
    check(c.get("/study").status_code == 200 and b"study console" in c.get("/study").content, "console served")
    base = {"participant_id": "P9", "condition": "baseline", "task": "resume_page"}
    for e in ("start", "step", "step", "done"):
        r = c.post("/api/study/event", json={**base, "event": e}); assert r.status_code == 200, r.text
    check(c.post("/api/study/event", json={**base, "event": "start", "task": "x"}).status_code == 422, "API validates")
    eid = c.post("/api/study/event", json={**base, "event": "step"}).json()["id"]
    check(c.delete(f"/api/study/event/{eid}").status_code == 200, "undo deletes event")
    kp = c.get("/api/study/kpis").json()
    check(kp["per_task"]["resume_page"]["baseline"]["median_steps"] == 2, "API KPIs from logged events")
    csv_text = c.get("/api/study/export.csv").text
    check(csv_text.startswith("id,ts,iso_time") and csv_text.count("\n") == 5, "CSV export has header + 4 events")
    check(c.get("/api/study/kpis", headers={"X-Forwarded-For": "1.2.3.4"}).status_code == 403, "tunnelled request refused")

    # ── voice: commands act before the LLM and only claim what happened ──
    class FakeWS:
        def __init__(self): self.sent = []
        async def send_json(self, m): self.sent.append(m)
    phone = FakeWS()
    main.android_connections.clear()
    r = asyncio.run(main.generate_voice_response("please mute everything"))[0]
    check("couldn't reach your phone" in r, "focus with no phone connected says so")
    main.android_connections["dev"] = phone
    r = asyncio.run(main.generate_voice_response("turn on do not disturb"))[0]
    check(phone.sent == [{"type": "FOCUS_MODE", "enabled": True}] and "priority-only" in r, "focus on sent to phone")
    asyncio.run(main.generate_voice_response("unmute please"))[0]
    check(phone.sent[-1] == {"type": "FOCUS_MODE", "enabled": False}, "'unmute' turns focus off (not on)")
    check("Nothing has been logged today" in asyncio.run(main.generate_voice_response("give me my evening brief"))[0], "brief with no data")
    main.db.log_stress("dev", 70); main.db.log_stress("dev", 50)   # live snapshot readings
    main.db.log_kpi("dev", 70, "Take a break", 60, "helpful", "task")
    b = asyncio.run(main.generate_voice_response("how was my day"))[0]
    check("average stress 60/100 over 2 readings" in b and "surfaced 1" in b and "1 marked helpful" in b,
          "brief built from logged data")
    phone.sent.clear()
    asyncio.run(main.generate_voice_response("how is my focus today"))[0]
    check(phone.sent == [], "asking about focus doesn't toggle DND")
    fb, prompt = asyncio.run(main.generate_voice_response("what's the weather"))
    check("on-device model" in fb and "logged" not in fb, "fallback text when phone has no model")
    check(prompt and "User: what's the weather" in prompt and "Never claim" in prompt, "open question returns a prompt for the phone LLM")
    r, p2 = asyncio.run(main.generate_voice_response("how was my day"))
    check(p2 is None, "exact answers never go to an LLM")
    import inspect
    check("httpx" not in inspect.getsource(main), "no hub-side LLM code left")

    t = c.get("/api/telemetry").json()
    check(t["stressScore"] == 42 or isinstance(t["stressScore"], int), "telemetry still serves")

with TestClient(from_host("10.0.0.5")) as c:
    check(c.get("/api/study/kpis").status_code == 403, "LAN client refused")

print(f"\n{ok} checks passed")

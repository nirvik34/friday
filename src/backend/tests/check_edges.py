import asyncio, os, sys, tempfile
os.environ.update({"FRIDAY_DATA_DIR": tempfile.mkdtemp(), "SQLITE_PATH": tempfile.mktemp(), "CHROMA_PATH": tempfile.mkdtemp()})
sys.path.insert(0, sys.argv[1])
import main
ok = 0
def check(c, label):
    global ok; assert c, label; ok += 1; print("PASS", label)
check(main.detect_focus_intent("how long is my commute?") is None, "'commute' is not 'mute'")
check(main.detect_focus_intent("please mute everything") is True, "'mute' still works")
check(main.detect_focus_intent("unmute") is False, "'unmute' still turns focus off")
# ── ContextObject schema is the contract ──
good = {"metadata": {"timestamp": "t", "device_id": "d", "session_id": "s", "message_id": "m"},
        "user_state": {"stress_score": 40},
        "sensor_data": {"battery_level": 80, "app_switches": 3, "notification_count": 2, "screen_on_time": 600}}
check(main.validate_context_object(good)[0], "valid v2 snapshot accepted")
bad = json_bad = __import__("copy").deepcopy(good); bad["sensor_data"]["typo_rate"] = 0.05
ok_, why = main.validate_context_object(bad)
check(not ok_ and "typo_rate" in why, "unknown field rejected loudly (no silent drift)")
bad2 = __import__("copy").deepcopy(good); del bad2["sensor_data"]["battery_level"]
check(not main.validate_context_object(bad2)[0], "missing required field rejected")
print(f"{ok} checks passed")

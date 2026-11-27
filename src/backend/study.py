"""
FRIDAY - study.py
User-study instrumentation: validation of facilitator-logged events and the
KPI computation behind /api/study/kpis.

Method (moderated usability test, within-subjects):
  each participant does every task twice — once the usual way ("baseline"),
  once with FRIDAY ("friday"). The facilitator presses Start, presses Step for
  every user action (tap, click, app switch, typed search), then Done or Fail.
  Time = Done/Fail minus Start on the server clock.
"""

from __future__ import annotations

import re
from statistics import mean, median
from typing import Optional

TASKS = {
    "resume_video": "Continue a YouTube video started on the phone, on the laptop",
    "resume_page": "Continue reading a web page opened on the phone, on the laptop",
    "notification_catchup": "Find the important items among notifications missed while away",
}
CONDITIONS = ("baseline", "friday")
ATTEMPT_EVENTS = ("start", "step", "done", "fail")
# event -> (min, max) for rated events; wtp is 1 = would pay, 0 = would not
RATED_EVENTS = {"stress_pre": (1, 5), "stress_post": (1, 5), "satisfaction": (1, 5), "wtp": (0, 1)}

TARGETS = {
    "effort_reduction_pct": 30.0,
    "task_completion_pct": 90.0,
    "ai_autonomy_pct": 85.0,
    "satisfaction_mean": 4.5,
    "willingness_to_pay_pct": 60.0,
}

_PID = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


def validate_event(body: dict) -> tuple[Optional[dict], Optional[str]]:
    """Return (clean_event, None) or (None, error message)."""
    pid = str(body.get("participant_id", ""))
    if not _PID.match(pid):
        return None, "participant_id must be 1-32 chars of letters, digits, _ or -"
    condition = body.get("condition")
    if condition not in CONDITIONS:
        return None, f"condition must be one of {CONDITIONS}"
    event = body.get("event")
    task = body.get("task")
    value = body.get("value")
    if event in ATTEMPT_EVENTS:
        if task not in TASKS:
            return None, f"task must be one of {list(TASKS)}"
        value = None
    elif event in RATED_EVENTS:
        task = task if task in TASKS else "session"  # ratings are per session
        lo, hi = RATED_EVENTS[event]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not lo <= value <= hi:
            return None, f"{event} needs a numeric value between {lo} and {hi}"
    else:
        return None, f"event must be one of {ATTEMPT_EVENTS + tuple(RATED_EVENTS)}"
    note = body.get("note")
    note = str(note)[:500] if note else None
    return {"participant_id": pid, "condition": condition, "task": task,
            "event": event, "value": value, "note": note}, None


def attempts(events: list[dict]) -> list[dict]:
    """Pair each start with the next done/fail for the same participant/condition/task."""
    open_: dict[tuple, dict] = {}
    out = []
    for e in sorted(events, key=lambda e: (e["ts"], e["id"])):
        key = (e["participant_id"], e["condition"], e["task"])
        if e["event"] == "start":
            open_[key] = {"participant_id": key[0], "condition": key[1], "task": key[2],
                          "start": e["ts"], "steps": 0}
        elif e["event"] == "step" and key in open_:
            open_[key]["steps"] += 1
        elif e["event"] in ("done", "fail") and key in open_:
            a = open_.pop(key)
            a["seconds"] = round(e["ts"] - a["start"], 2)
            a["success"] = e["event"] == "done"
            out.append(a)
    return out


def _pct(n: float, d: float) -> Optional[float]:
    return round(100.0 * n / d, 1) if d else None


STRESS_WINDOW_S = 600  # phone readings this long before a self-report are compared with it


def _ranks(xs: list[float]) -> list[float]:
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    ranks = [0.0] * len(xs)
    i = 0
    while i < len(order):  # average ranks for ties
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return ranks


def stress_validity(events: list[dict], readings: list[tuple[float, float]]) -> Optional[dict]:
    """Spearman correlation between self-reported stress and the phone's mean score in the
    STRESS_WINDOW_S before each report. None with fewer than 3 usable pairs."""
    pairs = []
    for e in events:
        if e["event"] not in ("stress_pre", "stress_post"):
            continue
        window = [s for t, s in readings if e["ts"] - STRESS_WINDOW_S <= t <= e["ts"]]
        if window:
            pairs.append((e["value"], mean(window)))
    if len(pairs) < 3:
        return None
    rx, ry = _ranks([p[0] for p in pairs]), _ranks([p[1] for p in pairs])
    mx, my = mean(rx), mean(ry)
    cov = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    var = (sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry)) ** 0.5
    return {"spearman": round(cov / var, 3) if var else None, "pairs": len(pairs)}


def compute_kpis(events: list[dict], reactions: dict[str, int],
                 stress_readings: Optional[list[tuple[float, float]]] = None) -> dict:
    att = attempts(events)
    per_task = {}
    reductions_time, reductions_steps = [], []
    for task in TASKS:
        row = {}
        for cond in CONDITIONS:
            ok = [a for a in att if a["task"] == task and a["condition"] == cond and a["success"]]
            row[cond] = {
                "attempts": sum(1 for a in att if a["task"] == task and a["condition"] == cond),
                "completed": len(ok),
                "median_seconds": median([a["seconds"] for a in ok]) if ok else None,
                "median_steps": median([a["steps"] for a in ok]) if ok else None,
            }
        b, f = row["baseline"], row["friday"]
        for metric, bucket, key in (("time", reductions_time, "median_seconds"),
                                    ("steps", reductions_steps, "median_steps")):
            r = (round(100.0 * (1 - f[key] / b[key]), 1)
                 if b[key] and f[key] is not None else None)
            row[f"{metric}_reduction_pct"] = r
            if r is not None:
                bucket.append(r)
        per_task[task] = row

    def completion(cond):
        a = [x for x in att if x["condition"] == cond]
        return _pct(sum(x["success"] for x in a), len(a))

    def rated(event, cond=None):
        return [e["value"] for e in events
                if e["event"] == event and (cond is None or e["condition"] == cond)]

    def stress_delta(cond):
        # per participant: post - pre within the condition (negative = calmer)
        deltas = []
        for pid in {e["participant_id"] for e in events if e["condition"] == cond}:
            pre = [e["value"] for e in events if e["participant_id"] == pid
                   and e["condition"] == cond and e["event"] == "stress_pre"]
            post = [e["value"] for e in events if e["participant_id"] == pid
                    and e["condition"] == cond and e["event"] == "stress_post"]
            if pre and post:
                deltas.append(post[-1] - pre[-1])
        return round(mean(deltas), 2) if deltas else None

    helpful, dismissed = reactions.get("helpful", 0), reactions.get("dismissed", 0)
    sat = rated("satisfaction", "friday")
    wtp = rated("wtp")
    effort = round(mean(reductions_time), 1) if reductions_time else None

    kpis = {
        "effort_reduction_pct": effort,
        "task_completion_pct": completion("friday"),
        # Relevance of AI actions = share of reacted-to cards the user marked helpful
        "ai_autonomy_pct": _pct(helpful, helpful + dismissed),
        "satisfaction_mean": round(mean(sat), 2) if sat else None,
        "willingness_to_pay_pct": _pct(sum(wtp), len(wtp)),
    }
    return {
        "participants": len({e["participant_id"] for e in events}),
        "kpis": kpis,
        "targets": TARGETS,
        "meets_target": {k: (v is not None and v >= TARGETS[k]) for k, v in kpis.items()},
        "supporting": {
            # How well the phone's stress score tracks what participants say (calibration evidence)
            "stress_validity": stress_validity(events, stress_readings or []),
            "step_reduction_pct": round(mean(reductions_steps), 1) if reductions_steps else None,
            "baseline_task_completion_pct": completion("baseline"),
            "stress_change_baseline": stress_delta("baseline"),
            "stress_change_friday": stress_delta("friday"),
            "card_reactions": reactions,
            "satisfaction_responses": len(sat),
            "wtp_responses": len(wtp),
        },
        "per_task": per_task,
        "method": __doc__.strip(),
    }

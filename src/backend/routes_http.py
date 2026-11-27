"""
FRIDAY - routes_http.py
REST endpoints: system, KPI logs, onboarding, privacy, user study, telemetry, transcription.
"""

from __future__ import annotations

import base64
import logging
import study
import time
from continuity import get_dynamic_pending_states
from datetime import datetime, timezone
from fastapi import APIRouter, File, HTTPException, Query, Request as FastAPIRequest, UploadFile
from fastapi.responses import FileResponse, Response
from hub_state import hub
from pathlib import Path
from config import settings
from runtime import android_connections, conn_mgr, laptop_connections, latest_contexts, recent_apps_history, recent_tabs_history, rt
from security import is_local_client, require_local
from typing import Optional

logger = logging.getLogger("friday.routes_http")
router = APIRouter()


@router.get("/health", tags=["system"])
async def health_check():
    """Server liveness check."""
    return {
        "status": "ok",
        "version": "1.0.0",
        "android_connections": len(android_connections),
        "laptop_connections": len(laptop_connections),
    }


@router.get("/api/status", tags=["system"])
async def agent_status(request: FastAPIRequest):
    """Return agent availability and memory store sizes."""
    require_local(request)
    return {
        "memory_count": rt.chroma.count() if rt.chroma else 0,
        "kpi_log_count": rt.db.count_logs() if rt.db else 0,
    }


@router.get("/api/logs", tags=["kpi"])
async def export_logs(
    request: FastAPIRequest,
    start_date: Optional[str] = Query(
        None, description="ISO date filter e.g. 2026-01-01"
    ),
    limit: int = Query(1000, le=10000),
):
    """
    Export KPI logs as JSON for judge verification.
    Filter by start_date (YYYY-MM-DD) and limit.
    """
    require_local(request)
    rows = rt.db.export_logs(start_date=start_date, limit=limit)
    return {"count": len(rows), "logs": rows}


@router.post("/api/onboarding/complete", tags=["onboarding"])
async def onboarding_complete(request: FastAPIRequest):
    """
    Receive onboarding completion notification from Android.
    Stores device config and enabled modules for session tracking.
    """
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    device_id = body.get("device_id", "unknown")
    enabled_modules = body.get("enabled_modules", [])
    modules_count = body.get("modules_enabled", 0)

    logger.info(
        f"Onboarding complete: device={device_id}, "
        f"modules_enabled={modules_count}, modules={enabled_modules}"
    )

    # Log to KPI database
    if rt.db:
        rt.db.log_session_event(
            session_id=f"onboarding_{device_id}",
            device_id=device_id,
            event_type="onboarding_complete",
            is_offline=False,
            latency_ms=0,
        )

    return {
        "status": "ok",
        "device_id": device_id,
        "modules_acknowledged": modules_count,
        "message": "Onboarding configuration received. FRIDAY backend ready.",
    }


@router.get("/api/my-data", tags=["privacy"])
async def my_data_summary(request: FastAPIRequest):
    """What FRIDAY has stored about the user, as counts per store."""
    require_local(request)
    return {"sqlite": rt.db.data_counts(), "memories": rt.chroma.count() if rt.chroma else 0}


@router.delete("/api/my-data", tags=["privacy"])
async def delete_my_data(request: FastAPIRequest):
    """Erase all personal data (logs, stress history, contexts, tabs, memories). Study events are kept."""
    require_local(request)
    deleted = rt.db.delete_personal_data()
    deleted["memories"] = rt.chroma.delete_all() if rt.chroma else 0
    conn_mgr.latest_contexts.clear()
    conn_mgr.recent_apps_history.clear()
    conn_mgr.recent_tabs_history.clear()
    hub.clear_continuity()
    logger.info(f"User data erased: {deleted}")
    return {"deleted": deleted}


@router.get("/study", tags=["study"], include_in_schema=False)
async def study_console(request: FastAPIRequest):
    require_local(request)
    return FileResponse(Path(__file__).parent / "static" / "study.html")


@router.get("/api/study/tasks", tags=["study"])
async def study_tasks(request: FastAPIRequest):
    require_local(request)
    return {"tasks": study.TASKS, "conditions": study.CONDITIONS}


@router.post("/api/study/event", tags=["study"])
async def study_event(request: FastAPIRequest):
    require_local(request)
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Body must be a JSON object")
    ev, err = study.validate_event(body)
    if err:
        raise HTTPException(status_code=422, detail=err)
    ts = time.time()
    event_id = rt.db.add_study_event(ts=ts, **ev)
    return {"id": event_id, "ts": ts, **ev}


@router.delete("/api/study/event/{event_id}", tags=["study"])
async def study_event_delete(event_id: int, request: FastAPIRequest):
    require_local(request)
    if not rt.db.delete_study_event(event_id):
        raise HTTPException(status_code=404, detail="No such event")
    return {"deleted": event_id}


@router.get("/api/study/events", tags=["study"])
async def study_events(request: FastAPIRequest):
    require_local(request)
    return {"events": rt.db.get_study_events()}


@router.get("/api/study/kpis", tags=["study"])
async def study_kpis(request: FastAPIRequest):
    require_local(request)
    return study.compute_kpis(rt.db.get_study_events(), rt.db.reaction_counts(), rt.db.stress_readings())


@router.get("/api/study/export.csv", tags=["study"])
async def study_export(request: FastAPIRequest):
    """Raw event log, the evidence behind every KPI."""
    require_local(request)
    import csv
    import io

    rows = rt.db.get_study_events()
    buf = io.StringIO()
    cols = ["id", "ts", "iso_time", "participant_id", "condition", "task", "event", "value", "note"]
    w = csv.DictWriter(buf, fieldnames=cols)
    w.writeheader()
    for r in rows:
        r["iso_time"] = datetime.fromtimestamp(r["ts"], timezone.utc).isoformat()
        w.writerow(r)
    return Response(
        buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="friday_study_events.csv"'},
    )


@router.get("/api/telemetry", tags=["telemetry"])
async def get_telemetry(request: FastAPIRequest, session_id: Optional[str] = Query(None)):
    """
    Get real-time telemetry data (stress, focus, tasks, media) for a session.
    """
    if not is_local_client(request):
        raise HTTPException(status_code=403, detail="Only available on the hub machine")
    ctx = None
    if session_id and session_id in latest_contexts:
        ctx = latest_contexts[session_id]
    elif latest_contexts:
        # fallback to the most recent context across all sessions
        ctx = list(latest_contexts.values())[-1]

    # Map context to the schema expected by content.js
    if ctx:
        sensor = ctx.get("sensor_data", {})
        user_state = ctx.get("user_state", {})

        # Focus efficiency from app switching (the phone has no real typo signal)
        app_switches = sensor.get("app_switches", 0)
        focus_efficiency = 100 - min(int(app_switches / 15 * 40), 90)

        active_task_payload = None  # the phone has no task source; kept for the extension's schema

        # Map media handoff
        media_handoff_payload = None
        last_phone_media = hub.last_phone_media
        if last_phone_media:
            media_handoff_payload = {
                "provider": last_phone_media.get("provider", "youtube"),
                "video_id": last_phone_media.get("video_id", ""),
                "title": last_phone_media.get("title", "YouTube Video"),
                "playback_timestamp_seconds": int(
                    last_phone_media.get("playback_timestamp_seconds", 0)
                ),
            }

        # Map active reading (page handoff from phone)
        active_reading_payload = None
        last_phone_page = hub.last_phone_page
        if last_phone_page:
            active_reading_payload = {
                "title": last_phone_page.get("title", "Active Webpage"),
                "timeLabel": "Resume reading",
                # Scroll position isn't tracked, so no progress is reported
                "completionPct": None,
                "url": last_phone_page.get("url", ""),
            }

        # Format recent apps list from history with relative times
        recent_apps = []
        for app in recent_apps_history:
            elapsed = int(time.time() - app["timestamp"])
            if elapsed < 60:
                time_str = "Just now"
            elif elapsed < 3600:
                time_str = f"{elapsed // 60}m ago"
            else:
                time_str = f"{elapsed // 3600}h ago"
            recent_apps.append(
                {
                    "name": app["name"],
                    "icon": app["icon"],
                    "time": time_str,
                    "color": app["color"],
                }
            )

        # Format recent tabs
        recent_tabs = []
        for tab in recent_tabs_history:
            recent_tabs.append(
                {"title": tab["title"], "url": tab["url"], "link": tab["link"]}
            )

        payload = {
            "stressScore": int(user_state.get("stress_score", 42)),
            "focusEfficiency": focus_efficiency,
            "activeTask": active_task_payload,
            "mediaHandoff": media_handoff_payload,
            "activeReading": active_reading_payload,
            "pendingStates": get_dynamic_pending_states(ctx),
            "recentApps": recent_apps,
            "recentTabs": recent_tabs,
        }
        return payload
    else:
        return {
            "stressScore": 42,
            "focusEfficiency": 100,
            "activeTask": None,
            "mediaHandoff": None,
            "activeReading": None,
            "pendingStates": [],
            "recentApps": [],
            "recentTabs": [],
        }


@router.post("/api/transcribe", tags=["voice"])
async def transcribe_audio(request: FastAPIRequest, file: UploadFile = File(...)):
    """
    HTTP endpoint for single-shot audio transcription.
    Upload an audio file and receive the transcribed text.
    """
    require_local(request)
    if rt.voice_agent is None:
        raise HTTPException(status_code=503, detail="Voice transcription unavailable")

    audio_data = await file.read()
    if len(audio_data) == 0:
        raise HTTPException(status_code=400, detail="Empty audio file")

    # Determine format from filename extension
    ext = file.filename.rsplit(".", 1)[-1].lower() if file.filename else "wav"

    result = await rt.voice_agent.transcribe_bytes(audio_data, source_format=ext)

    if result.get("error"):
        raise HTTPException(status_code=500, detail=result["error"])

    return {
        "text": result["text"],
        "duration_ms": result["duration_ms"],
    }


# ──────────────────────────────────────────────────────────────────────────────
# Pairing: the hub machine opens a PIN/QR window; the phone completes it once.
# ──────────────────────────────────────────────────────────────────────────────


@router.get("/pair", tags=["pairing"], include_in_schema=False)
async def pair_console(request: FastAPIRequest):
    require_local(request)
    return FileResponse(Path(__file__).parent / "static" / "pair.html")


@router.post("/api/pair/start", tags=["pairing"])
async def pair_start(request: FastAPIRequest):
    require_local(request)
    import io
    import qrcode
    import qrcode.image.svg
    from discovery import get_local_ip

    info = rt.pairing.start(f"ws://{get_local_ip()}:{settings.PORT}/ws/android")
    buf = io.BytesIO()
    qrcode.make(info["qr_payload"], image_factory=qrcode.image.svg.SvgPathImage).save(buf)
    return {**info, "qr_svg": buf.getvalue().decode()}


@router.post("/api/pair/complete", tags=["pairing"])
async def pair_complete(request: FastAPIRequest):
    """Called by the phone over the LAN. Wrong, expired or burnt PINs get a plain 403."""
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Body must be a JSON object")
    result = rt.pairing.complete(body.get("pin"), str(body.get("public_key") or ""))
    if result is None:
        raise HTTPException(status_code=403, detail="Pairing refused")
    device_id, secret = result
    rt.db.add_device(device_id, str(body.get("device_name") or "Phone"), secret, time.time())
    logger.info(f"Paired new device {device_id}")
    return {"device_id": device_id,
            "hub_public_key": base64.b64encode(rt.pairing.identity.public_der).decode(),
            "confirm": rt.pairing.confirm(secret, device_id)}


@router.get("/api/devices", tags=["pairing"])
async def list_devices(request: FastAPIRequest):
    require_local(request)
    return {"devices": rt.db.list_devices()}


@router.delete("/api/devices/{device_id}", tags=["pairing"])
async def revoke_device(device_id: str, request: FastAPIRequest):
    require_local(request)
    if not rt.db.revoke_device(device_id):
        raise HTTPException(status_code=404, detail="No such device")
    return {"revoked": device_id}

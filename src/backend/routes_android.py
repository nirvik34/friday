"""
FRIDAY - routes_android.py
The phone's WebSocket: signed snapshots in, continuity and commands out.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from cards import handle_card_event, record_reaction, validate_card_event
from config import settings
from continuity import push_laptop_leftover_notification, relay_live_telemetry, update_recent_apps, update_recent_tabs
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from hub_state import hub
from runtime import conn_mgr, laptop_connections, latest_contexts, recent_tabs_history, rt
from security import validate_context_object, verify_device, ws_origin_allowed

logger = logging.getLogger("friday.routes_android")
router = APIRouter()


async def execute_hub_context_summary_generation(raw_payload: str) -> str:
    """Rule-based digest for older app builds; current builds summarise on the phone."""
    # Rule-based fallback summary logic
    lines = [line.strip() for line in raw_payload.split("\n") if line.strip()]
    if not lines:
        return "You had no notifications during this period of inactivity."

    app_counts = {}
    for line in lines:
        if line.startswith("[App: ") and "]" in line:
            app_name = line.split("]")[0].replace("[App: ", "")
            # Get simpler app name
            app_name = app_name.split(".")[-1]
            app_counts[app_name] = app_counts.get(app_name, 0) + 1

    summary_parts = [f"{count} from {app}" for app, count in app_counts.items()]
    return (
        f"While you were away, you missed {len(lines)} updates: "
        + ", ".join(summary_parts)
        + "."
    )


@router.websocket("/ws/android")
async def android_ws(websocket: WebSocket):
    """
    Persistent WebSocket for Android sensor stream.

    Protocol:
      Android → Backend : JSON ContextObject (every 15 s or on event)
      Backend → Android : JSON response/action card
      Backend → Android : ACK every 100 messages
    """
    if not ws_origin_allowed(websocket):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    device_id = None
    msg_counter = 0

    logger.info("Android WebSocket connected")

    # On connect: send enriched LAPTOP_STATUS with last 3 recent_tabs so phone
    # immediately knows what the user left open on the laptop (device switch moment).
    try:
        await websocket.send_json(
            {
                "type": "LAPTOP_STATUS",
                "laptop_active": len(laptop_connections) > 0,
                "recent_tabs": [
                    {"title": tab["title"], "url": tab["url"], "link": tab["link"]}
                    for tab in recent_tabs_history[:3]
                ],
                "timestamp": int(time.time() * 1000),
            }
        )
    except Exception:
        pass

    # If laptop has leftover media/page, push the handoff notification immediately
    # so Android can surface it as a device-switch continuity alert.
    lm = hub.last_laptop_media
    lp = hub.last_laptop_page
    if lm or lp:
        try:
            await push_laptop_leftover_notification("connecting_device", websocket)
        except Exception as e:
            logger.warning(f"Failed to push leftover on connect: {e}")

    try:
        while True:
            raw = await asyncio.wait_for(websocket.receive_text(), timeout=60.0)

            # Parse
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                await websocket.send_json({"error": "invalid JSON"})
                continue

            # Every phone message is a signed envelope from a paired device:
            # {"device_id": "...", "signed_payload": "<JSON>", "hmac_signature": "<hex>"}
            # The signature covers the exact signed_payload string (no re-serialisation drift).
            if isinstance(data, dict) and "signed_payload" in data:
                signed = data.get("signed_payload") or ""
                if not (isinstance(signed, str) and verify_device(data.get("device_id"), signed.encode(), data.get("hmac_signature"))):
                    await websocket.send_json({"error": "signature invalid or device not paired"})
                    continue
                try:
                    data = json.loads(signed)
                except json.JSONDecodeError:
                    await websocket.send_json({"error": "invalid JSON"})
                    continue
            elif settings.ENFORCE_HMAC:
                await websocket.send_json({"error": "signature required: pair this phone at http://<hub>:8000/pair"})
                continue
            if not isinstance(data, dict):
                await websocket.send_json({"error": "invalid JSON"})
                continue

            # ── Handle feedback messages from Android RLHF ──
            msg_type = data.get("type", "")
            if msg_type == "feedback":
                action_id = data.get("action_id")
                user_reaction = data.get(
                    "user_reaction"
                )  # helpful / dismissed / ignored
                if action_id and user_reaction:
                    record_reaction(action_id, user_reaction)
                    logger.info(f"Android feedback: {action_id} → {user_reaction}")

                    if action_id.startswith("act_media_handoff"):
                        for sid, ctx in list(latest_contexts.items()):
                            sensor = ctx.get("sensor_data", {})
                            sensor["active_media"] = None
                        if hub.last_laptop_media:
                            hub.last_laptop_media = None
                    elif action_id.startswith("act_page_handoff"):
                        for sid, ctx in list(latest_contexts.items()):
                            sensor = ctx.get("sensor_data", {})
                            sensor["active_page"] = None
                        if hub.last_laptop_page:
                            hub.last_laptop_page = None
                continue

            if msg_type == "card_event":
                err = validate_card_event(data)
                if err:
                    await websocket.send_json({"error": f"invalid card_event: {err}"})
                else:
                    await handle_card_event(data.get("device_id") or device_id or "android", data)
                continue

            if msg_type == "LIVE_TRACKER_SIGNAL":
                logger.info(
                    f"Live tracker update: app={data.get('package_id')}"
                )
                continue

            if msg_type == "BATCH_SUMMARY_REQUEST":
                raw_payload = data.get("raw_payload", "")
                logger.info(
                    f"Batch summary request received. Length={len(raw_payload)}"
                )
                summary = await execute_hub_context_summary_generation(raw_payload)
                response_frame = {
                    "type": "INACTIVITY_DIGEST_RESPONSE",
                    "summary": summary,
                }
                await websocket.send_json(response_frame)
                continue

            if msg_type == "sync_request":
                logger.info("Sync request received from Android app")
                lm = hub.last_laptop_media
                lp = hub.last_laptop_page

                tasks = []
                if lm:
                    tasks.append((lm.get("timestamp", 0), "media", lm))
                if lp:
                    tasks.append((lp.get("timestamp", 0), "page", lp))

                if tasks:
                    tasks.sort(key=lambda x: x[0], reverse=True)
                    most_recent = tasks[0]

                    if most_recent[1] == "media":
                        lm = most_recent[2]
                        try:
                            payload = {
                                "type": "MEDIA_HANDOFF",
                                "action_id": f"act_media_handoff_{int(time.time())}",
                                "message": f"Resume watching: {lm.get('title')}",
                                "agent": "Continuity",
                                "score": 95.0,
                                "provider": "youtube",
                                "video_id": lm.get("video_id", ""),
                                "playback_timestamp_seconds": lm.get(
                                    "playback_timestamp_seconds", 0
                                ),
                                "timestamp": int(time.time() * 1000),
                            }
                            await websocket.send_json(payload)
                            logger.info(
                                "Sent last laptop media to Android sync request (most recent)"
                            )
                        except Exception as e:
                            logger.warning(
                                f"Failed to send media handoff during sync: {e}"
                            )
                    else:
                        lp = most_recent[2]
                        try:
                            payload = {
                                "type": "PAGE_HANDOFF",
                                "action_id": f"act_page_handoff_{int(time.time())}",
                                "message": f"Resume reading: {lp.get('title')}",
                                "agent": "Continuity",
                                "score": 95.0,
                                "url": lp.get("url", ""),
                                "timestamp": int(time.time() * 1000),
                            }
                            await websocket.send_json(payload)
                            logger.info(
                                "Sent last laptop page to Android sync request (most recent)"
                            )
                        except Exception as e:
                            logger.warning(
                                f"Failed to send page handoff during sync: {e}"
                            )
                continue

            # ── Handle individual sensor events (not full ContextObjects) ──
            # The Android side also sends raw events like app_switch,
            # typing_metrics, notification. Log them but don't orchestrate.
            if msg_type in (
                "app_switch",
                "typing_metrics",
                "notification",
                "biometric_baseline",
            ):
                logger.debug(f"Individual sensor event received: {msg_type}")
                if msg_type == "app_switch":
                    package_name = data.get("package_name") or data.get("package_id")
                    if package_name:
                        update_recent_apps(package_name)
                continue

            # Validate ContextObject schema
            ok, reason = validate_context_object(data)
            if not ok:
                logger.warning(f"Rejected ContextObject: {reason}")
                await websocket.send_json({"error": f"invalid ContextObject: {reason}"})
                continue

            device_id = data["metadata"]["device_id"]
            await conn_mgr.add_android(device_id, websocket)
            session_id = data["metadata"]["session_id"]

            # Replayed offline snapshots are history, not "now": record them but don't
            # overwrite live state, push handoffs or run the agents (a reconnect can replay
            # hundreds at once, which stalled the socket and spammed the laptop).
            if data.get("is_offline_replay", False):
                rt.db.log_session_event(
                    session_id=session_id,
                    device_id=device_id,
                    event_type="context_replayed",
                    is_offline=True,
                    latency_ms=0,
                )
                continue

            prev_context = latest_contexts.get(session_id)
            latest_contexts[session_id] = data
            # Every live reading is kept so the study can check the score against self-reports
            rt.db.log_stress(device_id, data["user_state"]["stress_score"])

            # Persist incoming context snapshot to SQLite
            if rt.db:
                import json as _json

                rt.db.save_context_snapshot(session_id, _json.dumps(data), time.time())

            # Extract focused app and active page/media from the context to keep recent histories up-to-date
            sensor = data.get("sensor_data", {})
            focused_app = sensor.get("focused_app")
            if focused_app:
                update_recent_apps(focused_app)
            active_page = sensor.get("active_page")
            if active_page:
                update_recent_tabs(active_page.get("title"), active_page.get("url"))
                hub.last_phone_page = active_page
            active_media = sensor.get("active_media")
            if active_media:
                hub.last_phone_media = active_media

            # Notify all connected laptops to refresh their UI
            for l_sid, l_ws in list(laptop_connections.items()):
                try:
                    await l_ws.send_json(
                        {
                            "type": "TELEMETRY_UPDATE",
                            "timestamp": int(time.time() * 1000),
                        }
                    )
                except Exception:
                    pass

            prev_sensor = prev_context.get("sensor_data", {}) if prev_context else {}
            prev_page = prev_sensor.get("active_page")

            # Transition: left a page on phone
            if prev_page and not active_page:
                title = prev_page.get("title", "Active Page")
                url = prev_page.get("url", "")
                action_id = f"act_page_handoff_{int(time.time())}"
                logger.info("Phone left a page -> pushing handoff to laptops")
                for l_sid, l_ws in list(laptop_connections.items()):
                    try:
                        payload = {
                            "type": "SHOW_CONTINUITY",
                            "action_id": action_id,
                            "url": url,
                            "content": {
                                "title": "Leftover Task on Phone",
                                "message": f"Resume reading: {title}",
                            },
                            "timestamp": int(time.time() * 1000),
                        }
                        await l_ws.send_json(payload)
                    except Exception as e:
                        logger.warning(
                            f"Failed to push page handoff to laptop {l_sid}: {e}"
                        )

            # Transition: left a video/media on phone
            prev_media = prev_sensor.get("active_media")
            active_media = sensor.get("active_media")
            if prev_media and not active_media:
                title = prev_media.get("title", "Active Video")
                vid = prev_media.get("video_id", "")
                playback_time = prev_media.get("playback_timestamp_seconds", 0)
                url = (
                    f"https://www.youtube.com/watch?v={vid}&t={playback_time}s"
                    if vid
                    else "https://www.youtube.com"
                )
                action_id = f"act_media_handoff_{int(time.time())}"
                logger.info("Phone left media -> pushing handoff to laptops")
                for l_sid, l_ws in list(laptop_connections.items()):
                    try:
                        payload = {
                            "type": "SHOW_CONTINUITY",
                            "action_id": action_id,
                            "url": url,
                            "content": {
                                "title": "Leftover Video on Phone",
                                "message": f"Resume watching: {title}",
                            },
                            "timestamp": int(time.time() * 1000),
                        }
                        await l_ws.send_json(payload)
                    except Exception as e:
                        logger.warning(
                            f"Failed to push media handoff to laptop {l_sid}: {e}"
                        )

            # Track offline replays
            is_offline_replay = data.get("is_offline_replay", False)

            # Log receipt
            rt.db.log_session_event(
                session_id=session_id,
                device_id=device_id,
                event_type="context_received",
                is_offline=is_offline_replay,
                latency_ms=0,
            )

            # The phone decides (LocalRules); the hub only relays live state to the laptop
            await relay_live_telemetry(data)

            # ACK every 100 messages
            msg_counter += 1
            if msg_counter % 100 == 0:
                await websocket.send_json({"type": "ACK", "count": msg_counter})

    except asyncio.TimeoutError:
        logger.warning("Android connection timed out (no heartbeat for 60 s)")
    except WebSocketDisconnect:
        logger.info(f"Android disconnected: {device_id}")
    except Exception as exc:
        logger.exception(f"Android WS error: {exc}")
    finally:
        if device_id:
            await conn_mgr.remove_android(device_id)

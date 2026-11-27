"""
FRIDAY - routes_laptop.py
The Chrome extension's WebSocket (hub machine only).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from cards import record_reaction
from continuity import broadcast_laptop_status
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from hub_state import hub
from runtime import conn_mgr, latest_contexts
from security import is_local_client, ws_origin_allowed

logger = logging.getLogger("friday.routes_laptop")
router = APIRouter()


@router.websocket("/ws/laptop")
async def laptop_ws(websocket: WebSocket):
    """
    Persistent WebSocket for Laptop (Chrome Extension) UI stream.

    Protocol:
      Backend  → Laptop : UICommand JSON (SHOW_CONTINUITY / SHOW_TOAST / …)
      Laptop   → Backend: user reaction JSON
    """
    # The extension runs on the hub machine; LAN devices must not receive handoffs
    if not ws_origin_allowed(websocket) or not is_local_client(websocket):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    session_id = None
    logger.info("Laptop WebSocket connected")

    try:
        # First message from laptop must identify its session
        raw = await asyncio.wait_for(websocket.receive_text(), timeout=30.0)
        data = json.loads(raw)
        session_id = data.get("session_id")
        if not session_id:
            session_id = f"laptop_{int(time.time())}"
        await conn_mgr.add_laptop(session_id, websocket)
        logger.info(f"Laptop registered session: {session_id}")
        await websocket.send_json({"type": "REGISTERED", "session_id": session_id})
        await broadcast_laptop_status()

        while True:
            raw = await asyncio.wait_for(websocket.receive_text(), timeout=120.0)
            reaction = json.loads(raw)

            # Handle telemetry updates from laptop
            msg_type = reaction.get("type")
            if msg_type == "LAPTOP_MEDIA_UPDATE":
                active_media = reaction.get("active_media")
                if active_media:
                    hub.last_laptop_media = active_media
                    logger.info("Updated last laptop media")

            elif msg_type == "LAPTOP_PAGE_UPDATE":
                active_page = reaction.get("active_page")
                if active_page:
                    hub.last_laptop_page = active_page
                    logger.info("Updated last laptop page")

            elif msg_type == "USER_FEEDBACK_LOOP":
                event_name = reaction.get("event")
                metadata = reaction.get("metadata") or {}
                logger.info(
                    f"User feedback loop: event={event_name}"
                )

                if event_name == "MEDIA_HANDOFF_EXECUTED":
                    vid = metadata.get("video_id")
                    for sid, ctx in list(latest_contexts.items()):
                        sensor = ctx.get("sensor_data", {})
                        am = sensor.get("active_media")
                        if am and am.get("video_id") == vid:
                            sensor["active_media"] = None
                    if (
                        hub.last_laptop_media
                        and hub.last_laptop_media.get("video_id") == vid
                    ):
                        hub.last_laptop_media = None
                    if (
                        hub.last_phone_media
                        and hub.last_phone_media.get("video_id") == vid
                    ):
                        hub.last_phone_media = None

                elif event_name == "PAGE_HANDOFF_EXECUTED":
                    url = metadata.get("url")
                    for sid, ctx in list(latest_contexts.items()):
                        sensor = ctx.get("sensor_data", {})
                        ap = sensor.get("active_page")
                        if ap and ap.get("url") == url:
                            sensor["active_page"] = None
                    if (
                        hub.last_laptop_page
                        and hub.last_laptop_page.get("url") == url
                    ):
                        hub.last_laptop_page = None
                    if (
                        hub.last_phone_page
                        and hub.last_phone_page.get("url") == url
                    ):
                        hub.last_phone_page = None

            # Handle user feedback / RLHF
            action_id = reaction.get("action_id")
            user_reaction = reaction.get(
                "user_reaction"
            )  # helpful / dismissed / ignored

            if action_id and user_reaction:
                record_reaction(action_id, user_reaction)
                logger.info(f"Feedback recorded: {action_id} → {user_reaction}")

                # Clear active phone tasks on reaction
                if action_id.startswith("act_media_handoff"):
                    if hub.last_phone_media:
                        hub.last_phone_media = None
                elif action_id.startswith("act_page_handoff"):
                    if hub.last_phone_page:
                        hub.last_phone_page = None

    except asyncio.TimeoutError:
        logger.warning(f"Laptop connection timed out: {session_id}")
    except WebSocketDisconnect:
        logger.info(f"Laptop disconnected: {session_id}")
    except Exception as exc:
        logger.exception(f"Laptop WS error: {exc}")
    finally:
        if session_id:
            await conn_mgr.remove_laptop(session_id)
            await broadcast_laptop_status()

"""
FRIDAY - continuity.py
Cross-device continuity: recent apps/tabs, laptop pushes, page/video handoffs.
"""

from __future__ import annotations

import logging
import time
from fastapi import WebSocket
from hub_state import hub
from runtime import android_connections, conn_mgr, laptop_connections, recent_tabs_history, rt
from typing import Optional

logger = logging.getLogger("friday.continuity")


async def broadcast_laptop_status():
    status_payload = {
        "type": "LAPTOP_STATUS",
        "laptop_active": len(laptop_connections) > 0,
        "recent_tabs": [
            {"title": tab["title"], "url": tab["url"], "link": tab["link"]}
            for tab in recent_tabs_history[:3]
        ],
        "timestamp": int(time.time() * 1000),
    }
    for dev_id, android_ws in list(android_connections.items()):
        try:
            await android_ws.send_json(status_payload)
        except Exception:
            pass


def get_app_details(package_name: str) -> dict:
    mapping = {
        "com.android.chrome": {
            "name": "Chrome",
            "icon": "language",
            "color": "#4285F4",
        },
        "com.sec.android.app.sbrowser": {
            "name": "Samsung Internet",
            "icon": "language",
            "color": "#0c32cf",
        },
        "org.mozilla.firefox": {
            "name": "Firefox",
            "icon": "language",
            "color": "#FF7139",
        },
        "com.google.android.youtube": {
            "name": "YouTube",
            "icon": "play_circle",
            "color": "#FF0000",
        },
        "com.google.android.gm": {
            "name": "Gmail",
            "icon": "drafts",
            "color": "#EA4335",
        },
        "com.whatsapp": {"name": "WhatsApp", "icon": "messages", "color": "#25D366"},
        "com.slack": {"name": "Slack", "icon": "category", "color": "#4A154B"},
        "com.android.settings": {
            "name": "Settings",
            "icon": "settings",
            "color": "#757575",
        },
        "com.friday.node": {"name": "FRIDAY", "icon": "category", "color": "#00E676"},
    }
    if package_name in mapping:
        return mapping[package_name].copy()

    # Generic fallback
    name = package_name.split(".")[-1].capitalize()
    return {"name": name, "icon": "category", "color": "#757575"}


def update_recent_apps(package_name: str):
    if not package_name:
        return
    details = get_app_details(package_name)
    details["timestamp"] = time.time()
    # Update in-memory cache
    conn_mgr.recent_apps_history[:] = [
        app for app in conn_mgr.recent_apps_history if app["name"] != details["name"]
    ]
    conn_mgr.recent_apps_history.insert(0, details)
    conn_mgr.recent_apps_history[:] = conn_mgr.recent_apps_history[:4]
    # Persist to SQLite
    if rt.db:
        rt.db.upsert_recent_app(
            name=details["name"],
            icon=details["icon"],
            color=details["color"],
            timestamp=details["timestamp"],
        )


def update_recent_tabs(title: str, url: str):
    if not url or not title:
        return
    # Clean up url format for display: e.g. remove protocol and long path
    try:
        from urllib.parse import urlparse

        parsed = urlparse(url)
        display_url = parsed.netloc + parsed.path
        if len(display_url) > 40:
            display_url = display_url[:37] + "..."
    except Exception:
        display_url = url

    details = {
        "title": title,
        "url": display_url,
        "link": url,
        "timestamp": time.time(),
    }
    # Update in-memory cache
    conn_mgr.recent_tabs_history[:] = [
        tab for tab in conn_mgr.recent_tabs_history if tab["link"] != url
    ]
    conn_mgr.recent_tabs_history.insert(0, details)
    conn_mgr.recent_tabs_history[:] = conn_mgr.recent_tabs_history[:3]
    # Persist to SQLite
    if rt.db:
        rt.db.upsert_recent_tab(
            title=title,
            url=display_url,
            link=url,
            timestamp=details["timestamp"],
        )


async def push_to_laptops(payload: dict):
    for l_sid, l_ws in list(laptop_connections.items()):
        try:
            await l_ws.send_json(payload)
        except Exception as e:
            logger.warning(f"Push to laptop {l_sid} failed: {e}")


def laptop_card(card: dict) -> dict:
    return {
        "type": "SHOW_CONTINUITY",
        "action_id": card["action_id"],
        "content": {"title": "FRIDAY", "message": card["message"], "score": card.get("score"),
                    "condition": card.get("condition"), "source_device": "android"},
    }


async def relay_live_telemetry(ctx: dict):
    """Interruption shield + live handoffs for the laptop extension (FRIDAY is single-user)."""
    sensor = ctx.get("sensor_data", {})
    await push_to_laptops({"type": "INTERRUPTION_SHIELD", "stress_score": ctx["user_state"]["stress_score"]})
    if sensor.get("active_media"):
        await push_to_laptops({"type": "MEDIA_HANDOFF", "active_media": sensor["active_media"]})
    if sensor.get("active_page"):
        await push_to_laptops({"type": "PAGE_HANDOFF", "active_page": sensor["active_page"]})


async def push_laptop_leftover_notification(device_id: str, android_ws: WebSocket):
    lm = hub.last_laptop_media
    lp = hub.last_laptop_page

    tasks = []
    if lm:
        vid = lm.get("video_id", "")
        m_url = f"https://www.youtube.com/watch?v={vid}" if vid else ""
        tasks.append((lm.get("timestamp", 0), "media", lm, m_url))
    if lp:
        tasks.append((lp.get("timestamp", 0), "page", lp, lp.get("url", "")))

    if not tasks:
        return

    tasks.sort(key=lambda x: x[0], reverse=True)
    ts, task_type, task_data, target_url = tasks[0]

    if target_url == conn_mgr.last_notified_laptop_url:
        return

    conn_mgr.last_notified_laptop_url = target_url
    conn_mgr.last_notified_laptop_timestamp = ts

    title = task_data.get(
        "title", "YouTube Video" if task_type == "media" else "Webpage"
    )
    update_recent_tabs(title, target_url)

    await broadcast_laptop_status()

    if task_type == "media":
        try:
            payload = {
                "type": "MEDIA_HANDOFF",
                "action_id": f"act_media_handoff_{int(time.time())}",
                "message": f"Resume watching: {title}",
                "agent": "Continuity",
                "score": 95.0,
                "provider": "youtube",
                "video_id": task_data.get("video_id", ""),
                "playback_timestamp_seconds": task_data.get(
                    "playback_timestamp_seconds", 0
                ),
                "timestamp": int(time.time() * 1000),
            }
            await android_ws.send_json(payload)
            logger.info(
                f"Pushed laptop media handoff to Android {device_id} on device switch"
            )
        except Exception as e:
            logger.warning(f"Failed to push media handoff on device switch: {e}")
    else:
        try:
            payload = {
                "type": "PAGE_HANDOFF",
                "action_id": f"act_page_handoff_{int(time.time())}",
                "message": f"Resume reading: {title}",
                "agent": "Continuity",
                "score": 95.0,
                "url": target_url,
                "timestamp": int(time.time() * 1000),
            }
            await android_ws.send_json(payload)
            logger.info(
                f"Pushed laptop page handoff to Android {device_id} on device switch"
            )
        except Exception as e:
            logger.warning(f"Failed to push page handoff on device switch: {e}")


def get_dynamic_pending_states(ctx: Optional[dict]) -> list[dict]:
    pending = []

    # 1. Last Phone Page (if present)
    last_phone_page = hub.last_phone_page
    if last_phone_page:
        pending.append(
            {
                "type": "drafts",
                "name": last_phone_page.get("title", "Active Webpage"),
                "status": "Left off on Phone",
                "link": last_phone_page.get("url", ""),
            }
        )

    # 2. Last Phone Media (if present)
    last_phone_media = hub.last_phone_media
    if last_phone_media:
        vid = last_phone_media.get("video_id")
        t = last_phone_media.get("playback_timestamp_seconds", 0)
        link = f"https://www.youtube.com/watch?v={vid}&t={t}s" if vid else ""
        time_str = f"Paused at {t // 60}:{t % 60:02d}" if t > 0 else "Ready to play"
        pending.append(
            {
                "type": "play_circle",
                "name": last_phone_media.get("title", "YouTube video"),
                "status": f"Left off on Phone • {time_str}",
                "link": link,
            }
        )

    # 3. Last Laptop Page (if present and not already in pending)
    last_laptop_page = hub.last_laptop_page
    if last_laptop_page:
        url = last_laptop_page.get("url")
        if url and not any(p["link"] == url for p in pending):
            pending.append(
                {
                    "type": "language",
                    "name": last_laptop_page.get("title", "Laptop Webpage"),
                    "status": "Left off on Laptop",
                    "link": url,
                }
            )

    # 4. Last Laptop Media (if present and not already in pending)
    last_laptop_media = hub.last_laptop_media
    if last_laptop_media:
        vid = last_laptop_media.get("video_id")
        t = last_laptop_media.get("playback_timestamp_seconds", 0)
        link = f"https://www.youtube.com/watch?v={vid}&t={t}s" if vid else ""
        if link and not any(p["link"] == link for p in pending):
            time_str = f"Paused at {t // 60}:{t % 60:02d}" if t > 0 else "Ready to play"
            pending.append(
                {
                    "type": "play_circle",
                    "name": last_laptop_media.get("title", "YouTube Video"),
                    "status": f"Left off on Laptop • {time_str}",
                    "link": link,
                }
            )

    return pending

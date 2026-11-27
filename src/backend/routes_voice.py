"""
FRIDAY - routes_voice.py
Voice/text queries: whisper transcription, crisis-first, exact commands; open questions go to the phone's LLM.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from cards import crisis_card
from config import settings
from continuity import laptop_card, push_to_laptops
from crisis import CRISIS_MESSAGE, detect_crisis
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from runtime import android_connections, latest_contexts, rt
from security import verify_device, ws_origin_allowed
from typing import Optional

logger = logging.getLogger("friday.routes_voice")
router = APIRouter()


@router.websocket("/ws/voice")
async def voice_ws(websocket: WebSocket):
    """
    WebSocket endpoint for streaming voice audio from Android.

    Protocol:
      Android → Backend : Binary audio frames (raw bytes)
      Android → Backend : JSON control messages:
        {"type": "voice_start", "format": "amr"} — begin recording
        {"type": "voice_end"}                     — finish recording, trigger transcription
      Backend → Android : JSON transcription result:
        {"type": "VOICE_TRANSCRIPTION", "text": "...", "duration_ms": 123}
    """
    if not ws_origin_allowed(websocket):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    logger.info("Voice WebSocket connected")

    audio_buffer = bytearray()
    source_format = "wav"
    authorized = not settings.ENFORCE_HMAC
    MAX_AUDIO_BYTES = 20 * 1024 * 1024  # ~10 min of compressed speech; stops memory exhaustion

    try:
        while True:
            message = await websocket.receive()

            if message.get("type") == "websocket.disconnect":
                logger.info("Voice WebSocket client disconnected cleanly")
                break

            if "bytes" in message and message["bytes"]:
                # Binary frame: accumulate audio data
                if not authorized:
                    continue
                if len(audio_buffer) + len(message["bytes"]) > MAX_AUDIO_BYTES:
                    await websocket.send_json({"type": "VOICE_ERROR", "error": "Recording too long"})
                    audio_buffer = bytearray()
                    continue
                audio_buffer.extend(message["bytes"])

            elif "text" in message and message["text"]:
                # JSON control message
                try:
                    data = json.loads(message["text"])
                except json.JSONDecodeError:
                    continue

                msg_type = data.get("type", "")

                if msg_type == "voice_start":
                    # Signed with the device's own key over "voice_start:<device_id>:<ts>"; ts must be fresh
                    ts, dev = data.get("ts"), data.get("device_id")
                    fresh = isinstance(ts, int) and abs(time.time() * 1000 - ts) < 60_000
                    if settings.ENFORCE_HMAC and not (
                        fresh and verify_device(dev, f"voice_start:{dev}:{ts}".encode(), data.get("sig"))
                    ):
                        await websocket.send_json({"type": "VOICE_ERROR", "error": "Unauthorized"})
                        authorized = False
                        continue
                    authorized = True
                    # New recording session — reset buffer
                    audio_buffer = bytearray()
                    fmt = str(data.get("format", "amr")).lower()
                    source_format = fmt if fmt.isalnum() and len(fmt) <= 5 else "amr"
                    logger.info(f"Voice recording started (format={source_format})")

                elif msg_type == "voice_end" and not authorized:
                    await websocket.send_json({"type": "VOICE_ERROR", "error": "Unauthorized"})

                elif msg_type == "voice_end":
                    # Recording finished — transcribe the buffer
                    if source_format == "text":
                        text_val = data.get("text", "")
                        result = {"text": text_val, "duration_ms": 0}
                    elif rt.voice_agent is None:
                        # Typed queries still work without whisper.cpp
                        await websocket.send_json(
                            {"type": "VOICE_ERROR", "error": "Voice transcription unavailable"}
                        )
                        continue
                    else:
                        if len(audio_buffer) == 0:
                            await websocket.send_json(
                                {
                                    "type": "VOICE_TRANSCRIPTION",
                                    "text": "",
                                    "duration_ms": 0,
                                    "error": "Empty audio buffer",
                                }
                            )
                            continue

                        logger.info(
                            f"Voice recording ended ({len(audio_buffer)} bytes). Transcribing..."
                        )
                        result = await rt.voice_agent.transcribe_bytes(
                            bytes(audio_buffer), source_format=source_format
                        )

                    voice_response, local_prompt = "", None
                    if result["text"]:
                        logger.info(f"Voice text received ({len(result['text'])} chars)")
                        voice_response, local_prompt = await generate_voice_response(
                            result["text"]
                        )

                    response = {
                        "type": "VOICE_TRANSCRIPTION",
                        "text": result["text"],
                        "response": voice_response,
                        "duration_ms": result["duration_ms"],
                    }
                    if local_prompt:
                        # The phone generates the answer with its on-device model
                        response["local_llm_prompt"] = local_prompt
                    if result.get("error"):
                        response["error"] = result["error"]

                    await websocket.send_json(response)

                    # Reset buffer for next recording
                    audio_buffer = bytearray()

    except WebSocketDisconnect:
        logger.info("Voice WebSocket disconnected")
    except Exception as exc:
        logger.exception(f"Voice WS error: {exc}")


async def send_crisis_card_to_phones():
    """Crisis cards go to every phone so they surface as a notification, not just a voice reply."""
    card = crisis_card()
    await push_to_laptops(laptop_card(card))
    for dev_id, ws in list(android_connections.items()):
        try:
            await ws.send_json(card)
        except Exception as e:
            logger.warning(f"Crisis card delivery to {dev_id} failed: {e}")


def detect_focus_intent(text_lower: str) -> Optional[bool]:
    """True = enable focus, False = disable, None = not a focus command."""
    # Whole phrases only: "how's my focus?" / "my commute" must not silence the phone
    if re.search(r"\b(unmute|stop focus|end focus|focus off|turn off focus)\b", text_lower):
        return False
    if re.search(r"\b(mute|silence|do not disturb|focus mode|turn on focus|start focus)\b", text_lower):
        return True
    return None


async def set_phone_focus_mode(enabled: bool) -> str:
    """Send FOCUS_MODE to every connected phone; the reply only claims what was delivered."""
    delivered = 0
    for dev_id, ws in list(android_connections.items()):
        try:
            await ws.send_json({"type": "FOCUS_MODE", "enabled": enabled})
            delivered += 1
        except Exception as e:
            logger.warning(f"FOCUS_MODE delivery to {dev_id} failed: {e}")
    if not delivered:
        return "I couldn't reach your phone, so focus mode wasn't changed."
    if enabled:
        return "Switching your phone to priority-only notifications. Say 'end focus' to turn it off."
    return "Focus mode is off; all notifications are back on."


def build_daily_brief() -> str:
    """Brief built only from logged data for today (UTC)."""
    if rt.db is None:
        return "I don't have any data logged yet."
    st = rt.db.daily_brief_stats()
    if not st["stress_samples"] and not st["cards_shown"]:
        return "Nothing has been logged today yet, so there's no brief to give."
    return (
        f"Today: average stress {st['avg_stress']:.0f}/100 over {st['stress_samples']} readings. "
        f"I surfaced {st['cards_shown']} suggestions ({st['helpful']} marked helpful)."
    )


LOCAL_LLM_FALLBACK = (
    "I can't answer that without the on-device model. I can still tell you your status, "
    "recall memories, give today's brief, or turn focus mode on and off."
)


async def generate_voice_response(text: str) -> tuple[str, Optional[str]]:
    """
    Returns (response, local_llm_prompt). The hub never runs an LLM: commands, status,
    memories and the brief are answered here exactly; anything open-ended comes back with
    a prompt for the phone's on-device model, and `response` is shown if that model is missing.
    """
    answer = await _deterministic_voice_reply(text)
    if answer is not None:
        return answer, None
    prompt = (
        "You are FRIDAY, a warm, concise assistant running on the user's own phone. "
        "Answer in 1 or 2 short sentences. Use the context only if it helps. "
        "Never claim you performed an action (muting, scheduling, sending, etc.); you can only answer.\n\n"
        f"Context:\n{_telemetry_context_text()}\n\nUser: {text}"
    )
    return LOCAL_LLM_FALLBACK, prompt


def _telemetry_context_text() -> str:
    if not latest_contexts:
        return "No live context available."
    ctx = list(latest_contexts.values())[-1]
    sensor = ctx.get("sensor_data", {})
    return (
        f"- Location: {sensor.get('location', 'unknown')}\n"
        f"- Stress score: {ctx.get('user_state', {}).get('stress_score', 'unknown')}/100\n"
        f"- App switches (15 min): {sensor.get('app_switches', 0)}\n"
        f"- Notifications: {sensor.get('notification_count', 0)}"
    )


async def _deterministic_voice_reply(text: str) -> Optional[str]:
    """Answers that must be exact (actions, data). None = open-ended, needs the phone's LLM."""
    # 1. Compile active telemetry context
    loc = "home"
    stress = 42

    if latest_contexts:
        try:
            ctx = list(latest_contexts.values())[-1]
            sensor = ctx.get("sensor_data", {})
            user_state = ctx.get("user_state", {})
            loc = sensor.get("location", "home")
            stress = user_state.get("stress_score", 42)

        except Exception as exc:
            logger.warning(f"Failed to compile telemetry context: {exc}")

    if detect_crisis(text):
        await send_crisis_card_to_phones()
        return CRISIS_MESSAGE

    text_lower = text.lower()
    focus = detect_focus_intent(text_lower)
    if focus is not None:
        return await set_phone_focus_mode(focus)
    if "brief" in text_lower or "how was my day" in text_lower:
        return build_daily_brief()

    # 2. Check if the voice command is asking to retrieve memories
    is_memory_query = any(
        kw in text_lower
        for kw in [
            "memory",
            "remember",
            "recall",
            "history",
            "past",
            "episodes",
            "what did i do",
            "what was i doing",
            "last time",
        ]
    )

    retrieved_memories = []
    if is_memory_query and rt.chroma:
        try:
            # We clean up common request phrases to perform a better semantic query
            query_term = text
            for kw in [
                "fetch data from memory",
                "fetch from memory",
                "query memory",
                "tell me my memory",
                "retrieve memory",
            ]:
                if kw in query_term.lower():
                    query_term = query_term.lower().replace(kw, "").strip()
            if not query_term:
                query_term = "work stress tasks activities"

            logger.info("Querying Chroma for voice assistant")
            results = await asyncio.to_thread(
                rt.chroma.query_memories, query_text=query_term, n_results=3
            )
            if results:
                retrieved_memories = results
        except Exception as exc:
            logger.warning(f"Failed to query Chroma in voice response: {exc}")

    # 4. Smart, high-fidelity fallback responder (No robotic "I heard you say... I'm processing it now")
    if is_memory_query:
        if retrieved_memories:
            top_mem = retrieved_memories[0].get("text", "")
            if len(retrieved_memories) > 1:
                second_mem = retrieved_memories[1].get("text", "")
                return f"I retrieved a couple of past episodes. Specifically: '{top_mem}', and another record says: '{second_mem}'."
            else:
                return f"According to your past memories, '{top_mem}'."
        else:
            return "I searched your past memory records but did not find any relevant episodes matching that query."

    is_status_query = any(
        kw in text_lower
        for kw in [
            "status",
            "stress",
            "how am i",
            "current state",
            "how is it going",
            "active task",
            "metric",
        ]
    )
    if is_status_query:
        if stress > 60:
            return f"Your current stress is elevated at {stress}/100 while at {loc}. I suggest pausing for a moment to take a deep breath."
        else:
            return f"You are currently at {loc} with a healthy stress score of {stress}/100."

    return None

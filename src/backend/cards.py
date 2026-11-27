"""
FRIDAY - cards.py
Cards are decided on the phone; here they are validated, logged, shown on the laptop and remembered.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from continuity import laptop_card, push_to_laptops
from crisis import CRISIS_MESSAGE
from datetime import datetime, timezone
from hub_state import hub
from runtime import laptop_connections, latest_contexts, rt
from typing import Optional

logger = logging.getLogger("friday.cards")


_bg_tasks: set = set()  # strong refs to fire-and-forget tasks


_CARD_FIELDS = {"action_id": str, "message": str, "agent": str, "condition": str,
                "score": (int, float), "stress_score": (int, float)}


def validate_card_event(d: dict) -> Optional[str]:
    for key, kind in _CARD_FIELDS.items():
        v = d.get(key)
        if isinstance(v, bool) or not isinstance(v, kind):
            return f"{key} missing or wrong type"
    if not d["action_id"] or len(d["action_id"]) > 128 or len(d["message"]) > 500:
        return "field too long"
    return None


async def handle_card_event(device_id: str, card: dict):
    """Log the phone's card for KPIs, show it on the laptop, and remember it."""
    log_id = rt.db.log_kpi(user_id=device_id, stress_score=card["stress_score"], suggested_action=card["message"],
                        response_score=card["score"], user_reaction=None, agent_type=card["agent"])
    hub.pending_cards[card["action_id"]] = log_id
    while len(hub.pending_cards) > 500:  # reactions only arrive for recent cards
        hub.pending_cards.pop(next(iter(hub.pending_cards)))
    await push_to_laptops(laptop_card(card))
    if rt.chroma:
        loc = (list(latest_contexts.values())[-1].get("sensor_data", {}).get("location", "unknown")
               if latest_contexts else "unknown")
        task = asyncio.create_task(asyncio.to_thread(
            rt.chroma.add_memory,
            doc_id=card["action_id"],
            text=f"[{datetime.now(timezone.utc).isoformat()}] Stress={card['stress_score']} Location={loc} Action: {card['message'][:100]}",
            metadata={"device_id": device_id, "stress_score": str(card["stress_score"]), "location": loc,
                      "action": card["message"], "agent": card["agent"]},
        ))
        _bg_tasks.add(task)
        task.add_done_callback(_bg_tasks.discard)


def record_reaction(action_id: str, reaction: str):
    log_id = hub.pending_cards.pop(action_id, None)
    if log_id:
        rt.db.update_reaction(log_id=log_id, reaction=reaction)


def crisis_card() -> dict:
    card = {"type": "FRIDAY_CARD", "action_id": f"act_crisis_{uuid.uuid4().hex[:12]}", "score": 100.0,
            "condition": "crisis", "message": CRISIS_MESSAGE, "agent": "wellbeing",
            "timestamp": int(time.time() * 1000), "laptop_active": len(laptop_connections) > 0}
    logger.warning("CRISIS signal — helpline card sent")
    rt.db.log_kpi(user_id="voice", stress_score=100, suggested_action="[CRISIS_HELPLINE]",
               response_score=100.0, user_reaction=None, agent_type="wellbeing")
    return card

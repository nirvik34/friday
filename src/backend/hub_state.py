"""
FRIDAY - hub_state.py
Everything the hub remembers between messages, in one explicit place (previously
attributes bolted onto the orchestrator object at startup).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class HubState:
    # Cross-device continuity: what each device was last reading/watching
    last_laptop_media: Optional[dict] = None
    last_laptop_page: Optional[dict] = None
    last_phone_media: Optional[dict] = None
    last_phone_page: Optional[dict] = None
    # Cards the phone delivered: action_id → kpi_logs row, so reactions can be recorded
    pending_cards: dict[str, int] = field(default_factory=dict)

    def clear_continuity(self) -> None:
        self.last_laptop_media = self.last_laptop_page = None
        self.last_phone_media = self.last_phone_page = None


hub = HubState()

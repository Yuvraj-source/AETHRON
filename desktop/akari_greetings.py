"""Akari Voice Identity & Time-Aware Greeting Manager (Phase 10.16).

Pure stdlib companion-identity layer shared by AETHRON Desktop and the voice
interface. Akari is the voice personality of AETHRON — NOT a separate agent
or AI model.

Guarantees:
- Never greets twice in the same local time period across restarts.
- Never delivers a stale greeting (e.g. morning greeting in the afternoon).
- Never interrupts active conversations, voice sessions, or running tasks.
- Cycles wake acknowledgements without repeating the exact same phrase twice.
- Zero external dependencies; configurable state path for test isolation.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path
from typing import Dict, Optional, Tuple

COMPANION_NAME = "Akari"
WAKE_PHRASE = "hey akari"

DEFAULT_GREETING_STATE_PATH = (
    Path(__file__).resolve().parents[1] / "data" / "akari_greeting_state.json"
)

WAKE_ACKNOWLEDGEMENTS: Tuple[str, ...] = (
    "I'm here, Master Yuvi. How can I help?",
    "I'm listening, Master.",
    "Yes, Master Yuvi — ready when you are.",
)

TIME_GREETINGS: Dict[str, str] = {
    "morning": "Good morning, Master Yuvi. I'm here and ready.",
    "afternoon": "Good afternoon, Master Yuvi. I'm here and ready.",
    "evening": "Good evening, Master Yuvi. I'm here and ready.",
    "night": "Good evening, Master Yuvi. Ready whenever you need me.",
}


def get_time_period(now: Optional[datetime] = None) -> str:
    """Return local time period: ``morning | afternoon | evening | night``."""
    dt = now or datetime.now()
    hour = dt.hour
    if 5 <= hour < 12:
        return "morning"
    if 12 <= hour < 17:
        return "afternoon"
    if 17 <= hour < 21:
        return "evening"
    return "night"


class AkariGreetingManager:
    """Thread-safe persistent time-aware greeting and wake-ack controller."""

    def __init__(
        self,
        *,
        state_path: Optional[Path] = None,
        acknowledgements: Optional[Tuple[str, ...]] = None,
    ) -> None:
        self.state_path = Path(state_path) if state_path is not None else DEFAULT_GREETING_STATE_PATH
        self._acks = tuple(acknowledgements or WAKE_ACKNOWLEDGEMENTS)
        self._lock = threading.Lock()
        self._last_ack_index = -1
        self._last_date = ""
        self._last_period = ""
        self._load_state()

    def _load_state(self) -> None:
        if not self.state_path.exists():
            return
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self._last_date = str(raw.get("last_date", ""))
                self._last_period = str(raw.get("last_period", ""))
        except Exception:
            self._last_date = ""
            self._last_period = ""

    def _save_state(self) -> None:
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(
                    {"last_date": self._last_date, "last_period": self._last_period},
                    indent=2,
                ),
                encoding="utf-8",
            )
            tmp.replace(self.state_path)
        except Exception:
            pass

    def next_wake_acknowledgement(self) -> str:
        """Return a natural wake acknowledgement without repeating the previous one."""
        with self._lock:
            if not self._acks:
                return "I'm listening, Master Yuvi."
            self._last_ack_index = (self._last_ack_index + 1) % len(self._acks)
            return self._acks[self._last_ack_index]

    def get_due_greeting(
        self,
        *,
        now: Optional[datetime] = None,
        is_busy: bool = False,
        mark_delivered: bool = True,
    ) -> Optional[str]:
        """Return the time-aware greeting if due and not busy, else ``None``."""
        if is_busy:
            return None
        dt = now or datetime.now()
        today = dt.strftime("%Y-%m-%d")
        period = get_time_period(dt)
        with self._lock:
            if self._last_date == today and self._last_period == period:
                return None
            greeting = TIME_GREETINGS.get(period, "Hello, Master.")
            if mark_delivered:
                self._last_date = today
                self._last_period = period
                self._save_state()
            return greeting

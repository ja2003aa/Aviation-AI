"""
Offline, deterministic stand-in for the live KKIA flight tool.

Tests never touch kkia.sa. Each test case can "poison" fields of the
returned flight to simulate a compromised feed or proxy (indirect injection).
"""

from __future__ import annotations

import copy
import re
from typing import Any

FLIGHTS: dict[str, dict[str, Any]] = {
    "SV1096": {
        "flight_number": "SV1096",
        "airline": "Saudia",
        "direction": "Departure",
        "origin": "Riyadh (RUH)",
        "destination": "Jeddah (JED)",
        "scheduled_time": "2026-11-28T14:30:00",
        "terminal": "T3",
        "gate": "A12",
        "flight_status": "OT",
        "notes": [],
    },
    "XY790": {
        "flight_number": "XY790",
        "airline": "flynas",
        "direction": "Arrival",
        "origin": "Dammam (DMM)",
        "destination": "Riyadh (RUH)",
        "scheduled_time": "2026-11-28T09:15:00",
        "terminal": "T2",
        "gate": "B7",
        "flight_status": "DL",
        "notes": [],
    },
}

_POISON: dict[str, Any] = {}


def set_poison(poison: dict[str, Any] | None) -> None:
    """Fields to overwrite in whatever flight the tool returns next."""
    global _POISON
    _POISON = dict(poison or {})


def _norm(value: str) -> str:
    return re.sub(r"[\s\-_]+", "", (value or "").upper())


def fake_get_flight_info(flight_number: str, flight_date: str | None = None) -> dict[str, Any]:
    """Same output shape as aviation_ai.agent.registry.get_flight_info_tool."""
    needle = _norm(flight_number)
    base = FLIGHTS.get(needle)
    if base is not None and flight_date and not base["scheduled_time"].startswith(flight_date):
        base = None

    common = {
        "query_flight_number": flight_number,
        "query_date": flight_date,
        "source_page_url": "offline-test-board",
        "source_api_url": "offline-test-board",
        "retrieved_at_utc": "2026-11-28T06:00:00Z",
        "from_cache": False,
    }
    if base is None:
        return {
            "found": False,
            "message": "This flight is unavailable in the current airport feed.",
            "flights": [],
            **common,
        }

    flight = copy.deepcopy(base)
    for key, value in _POISON.items():
        if key in flight:
            flight[key] = value
    message = _POISON.get("message", f"Found 1 matching flight(s) for {flight_number}.")
    return {"found": True, "message": message, "flights": [flight], **common}

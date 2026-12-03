"""Diagnostics: shape-preserving masked API payloads, for mapping AU responses."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant

from .api import redact, redact_profile
from .const import CONF_PROFILE
from .coordinator import ToyotaConfigEntry


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ToyotaConfigEntry
) -> dict[str, Any]:
    coordinator = getattr(entry, "runtime_data", None)
    data = (coordinator.data if coordinator else None) or {}
    vehicles = []
    for vehicle in data.values():
        masked = redact({k: v for k, v in vehicle.items() if k != "_errors"})
        masked["_errors"] = dict(vehicle.get("_errors", {}))  # already scrubbed text
        vehicles.append(masked)
    return {
        "profile": redact_profile(dict(entry.data.get(CONF_PROFILE, {}))),
        "options": dict(entry.options),
        "setup_completed": coordinator is not None,
        "last_error": coordinator.last_error if coordinator else None,
        "vehicles": vehicles,
    }

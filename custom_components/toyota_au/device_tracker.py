"""Last reported parking location. Disabled by default: enabling it puts the
car's position into your Home Assistant history.

Australian cars report position inside the telemetry, status and EV
responses, so no separate location request is needed.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.device_tracker import SourceType, TrackerEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import ToyotaConfigEntry
from .entity import ToyotaEntity, add_entities_as_data_arrives, dig

_POSITIONS = (
    "telemetry.vehicleLocation",
    "status.status",
    "electric.positionInfo",
    "location.vehicleLocation",
)


def position(data: dict[str, Any]) -> tuple[float, float] | None:
    """First usable (lat, lon) among the known places; 0,0 means no fix."""
    for path in _POSITIONS:
        node = dig(data, path)
        if not isinstance(node, dict):
            continue
        try:
            lat, lon = float(node.get("latitude")), float(node.get("longitude"))
        except (TypeError, ValueError):
            continue
        if isinstance(node.get("latitude"), bool):
            continue
        if (lat, lon) != (0.0, 0.0) and -90 <= lat <= 90 and -180 <= lon <= 180:
            return lat, lon
    return None


async def async_setup_entry(
    hass: HomeAssistant, entry: ToyotaConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator = entry.runtime_data

    def build(vin: str, data: dict[str, Any]):
        if position(data) is not None:
            yield "location", lambda: ToyotaTracker(coordinator, vin, "location")

    add_entities_as_data_arrives(entry, async_add_entities, build)


class ToyotaTracker(ToyotaEntity, TrackerEntity):
    _attr_translation_key = "location"
    _attr_source_type = SourceType.GPS
    _attr_entity_registry_enabled_default = False

    @property
    def available(self) -> bool:
        return super().available and position(self.vehicle_data) is not None

    @property
    def latitude(self) -> float | None:
        found = position(self.vehicle_data)
        return found[0] if found else None

    @property
    def longitude(self) -> float | None:
        found = position(self.vehicle_data)
        return found[1] if found else None

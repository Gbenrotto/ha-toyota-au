"""Picture of the car, as Toyota renders it for the app (from the vehicle list)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.image import ImageEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import ToyotaConfigEntry, ToyotaCoordinator
from .entity import ToyotaEntity, add_entities_as_data_arrives


def image_url(data: dict[str, Any]) -> str | None:
    vehicle = data.get("vehicle") or {}
    for key in ("image", "stockPicReference"):
        url = vehicle.get(key)
        if isinstance(url, str) and url.lower().startswith("https://"):
            return url
    return None


async def async_setup_entry(
    hass: HomeAssistant, entry: ToyotaConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator = entry.runtime_data

    def build(vin: str, data: dict[str, Any]):
        if image_url(data):
            yield "vehicle_image", lambda: ToyotaVehicleImage(coordinator, vin, "vehicle_image")

    add_entities_as_data_arrives(entry, async_add_entities, build)


class ToyotaVehicleImage(ToyotaEntity, ImageEntity):
    _attr_translation_key = "vehicle_image"

    def __init__(self, coordinator: ToyotaCoordinator, vin: str, key: str) -> None:
        ToyotaEntity.__init__(self, coordinator, vin, key)
        ImageEntity.__init__(self, coordinator.hass)
        self._url = image_url(coordinator.data[vin])
        self._attr_image_url = self._url
        self._attr_image_last_updated = dt_util.utcnow()

    def _handle_coordinator_update(self) -> None:
        url = image_url(self.vehicle_data)
        if url and url != self._url:
            self._url = url
            self._attr_image_url = url
            self._attr_image_last_updated = dt_util.utcnow()
            self._cached_image = None
        super()._handle_coordinator_update()

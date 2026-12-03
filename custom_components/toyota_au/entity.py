"""Shared entity base and data helpers."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER
from .coordinator import ToyotaConfigEntry, ToyotaCoordinator


def dig(data: dict[str, Any] | None, path: str) -> Any:
    """Follow a dotted path through nested dicts; None if anything is missing."""
    cur: Any = data
    for part in path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


def first(data: dict[str, Any] | None, paths: tuple[str, ...]) -> Any:
    """First non-None value among candidate paths."""
    for path in paths:
        if (value := dig(data, path)) is not None:
            return value
    return None


def endpoint_available(data: dict[str, Any], paths: tuple[str, ...]) -> bool:
    """True if any endpoint feeding these paths returned a payload."""
    return any(data.get(p.split(".", 1)[0]) is not None for p in paths)


def add_entities_as_data_arrives(
    entry: ToyotaConfigEntry,
    async_add_entities: AddEntitiesCallback,
    build: Callable[[str, dict[str, Any]], Iterable[tuple[str, Callable[[], Entity]]]],
) -> None:
    """Create entities now, and later for data that only shows up on a later poll.

    An endpoint that fails at startup (or a door the car has not reported yet)
    must not need a manual reload to appear.
    """
    coordinator = entry.runtime_data
    known: set[str] = set()

    @callback
    def _sync() -> None:
        new: list[Entity] = []
        for vin, data in (coordinator.data or {}).items():
            for key, factory in build(vin, data):
                uid = f"{vin}_{key}"
                if uid not in known:
                    known.add(uid)
                    new.append(factory())
        if new:
            async_add_entities(new)

    _sync()
    entry.async_on_unload(coordinator.async_add_listener(_sync))


class ToyotaEntity(CoordinatorEntity[ToyotaCoordinator]):
    """Base entity bound to one VIN."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: ToyotaCoordinator, vin: str, key: str) -> None:
        super().__init__(coordinator)
        self._vin = vin
        self._attr_unique_id = f"{vin}_{key}"
        vehicle = coordinator.data[vin].get("vehicle", {})
        model = first(
            vehicle,
            ("displayModelDescription", "carModelName", "modelDescription", "modelName"),
        )
        model = str(model) if isinstance(model, (str, int)) else None
        nickname = vehicle.get("nickName")
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, vin)},
            manufacturer=MANUFACTURER,
            model=model,
            name=(nickname if isinstance(nickname, str) and nickname else None)
            or model
            or f"Toyota {vin[-4:]}",
        )

    @property
    def vehicle_data(self) -> dict[str, Any]:
        return self.coordinator.data.get(self._vin, {})

    @property
    def available(self) -> bool:
        return super().available and self._vin in self.coordinator.data

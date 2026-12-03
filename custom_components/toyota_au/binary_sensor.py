"""Binary sensors for Toyota AU: charging, plug, doors, locks, windows.

Australian cars report doors and locks as a list of categories ("Driver
Side", "Passenger Side", "Other"), each with sections ("Door", "Window",
"Hood", "Hatch", ...) whose values read "Open"/"Closed" and
"Locked"/"Unlocked". Sensors are created for whatever this car reports.
European-style fields (status.doors.*) are still understood as a fallback.

Two summary sensors ("Locks", "Doors and windows") are enabled by default;
per-item lock and window sensors are created disabled to keep the device
page short.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import ToyotaConfigEntry, ToyotaCoordinator
from .entity import ToyotaEntity, add_entities_as_data_arrives, dig, first
from .sensor import PLUG_CHARGING, PLUG_PLUGGED_IN

_ON = {
    BinarySensorDeviceClass.DOOR: {"open", "opened", "ajar"},
    BinarySensorDeviceClass.WINDOW: {"open", "opened"},
    BinarySensorDeviceClass.OPENING: {"open", "opened", "ajar"},
    BinarySensorDeviceClass.LOCK: {"unlocked", "unlock"},
    BinarySensorDeviceClass.BATTERY_CHARGING: {"charging"},
}
_OFF = {
    BinarySensorDeviceClass.DOOR: {"closed", "close"},
    BinarySensorDeviceClass.WINDOW: {"closed", "close"},
    BinarySensorDeviceClass.OPENING: {"closed", "close"},
    BinarySensorDeviceClass.LOCK: {"locked", "lock"},
}
_LOCK_WORDS = {"locked", "lock", "unlocked", "unlock"}
_OPEN_WORDS = {"open", "opened", "ajar", "closed", "close"}

_STATUS_LIST = "status.status.vehicleStatus"
_PLUG = ("electric.vehicleInfo.chargeInfo.plugStatus",
         "status.electricStatus.vehicleInfo.chargeInfo.plugStatus")


def _state(raw: Any, device_class: BinarySensorDeviceClass) -> bool | None:
    """Map a raw status word to on/off, or None when unrecognised."""
    if raw is None or isinstance(raw, (dict, list)):
        return None
    value = str(raw).strip().lower()
    if value in _ON[device_class]:
        return True
    if device_class is BinarySensorDeviceClass.BATTERY_CHARGING:
        return False
    return False if value in _OFF[device_class] else None


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def parse_status_list(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Flatten the AU status list into {slug: {name, kind, open, lock}}.

    kind is the section class ("window" for windows, else "door").
    open/lock hold the raw words found (or None).
    """
    out: dict[str, dict[str, Any]] = {}
    categories = dig(data, _STATUS_LIST)
    if not isinstance(categories, list):
        return out
    for category in categories:
        if not isinstance(category, dict):
            continue
        cat = str(category.get("category") or "").strip()
        for section in category.get("sections") or []:
            if not isinstance(section, dict):
                continue
            sec = str(section.get("section") or "").strip()
            if not sec:
                continue
            words = [
                str(v.get("value")).strip()
                for v in section.get("values") or []
                if isinstance(v, dict) and v.get("value") is not None
            ]
            open_word = next((w for w in words if w.lower() in _OPEN_WORDS), None)
            lock_word = next((w for w in words if w.lower() in _LOCK_WORDS), None)
            if open_word is None and lock_word is None:
                continue
            # "Other" just groups hood/hatch/trunk; the section name says it all.
            name = sec if cat.lower() in ("", "other") else f"{cat} {sec}"
            out[_slug(name)] = {
                "name": name,
                "kind": "window" if "window" in sec.lower() else "door",
                "open": open_word,
                "lock": lock_word,
            }
    return out


# ------------------------------------------------- European-style fallbacks

_DOORS = {
    "driver": "driver",
    "passenger": "passenger",
    "rear_left": "rearLeft",
    "rear_right": "rearRight",
    "boot": "rearBack",
    "bonnet": "hood",
}
_WINDOWS = {
    "driver": "driver",
    "passenger": "passenger",
    "rear_left": "rearLeft",
    "rear_right": "rearRight",
}


@dataclass(frozen=True, kw_only=True)
class ToyotaBinaryDescription(BinarySensorEntityDescription):
    path: str


def _eu_descriptions() -> list[ToyotaBinaryDescription]:
    out = [
        ToyotaBinaryDescription(
            key="charging_eu",
            translation_key="charging",
            path="electric.chargingStatus",
            device_class=BinarySensorDeviceClass.BATTERY_CHARGING,
        )
    ]
    for key, api in _DOORS.items():
        out.append(
            ToyotaBinaryDescription(
                key=f"door_{key}",
                translation_key=f"door_{key}",
                path=f"status.doors.{api}.openStatus.status",
                device_class=BinarySensorDeviceClass.DOOR,
            )
        )
        if key != "bonnet":
            out.append(
                ToyotaBinaryDescription(
                    key=f"lock_{key}",
                    translation_key=f"lock_{key}",
                    path=f"status.doors.{api}.lockStatus.status",
                    device_class=BinarySensorDeviceClass.LOCK,
                    entity_registry_enabled_default=False,
                )
            )
    for key, api in _WINDOWS.items():
        out.append(
            ToyotaBinaryDescription(
                key=f"window_{key}",
                translation_key=f"window_{key}",
                path=f"status.windows.{api}.status",
                device_class=BinarySensorDeviceClass.WINDOW,
                entity_registry_enabled_default=False,
            )
        )
    return out


BINARY_SENSORS = _eu_descriptions()
_EU_LOCKS = [d for d in BINARY_SENSORS if d.device_class is BinarySensorDeviceClass.LOCK]
_EU_OPENINGS = [
    d for d in BINARY_SENSORS
    if d.device_class in (BinarySensorDeviceClass.DOOR, BinarySensorDeviceClass.WINDOW)
]


def _all_lock_states(data: dict[str, Any]) -> dict[str, bool | None]:
    states = {
        item["name"]: _state(item["lock"], BinarySensorDeviceClass.LOCK)
        for item in parse_status_list(data).values()
        if item["lock"] is not None
    }
    for d in _EU_LOCKS:
        if (raw := dig(data, d.path)) is not None:
            states[d.key] = _state(raw, BinarySensorDeviceClass.LOCK)
    return states


def _all_open_states(data: dict[str, Any]) -> dict[str, bool | None]:
    states = {
        item["name"]: _state(item["open"], BinarySensorDeviceClass.OPENING)
        for item in parse_status_list(data).values()
        if item["open"] is not None
    }
    for d in _EU_OPENINGS:
        if (raw := dig(data, d.path)) is not None:
            states[d.key] = _state(raw, d.device_class)
    return states


async def async_setup_entry(
    hass: HomeAssistant, entry: ToyotaConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator = entry.runtime_data

    def build(vin: str, data: dict[str, Any]):
        if isinstance(first(data, _PLUG), (int, float)):
            yield "charging", lambda: ToyotaPlugSensor(coordinator, vin, "charging", charging=True)
            yield "plugged_in", lambda: ToyotaPlugSensor(coordinator, vin, "plugged_in", charging=False)
        for slug, item in parse_status_list(data).items():
            if item["open"] is not None:
                yield f"open_{slug}", lambda s=slug, i=item: ToyotaListSensor(
                    coordinator, vin, s, i, lock=False
                )
            if item["lock"] is not None:
                yield f"lock_{slug}", lambda s=slug, i=item: ToyotaListSensor(
                    coordinator, vin, s, i, lock=True
                )
        for desc in BINARY_SENSORS:
            if dig(data, desc.path) is not None:
                yield desc.key, lambda d=desc: ToyotaBinarySensor(coordinator, vin, d)
        if _all_lock_states(data):
            yield "locks", lambda: ToyotaLocksSummary(coordinator, vin, "locks")
        if _all_open_states(data):
            yield "openings", lambda: ToyotaOpeningsSummary(coordinator, vin, "openings")

    add_entities_as_data_arrives(entry, async_add_entities, build)


class ToyotaPlugSensor(ToyotaEntity, BinarySensorEntity):
    """AU plugStatus code -> charging / plugged in (the app's own rule)."""

    def __init__(self, coordinator: ToyotaCoordinator, vin: str, key: str, charging: bool) -> None:
        super().__init__(coordinator, vin, key)
        self._charging = charging
        self._attr_translation_key = key
        self._attr_device_class = (
            BinarySensorDeviceClass.BATTERY_CHARGING if charging else BinarySensorDeviceClass.PLUG
        )

    @property
    def available(self) -> bool:
        return super().available and isinstance(first(self.vehicle_data, _PLUG), (int, float))

    @property
    def is_on(self) -> bool | None:
        code = first(self.vehicle_data, _PLUG)
        if not isinstance(code, (int, float)) or isinstance(code, bool):
            return None
        code = int(code)
        return code in PLUG_CHARGING if self._charging else code in PLUG_CHARGING | PLUG_PLUGGED_IN

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"plug_status_code": first(self.vehicle_data, _PLUG)}


class ToyotaListSensor(ToyotaEntity, BinarySensorEntity):
    """One door/window/hood/hatch (open) or its lock, from the AU status list."""

    def __init__(
        self, coordinator: ToyotaCoordinator, vin: str, slug: str, item: dict[str, Any], lock: bool
    ) -> None:
        super().__init__(coordinator, vin, f"{'lock' if lock else 'open'}_{slug}")
        self._slug = slug
        self._lock = lock
        self._attr_name = f"{item['name']} lock" if lock else item["name"]
        if lock:
            self._attr_device_class = BinarySensorDeviceClass.LOCK
            self._attr_entity_registry_enabled_default = False
        elif item["kind"] == "window":
            self._attr_device_class = BinarySensorDeviceClass.WINDOW
            self._attr_entity_registry_enabled_default = False
        else:
            self._attr_device_class = BinarySensorDeviceClass.DOOR

    def _item(self) -> dict[str, Any] | None:
        return parse_status_list(self.vehicle_data).get(self._slug)

    @property
    def available(self) -> bool:
        return super().available and self._item() is not None

    @property
    def is_on(self) -> bool | None:
        item = self._item()
        if item is None:
            return None
        raw = item["lock"] if self._lock else item["open"]
        return _state(raw, BinarySensorDeviceClass.LOCK if self._lock else BinarySensorDeviceClass.OPENING)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        item = self._item() or {}
        return {"raw_value": item.get("lock" if self._lock else "open")}


class ToyotaBinarySensor(ToyotaEntity, BinarySensorEntity):
    """European-style field (fallback)."""

    entity_description: ToyotaBinaryDescription

    def __init__(
        self, coordinator: ToyotaCoordinator, vin: str, description: ToyotaBinaryDescription
    ) -> None:
        super().__init__(coordinator, vin, description.key)
        self.entity_description = description

    @property
    def available(self) -> bool:
        root = self.entity_description.path.split(".", 1)[0]
        return super().available and self.vehicle_data.get(root) is not None

    @property
    def is_on(self) -> bool | None:
        desc = self.entity_description
        return _state(dig(self.vehicle_data, desc.path), desc.device_class)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        raw = dig(self.vehicle_data, self.entity_description.path)
        return {"raw_value": raw if isinstance(raw, (str, int, float, bool)) else None}


class _Summary(ToyotaEntity, BinarySensorEntity):
    """On if any member is on; unknown if no member reports a recognised value."""

    _attribute: str

    def _states(self) -> dict[str, bool | None]:
        raise NotImplementedError

    @property
    def available(self) -> bool:
        return super().available and self.vehicle_data.get("status") is not None

    @property
    def is_on(self) -> bool | None:
        states = self._states().values()
        if any(s is True for s in states):
            return True
        return False if any(s is False for s in states) else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        states = self._states()
        return {
            self._attribute: sorted(k for k, s in states.items() if s is True),
            "unrecognised": sorted(k for k, s in states.items() if s is None),
        }


class ToyotaLocksSummary(_Summary):
    """On means at least one door is unlocked."""

    _attr_translation_key = "locks"
    _attr_device_class = BinarySensorDeviceClass.LOCK
    _attribute = "unlocked"

    def _states(self) -> dict[str, bool | None]:
        return _all_lock_states(self.vehicle_data)


class ToyotaOpeningsSummary(_Summary):
    """On means at least one door, the boot, the bonnet or a window is open."""

    _attr_translation_key = "openings"
    _attr_device_class = BinarySensorDeviceClass.OPENING
    _attribute = "open"

    def _states(self) -> dict[str, bool | None]:
        return _all_open_states(self.vehicle_data)

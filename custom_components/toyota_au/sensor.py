"""Sensors for Toyota AU.

Each sensor lists candidate paths, Australian (North American "OneApp")
response shapes first and the European shapes as fallbacks. A sensor is
created only once a value actually appears, so a car never gets a row of
permanently 'unknown' entities for data it does not report.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import math
from datetime import UTC, datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfLength,
    UnitOfPressure,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import ToyotaConfigEntry, ToyotaCoordinator
from .entity import (
    ToyotaEntity,
    add_entities_as_data_arrives,
    endpoint_available,
    first,
)

MILES_TO_KM = 1.609344
KPA_PER_PSI = 6.894757
# Toyota uses all-ones values to mean "no reading" (e.g. 65535 minutes).
_SENTINELS = {1023, 16383, 65535}

# How the app reads plugStatus on this generation (from the app's own enum):
# 36 = plugged in, 40 or 56 = charging, anything else = not plugged in.
PLUG_PLUGGED_IN = {36}
PLUG_CHARGING = {40, 56}


def _number(value: Any) -> float | int | None:
    if isinstance(value, dict):
        value = value.get("value")
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return int(number) if number.is_integer() else number


def _km(value: Any) -> float | int | None:
    """Accept a bare number or {'value': n, 'unit': 'km'|'mi'}; return km."""
    number = _number(value)
    if number is None:
        return None
    unit = str(value.get("unit", "km")).lower() if isinstance(value, dict) else "km"
    return round(number * MILES_TO_KM, 1) if unit.startswith("mi") else number


def _psi(value: Any) -> float | int | None:
    """Tyre pressure as {'value': n, 'unit': 'psi'|'kpa'|'bar'}; return psi."""
    number = _number(value)
    if number is None or number <= 0:
        return None
    unit = str(value.get("unit", "psi")).lower() if isinstance(value, dict) else "psi"
    if unit.startswith("kpa"):
        return round(number / KPA_PER_PSI, 1)
    if unit.startswith("bar"):
        return round(number * 14.5038, 1)
    return number


def _minutes(value: Any) -> float | int | None:
    number = _number(value)
    if number is None or number < 0 or int(number) in _SENTINELS:
        return None
    return number


def _timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    parsed = dt_util.parse_datetime(value)
    if parsed is None:
        return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else dt_util.as_utc(parsed)


def _charging_text(value: Any) -> str | None:
    """AU: numeric plugStatus -> words. EU: text status passes through."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        code = int(value)
        if code in PLUG_CHARGING:
            return "charging"
        if code in PLUG_PLUGGED_IN:
            return "plugged in"
        return "not plugged in"
    return str(value)


@dataclass(frozen=True, kw_only=True)
class ToyotaSensorDescription(SensorEntityDescription):
    paths: tuple[str, ...]
    convert: Callable[[Any], Any]


_CHARGE = "electric.vehicleInfo.chargeInfo"


def _tyre(key: str, path: str) -> ToyotaSensorDescription:
    return ToyotaSensorDescription(
        key=key,
        translation_key=key,
        paths=(path,),
        convert=_psi,
        device_class=SensorDeviceClass.PRESSURE,
        native_unit_of_measurement=UnitOfPressure.PSI,
        # Tyres are read in psi in Australia; HA would otherwise show kPa.
        suggested_unit_of_measurement=UnitOfPressure.PSI,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
    )


SENSORS: tuple[ToyotaSensorDescription, ...] = (
    ToyotaSensorDescription(
        key="battery_level",
        translation_key="battery_level",
        paths=(
            f"{_CHARGE}.chargeRemainingAmount",
            "status.electricStatus.vehicleInfo.chargeInfo.chargeRemainingAmount",
            "electric.batteryLevel",
            "telemetry.batteryLevel",
        ),
        convert=_number,
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
    ),
    ToyotaSensorDescription(
        key="ev_range",
        translation_key="ev_range",
        paths=(f"{_CHARGE}.evDistance", "electric.evRange", "telemetry.distanceToEmpty"),
        convert=_km,
        device_class=SensorDeviceClass.DISTANCE,
        native_unit_of_measurement=UnitOfLength.KILOMETERS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
    ),
    ToyotaSensorDescription(
        # The app shows this figure as its headline range.
        key="ev_range_ac",
        translation_key="ev_range_ac",
        paths=(f"{_CHARGE}.evDistanceAC", "electric.evRangeWithAc"),
        convert=_km,
        device_class=SensorDeviceClass.DISTANCE,
        native_unit_of_measurement=UnitOfLength.KILOMETERS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
    ),
    ToyotaSensorDescription(
        key="fuel_level",
        translation_key="fuel_level",
        paths=("telemetry.fuelLevel",),
        convert=_number,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        icon="mdi:gas-station",
    ),
    ToyotaSensorDescription(
        key="fuel_range",
        translation_key="fuel_range",
        paths=("telemetry.fuelRange",),
        convert=_km,
        device_class=SensorDeviceClass.DISTANCE,
        native_unit_of_measurement=UnitOfLength.KILOMETERS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        icon="mdi:gas-station",
    ),
    ToyotaSensorDescription(
        key="total_range",
        translation_key="total_range",
        paths=("telemetry.totalRange",),
        convert=_km,
        device_class=SensorDeviceClass.DISTANCE,
        native_unit_of_measurement=UnitOfLength.KILOMETERS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
    ),
    ToyotaSensorDescription(
        key="total_range_ac",
        translation_key="total_range_ac",
        paths=("telemetry.totalRangeAC",),
        convert=_km,
        device_class=SensorDeviceClass.DISTANCE,
        native_unit_of_measurement=UnitOfLength.KILOMETERS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
    ),
    ToyotaSensorDescription(
        key="charging_status",
        translation_key="charging_status",
        paths=(f"{_CHARGE}.plugStatus", "electric.chargingStatus", "telemetry.chargingStatus"),
        convert=_charging_text,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    ToyotaSensorDescription(
        key="remaining_charge_time",
        translation_key="remaining_charge_time",
        paths=(f"{_CHARGE}.remainingChargeTime", "electric.remainingChargeTime"),
        convert=_minutes,
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
    ),
    ToyotaSensorDescription(
        key="odometer",
        translation_key="odometer",
        paths=("telemetry.odometer", "status.status.telemetry.odo"),
        convert=_km,
        device_class=SensorDeviceClass.DISTANCE,
        native_unit_of_measurement=UnitOfLength.KILOMETERS,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=0,
    ),
    ToyotaSensorDescription(
        key="next_service",
        translation_key="next_service",
        paths=("telemetry.nextService",),
        convert=_km,
        device_class=SensorDeviceClass.DISTANCE,
        native_unit_of_measurement=UnitOfLength.KILOMETERS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
    ),
    _tyre("tyre_front_left", "telemetry.flTirePressure"),
    _tyre("tyre_front_right", "telemetry.frTirePressure"),
    _tyre("tyre_rear_left", "telemetry.rlTirePressure"),
    _tyre("tyre_rear_right", "telemetry.rrTirePressure"),
    ToyotaSensorDescription(
        key="last_update",
        translation_key="last_update",
        paths=(
            "telemetry.lastTimestamp",
            "status.status.occurrenceDate",
            "electric.vehicleInfo.acquisitionDatetime",
            "electric.lastUpdateTimestamp",
            "status.lastUpdateTimestamp",
            "telemetry.timestamp",
        ),
        convert=_timestamp,
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ToyotaConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator = entry.runtime_data

    def build(vin: str, data: dict[str, Any]):
        for desc in SENSORS:
            if desc.convert(first(data, desc.paths)) is not None:
                yield desc.key, lambda d=desc: ToyotaSensor(coordinator, vin, d)

    add_entities_as_data_arrives(entry, async_add_entities, build)


# Names stay "Range" for other powertrains. A plug-in hybrid already has a
# separate Fuel range, so these two are the electric figures.
_PHEV_RANGE_NAMES = {
    "ev_range": "EV range",
    "ev_range_ac": "EV range with A/C",
}


def _show_ev_range_name(data: dict[str, Any]) -> bool:
    """True when this car also has a petrol range, so the electric one needs a prefix.

    Fuel type I is the plug-in hybrid. A tank reading covers the same car when
    the vehicle list omits that field. A battery EV keeps the name Range.
    """
    vehicle = data.get("vehicle")
    if isinstance(vehicle, dict):
        fuel = vehicle.get("fuelType")
        if isinstance(fuel, str) and fuel.strip().upper() == "I":
            return True
    return first(data, ("telemetry.fuelLevel", "telemetry.fuelRange")) is not None


class ToyotaSensor(ToyotaEntity, SensorEntity):
    entity_description: ToyotaSensorDescription

    def __init__(
        self, coordinator: ToyotaCoordinator, vin: str, description: ToyotaSensorDescription
    ) -> None:
        super().__init__(coordinator, vin, description.key)
        self.entity_description = description

    @property
    def name(self) -> Any:
        label = _PHEV_RANGE_NAMES.get(self.entity_description.key)
        if label is not None and _show_ev_range_name(self.vehicle_data):
            return label
        return super().name

    @property
    def available(self) -> bool:
        return super().available and endpoint_available(
            self.vehicle_data, self.entity_description.paths
        )

    @property
    def native_value(self) -> Any:
        desc = self.entity_description
        return desc.convert(first(self.vehicle_data, desc.paths))

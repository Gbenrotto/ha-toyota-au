"""24MM / 26BEV vehicle status.

myToyota Connect reads those generations from one GraphQL query
(GetVehicleStatus) on api.telematicsct.com.au. The same document carries
doors, telemetry and electric data, so the three older REST routes are not
called. The response is reshaped into the status / electric / telemetry
objects the entities already understand.

The phone also sends a Play Integrity DPoP proof (Enigma). This client sends
the profile GraphQL key and resolver key the app puts on the request before
that proof is added. A forged DPoP is not attempted.
"""

from __future__ import annotations

from datetime import datetime
import math
import re
from typing import Any

GRAPHQL_GENERATIONS = frozenset({"24MM", "26BEV"})

# Exact document from the app (ax/b$j GetVehicleStatus).
GET_VEHICLE_STATUS = "query GetVehicleStatus($vin: String!) { getVehicleStatus(vin: $vin) { vin lastUpdateDateTime vehicleState { lastUpdateDateTime driverPosition doors { driverSide { lock { status } position { status } } passengerSide { lock { status } position { status } } rearDriverSide { lock { status } position { status } } rearPassengerSide { lock { status } position { status } } } windows { driverSide { position { status } } passengerSide { position { status } } rearDriverSide { position { status } } rearPassengerSide { position { status } } } hatch { lock { status } position { status } } hood { position { status } } moonroof { position { status } } lamps { head { status } tail { status } hazard { status } } sensors { intrusion { status } inclination { status } } interiorCheck { rearSeatRemainder { status } humanDetection { status } } trunk { lock { status } position { status } } tailgate { lock { status } position { status } } glassHatch { position { status } } tires { rearRight { psi displayLowTirePressureWarning bar kpa } lastUpdateDateTime inVehicleSettings frontLeft { psi kpa bar displayLowTirePressureWarning } frontRight { psi kpa bar displayLowTirePressureWarning } rearLeft { psi kpa bar displayLowTirePressureWarning } frontRight { psi kpa bar displayLowTirePressureWarning } frontLeft { psi kpa bar displayLowTirePressureWarning } spare { psi kpa bar displayLowTirePressureWarning } lastUpdateDateTime } engine { lastUpdateBy startTime stopTime running lastUpdateDateTime status } } tripdetails { lastUpdateDateTime tripA { value unit } tripB { unit value } tripCount { unit value } } location { latitude longitude lastUpdateDateTime } telemetry { lastUpdateDateTime odo { unit value } fugage { unit value } range { unit value } totalAverageFuelConsumption { unit value } averageFuelConsumptionSinceStart { unit value } } electric { lastUpdateDateTime battery { chargeRemainingAmount { unit value } powerSupplyPossibleTime { unit value } travelableDistance { unit value } travelableDistanceSubtractionRate { unit value } travelableDistanceAC { unit value } mileageDuringTrip { unit value } cruisingRangeSubtractionRate { unit value } averageConsumptionSinceStart { unit value } plugInEnergy { unit value } stateOfChargeDisplay { unit value } } charging { chargeType chargingStatus chargingState remainingChargeTime { unit value } remainingChargeTimeTo80Percent { unit value } acChargePowerTotal { unit value } dcChargePowerTotal { unit value } actualChargingRate { unit value } connector { status plugInInfo plugStatus } chargeSettings { schedules { enabled settingId startTime endTime daysOfTheWeek status nextChargeSettingId } maxACCurrent { value setting } maxDCPower { value setting } electricSupplyModeLimit { value setting } electricSupplyLimitFunction targetLimit { value unit } acCurrentSelections { key enabled } dcPowerSelections { key enabled } electricSupplyLimitSelections { key enabled } lastUpdateDateTime } maxChargeCurrent { value setting } dcChargingPowerSetting { value setting } limitSelectionNumbers limitSelectionValues lastUpdateDateTime } gasoline { powerSupplyPossibleTime { unit value } travelableDistance { unit value } } } } }"

_REST_REJECTION = re.compile(r"invalid generation|ONE-RR-20028|ONE-RES-10015", re.I)
# Same factor sensor.py uses when a quantity is in miles.
_MILES_TO_KM = 1.609344
_SKIP_WORDS = {"not supported", "unsupported", "unknown", "n/a", "na"}
# GraphQL chargingState words that mean the car is not taking a charge.
_CHARGE_TEXT = {
    "vehiclestop": "not charging",
    "stopped": "not charging",
    "notcharging": "not charging",
    "idle": "not charging",
}
_PLUG_CODES = {
    "charging": 40,
    "charge": 40,
    "quickcharging": 56,
    "dccharging": 56,
    "plugged": 36,
    "pluggedin": 36,
    "connected": 36,
    "unplugged": 0,
    "notplugged": 0,
    "notpluggedin": 0,
    "disconnected": 0,
    "notconnected": 0,
}


def uses_graphql(generation: str | None) -> bool:
    """True when the vehicle list generation is one the app serves via GraphQL."""
    return (generation or "").strip().upper() in GRAPHQL_GENERATIONS


def is_phev(fuel_type: str | None, ev_vehicle: bool | None) -> bool:
    """True when the app's home widget is the plug-in hybrid one.

    A battery EV is evVehicle with fuel type E, and that widget reads
    stateOfChargeDisplay. Fuel type I, or any other evVehicle, is the
    plug-in hybrid widget, which reads plugInEnergy.
    """
    fuel = (fuel_type or "").strip().upper()
    if ev_vehicle and fuel == "E":
        return False
    if fuel == "I":
        return True
    return bool(ev_vehicle)


def rest_rejected_generation(errors: dict[str, str]) -> bool:
    """True when REST failed the way a 24MM car fails on the old routes."""
    if not errors:
        return False
    return bool(_REST_REJECTION.search(" ".join(errors.values())))


def device_timezone() -> str:
    """IANA name when the clock has one, otherwise the short zone abbreviation."""
    now = datetime.now().astimezone()
    key = getattr(now.tzinfo, "key", None)
    return str(key or now.tzname() or "UTC")


def map_vehicle_status(vehicle: dict[str, Any], *, phev: bool = False) -> dict[str, Any]:
    """Project a getVehicleStatus object onto the REST shapes the entities read."""
    state = vehicle.get("vehicleState") if isinstance(vehicle.get("vehicleState"), dict) else {}
    doors = state.get("doors") if isinstance(state.get("doors"), dict) else {}
    windows = state.get("windows") if isinstance(state.get("windows"), dict) else {}
    categories = _categories(doors, windows, state)
    position = _position(vehicle.get("location"))
    occurred = state.get("lastUpdateDateTime") or vehicle.get("lastUpdateDateTime")
    inner: dict[str, Any] = {}
    if occurred:
        inner["occurrenceDate"] = occurred
    if categories:
        inner["vehicleStatus"] = categories
    if position:
        inner["latitude"] = position["latitude"]
        inner["longitude"] = position["longitude"]

    telem = vehicle.get("telemetry") if isinstance(vehicle.get("telemetry"), dict) else {}
    tires = state.get("tires") if isinstance(state.get("tires"), dict) else {}
    fuel_range = _quantity(telem.get("range"))
    telemetry_fields = {
        "odometer": _quantity(telem.get("odo")),
        "distanceToEmpty": fuel_range,
        "lastTimestamp": telem.get("lastUpdateDateTime") or vehicle.get("lastUpdateDateTime"),
        "flTirePressure": _tyre(tires.get("frontLeft")),
        "frTirePressure": _tyre(tires.get("frontRight")),
        "rlTirePressure": _tyre(tires.get("rearLeft")),
        "rrTirePressure": _tyre(tires.get("rearRight")),
        "vehicleLocation": position,
    }
    # The PHEV home widget reads fugage as the tank bar and telemetry.range as
    # the petrol distance. A battery EV does not show those.
    if phev:
        telemetry_fields["fuelLevel"] = _percent(telem.get("fugage"))
        telemetry_fields["fuelRange"] = fuel_range
    telemetry = _compact(telemetry_fields)

    electric_in = vehicle.get("electric") if isinstance(vehicle.get("electric"), dict) else None
    electric = _electric(electric_in, position, phev=phev) if electric_in is not None else None
    if phev and isinstance(telemetry, dict) and isinstance(electric, dict):
        info = electric.get("vehicleInfo")
        charge = info.get("chargeInfo") if isinstance(info, dict) else None
        if isinstance(charge, dict):
            # The app headline is petrol distance plus the electric distance.
            # Publish a total only when both parts are present.
            telemetry["totalRange"] = _sum_km(telemetry.get("fuelRange"), charge.get("evDistance"))
            telemetry["totalRangeAC"] = _sum_km(
                telemetry.get("fuelRange"), charge.get("evDistanceAC")
            )
            telemetry = _compact(telemetry)

    status = None
    if inner or vehicle.get("lastUpdateDateTime"):
        status = {"lastUpdateTimestamp": vehicle.get("lastUpdateDateTime"), "status": inner}
    return {"status": status, "electric": electric, "telemetry": telemetry, "location": None}


def _categories(doors: dict[str, Any], windows: dict[str, Any], state: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for name, order, front, rear in (
        ("Driver Side", 1, "driverSide", "rearDriverSide"),
        ("Passenger Side", 2, "passengerSide", "rearPassengerSide"),
    ):
        sections = _side(doors, windows, front, rear)
        if sections:
            out.append({"category": name, "displayOrder": order, "sections": sections})
    other: list[dict[str, Any]] = []
    _add(other, "Hood", _word(_node(state.get("hood")).get("position")))
    hatch = _first_node(state, ("hatch", "tailgate", "trunk"))
    _add(other, "Hatch", *_open_lock(hatch))
    if other:
        out.append({"category": "Other", "displayOrder": 3, "sections": other})
    moon = _word(_node(state.get("moonroof")).get("position"))
    if moon:
        out.append(
            {
                "category": "Moonroof",
                "displayOrder": 4,
                "sections": [{"section": "Moonroof", "values": [{"value": moon, "status": 0}]}],
            }
        )
    return out


def _side(doors: dict[str, Any], windows: dict[str, Any], front: str, rear: str) -> list[dict[str, Any]]:
    sections: list[dict[str, Any]] = []
    _add(sections, "Door", *_open_lock(doors.get(front)))
    _add(sections, "Window", _word(_node(windows.get(front)).get("position")))
    _add(sections, "Rear Door", *_open_lock(doors.get(rear)))
    _add(sections, "Rear Window", _word(_node(windows.get(rear)).get("position")))
    return sections


def _electric(
    electric: dict[str, Any], position: dict[str, Any] | None, *, phev: bool
) -> dict[str, Any] | None:
    battery = electric.get("battery") if isinstance(electric.get("battery"), dict) else {}
    charging = electric.get("charging") if isinstance(electric.get("charging"), dict) else {}
    connector = charging.get("connector") if isinstance(charging.get("connector"), dict) else {}
    plug = _plug(connector.get("plugStatus"), charging.get("chargingState") or charging.get("chargingStatus"))
    charge_info = {
        # The battery sensor reads this path. It is the percent the app shows,
        # which is not chargeRemainingAmount on a 24MM plug-in hybrid.
        "chargeRemainingAmount": _displayed_soc(battery, phev=phev),
        "evDistance": _quantity(battery.get("travelableDistance")),
        "evDistanceAC": _quantity(battery.get("travelableDistanceAC")),
        "plugStatus": plug,
        "remainingChargeTime": _minutes(charging.get("remainingChargeTime")),
    }
    payload: dict[str, Any] = {
        "vehicleInfo": {
            "chargeInfo": charge_info,
            "acquisitionDatetime": electric.get("lastUpdateDateTime"),
        }
    }
    if position:
        payload["positionInfo"] = position
    if isinstance(plug, str):
        payload["chargingStatus"] = plug
    return _compact(payload) or payload


def _compact(data: dict[str, Any]) -> dict[str, Any] | None:
    """Drop a dict whose values are all missing. Nested dicts count as present."""
    kept = {key: value for key, value in data.items() if value is not None}
    return kept or None


def _node(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _first_node(state: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    for key in keys:
        node = state.get(key)
        if isinstance(node, dict) and any(_open_lock(node)):
            return node
    return {}


def _open_lock(node: Any) -> tuple[str | None, str | None]:
    found = _node(node)
    return _word(found.get("position")), _word(found.get("lock"))


def _add(sections: list[dict[str, Any]], name: str, *words: str | None) -> None:
    values = [{"value": word, "status": 0} for word in words if word]
    if values:
        sections.append({"section": name, "values": values})


def _word(node: Any) -> str | None:
    if isinstance(node, dict):
        node = node.get("status")
    if not isinstance(node, str):
        return None
    text = node.strip()
    if not text or text.lower() in _SKIP_WORDS:
        return None
    return text


def _position(node: Any) -> dict[str, Any] | None:
    if not isinstance(node, dict):
        return None
    lat, lon = node.get("latitude"), node.get("longitude")
    if isinstance(lat, bool) or isinstance(lon, bool):
        return None
    try:
        lat_f, lon_f = float(lat), float(lon)
    except (TypeError, ValueError):
        return None
    if (lat_f, lon_f) == (0.0, 0.0) or not (-90 <= lat_f <= 90 and -180 <= lon_f <= 180):
        return None
    return {"latitude": lat, "longitude": lon}


def _percent(node: Any) -> dict[str, Any] | None:
    """A percent quantity. A missing unit is percent; km or kWh is not."""
    if isinstance(node, bool) or node is None:
        return None
    if isinstance(node, (int, float)):
        return {"value": node, "unit": "%"}
    if not isinstance(node, dict):
        return None
    value = node.get("value")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    unit = str(node.get("unit") or "%").strip().lower()
    if unit in {"%", "percent", "pct"} or unit.startswith("percent"):
        return {"value": value, "unit": "%"}
    return None


def _displayed_soc(battery: dict[str, Any], *, phev: bool) -> dict[str, Any] | None:
    """Percent on the myToyota Connect home widget for this powertrain."""
    plug = _percent(battery.get("plugInEnergy"))
    display = _percent(battery.get("stateOfChargeDisplay"))
    remaining = _percent(battery.get("chargeRemainingAmount"))
    if phev and plug is not None:
        return plug
    if display is not None:
        return display
    return remaining if remaining is not None else plug


def _km_number(node: Any) -> float | None:
    """Kilometres from a quantity. Miles are converted before a total is added."""
    if not isinstance(node, dict):
        return None
    raw = node.get("value")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    number = float(raw)
    if not math.isfinite(number):
        return None
    unit = str(node.get("unit") or "km").strip().lower()
    if unit.startswith("mi"):
        return round(number * _MILES_TO_KM, 1)
    return number


def _sum_km(left: Any, right: Any) -> dict[str, Any] | None:
    """Add two distances once both are in kilometres. Missing either side is missing."""
    a = _km_number(left)
    b = _km_number(right)
    if a is None or b is None:
        return None
    total = round(a + b, 3)
    value: int | float = int(total) if total.is_integer() else total
    return {"value": value, "unit": "km"}


def _quantity(node: Any) -> dict[str, Any] | None:
    if isinstance(node, bool) or node is None:
        return None
    if isinstance(node, (int, float)):
        return {"value": node, "unit": "km"}
    if isinstance(node, dict) and node.get("value") is not None and not isinstance(node.get("value"), bool):
        return {"value": node["value"], "unit": node.get("unit") or "km"}
    return None


def _tyre(node: Any) -> dict[str, Any] | None:
    if not isinstance(node, dict):
        return None
    for unit in ("psi", "kpa", "bar"):
        if node.get(unit) is not None and not isinstance(node.get(unit), bool):
            return {"value": node[unit], "unit": unit}
    return None


def _minutes(node: Any) -> float | int | None:
    quantity = _quantity(node)
    if quantity is None:
        return None
    try:
        value = float(quantity["value"])
    except (TypeError, ValueError):
        return None
    unit = str(quantity["unit"]).lower()
    if unit.startswith("h"):
        value *= 60
    elif unit.startswith("s"):
        value /= 60
    if value < 0:
        return None
    return int(value) if value.is_integer() else value


def _plug(plug_status: Any, charging_state: Any) -> int | str | None:
    """Numeric plug code when we know it. Otherwise the raw word, for the text sensor."""
    state = _key(charging_state)
    if state in _PLUG_CODES and "charg" in state:
        return _PLUG_CODES[state]
    if state and "charg" in state and not any(skip in state for skip in ("not", "stop", "idle")):
        return 40
    mapped = _plug_word(plug_status)
    if mapped is not None:
        return mapped
    if isinstance(charging_state, str) and charging_state.strip():
        return _charge_text(charging_state)
    return None


def _plug_word(value: Any) -> int | str | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    key = _key(text)
    if key in _PLUG_CODES:
        return _PLUG_CODES[key]
    return _charge_text(text)


def _charge_text(text: str) -> str:
    cleaned = text.strip()
    return _CHARGE_TEXT.get(_key(cleaned), cleaned)


def _key(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return re.sub(r"[^a-z0-9]", "", value.lower())

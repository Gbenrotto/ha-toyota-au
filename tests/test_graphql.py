"""24MM / 26BEV cars are read from GraphQL, not the older REST routes."""

from __future__ import annotations

import json

from homeassistant.core import HomeAssistant

from custom_components.toyota_au import api
from custom_components.toyota_au.binary_sensor import parse_status_list
from custom_components.toyota_au.graphql import (
    GET_VEHICLE_STATUS,
    is_phev,
    map_vehicle_status,
    uses_graphql,
)

from .mock_toyota import API_KEY, GRAPHQL_API_KEY, GUID, VIN
from .test_integration import _add_entry, _client, _session

SAMPLE = {
    "lastUpdateDateTime": "2026-12-10T01:02:03Z",
    "vehicleState": {
        "lastUpdateDateTime": "2026-12-10T01:02:03Z",
        "doors": {
            "driverSide": {"lock": {"status": "Locked"}, "position": {"status": "Closed"}},
            "passengerSide": {"lock": {"status": "Unlocked"}, "position": {"status": "Open"}},
            "rearDriverSide": {"lock": {"status": "Locked"}, "position": {"status": "Closed"}},
        },
        "windows": {
            "driverSide": {"position": {"status": "Closed"}},
            "rearDriverSide": {"position": {"status": "Not Supported"}},
        },
        "hood": {"position": {"status": "Closed"}},
        "moonroof": {"position": {"status": "Not Supported"}},
        "tailgate": {"lock": {"status": "Locked"}, "position": {"status": "Closed"}},
        "tires": {"frontLeft": {"psi": 36}, "rearRight": {"kpa": 220}},
    },
    "location": {"latitude": -37.8136, "longitude": 144.9631},
    "telemetry": {
        "lastUpdateDateTime": "2026-12-10T01:02:03Z",
        "odo": {"unit": "km", "value": 12345},
        "range": {"unit": "km", "value": 480},
    },
    "electric": {
        "lastUpdateDateTime": "2026-12-10T01:02:03Z",
        "battery": {
            "chargeRemainingAmount": {"unit": "%", "value": 64},
            "travelableDistance": {"unit": "km", "value": 42},
            "travelableDistanceAC": {"unit": "km", "value": 35.5},
        },
        "charging": {
            "chargingState": "Charging",
            "remainingChargeTime": {"unit": "min", "value": 25},
            "connector": {"plugStatus": "Connected"},
        },
    },
}


def test_query_is_the_app_document():
    assert GET_VEHICLE_STATUS.startswith("query GetVehicleStatus($vin: String!)")
    assert "travelableDistanceAC" in GET_VEHICLE_STATUS
    assert "getVehicleStatus(vin: $vin)" in GET_VEHICLE_STATUS


def test_generation_switch():
    assert uses_graphql("24MM") and uses_graphql("24mm") and uses_graphql("26BEV")
    assert not uses_graphql("21MM") and not uses_graphql("") and not uses_graphql(None)


def test_powertrain_split_matches_the_app():
    assert is_phev("I", True) and is_phev("I", False) and is_phev(None, True)
    assert not is_phev("E", True) and not is_phev(None, False) and not is_phev("E", None)


def test_graphql_payload_matches_existing_sensors():
    mapped = map_vehicle_status(SAMPLE)
    charge = mapped["electric"]["vehicleInfo"]["chargeInfo"]
    assert charge["chargeRemainingAmount"] == {"unit": "%", "value": 64}
    assert charge["evDistance"]["value"] == 42
    assert charge["evDistanceAC"]["value"] == 35.5
    assert charge["plugStatus"] == 40  # chargingState wins over "Connected"
    assert charge["remainingChargeTime"] == 25
    assert mapped["telemetry"]["odometer"] == {"unit": "km", "value": 12345}
    assert mapped["telemetry"]["flTirePressure"] == {"value": 36, "unit": "psi"}
    assert mapped["telemetry"]["rrTirePressure"] == {"value": 220, "unit": "kpa"}
    assert mapped["telemetry"]["distanceToEmpty"]["value"] == 480
    assert "fuelLevel" not in mapped["telemetry"]
    assert "fuelRange" not in mapped["telemetry"]
    assert "totalRange" not in mapped["telemetry"]
    assert "totalRangeAC" not in mapped["telemetry"]
    assert mapped["telemetry"]["vehicleLocation"]["latitude"] == -37.8136
    doors = parse_status_list(mapped)
    assert doors["driver_side_door"] == {
        "name": "Driver Side Door",
        "kind": "door",
        "open": "Closed",
        "lock": "Locked",
    }
    assert doors["passenger_side_door"]["open"] == "Open"
    assert doors["passenger_side_door"]["lock"] == "Unlocked"
    assert doors["driver_side_rear_door"]["lock"] == "Locked"
    assert doors["hatch"]["open"] == "Closed"
    assert doors["hood"]["open"] == "Closed"
    assert "moonroof" not in doors
    assert "driver_side_rear_window" not in doors


def _battery(**fields: dict) -> dict:
    return {
        "lastUpdateDateTime": "2026-12-10T01:02:03Z",
        "electric": {"battery": fields},
    }


def test_phev_battery_is_plug_in_energy_not_the_other_percents():
    mapped = map_vehicle_status(
        _battery(
            chargeRemainingAmount={"unit": "%", "value": 100},
            stateOfChargeDisplay={"unit": "%", "value": 100},
            plugInEnergy={"unit": "%", "value": 61},
        ),
        phev=True,
    )
    assert mapped["electric"]["vehicleInfo"]["chargeInfo"]["chargeRemainingAmount"]["value"] == 61


def test_phev_exposes_fuel_tank_and_petrol_range():
    mapped = map_vehicle_status(
        {
            "telemetry": {
                "fugage": {"unit": "%", "value": 40},
                "range": {"unit": "km", "value": 510},
            }
        },
        phev=True,
    )
    assert mapped["telemetry"]["fuelLevel"] == {"unit": "%", "value": 40}
    assert mapped["telemetry"]["fuelRange"]["value"] == 510
    assert mapped["telemetry"]["distanceToEmpty"]["value"] == 510
    hidden = map_vehicle_status(
        {"telemetry": {"fugage": {"unit": "%", "value": 40}, "range": {"unit": "km", "value": 510}}},
        phev=False,
    )
    assert "fuelLevel" not in hidden["telemetry"]
    assert "fuelRange" not in hidden["telemetry"]
    assert "totalRange" not in hidden["telemetry"]


def test_phev_total_range_adds_fuel_and_electric_distance():
    mapped = map_vehicle_status(
        {
            "telemetry": {
                "fugage": {"unit": "%", "value": 40},
                "range": {"unit": "km", "value": 510},
            },
            "electric": {
                "battery": {
                    "travelableDistance": {"unit": "km", "value": 42},
                    "travelableDistanceAC": {"unit": "km", "value": 35.5},
                }
            },
        },
        phev=True,
    )
    assert mapped["telemetry"]["totalRange"] == {"value": 552, "unit": "km"}
    assert mapped["telemetry"]["totalRangeAC"] == {"value": 545.5, "unit": "km"}
    miles = map_vehicle_status(
        {
            "telemetry": {"range": {"unit": "mi", "value": 10}},
            "electric": {
                "battery": {
                    "travelableDistance": {"unit": "km", "value": 5},
                    "travelableDistanceAC": {"unit": "mi", "value": 2},
                }
            },
        },
        phev=True,
    )
    # 10 mi is 16.1 km. 2 mi with A/C is 3.2 km.
    assert miles["telemetry"]["totalRange"] == {"value": 21.1, "unit": "km"}
    assert miles["telemetry"]["totalRangeAC"] == {"value": 19.3, "unit": "km"}
    partial = map_vehicle_status(
        {
            "telemetry": {"range": {"unit": "km", "value": 510}},
            "electric": {"battery": {}},
        },
        phev=True,
    )
    assert "totalRange" not in partial["telemetry"]
    assert "totalRangeAC" not in partial["telemetry"]
    hidden = map_vehicle_status(
        {
            "telemetry": {"range": {"unit": "km", "value": 510}},
            "electric": {"battery": {"travelableDistance": {"unit": "km", "value": 42}}},
        },
        phev=False,
    )
    assert "totalRange" not in hidden["telemetry"]


def test_bev_battery_is_state_of_charge_display():
    mapped = map_vehicle_status(
        _battery(
            chargeRemainingAmount={"unit": "%", "value": 100},
            stateOfChargeDisplay={"unit": "%", "value": 80},
            plugInEnergy={"unit": "%", "value": 61},
        ),
        phev=False,
    )
    assert mapped["electric"]["vehicleInfo"]["chargeInfo"]["chargeRemainingAmount"]["value"] == 80


def test_charge_time_units_and_unplugged():
    mapped = map_vehicle_status(
        {
            "electric": {
                "battery": {},
                "charging": {
                    "remainingChargeTime": {"unit": "s", "value": 120},
                    "connector": {"plugStatus": "Unplugged"},
                },
            }
        }
    )
    charge = mapped["electric"]["vehicleInfo"]["chargeInfo"]
    assert charge["remainingChargeTime"] == 2
    assert charge["plugStatus"] == 0
    stopped = map_vehicle_status(
        {"electric": {"charging": {"chargingState": "VehicleStop", "connector": {}}}}
    )
    assert stopped["electric"]["vehicleInfo"]["chargeInfo"]["plugStatus"] == "not charging"
    assert stopped["electric"]["chargingStatus"] == "not charging"


def _vehicle(generation: str) -> dict:
    return {"vin": VIN, "nickName": "Rav", "carModelName": "RAV4", "generation": generation, "brand": "T"}


async def test_24mm_skips_rest_and_posts_graphql(fake):
    fake.vehicles_payload = [_vehicle("24MM")]
    fake.graphql_vehicle = SAMPLE
    async with _session() as session:
        client = _client(session)
        await client.get_vehicles()
        data = await client.get_vehicle_data(VIN)
    assert fake.graphql_calls == 1
    assert fake.counts.get("/v1/vehicle/status", 0) == 0
    assert fake.counts.get("/v1/vehicle/electric/status", 0) == 0
    assert fake.counts.get("/v3/telemetry", 0) == 0
    body = json.loads(fake.graphql_body)
    assert body["operationName"] == "GetVehicleStatus"
    assert body["variables"] == {"vin": VIN}
    assert "travelableDistanceAC" in body["query"]
    headers = {key.lower(): value for key, value in fake.graphql_headers.items()}
    assert headers["x-api-key"] == GRAPHQL_API_KEY
    assert headers["x-resolver-api-key"] == API_KEY
    assert headers["x-guid"] == GUID
    assert headers["x-channel"] == "ONEAPP"
    assert headers["x-appbrand"] == "T"
    assert headers["authorization"].startswith("Bearer ")
    assert data["_errors"] == {}
    assert data["electric"]["vehicleInfo"]["chargeInfo"]["chargeRemainingAmount"]["value"] == 64
    assert data["telemetry"]["odometer"]["value"] == 12345


async def test_graphql_generations_use_per_endpoint_rest_header_names(fake):
    fake.vehicles_payload = [_vehicle("26BEV")]
    async with _session() as session:
        client = _client(session)
        await client.get_vehicles()
        status = client._headers(VIN, "status")
        electric = client._headers(VIN, "electric")
        telemetry = client._headers(VIN, "telemetry")
    assert status["X-GENERATION"] == "26BEV"
    assert "generation" not in status and "x-generation" not in status
    assert "X-REGION" not in status and "X-BRAND" not in status
    assert electric["X-GENERATION"] == "26BEV"
    assert electric["X-REGION"] == "AU" and electric["X-BRAND"] == "T"
    assert "generation" not in electric and "x-generation" not in electric
    assert telemetry["generation"] == "26BEV"
    assert "X-GENERATION" not in telemetry and "x-generation" not in telemetry


async def test_21mm_does_not_call_graphql(fake):
    async with _session() as session:
        client = _client(session)
        await client.get_vehicles()
        data = await client.get_vehicle_data(VIN)
    assert fake.graphql_calls == 0
    assert data["_errors"] == {}
    assert data["electric"]["batteryLevel"] == 71


async def test_graphql_dpop_failure_is_explained(fake):
    fake.vehicles_payload = [_vehicle("26BEV")]
    fake.graphql_status = 400
    fake.graphql_error = {"message": "missing DPoP"}
    async with _session() as session:
        client = _client(session)
        await client.get_vehicles()
        data = await client.get_vehicle_data(VIN)
    assert fake.graphql_calls == 1
    assert data["status"] is None and data["electric"] is None and data["telemetry"] is None
    assert "DPoP" in data["_errors"]["status"]
    assert "Play Integrity" in data["_errors"]["status"]


async def test_rest_rejection_falls_back_to_graphql(fake, monkeypatch):
    async def _no_sleep(*_args, **_kwargs):
        return None

    monkeypatch.setattr(api.asyncio, "sleep", _no_sleep)
    fake.reject_other_generations = True
    fake.vehicles_payload = [_vehicle("FOO4")]
    fake.graphql_vehicle = {"telemetry": {"odo": {"unit": "km", "value": 10}}}
    async with _session() as session:
        client = _client(session)
        await client.get_vehicles()
        data = await client.get_vehicle_data(VIN)
    assert fake.counts.get("/v1/vehicle/status", 0) >= 1
    assert fake.graphql_calls == 1
    assert data["_errors"] == {}
    assert data["telemetry"]["odometer"]["value"] == 10


async def test_24mm_entities(hass: HomeAssistant, fake, all_entities_enabled):
    fake.vehicles_payload = [_vehicle("24MM")]
    fake.graphql_vehicle = SAMPLE
    entry = await _add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    def state(entity_id: str):
        found = hass.states.get(entity_id)
        assert found is not None, entity_id
        return found

    assert state("sensor.rav_battery").state == "64"
    assert state("sensor.rav_range").state == "42"
    assert state("sensor.rav_range").attributes["friendly_name"] == "Rav Range"
    assert state("sensor.rav_range_with_a_c").state == "35.5"
    assert state("sensor.rav_range_with_a_c").attributes["friendly_name"] == "Rav Range with A/C"
    assert hass.states.get("sensor.rav_total_range") is None
    assert hass.states.get("sensor.rav_total_range_with_a_c") is None
    assert state("sensor.rav_odometer").state == "12345"
    assert state("sensor.rav_front_left_tyre").state == "36"
    assert state("sensor.rav_charge_time_remaining").state == "25"
    assert state("sensor.rav_charging_status").state == "charging"
    assert state("binary_sensor.rav_charging").state == "on"
    assert state("binary_sensor.rav_plugged_in").state == "on"
    assert state("binary_sensor.rav_driver_side_door").state == "off"
    assert state("binary_sensor.rav_passenger_side_door").state == "on"
    assert state("binary_sensor.rav_hatch").state == "off"
    assert state("binary_sensor.rav_locks").state == "on"
    assert state("device_tracker.rav_location").attributes["latitude"] == -37.8136
    assert fake.counts.get("/v1/vehicle/status", 0) == 0


async def test_phev_entity_shows_plug_in_energy(hass: HomeAssistant, fake, all_entities_enabled):
    vehicle = _vehicle("24MM")
    vehicle["fuelType"] = "I"
    vehicle["evVehicle"] = True
    fake.vehicles_payload = [vehicle]
    sample = json.loads(json.dumps(SAMPLE))
    sample["electric"]["battery"].update(
        {
            "chargeRemainingAmount": {"unit": "%", "value": 100},
            "stateOfChargeDisplay": {"unit": "%", "value": 100},
            "plugInEnergy": {"unit": "%", "value": 61},
        }
    )
    sample["telemetry"]["fugage"] = {"unit": "%", "value": 40}
    fake.graphql_vehicle = sample
    entry = await _add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.rav_battery").state == "61"
    ev_range = hass.states.get("sensor.rav_ev_range")
    ev_range_ac = hass.states.get("sensor.rav_ev_range_with_a_c")
    total = hass.states.get("sensor.rav_total_range")
    total_ac = hass.states.get("sensor.rav_total_range_with_a_c")
    assert ev_range is not None and ev_range.state == "42"
    assert ev_range.attributes["friendly_name"] == "Rav EV range"
    assert ev_range_ac is not None and ev_range_ac.state == "35.5"
    assert ev_range_ac.attributes["friendly_name"] == "Rav EV range with A/C"
    assert hass.states.get("sensor.rav_range") is None
    assert total is not None and total.state == "522"
    assert total.attributes["friendly_name"] == "Rav Total range"
    assert total_ac is not None and total_ac.state == "515.5"
    assert total_ac.attributes["friendly_name"] == "Rav Total range with A/C"
    assert hass.states.get("sensor.rav_fuel").state == "40"
    assert hass.states.get("sensor.rav_fuel_range").state == "480"

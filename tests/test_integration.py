"""End-to-end tests against the fake backend."""

from __future__ import annotations

from datetime import timedelta
import json
from pathlib import Path

import aiohttp
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.util import dt as dt_util

from custom_components.toyota_au import api
from custom_components.toyota_au.const import DOMAIN, PROFILE_FILENAME
from custom_components.toyota_au.diagnostics import async_get_config_entry_diagnostics

from .mock_toyota import GUID, OTP, PASSWORD, PROFILE, USER, VIN, FakeToyota

ROOT = Path(__file__).resolve().parents[1]
USER_INPUT = {"username": USER, "password": PASSWORD, "profile": json.dumps(PROFILE)}
ENTRY_DATA = {"username": USER, "password": PASSWORD, "profile": PROFILE}


# ------------------------------------------------------------------ profiles


def test_template_profile_is_rejected():
    raw = json.loads((ROOT / "profiles" / "au_template.json").read_text())
    with pytest.raises(api.ProfileError, match="FILL_IN"):
        api.Profile.from_dict(raw)


def test_completed_profile_builds_urls():
    profile = api.Profile.from_dict({**PROFILE, "auth_base_url": "https://login.example.com", "realm": "abc"})
    assert profile.authenticate_url == (
        "https://login.example.com/json/realms/root/realms/abc/"
        "authenticate?authIndexType=service&authIndexValue=oneapp"
    )
    assert profile.endpoint("electric") == "/v1/vehicle/electric/status"
    assert profile.auth_host == "login.example.com"
    assert profile.graphql_base_url == "https://api.telematicsct.com.au"


@pytest.mark.parametrize(
    "change",
    [
        {"api_base_url": "http://api.example.com"},
        {"graphql_base_url": "http://api.example.com"},
        {"auth_base_url": "https://login.toyota.com.au@evil.example"},
        {"auth_base_url": "https://user:pw@evil.example"},
        {"auth_base_url": "https://"},
        {"auth_base_url": "https://a.example/b?c=d"},
        {"auth_base_url": "https://a.example/#frag"},
        {"auth_base_url": "https://localhost"},
        {"api_base_url": 42},
        {"bogus": 1},
        {"api_key": ""},
        {"api_key": None},
        {"graphql_api_key": ""},
        {"graphql_api_key": None},
        {"scope": ["openid"]},
        {"client_secret": 5},
        {"realm": "a/../b"},
        {"endpoints": {"nope": "/x"}},
        {"endpoints": {"status": "@evil.example/v1"}},
        {"endpoints": {"status": ".evil.example/x"}},
        {"endpoints": {"status": ":8443/x"}},
        {"endpoints": {"status": "//evil.example/x"}},
        {"endpoints": {"status": "https://evil.example/x"}},
        {"endpoints": {"status": 7}},
        {"endpoints": {"vehicles": None}},
        {"endpoints": []},
        {"code_challenge_method": "S512"},
        {"extra_headers": {"Authorization": "Bearer x"}},
        {"extra_headers": {"VIN": "x"}},
        {"extra_headers": {"x-ok": "a\r\nInjected: 1"}},
        {"extra_headers": {"bad name": "x"}},
        {"extra_headers": {"x-n": 1}},
        {"user_agent": "a\nb"},
    ],
)
def test_bad_profiles(change):
    with pytest.raises(api.ProfileError):
        api.Profile.from_dict({**PROFILE, **change})


def test_good_profile_variants():
    p = api.Profile.from_dict(
        {
            **PROFILE,
            "_note": "comments are ignored",
            "api_base_url": "https://API.Example.com:8443/base/",
            "endpoints": {"telemetry": None, "status": "/v9/status_x"},
            "extra_headers": {"x-device-id": "abc"},
            "client_secret": None,
        }
    )
    assert p.api_base_url == "https://api.example.com:8443/base"
    assert p.endpoint("telemetry") is None
    assert p.endpoint("status") == "/v9/status_x"


def test_redact_keeps_shape_and_drops_identity():
    payload = {
        "vin": VIN,
        "imageUrl": f"https://img.example/{VIN}.png",
        "customerName": "Jane Citizen",
        "note": "contact jane@example.com",
        "vehicleLocation": {"latitude": -33.8688, "lon": 151.2093, "displayName": "1 Example St"},
        "coordinates": [-33.8688, 151.2093],
        "position": {"x": 1.5},
        "postcode": 2000,
        "customerId": 991,
        "drivingRange": 312,
        "savings": 4,
        "batteryLevel": 71,
        "chargingStatus": "charging",
        "odometer": {"unit": "km", "value": 18250},
        "lastUpdateTimestamp": "2026-12-02T10:15:00Z",
        "connected": True,
        "nothing": None,
    }
    out = api.redact(payload)
    dumped = json.dumps(out)
    for secret in (VIN, "Jane", "jane@", "Example St", "33.8688", "151.2093", "2000", "991", "1.5"):
        assert secret not in dumped, secret
    assert set(out) == set(payload)  # every key survives
    assert out["drivingRange"] == 312 and out["savings"] == 4 and out["batteryLevel"] == 71
    assert out["chargingStatus"] == "charging"
    assert out["odometer"] == {"unit": "km", "value": 18250}
    assert out["lastUpdateTimestamp"] == "2026-12-02T10:15:00Z"
    assert out["connected"] is True and out["nothing"] is None
    assert out["coordinates"] == [0, 0]


def test_error_text_never_carries_the_body():
    body = json.dumps(
        {"message": f"invalid guid and vin mapping for {VIN}", "token": "Bearer aaa.bbb.ccc",
         "echo": {"authorization": "Bearer eyJhbGciOi.eyJzdWIiOiJ4In0.c2ln", "guid": GUID}}
    )
    err = api.ApiError(403, body, "/v1/vehicle/status")
    text = f"{err} | {err.detail}"
    assert "invalid guid and vin mapping" in text
    assert VIN not in text and "eyJ" not in text and GUID not in text and "aaa.bbb" not in text
    assert "api_key" in err.detail
    assert api.scrub_text(f"u {USER} v {VIN} at -33.868812, 151.20931") == (
        "u <email> v <vin> at <coord>, <coord>"
    )


# -------------------------------------------------------------------- client


def _session():
    return aiohttp.ClientSession(cookie_jar=api.new_cookie_jar())


def _client(session, **kwargs):
    return api.ToyotaClient(
        session, api.Profile.from_dict(PROFILE), USER, kwargs.pop("password", PASSWORD), **kwargs
    )


async def test_client_login_and_read(fake):
    saved = []
    async with _session() as session:
        client = _client(session, on_tokens=lambda rt, guid: saved.append((rt, guid)))
        vehicles = await client.get_vehicles()
        data = await client.get_vehicle_data(VIN)
    assert [v["vin"] for v in vehicles] == [VIN]
    assert data["electric"]["batteryLevel"] == 71
    assert data["_errors"] == {}
    assert saved == [("rt-1", GUID)]
    assert (fake.full_logins, fake.password_posts) == (1, 1)


async def test_client_wrong_password(fake):
    async with _session() as session:
        client = _client(session, password="nope")
        with pytest.raises(api.InvalidAuth):
            await client.login()
    assert fake.password_posts == 1


@pytest.mark.parametrize("fake_options", [{"soft_reject": True}])
async def test_password_is_submitted_once_when_login_page_is_re_presented(fake):
    """Security H1: a server that re-shows the form must not get the password again."""
    async with _session() as session:
        client = _client(session, password="stale")
        with pytest.raises(api.InvalidAuth):
            await client.login()
    assert fake.password_posts == 1


@pytest.mark.parametrize(
    "prompt_type,prompt",
    [
        ("PasswordCallback", "Choose a NEW password"),
        ("NameCallback", "Nickname shown publicly"),
        ("NameCallback", "Market Locale"),
        ("TextInputCallback", "Hidden value"),
    ],
)
def test_unknown_login_field_is_left_untouched(prompt_type, prompt):
    """No credential goes into a field we do not recognise, and login continues
    (EU/NA send locale and hidden callbacks that must pass through)."""
    client = api.ToyotaClient(None, api.Profile.from_dict(PROFILE), USER, PASSWORD)
    data = {"callbacks": [FakeToyota._cb(prompt_type, prompt)]}
    client._answer_callbacks(data, None)
    assert data["callbacks"][0]["input"][0]["value"] == ""


def test_locale_name_callbacks_do_not_get_the_username():
    client = api.ToyotaClient(None, api.Profile.from_dict(PROFILE), USER, PASSWORD)
    data = {
        "callbacks": [
            FakeToyota._cb("NameCallback", "Market Locale"),
            FakeToyota._cb("NameCallback", "User Name"),
            FakeToyota._cb("PasswordCallback", "Password"),
        ]
    }
    client._answer_callbacks(data, None)
    values = [c["input"][0]["value"] for c in data["callbacks"]]
    assert values == ["", USER, PASSWORD]


@pytest.mark.parametrize("callbacks", ["x", [{"type": "NameCallback", "input": []}], [5]])
def test_malformed_callbacks_raise_auth_error(callbacks):
    client = api.ToyotaClient(None, api.Profile.from_dict(PROFILE), USER, PASSWORD)
    with pytest.raises(api.AuthError):
        client._answer_callbacks({"callbacks": callbacks}, None)


def test_pin_prompt_is_treated_as_otp_not_password():
    client = api.ToyotaClient(None, api.Profile.from_dict(PROFILE), USER, PASSWORD)
    data = {"callbacks": [FakeToyota._cb("PasswordCallback", "Enter the 6-digit PIN sent to your phone")]}
    with pytest.raises(api.OtpRequired):
        client._answer_callbacks(data, None)
    assert data["callbacks"][0]["input"][0]["value"] == ""


@pytest.mark.parametrize("fake_options", [{"require_otp": True}])
async def test_client_otp(fake):
    async with _session() as session:
        client = _client(session)
        with pytest.raises(api.OtpRequired):
            await client.login()
        with pytest.raises(api.OtpRequired):
            await client.login("000000")
        await client.login(OTP)
        assert client.guid == GUID
    assert fake.password_posts == 1


async def test_no_request_follows_a_redirect(fake):
    """Security H3: password, refresh token and API key must not chase a 3xx."""
    async with _session() as session:
        client = _client(session, refresh_token="rt-1", guid=GUID)
        await client.get_vehicles()
        fake.redirect_to = f"{fake.base}/sink"
        with pytest.raises(api.ToyotaError):
            await client.get("status", VIN)  # API GET
        fake.valid_access = set()
        client._expires_at = 0
        with pytest.raises(api.ToyotaError):
            await client.get_vehicles()  # refresh POST
        with pytest.raises(api.AuthError):
            await client.login()  # authenticate POST
    assert fake.seen_at_sink == []


async def test_client_uses_refresh_token_then_recovers_from_401(fake):
    async with _session() as session:
        client = _client(session, refresh_token="rt-1", guid=GUID)
        await client.get_vehicles()
        assert (fake.full_logins, fake.refreshes) == (0, 1)
        fake.valid_access = set()  # server-side expiry
        await client.get_vehicles()
        assert (fake.full_logins, fake.refreshes) == (0, 2)
        fake.valid_refresh = "rotated"  # refresh token dies -> one full login
        fake.valid_access = set()
        await client.get_vehicles()
        assert fake.full_logins == 1


@pytest.mark.parametrize("status", [403, 429, 503])
async def test_token_endpoint_outage_does_not_resend_password(fake, status):
    """Security M4: only an invalid refresh token justifies a password login."""
    async with _session() as session:
        client = _client(session, refresh_token="rt-1", guid=GUID)
        fake.refresh_status = status
        with pytest.raises(api.ToyotaError) as err:
            await client.get_vehicles()
        assert not isinstance(err.value, api.AuthError)
    assert fake.password_posts == 0


async def test_automatic_password_logins_are_rate_limited(fake):
    async with _session() as session:
        client = _client(session, refresh_token="dead", guid=GUID)
        await client.get_vehicles()  # refresh rejected (400) -> one password login
        assert fake.password_posts == 1
        fake.valid_refresh = "rotated-again"
        fake.valid_access = set()
        client._expires_at = 0
        with pytest.raises(api.ToyotaError, match="Holding off"):
            await client.get_vehicles()
    assert fake.password_posts == 1


@pytest.mark.parametrize("fake_options", [{"failing": ("/v3/telemetry",)}])
async def test_client_partial_failure_is_scrubbed(fake):
    async with _session() as session:
        client = _client(session)
        await client.get_vehicles()
        data = await client.get_vehicle_data(VIN)
    assert data["telemetry"] is None and data["location"] is not None
    message = data["_errors"]["telemetry"]
    assert "404" in message and "no subscription" in message
    assert VIN not in message and "abc.def" not in message


@pytest.mark.parametrize(
    "payload,expect",
    [
        ({"vehicles": [{"vin": VIN}]}, 1),
        ({"vin": VIN}, 1),
        ([{"vin": VIN}, {"vin": "JTMZZZZZ1F2345679"}, {"novin": 1}], 2),
        ([], 0),
    ],
)
async def test_vehicle_payload_shapes(fake, payload, expect):
    fake.vehicles_payload = payload
    async with _session() as session:
        assert len(await _client(session).get_vehicles()) == expect


async def test_unexpected_vehicle_shape_is_explained(fake):
    fake.vehicles_payload = {"cars": [{"vehicleIdentificationNumber": VIN}]}
    async with _session() as session:
        with pytest.raises(api.ToyotaError, match="keys seen: cars") as err:
            await _client(session).get_vehicles()
    assert VIN not in err.value.detail


async def test_check_hosts_needs_no_credentials(fake):
    async with _session() as session:
        result = await _client(session).check_hosts()
    assert result["api"].startswith("OK")
    assert fake.password_posts == 0


# ------------------------------------------------------------ Home Assistant


async def _add_entry(hass, **data):
    entry = MockConfigEntry(
        domain=DOMAIN, data={**ENTRY_DATA, **data}, title="myToyota (pg@example.com)",
        unique_id=USER,
    )
    entry.add_to_hass(hass)
    return entry


async def _start_flow(hass, **overrides):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER_INPUT, **overrides}
    )


async def test_config_flow_rejects_template(hass: HomeAssistant, fake):
    template = (ROOT / "profiles" / "au_template.json").read_text()
    result = await _start_flow(hass, profile=template)
    assert result["errors"] == {"base": "invalid_profile"}
    assert "FILL_IN" in result["description_placeholders"]["detail"]


async def test_config_flow_wrong_password_does_not_echo_password(hass: HomeAssistant, fake):
    result = await _start_flow(hass, password="hunter2-wrong")
    assert result["errors"] == {"base": "invalid_auth"}
    assert "hunter2-wrong" not in json.dumps(result, default=str)


async def test_config_flow_names_the_keys_to_check(hass: HomeAssistant, fake):
    bad = {**PROFILE, "client_id": "wrong-client"}
    result = await _start_flow(hass, profile=json.dumps(bad))
    assert result["errors"] == {"base": "auth_failed"}
    detail = result["description_placeholders"]["detail"]
    assert "authorise" in detail and "client_id" in detail and "redirect_uri" in detail

    bad = {**PROFILE, "api_key": "wrong-key"}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER_INPUT, "profile": json.dumps(bad)}
    )
    assert result["errors"] == {"base": "cannot_connect"}
    assert "api_key" in result["description_placeholders"]["detail"]


async def test_config_flow_reads_profile_file(hass: HomeAssistant, fake):
    path = Path(hass.config.path(PROFILE_FILENAME))
    path.write_text(json.dumps({**PROFILE, "_comment": "x"}))
    try:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        assert "profile" not in result["data_schema"].schema  # email + password only
        note = result["description_placeholders"]["profile_note"]
        assert PROFILE_FILENAME in note and "auth.invalid" not in note  # shows resolved host
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"username": USER, "password": PASSWORD}
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert result["title"] == f"myToyota ({USER})"
        assert "_comment" not in result["data"]["profile"]
        await hass.async_block_till_done()

        # Editing the file and reloading applies it.
        path.write_text(json.dumps({**PROFILE, "app_version": "99.0"}))
        entry = hass.config_entries.async_entries(DOMAIN)[0]
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.data["profile"]["app_version"] == "99.0"

        # A broken file is a clear setup error, not a silent fallback.
        path.write_text("{not json")
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.SETUP_ERROR
        assert "not valid JSON" in entry.reason
    finally:
        path.unlink()


@pytest.mark.parametrize("fake_options", [{"require_otp": True}])
async def test_config_flow_with_otp_creates_entities(
    hass: HomeAssistant, fake, all_entities_enabled
):
    result = await _start_flow(hass)
    assert result["step_id"] == "otp"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"otp": "1"})
    assert result["errors"] == {"base": "invalid_otp"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"otp": OTP})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["refresh_token"] == "rt-1"
    await hass.async_block_till_done()

    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert entry.state is ConfigEntryState.LOADED
    # Setup reused the stored refresh token: no second OTP login.
    assert (fake.full_logins, fake.password_posts) == (1, 1)

    def state(entity_id):
        found = hass.states.get(entity_id)
        assert found is not None, f"{entity_id} missing; have {hass.states.async_entity_ids()}"
        return found

    assert state("sensor.bee_zed_battery").state == "71"
    assert state("sensor.bee_zed_range").state == "312.5"
    assert float(state("sensor.bee_zed_range_with_a_c").state) == pytest.approx(160.9, abs=0.1)
    assert state("sensor.bee_zed_charging_status").state == "charging"
    assert state("sensor.bee_zed_charge_time_remaining").state == "95"
    assert state("sensor.bee_zed_odometer").state == "18250"
    assert state("sensor.bee_zed_last_update").state == "2026-12-02T10:15:00+00:00"
    assert state("binary_sensor.bee_zed_charging").state == "on"
    assert state("binary_sensor.bee_zed_driver_door").state == "off"
    assert state("binary_sensor.bee_zed_boot").state == "on"
    assert state("binary_sensor.bee_zed_boot_lock").state == "on"  # on == unlocked
    assert state("binary_sensor.bee_zed_driver_door_lock").state == "off"
    assert state("binary_sensor.bee_zed_bonnet").state == "off"
    # Unrecognised raw value is reported as unknown, not guessed.
    assert state("binary_sensor.bee_zed_driver_window").state == "unknown"
    # Doors the car did not report are not created.
    assert hass.states.get("binary_sensor.bee_zed_passenger_door") is None
    locks = state("binary_sensor.bee_zed_locks")
    assert locks.state == "on" and locks.attributes["unlocked"] == ["lock_boot"]
    openings = state("binary_sensor.bee_zed_doors_and_windows")
    assert openings.state == "on" and openings.attributes["open"] == ["door_boot"]
    assert openings.attributes["unrecognised"] == ["window_driver"]
    assert state("device_tracker.bee_zed_location").attributes["latitude"] == -33.8688

    diag = await async_get_config_entry_diagnostics(hass, entry)
    dumped = json.dumps(diag)
    for secret in (VIN, "test-api-key", "test-graphql-key", "151.2093", "33.8688", USER, PASSWORD, "rt-1", "Bee Zed"):
        assert secret not in dumped, secret
    assert diag["vehicles"][0]["electric"]["batteryLevel"] == 71
    assert diag["vehicles"][0]["status"]["doors"]["driver"]["lockStatus"]["status"] == "locked"

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_privacy_and_clutter_defaults(hass: HomeAssistant, fake):
    """Location, per-door locks, windows and A/C range are off until enabled."""
    await _add_entry(hass)
    assert await hass.config_entries.async_setup_component(hass, DOMAIN, {}) if False else True
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    registry = er.async_get(hass)
    disabled = {
        e.entity_id for e in er.async_entries_for_config_entry(registry, entry.entry_id)
        if e.disabled_by is not None
    }
    assert disabled == {
        "device_tracker.bee_zed_location",
        "binary_sensor.bee_zed_driver_door_lock",
        "binary_sensor.bee_zed_boot_lock",
        "binary_sensor.bee_zed_driver_window",
    }
    assert hass.states.get("device_tracker.bee_zed_location") is None
    assert hass.states.get("binary_sensor.bee_zed_locks").state == "on"


@pytest.mark.parametrize("fake_options", [{"failing": ("/v3/telemetry", "/v1/location")}])
async def test_entities_appear_when_an_endpoint_recovers(
    hass: HomeAssistant, fake, all_entities_enabled
):
    entry = await _add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.bee_zed_battery").state == "71"
    assert hass.states.get("sensor.bee_zed_odometer") is None

    fake.failing.clear()
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("sensor.bee_zed_odometer").state == "18250"
    assert hass.states.get("device_tracker.bee_zed_location") is not None


async def test_bad_password_at_setup_starts_reauth(hass: HomeAssistant, fake):
    entry = await _add_entry(hass, password="stale")
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert [f["step_id"] for f in flows] == ["reauth_confirm"]
    result = await hass.config_entries.flow.async_configure(
        flows[0]["flow_id"], {"password": PASSWORD}
    )
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert entry.data["password"] == PASSWORD
    assert fake.password_posts == 2  # one stale, one good; no retry storm


async def test_profile_fault_is_not_a_password_prompt(hass: HomeAssistant, fake):
    """A wrong client_id must retry later, not ask for a password that cannot fix it."""
    entry = await _add_entry(hass, profile={**PROFILE, "client_id": "rotated"})
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert hass.config_entries.flow.async_progress() == []
    assert "client_id" in entry.reason


async def test_reconfigure_applies_new_profile(hass: HomeAssistant, fake):
    entry = await _add_entry(hass, profile={**PROFILE, "api_key": "old-key"})
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY

    result = await entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "reconfigure"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"profile": json.dumps(PROFILE)}
    )
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert entry.data["profile"]["api_key"] == "test-api-key"
    assert entry.data["password"] == PASSWORD


async def test_repair_issue_after_repeated_failures_and_clears(hass: HomeAssistant, fake, freezer):
    entry = await _add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    issues = ir.async_get(hass)
    issue_id = f"profile_outdated_{entry.entry_id}"

    fake.failing = {"/v1/vehicle/electric/status", "/v1/vehicle/status", "/v1/location", "/v3/telemetry"}
    for n in range(6):
        assert issues.async_get_issue(DOMAIN, issue_id) is None, n
        await entry.runtime_data.async_refresh()
    issue = issues.async_get_issue(DOMAIN, issue_id)
    assert issue is not None and "404" in issue.translation_placeholders["detail"]
    assert VIN not in json.dumps(issue.translation_placeholders)
    assert hass.states.get("sensor.bee_zed_battery").state == "unavailable"
    assert (await async_get_config_entry_diagnostics(hass, entry))["last_error"]

    fake.failing = set()
    await entry.runtime_data.async_refresh()
    assert issues.async_get_issue(DOMAIN, issue_id) is None
    assert hass.states.get("sensor.bee_zed_battery").state == "71"


async def test_diagnostics_work_when_setup_failed(hass: HomeAssistant, fake):
    entry = await _add_entry(hass, profile={**PROFILE, "api_key": "bad"})
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["setup_completed"] is False and diag["vehicles"] == []
    assert diag["profile"]["api_key"] == "<redacted>"
    assert diag["profile"]["graphql_api_key"] == "<redacted>"


async def test_options_flow_applies_and_token_saves_do_not_reload(hass: HomeAssistant, fake):
    entry = await _add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = entry.runtime_data
    assert entry.data["refresh_token"] == "rt-1"  # persisted by the token callback
    assert entry.runtime_data is coordinator  # ...without a reload

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"scan_interval_minutes": 30}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.runtime_data is not coordinator
    assert entry.runtime_data.update_interval.total_seconds() == 1800


async def test_duplicate_account_is_refused(hass: HomeAssistant, fake):
    await _add_entry(hass)
    result = await _start_flow(hass, username=USER.upper())
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "already_configured"


async def test_scheduled_poll_runs(hass: HomeAssistant, fake):
    entry = await _add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    before = fake.counts["/v1/vehicle/electric/status"]
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=16))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.counts["/v1/vehicle/electric/status"] == before + 1


@pytest.mark.parametrize("fake_options", [{"require_otp": False}])
async def test_transient_login_5xx_retries_not_reauth(hass, fake):
    """H2: a 503 from the auth host must become a retry, not a password prompt."""
    import custom_components.toyota_au.api as _api

    async def boom(self, *a, **k):
        return 503, "upstream", ""

    entry = await _add_entry(hass)
    orig = _api.ToyotaClient._send
    _api.ToyotaClient._send = boom
    try:
        assert not await hass.config_entries.async_setup(entry.entry_id)
    finally:
        _api.ToyotaClient._send = orig
    await hass.async_block_till_done()
    from homeassistant.config_entries import ConfigEntryState
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert hass.config_entries.flow.async_progress() == []


def test_non_finite_and_naive_timestamp():
    from custom_components.toyota_au.sensor import _number, _timestamp
    assert _number("NaN") is None and _number(float("inf")) is None
    assert _timestamp("2026-12-02T10:15:00").isoformat() == "2026-12-02T10:15:00+00:00"
    assert _timestamp("2026-12-02T10:15:00+09:30").isoformat() == "2026-12-02T00:45:00+00:00"


async def test_scalar_vehicles_payload_does_not_crash(fake):
    fake.vehicles_payload = 5
    async with _session() as session:
        with pytest.raises(api.ToyotaError):
            await _client(session).get_vehicles()


async def test_endpoint_failure_after_setup_shows_unavailable(hass, fake):
    """M1: an entity whose source endpoint stops answering goes unavailable,
    while entities fed by healthy endpoints keep reporting."""
    entry = await _add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("binary_sensor.bee_zed_charging").state == "on"
    fake.failing = {"/v1/vehicle/electric/status"}
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    # charging is fed only by the electric endpoint -> unavailable, not a stale "on"
    assert hass.states.get("binary_sensor.bee_zed_charging").state == "unavailable"
    # odometer comes from telemetry, which is still healthy
    assert hass.states.get("sensor.bee_zed_odometer").state == "18250"


# ---------------------------------------------- Australian sign-in tree (real)


def _hidden(key, value=""):
    return {
        "type": "HiddenValueCallback",
        "output": [{"name": "value", "value": value}, {"name": "id", "value": key}],
        "input": [{"name": "IDToken9", "value": value}],
    }


def test_au_sign_in_step_answers_locale_deviceprint_and_brand_flag():
    client = api.ToyotaClient(None, api.Profile.from_dict(PROFILE), USER, PASSWORD)
    data = {
        "callbacks": [
            FakeToyota._cb("NameCallback", "ui_locales"),
            _hidden("devicePrint"),
            _hidden("brandFlag"),
            FakeToyota._cb("NameCallback", "User Name"),
            FakeToyota._cb("PasswordCallback", "Password"),
        ]
    }
    client._answer_callbacks(data, None)
    values = [c["input"][0]["value"] for c in data["callbacks"]]
    assert values[0] == "en-AU"
    device = json.loads(values[1])
    assert device["appId"] == "com.au.toyota.oneapp" and device["language"] == "en-AU"
    assert device["emulator"] == "real" and "geolocation" not in device
    assert USER not in values[1]  # hardware id is derived, not the email
    assert values[2] == "false"
    assert values[3:] == [USER, PASSWORD]
    # same account -> same device id every time (avoids repeated new-device prompts)
    again = {"callbacks": [_hidden("devicePrint")]}
    client._answer_callbacks(again, None)
    assert json.loads(again["callbacks"][0]["input"][0]["value"])["hardwareId"] == device["hardwareId"]


def test_hidden_ui_locales_and_nz_locale():
    profile = api.Profile.from_dict({**PROFILE, "locale": "en-NZ"})
    client = api.ToyotaClient(None, profile, USER, PASSWORD)
    data = {"callbacks": [_hidden("ui_locales"), FakeToyota._cb("NameCallback", "UI Locale")]}
    client._answer_callbacks(data, None)
    assert [c["input"][0]["value"] for c in data["callbacks"]] == ["en-NZ", "en-NZ"]


@pytest.mark.parametrize(
    "message,expected",
    [
        ("Invalid UI Locale provided", api.AuthError),
        ("User Not Found", api.InvalidAuth),
        ("Invalid username or password", api.InvalidAuth),
        ("Your account is locked", api.InvalidAuth),
    ],
)
def test_server_messages_are_classified(message, expected):
    client = api.ToyotaClient(None, api.Profile.from_dict(PROFILE), USER, PASSWORD)
    data = {"callbacks": [FakeToyota._cb("TextOutputCallback", message)]}
    with pytest.raises(api.AuthError) as err:
        client._answer_callbacks(data, None)
    assert type(err.value) is expected


def test_locked_account_hidden_status_stops_login():
    client = api.ToyotaClient(None, api.Profile.from_dict(PROFILE), USER, PASSWORD)
    with pytest.raises(api.InvalidAuth, match="locked"):
        client._answer_callbacks({"callbacks": [_hidden("ACCOUNT_STATUS", "USER_LOCKED")]}, None)


async def test_opening_request_carries_the_locale(fake):
    """Real AU server: no locale on the first POST -> 'Invalid UI Locale provided'."""
    async with _session() as session:
        await _client(session).login()
    assert fake.full_logins == 1


async def test_wrong_locale_is_a_profile_error_not_a_bad_password(fake):
    async with _session() as session:
        client = api.ToyotaClient(
            session, api.Profile.from_dict({**PROFILE, "locale": "xx-YY"}), USER, PASSWORD
        )
        with pytest.raises(api.AuthError) as err:
            await client.login()
    assert type(err.value) is api.AuthError and "locale" in err.value.detail
    assert fake.password_posts == 0


async def test_generation_headers_come_from_the_vehicle_list(fake):
    """Real AU server: EV status needs x-generation, telemetry needs 'generation'."""
    async with _session() as session:
        client = _client(session)
        await client.get_vehicles()
        data = await client.get_vehicle_data(VIN)
    assert data["_errors"] == {}
    assert data["electric"]["batteryLevel"] == 71 and data["telemetry"] is not None


async def test_older_cars_keep_the_original_rest_header_names(fake):
    """21MM status, electric, and telemetry keep both generation header names.

    The per-endpoint names are only for 24MM and 26BEV. HTTP treats the names
    as case-insensitive, so the fake server cannot tell them apart.
    """
    seen: dict[str, dict[str, str]] = {}

    async with _session() as session:
        client = _client(session)
        send = client._send

        async def capture(method, url, stage, keys, **kwargs):
            if stage in ("status", "electric", "telemetry"):
                seen[stage] = dict(kwargs.get("headers") or {})
            return await send(method, url, stage, keys, **kwargs)

        client._send = capture
        await client.get_vehicles()
        data = await client.get_vehicle_data(VIN)

    assert data["_errors"] == {}
    for stage in ("status", "electric", "telemetry"):
        headers = seen[stage]
        assert headers["x-generation"] == "21MM"
        assert headers["generation"] == "21MM"
        assert "X-GENERATION" not in headers
        assert "X-REGION" not in headers
        assert "X-BRAND" not in headers
    assert seen["status"]["x-brand"] == "T"
    assert seen["status"]["x-region"] == "AU"


async def test_without_the_vehicle_list_generation_routes_fail(fake):
    async with _session() as session:
        data = await _client(session).get_vehicle_data(VIN)
    assert "x-generation" in data["_errors"]["electric"]


def test_save_device_details_is_ticked_and_can_be_turned_off():
    cb = {
        "type": "BooleanAttributeInputCallback",
        "output": [{"name": "prompt", "value": "Want to save device details?"}, {"name": "value", "value": False}],
        "input": [{"name": "IDToken5", "value": False}],
    }
    client = api.ToyotaClient(None, api.Profile.from_dict(PROFILE), USER, PASSWORD)
    data = {"callbacks": [json.loads(json.dumps(cb))]}
    client._answer_callbacks(data, None)
    assert data["callbacks"][0]["input"][0]["value"] is True
    client = api.ToyotaClient(None, api.Profile.from_dict({**PROFILE, "remember_device": False}), USER, PASSWORD)
    data = {"callbacks": [json.loads(json.dumps(cb))]}
    client._answer_callbacks(data, None)
    assert data["callbacks"][0]["input"][0]["value"] is False


def test_wrong_password_reports_remaining_attempts():
    client = api.ToyotaClient(None, api.Profile.from_dict(PROFILE), USER, PASSWORD)
    client._answer_callbacks({"callbacks": [FakeToyota._cb("PasswordCallback", "Password")]}, None)
    client._answer_callbacks({"callbacks": [_hidden("REMAINING_ATTEMPTS", "3")]}, None)
    with pytest.raises(api.InvalidAuth, match="3 attempt"):
        client._answer_callbacks({"callbacks": [FakeToyota._cb("PasswordCallback", "Password")]}, None)


# --------------------------------------- real Australian response shapes (bZ4X)


@pytest.mark.parametrize("fake_options", [{"au": True}])
async def test_au_shapes_map_to_entities(hass: HomeAssistant, fake, all_entities_enabled):
    entry = await _add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    def state(entity_id):
        found = hass.states.get(entity_id)
        assert found is not None, f"{entity_id} missing; have {sorted(hass.states.async_entity_ids())}"
        return found

    # EV status (the car's own numbers)
    assert state("sensor.bee_zed_battery").state == "100"
    assert state("sensor.bee_zed_range").state == "400.5"
    assert state("sensor.bee_zed_range_with_a_c").state == "350.2"
    assert state("sensor.bee_zed_charging_status").state == "not plugged in"  # plugStatus 45
    assert state("binary_sensor.bee_zed_charging").state == "off"
    assert state("binary_sensor.bee_zed_plugged_in").state == "off"
    # 65535 = no value: the sensor is not created until the car reports a real time
    assert hass.states.get("sensor.bee_zed_charge_time_remaining") is None
    # Telemetry
    assert state("sensor.bee_zed_odometer").state == "15000"
    assert state("sensor.bee_zed_next_service").state == "5000"
    assert state("sensor.bee_zed_front_left_tyre").state == "36"
    assert state("sensor.bee_zed_rear_right_tyre").attributes["unit_of_measurement"] == "psi"
    assert state("sensor.bee_zed_last_update").state == "2026-01-01T00:00:00+00:00"
    # Doors and locks from the AU status list
    assert state("binary_sensor.bee_zed_driver_side_door").state == "off"
    assert state("binary_sensor.bee_zed_driver_side_door_lock").state == "off"
    assert state("binary_sensor.bee_zed_passenger_side_rear_door_lock").state == "on"  # unlocked
    assert state("binary_sensor.bee_zed_hatch").state == "on"  # open
    assert state("binary_sensor.bee_zed_hood").state == "off"
    assert state("binary_sensor.bee_zed_driver_side_window").attributes["device_class"] == "window"
    assert hass.states.get("binary_sensor.bee_zed_moonroof") is None  # "Not Supported"
    locks = state("binary_sensor.bee_zed_locks")
    assert locks.state == "on" and locks.attributes["unlocked"] == ["Passenger Side Rear Door"]
    openings = state("binary_sensor.bee_zed_doors_and_windows")
    assert openings.state == "on" and openings.attributes["open"] == ["Hatch"]
    # Position comes from telemetry; the separate location route is not needed
    tracker = state("device_tracker.bee_zed_location")
    assert tracker.attributes["latitude"] == -33.8688

    diag = await async_get_config_entry_diagnostics(hass, entry)
    dumped = json.dumps(diag)
    assert "Driver Side" in dumped and "Unlocked" in dumped  # status words survive masking
    for secret in (VIN, "-33.8688", "151.2093", "Example St", "test-api-key", "test-graphql-key"):
        assert secret not in dumped, secret


@pytest.mark.parametrize("fake_options", [{"au": True}])
async def test_au_defaults_keep_the_device_page_short(hass: HomeAssistant, fake):
    entry = await _add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    registry = er.async_get(hass)
    entries = er.async_entries_for_config_entry(registry, entry.entry_id)
    disabled = {e.entity_id for e in entries if e.disabled_by is not None}
    assert "device_tracker.bee_zed_location" in disabled
    assert "binary_sensor.bee_zed_driver_side_door_lock" in disabled
    assert "binary_sensor.bee_zed_driver_side_window" in disabled
    enabled = {e.entity_id for e in entries if e.disabled_by is None}
    for wanted in ("sensor.bee_zed_battery", "sensor.bee_zed_range_with_a_c",
                   "binary_sensor.bee_zed_locks", "binary_sensor.bee_zed_doors_and_windows",
                   "binary_sensor.bee_zed_hatch", "sensor.bee_zed_front_left_tyre"):
        assert wanted in enabled, wanted


def test_status_list_parser_ignores_junk():
    from custom_components.toyota_au.binary_sensor import parse_status_list
    data = {"status": {"status": {"vehicleStatus": [
        "junk", {"category": "Driver Side", "sections": [None, {"section": ""}, {"section": "Door", "values": [5, {"value": "Ajar"}]}]},
    ]}}}
    assert parse_status_list(data) == {
        "driver_side_door": {"name": "Driver Side Door", "kind": "door", "open": "Ajar", "lock": None}
    }
    assert parse_status_list({}) == {}


@pytest.mark.parametrize("fake_options", [{"au": True}])
async def test_vehicle_picture_entity(hass: HomeAssistant, fake):
    entry = await _add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    picture = hass.states.get("image.bee_zed_picture")
    assert picture is not None
    assert picture.attributes["entity_picture"].startswith("/api/image_proxy/image.bee_zed_picture")

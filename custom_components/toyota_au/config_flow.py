"""Config flow for Toyota AU.

The region profile is read from <config>/toyota_au_profile.json when present,
so setup asks only for email and password. A paste box appears only when no
profile file exists.
"""

from __future__ import annotations

from collections.abc import Mapping
import json
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import (
    AuthError,
    InvalidAuth,
    OtpRequired,
    Profile,
    ProfileError,
    ToyotaClient,
    ToyotaError,
    new_cookie_jar,
)
from .const import (
    CONF_GUID,
    CONF_OTP,
    CONF_PROFILE,
    CONF_REFRESH_TOKEN,
    CONF_SCAN_INTERVAL_MIN,
    DEFAULT_SCAN_INTERVAL_MIN,
    DOMAIN,
    MAX_SCAN_INTERVAL_MIN,
    MIN_SCAN_INTERVAL_MIN,
    PROFILE_FILENAME,
)
from .profile_store import async_load_profile

_LOGGER = logging.getLogger(__name__)

_EMAIL = TextSelector(TextSelectorConfig(type=TextSelectorType.EMAIL))
_PASSWORD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
_JSON = TextSelector(TextSelectorConfig(multiline=True))
OTP_SCHEMA = vol.Schema({vol.Required(CONF_OTP): str})


class ToyotaAuConfigFlow(ConfigFlow, domain=DOMAIN):
    """Email + password, a profile from file (or pasted), optional OTP step."""

    VERSION = 1

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}
        self._client: ToyotaClient | None = None
        self._otp_prompt = ""
        self._detail = ""

    # ------------------------------------------------------------- helpers

    async def _resolve_profile(
        self, user_input: dict[str, Any] | None
    ) -> tuple[dict[str, Any] | None, str]:
        """Profile from file if there is one, else from the paste box.

        Returns (profile, description of where it came from). Raises ProfileError.
        """
        profile, source = await async_load_profile(self.hass)
        if profile is not None:
            return profile, source
        pasted = (user_input or {}).get(CONF_PROFILE, "")
        if not pasted.strip():
            return None, ""
        try:
            raw = json.loads(pasted)
        except ValueError as err:
            raise ProfileError(f"The pasted profile is not valid JSON ({err})") from err
        Profile.from_dict(raw)
        return {k: v for k, v in raw.items() if not str(k).startswith("_")}, "pasted profile"

    async def _profile_note(self) -> tuple[bool, str]:
        """(file found?, sentence for the form telling the user what will be used)."""
        try:
            profile, source = await async_load_profile(self.hass)
        except ProfileError as err:
            return True, f"Profile file problem: {err}"
        if profile is None:
            path = self.hass.config.path(PROFILE_FILENAME)
            return False, (
                f"No profile file found. Copy your completed profile to {path} and "
                "reopen this dialog, or paste it below."
            )
        parsed = Profile.from_dict(profile)
        return True, (
            f"Using {source}. Your password will be sent to {parsed.auth_host}; "
            f"vehicle data comes from {parsed.api_host}. Stop if those are not Toyota hosts."
        )

    async def _try_login(self, otp: str | None = None) -> str | None:
        """Log in and list vehicles. Returns an error key, or None on success."""
        self._detail = ""
        try:
            if self._client is None:
                self._client = ToyotaClient(
                    async_create_clientsession(self.hass, cookie_jar=new_cookie_jar()),
                    Profile.from_dict(self._data[CONF_PROFILE]),
                    self._data[CONF_USERNAME],
                    self._data[CONF_PASSWORD],
                )
            await self._client.login(otp)
        except OtpRequired as err:
            self._otp_prompt = err.prompt
            return "otp"
        except InvalidAuth as err:
            self._client, self._detail = None, err.detail
            return "invalid_auth"
        except AuthError as err:
            self._client, self._detail = None, err.detail
            return "auth_failed"
        except ToyotaError as err:  # could not reach the login host
            self._client, self._detail = None, err.detail
            return "auth_unreachable"

        try:
            vehicles = await self._client.get_vehicles()
        except ToyotaError as err:
            self._client, self._detail = None, err.detail
            return "cannot_connect"
        if not vehicles:
            self._client = None
            return "no_vehicles"
        self._data[CONF_REFRESH_TOKEN] = self._client.refresh_token
        self._data[CONF_GUID] = self._client.guid
        return None

    async def _finish(self) -> ConfigFlowResult:
        if self.source == SOURCE_REAUTH:
            return self.async_update_reload_and_abort(
                self._get_reauth_entry(), data=self._data
            )
        if self.source == SOURCE_RECONFIGURE:
            return self.async_update_reload_and_abort(
                self._get_reconfigure_entry(), data=self._data
            )
        return self.async_create_entry(
            title=f"myToyota ({self._data[CONF_USERNAME]})", data=self._data
        )

    def _detail_text(self) -> str:
        return f"Last attempt: {self._detail}" if self._detail else ""

    # --------------------------------------------------------------- steps

    async def async_step_user(
        self,
        user_input: dict[str, Any] | None = None,
        errors: dict[str, str] | None = None,
    ) -> ConfigFlowResult:
        errors = dict(errors or {})
        if user_input is not None and not errors:
            try:
                profile, _ = await self._resolve_profile(user_input)
            except ProfileError as err:
                profile, self._detail = None, str(err)
                errors["base"] = "invalid_profile"
            else:
                if profile is None:
                    errors["base"] = "profile_missing"
            if profile is not None:
                await self.async_set_unique_id(user_input[CONF_USERNAME].strip().lower())
                self._abort_if_unique_id_configured()
                self._data = {
                    CONF_USERNAME: user_input[CONF_USERNAME].strip(),
                    CONF_PASSWORD: user_input[CONF_PASSWORD],
                    CONF_PROFILE: profile,
                }
                self._client = None
                error = await self._try_login()
                if error is None:
                    return await self._finish()
                if error == "otp":
                    return await self.async_step_otp()
                errors["base"] = error

        has_file, note = await self._profile_note()
        fields: dict[Any, Any] = {
            vol.Required(CONF_USERNAME): _EMAIL,
            vol.Required(CONF_PASSWORD): _PASSWORD,
        }
        if not has_file:
            fields[vol.Required(CONF_PROFILE)] = _JSON
        # Never send the password back to the browser.
        suggested = {k: v for k, v in (user_input or self._data).items() if k == CONF_USERNAME}
        if not has_file and user_input and isinstance(user_input.get(CONF_PROFILE), str):
            suggested[CONF_PROFILE] = user_input[CONF_PROFILE]
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(vol.Schema(fields), suggested),
            errors=errors,
            description_placeholders={"profile_note": note, "detail": self._detail_text()},
        )

    async def async_step_otp(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            error = await self._try_login(user_input[CONF_OTP].strip())
            if error is None:
                return await self._finish()
            if error != "otp":
                # Go back to the form that started this, keeping the error.
                if self.source == SOURCE_REAUTH:
                    return await self.async_step_reauth_confirm(errors={"base": error})
                if self.source == SOURCE_RECONFIGURE:
                    return await self.async_step_reconfigure(errors={"base": error})
                return await self.async_step_user(errors={"base": error})
            errors["base"] = "invalid_otp"
        return self.async_show_form(
            step_id="otp",
            data_schema=OTP_SCHEMA,
            errors=errors,
            description_placeholders={"prompt": self._otp_prompt},
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        self._data = dict(entry_data)
        self._data.pop(CONF_REFRESH_TOKEN, None)
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self,
        user_input: dict[str, Any] | None = None,
        errors: dict[str, str] | None = None,
    ) -> ConfigFlowResult:
        errors = dict(errors or {})
        if user_input is not None and not errors:
            self._data[CONF_PASSWORD] = user_input[CONF_PASSWORD]
            self._client = None
            error = await self._try_login()
            if error is None:
                return await self._finish()
            if error == "otp":
                return await self.async_step_otp()
            errors["base"] = error
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): _PASSWORD}),
            errors=errors,
            description_placeholders={
                "username": self._data.get(CONF_USERNAME, ""),
                "detail": self._detail_text(),
            },
        )

    async def async_step_reconfigure(
        self,
        user_input: dict[str, Any] | None = None,
        errors: dict[str, str] | None = None,
    ) -> ConfigFlowResult:
        """Apply a changed profile (and optionally a new password) without re-adding."""
        entry = self._get_reconfigure_entry()
        if not self._data:
            self._data = dict(entry.data)
        errors = dict(errors or {})
        if user_input is not None and not errors:
            try:
                profile, _ = await self._resolve_profile(user_input)
            except ProfileError as err:
                profile, self._detail = None, str(err)
                errors["base"] = "invalid_profile"
            else:
                if profile is None:
                    errors["base"] = "profile_missing"
            if profile is not None:
                self._data[CONF_PROFILE] = profile
                if user_input.get(CONF_PASSWORD):
                    self._data[CONF_PASSWORD] = user_input[CONF_PASSWORD]
                self._data.pop(CONF_REFRESH_TOKEN, None)
                self._client = None
                error = await self._try_login()
                if error is None:
                    return await self._finish()
                if error == "otp":
                    return await self.async_step_otp()
                errors["base"] = error

        has_file, note = await self._profile_note()
        fields: dict[Any, Any] = {vol.Optional(CONF_PASSWORD): _PASSWORD}
        suggested: dict[str, Any] = {}
        if not has_file:
            fields[vol.Required(CONF_PROFILE)] = _JSON
            suggested[CONF_PROFILE] = (user_input or {}).get(CONF_PROFILE) or json.dumps(
                entry.data.get(CONF_PROFILE, {}), indent=2
            )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(vol.Schema(fields), suggested),
            errors=errors,
            description_placeholders={"profile_note": note, "detail": self._detail_text()},
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return ToyotaAuOptionsFlow()


class ToyotaAuOptionsFlow(OptionsFlow):
    """Poll interval."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            minutes = int(user_input[CONF_SCAN_INTERVAL_MIN])
            minutes = max(MIN_SCAN_INTERVAL_MIN, min(MAX_SCAN_INTERVAL_MIN, minutes))
            return self.async_create_entry(data={CONF_SCAN_INTERVAL_MIN: minutes})
        current = self.config_entry.options.get(
            CONF_SCAN_INTERVAL_MIN, DEFAULT_SCAN_INTERVAL_MIN
        )
        schema = vol.Schema(
            {
                vol.Required(CONF_SCAN_INTERVAL_MIN, default=current): NumberSelector(
                    NumberSelectorConfig(
                        min=MIN_SCAN_INTERVAL_MIN,
                        max=MAX_SCAN_INTERVAL_MIN,
                        step=1,
                        mode=NumberSelectorMode.BOX,
                        unit_of_measurement="min",
                    )
                )
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)

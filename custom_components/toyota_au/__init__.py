"""Toyota Connected Services Australia (unofficial, read-only)."""

from __future__ import annotations

import logging

from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from .api import Profile, ProfileError, ToyotaClient, new_cookie_jar
from .const import (
    CONF_GUID,
    CONF_PROFILE,
    CONF_REFRESH_TOKEN,
    CONF_SCAN_INTERVAL_MIN,
    DEFAULT_SCAN_INTERVAL_MIN,
    DOMAIN,
    ISSUE_PROFILE_OUTDATED,
)
from .coordinator import ToyotaConfigEntry, ToyotaCoordinator
from .profile_store import async_load_profile

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.BINARY_SENSOR, Platform.DEVICE_TRACKER, Platform.IMAGE, Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: ToyotaConfigEntry) -> bool:
    """Set up from a config entry."""
    try:
        # A profile file wins over the stored copy, so "edit file, reload" works.
        file_profile, source = await async_load_profile(hass)
        raw = file_profile if file_profile is not None else entry.data[CONF_PROFILE]
        profile = Profile.from_dict(raw)
    except ProfileError as err:
        raise ConfigEntryError(f"Invalid region profile: {err}") from err
    if file_profile is not None and file_profile != entry.data.get(CONF_PROFILE):
        _LOGGER.info("Using updated region profile from %s", source)
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_PROFILE: file_profile}
        )

    @callback
    def _save_tokens(refresh_token: str, guid: str) -> None:
        if (
            entry.data.get(CONF_REFRESH_TOKEN) != refresh_token
            or entry.data.get(CONF_GUID) != guid
        ):
            hass.config_entries.async_update_entry(
                entry,
                data={**entry.data, CONF_REFRESH_TOKEN: refresh_token, CONF_GUID: guid},
            )

    client = ToyotaClient(
        # Dedicated session that stores no cookies.
        async_create_clientsession(hass, cookie_jar=new_cookie_jar()),
        profile,
        entry.data[CONF_USERNAME],
        entry.data[CONF_PASSWORD],
        refresh_token=entry.data.get(CONF_REFRESH_TOKEN),
        guid=entry.data.get(CONF_GUID),
        on_tokens=_save_tokens,
    )
    coordinator = ToyotaCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_entry_updated))
    return True


async def _async_entry_updated(hass: HomeAssistant, entry: ToyotaConfigEntry) -> None:
    """Reload only when the poll interval changed (token saves must not reload)."""
    wanted = 60 * entry.options.get(CONF_SCAN_INTERVAL_MIN, DEFAULT_SCAN_INTERVAL_MIN)
    if entry.runtime_data.update_interval.total_seconds() != wanted:
        await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ToyotaConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ToyotaConfigEntry) -> None:
    """Clean up the repair issue when the integration is removed."""
    ir.async_delete_issue(hass, DOMAIN, f"{ISSUE_PROFILE_OUTDATED}_{entry.entry_id}")

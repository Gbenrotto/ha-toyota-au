"""Data coordinator for Toyota AU."""

from __future__ import annotations

from datetime import timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import VEHICLE_ENDPOINTS, InvalidAuth, OtpRequired, ToyotaClient, ToyotaError
from .const import (
    CONF_SCAN_INTERVAL_MIN,
    DEFAULT_SCAN_INTERVAL_MIN,
    DOMAIN,
    FAILURES_BEFORE_REPAIR,
    ISSUE_PROFILE_OUTDATED,
)

_LOGGER = logging.getLogger(__name__)

type ToyotaConfigEntry = ConfigEntry[ToyotaCoordinator]


class ToyotaCoordinator(DataUpdateCoordinator[dict[str, dict[str, Any]]]):
    """Polls Toyota's cloud. Read-only: never wakes the car."""

    config_entry: ToyotaConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: ToyotaConfigEntry, client: ToyotaClient
    ) -> None:
        minutes = entry.options.get(CONF_SCAN_INTERVAL_MIN, DEFAULT_SCAN_INTERVAL_MIN)
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(minutes=minutes),
        )
        self.client = client
        self.last_error: str | None = None
        self._vehicles: list[dict[str, Any]] | None = None
        self._failures = 0

    @property
    def _issue_id(self) -> str:
        return f"{ISSUE_PROFILE_OUTDATED}_{self.config_entry.entry_id}"

    def _failed(self, detail: str) -> UpdateFailed:
        self.last_error = detail
        self._failures += 1
        if self._failures >= FAILURES_BEFORE_REPAIR:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                self._issue_id,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key=ISSUE_PROFILE_OUTDATED,
                translation_placeholders={
                    "account": self.config_entry.title,
                    "detail": detail,
                },
            )
        return UpdateFailed(detail)

    async def _async_update_data(self) -> dict[str, dict[str, Any]]:
        try:
            if not self._vehicles:
                self._vehicles = await self.client.get_vehicles()
            data: dict[str, dict[str, Any]] = {}
            for vehicle in self._vehicles:
                vin = vehicle["vin"]
                data[vin] = await self.client.get_vehicle_data(vin)
                data[vin]["vehicle"] = vehicle
        except (InvalidAuth, OtpRequired) as err:
            # Only a credential problem should ask the user to sign in again.
            self.last_error = err.detail
            raise ConfigEntryAuthFailed(err.detail) from err
        except ToyotaError as err:
            raise self._failed(err.detail) from err

        if not data:
            raise self._failed("No vehicles on this account")
        if all(all(v.get(n) is None for n in VEHICLE_ENDPOINTS) for v in data.values()):
            errors = next(iter(data.values()))["_errors"]
            raise self._failed(
                "Every endpoint failed: " + "; ".join(f"{k}: {v}" for k, v in errors.items())
            )
        for vin, v in data.items():
            if v["_errors"]:
                _LOGGER.debug("Partial data for ...%s: %s", vin[-4:], v["_errors"])

        if self._failures >= FAILURES_BEFORE_REPAIR:
            ir.async_delete_issue(self.hass, DOMAIN, self._issue_id)
        self._failures = 0
        self.last_error = None
        return data

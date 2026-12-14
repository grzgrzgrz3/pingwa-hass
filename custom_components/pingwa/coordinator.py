"""Data update coordinator for the pingwa integration.

Polls ``GET /v1/me`` on a slow cadence to back the diagnostic status entities
(sensors + binary sensors) grouped under a single "pingwa" device.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .client import pingwa_headers
from .const import CONF_API_BASE, CONF_API_KEY, DOMAIN, LEGACY_UNIQUE_ID
from .ids import account_id

_LOGGER = logging.getLogger(__name__)

UPDATE_INTERVAL = timedelta(minutes=10)


def pingwa_device_info(entry: ConfigEntry) -> DeviceInfo:
    """Return the shared DeviceInfo grouping all pingwa entities."""
    return DeviceInfo(
        identifiers={(DOMAIN, entry.entry_id)},
        name="pingwa",
        manufacturer="pingwa",
        model="WhatsApp account",
        entry_type=DeviceEntryType.SERVICE,
        configuration_url="https://pingwa.dev",
    )


class PingwaCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Coordinator polling pingwa's GET /v1/me account status endpoint."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialise the coordinator from the config entry."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
        )
        self._entry = entry
        self._api_base: str = entry.data[CONF_API_BASE]
        self._api_key: str = entry.data[CONF_API_KEY]

    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch the current account status from pingwa."""
        session = async_get_clientsession(self.hass)
        url = f"{self._api_base}/v1/me"
        headers = pingwa_headers(self._api_key)
        try:
            async with session.get(
                url,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                if resp.status == 401:
                    raise ConfigEntryAuthFailed("pingwa API key rejected (401)")
                if resp.status != 200:
                    raise UpdateFailed(
                        f"pingwa /v1/me returned status {resp.status}"
                    )
                data = await resp.json()
        except (aiohttp.ClientError, TimeoutError) as err:
            raise UpdateFailed(f"Could not reach pingwa: {err}") from err
        self._adopt_account_id(data)
        return data

    def _adopt_account_id(self, me: Any) -> None:
        """Give an entry made before pingwa returned account_id its account id.

        Reauth compares the account behind a new key with this unique_id, so it
        can refuse a key for a different pingwa account.
        """
        new_id = account_id(me)
        if new_id is None or self._entry.unique_id != LEGACY_UNIQUE_ID:
            return
        self.hass.config_entries.async_update_entry(self._entry, unique_id=new_id)

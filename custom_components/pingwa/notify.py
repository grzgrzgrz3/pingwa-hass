"""Notify entity for the pingwa integration.

Uses the modern entity-based notify platform (NotifyEntity, HA 2024.6+):
users call `notify.send_message` targeting the `notify.pingwa` entity.
The legacy BaseNotificationService pattern is deprecated in core.
"""

from __future__ import annotations

import logging

import aiohttp

from homeassistant.components.notify import NotifyEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import ATTR_TEXT
from .coordinator import pingwa_device_info

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry,  # PingwaConfigEntry; untyped to avoid a circular import
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the pingwa notify entity from a config entry."""
    async_add_entities([PingwaNotifyEntity(entry)])


class PingwaNotifyEntity(NotifyEntity):
    """Send WhatsApp messages through pingwa."""

    _attr_should_poll = False
    # Join the shared "pingwa" device. has_entity_name + name=None makes this
    # the device's main feature, so the entity id stays notify.pingwa (the
    # device name). unique_id is unchanged from the original behaviour.
    _attr_has_entity_name = True
    _attr_name = None

    def __init__(self, entry) -> None:
        """Initialize the notify entity."""
        self._entry = entry
        self._attr_unique_id = entry.entry_id
        self._attr_device_info = pingwa_device_info(entry)

    async def async_send_message(self, message: str, title: str | None = None) -> None:
        """Send a WhatsApp message via POST /v1/notify."""
        runtime = self._entry.runtime_data
        session = async_get_clientsession(self.hass)
        headers = {"Authorization": f"Bearer {runtime.api_key}"}
        text = f"{title}\n{message}" if title else message

        try:
            async with session.post(
                f"{runtime.api_base}/v1/notify",
                headers=headers,
                json={ATTR_TEXT: text},
                timeout=aiohttp.ClientTimeout(total=30),
            ) as resp:
                if resp.status == 202:
                    return
                api_message = await _error_message(resp)
                if resp.status == 401:
                    _LOGGER.error(
                        "pingwa notify: API key rejected (401) — reconfigure"
                        " the integration"
                    )
                    return
                if resp.status in (402, 429):
                    _LOGGER.warning(
                        "pingwa notify: quota/rate limited (%s): %s",
                        resp.status,
                        api_message or "no detail",
                    )
                    return
                raise HomeAssistantError(
                    f"pingwa notify failed with status {resp.status}"
                    + (f": {api_message}" if api_message else "")
                )
        except TimeoutError as err:
            raise HomeAssistantError("pingwa notify timed out") from err
        except aiohttp.ClientError as err:
            raise HomeAssistantError(f"Could not reach pingwa: {err}") from err


async def _error_message(resp: aiohttp.ClientResponse) -> str | None:
    """Extract the {error, message, action} message from an error body."""
    try:
        body = await resp.json()
    except (aiohttp.ClientError, ValueError):
        return None
    if isinstance(body, dict):
        return body.get("message") or body.get("error")
    return None

"""Notify entities for the pingwa integration.

Uses the modern entity-based notify platform (NotifyEntity, HA 2024.6+):
users call `notify.send_message` targeting a pingwa notify entity. The legacy
BaseNotificationService pattern is deprecated in core.

`notify.send_message` has no target field, so who gets a message is a
property of the entity:

* notify.pingwa sends to the recipients set in the options ("Who
  notify.pingwa sends to"); absent, to this number's own phone as before;
* notify.pingwa_team always sends to the team (this number plus every active
  member), so one automation can alert the household and another only you
  without touching the options.
"""

from __future__ import annotations

import logging
from typing import Any

import aiohttp
from homeassistant.components.notify import NotifyEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api_errors import error_fields, error_message, response_body
from .client import pingwa_headers
from .const import ATTR_TEXT, ATTR_TO, CONF_NOTIFY_TO, TO_TEAM
from .coordinator import pingwa_device_info
from .send import NO_DELIVERABLE, describe_skipped, normalize_to, skipped_of

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry,  # PingwaConfigEntry; untyped to avoid a circular import
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the pingwa notify entities from a config entry."""
    async_add_entities([PingwaNotifyEntity(entry), PingwaTeamNotifyEntity(entry)])


class _PingwaSendEntity(NotifyEntity):
    """POST /v1/notify; subclasses say who gets it (_to)."""

    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(self, entry) -> None:
        """Initialize the notify entity."""
        self._entry = entry
        self._attr_device_info = pingwa_device_info(entry)

    def _to(self) -> str | list[str] | None:
        """Who this entity sends to; None = "me" (the body carries no `to`)."""
        raise NotImplementedError

    async def async_send_message(self, message: str, title: str | None = None) -> None:
        """Send a WhatsApp message via POST /v1/notify."""
        runtime = self._entry.runtime_data
        session = async_get_clientsession(self.hass)
        text = f"{title}\n{message}" if title else message
        payload: dict[str, Any] = {ATTR_TEXT: text}
        if (to := self._to()) is not None:
            payload[ATTR_TO] = to

        try:
            async with session.post(
                f"{runtime.api_base}/v1/notify",
                headers=pingwa_headers(runtime.api_key),
                json=payload,
                timeout=aiohttp.ClientTimeout(total=30),
            ) as resp:
                body = await response_body(resp)
                if resp.status == 202:
                    runtime.monthly_limit.sent(self.hass)
                    if skipped := skipped_of(body):
                        _LOGGER.warning(
                            "pingwa notify: not delivered to %s",
                            describe_skipped(skipped),
                        )
                    return
                api_message = error_message(body)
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
                    if resp.status == 402:
                        runtime.monthly_limit.refused(self.hass, body)
                    return
                detail = error_fields(body)
                if resp.status == 409 and detail.get("error") == NO_DELIVERABLE:
                    _LOGGER.warning(
                        "pingwa notify: nobody got it, nothing was sent or counted: %s",
                        describe_skipped(skipped_of(detail)) or "no detail",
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


class PingwaNotifyEntity(_PingwaSendEntity):
    """Send WhatsApp messages through pingwa (notify.pingwa)."""

    # name=None makes this the device's main feature, so the entity id stays
    # notify.pingwa (the device name). unique_id is unchanged from the
    # original behaviour.
    _attr_name = None

    def __init__(self, entry) -> None:
        """Initialize the notify entity."""
        super().__init__(entry)
        self._attr_unique_id = entry.entry_id

    def _to(self) -> str | list[str] | None:
        return normalize_to(self._entry.options.get(CONF_NOTIFY_TO))


class PingwaTeamNotifyEntity(_PingwaSendEntity):
    """Send to the whole team: this number plus every active member."""

    # Named "Team" by the translation key: notify.pingwa_team.
    _attr_translation_key = "team"

    def __init__(self, entry) -> None:
        """Initialize the team notify entity."""
        super().__init__(entry)
        self._attr_unique_id = f"{entry.entry_id}_team"

    def _to(self) -> str:
        return TO_TEAM

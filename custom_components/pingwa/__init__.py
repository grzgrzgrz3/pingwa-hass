"""The pingwa (WhatsApp) integration.

Inbound-only for this scaffold: registers an HA webhook that pingwa delivers
replies to, verifies the HMAC signature, and fires a `pingwa_reply` HA event.
Outbound notify/ask services arrive in a later release.
"""

from __future__ import annotations

import hmac
import logging
from hashlib import sha256
from typing import Any

import aiohttp
from aiohttp.web import Request, Response

from homeassistant.components import webhook
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    CONF_API_BASE,
    CONF_API_KEY,
    CONF_PINGWA_WEBHOOK_ID,
    CONF_WEBHOOK_ID,
    CONF_WEBHOOK_SECRET,
    DOMAIN,
    EVENT_REPLY,
    SIGNATURE_HEADER,
    SIGNATURE_PREFIX,
)

_LOGGER = logging.getLogger(__name__)

# Fields copied from the pingwa delivery payload into the HA event.
_EVENT_FIELDS = (
    "message_id",
    "body",
    "button_id",
    "reply_to_message_id",
    "window_open",
    "created_at",
)

type PingwaConfigEntry = ConfigEntry[dict[str, Any]]


async def async_setup_entry(hass: HomeAssistant, entry: PingwaConfigEntry) -> bool:
    """Set up pingwa from a config entry: register the inbound webhook handler."""
    webhook_id: str = entry.data[CONF_WEBHOOK_ID]
    secret: str = entry.data[CONF_WEBHOOK_SECRET]

    async def handle_webhook(
        hass: HomeAssistant, webhook_id: str, request: Request
    ) -> Response:
        """Handle an inbound pingwa delivery."""
        raw_body = await request.read()

        signature = request.headers.get(SIGNATURE_HEADER, "")
        expected = SIGNATURE_PREFIX + hmac.new(
            secret.encode("utf-8"), raw_body, sha256
        ).hexdigest()

        if not signature or not hmac.compare_digest(signature, expected):
            _LOGGER.warning("pingwa webhook: bad or missing signature; rejecting")
            return Response(status=401)

        try:
            payload = await request.json()
        except ValueError:
            _LOGGER.warning("pingwa webhook: body was not valid JSON")
            return Response(status=400)

        if not isinstance(payload, dict):
            _LOGGER.warning("pingwa webhook: JSON body was not an object")
            return Response(status=400)

        event_data = {field: payload.get(field) for field in _EVENT_FIELDS}
        hass.bus.async_fire(EVENT_REPLY, event_data)

        # Return 200 quickly so pingwa does not retry.
        return Response(status=200)

    webhook.async_register(
        hass,
        DOMAIN,
        "pingwa (WhatsApp)",
        webhook_id,
        handle_webhook,
    )
    _LOGGER.debug("Registered pingwa webhook %s", webhook_id)

    return True


async def async_unload_entry(hass: HomeAssistant, entry: PingwaConfigEntry) -> bool:
    """Unload a config entry: unregister the webhook and delete it on pingwa."""
    webhook_id: str = entry.data[CONF_WEBHOOK_ID]
    webhook.async_unregister(hass, webhook_id)

    api_base: str = entry.data[CONF_API_BASE]
    api_key: str = entry.data[CONF_API_KEY]
    pingwa_webhook_id: str = entry.data[CONF_PINGWA_WEBHOOK_ID]

    # Best-effort remote cleanup: ignore network errors.
    session = async_get_clientsession(hass)
    url = f"{api_base}/v1/webhooks/{pingwa_webhook_id}"
    headers = {"Authorization": f"Bearer {api_key}"}
    try:
        async with session.delete(url, headers=headers) as resp:
            if resp.status not in (200, 404):
                _LOGGER.debug(
                    "pingwa webhook delete returned status %s", resp.status
                )
    except aiohttp.ClientError as err:
        _LOGGER.debug("pingwa webhook delete failed (ignored): %s", err)

    return True

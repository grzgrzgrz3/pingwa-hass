"""The pingwa (WhatsApp) integration.

Registers an HA webhook that pingwa delivers replies to, verifies the HMAC
signature, and fires a `pingwa_reply` HA event. Provides a `notify.pingwa`
entity for outbound messages and a `pingwa.ask` service for question /
approval round-trips.
"""

from __future__ import annotations

import hmac
import logging
from dataclasses import dataclass
from hashlib import sha256

import aiohttp
from aiohttp.web import Request, Response

from homeassistant.components import webhook
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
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
    MAX_BODY_BYTES,
    SERVICE_ASK,
    SIGNATURE_HEADER,
    SIGNATURE_PREFIX,
)
from .coordinator import PingwaCoordinator
from .services import async_register_services

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.NOTIFY,
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
]

# Fields copied from the pingwa delivery payload into the HA event.
_EVENT_FIELDS = (
    "message_id",
    "body",
    "button_id",
    "reply_to_message_id",
    "window_open",
    "created_at",
)


@dataclass(slots=True)
class PingwaRuntimeData:
    """Runtime data for a pingwa config entry."""

    api_base: str
    api_key: str
    coordinator: PingwaCoordinator


type PingwaConfigEntry = ConfigEntry[PingwaRuntimeData]


async def async_setup_entry(hass: HomeAssistant, entry: PingwaConfigEntry) -> bool:
    """Set up pingwa from a config entry."""
    coordinator = PingwaCoordinator(hass, entry)
    # Deliberately NOT async_config_entry_first_refresh: status polling must
    # not block or fail setup if pingwa is unreachable. Entities simply show
    # unavailable until the first successful poll.
    await coordinator.async_refresh()

    entry.runtime_data = PingwaRuntimeData(
        api_base=entry.data[CONF_API_BASE],
        api_key=entry.data[CONF_API_KEY],
        coordinator=coordinator,
    )

    webhook_id: str = entry.data[CONF_WEBHOOK_ID]
    secret: str = entry.data[CONF_WEBHOOK_SECRET]

    async def handle_webhook(
        hass: HomeAssistant, webhook_id: str, request: Request
    ) -> Response:
        """Handle an inbound pingwa delivery."""
        # Pre-auth DoS guard: reject before reading the body. pingwa always
        # sends Content-Length, so a missing header is rejected too.
        if (
            request.content_length is None
            or request.content_length > MAX_BODY_BYTES
        ):
            _LOGGER.warning(
                "pingwa webhook: missing or oversize body (Content-Length=%s)",
                request.content_length,
            )
            return Response(status=413)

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
        # cloud_push: deliveries come from pingwa's servers, never the LAN.
        local_only=False,
        allowed_methods=["POST"],
    )
    _LOGGER.debug("Registered pingwa webhook %s", webhook_id)

    async_register_services(hass)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    return True


async def async_unload_entry(hass: HomeAssistant, entry: PingwaConfigEntry) -> bool:
    """Unload a config entry: unregister the webhook and delete it on pingwa."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    webhook_id: str = entry.data[CONF_WEBHOOK_ID]
    webhook.async_unregister(hass, webhook_id)
    hass.services.async_remove(DOMAIN, SERVICE_ASK)

    api_base: str = entry.data[CONF_API_BASE]
    api_key: str = entry.data[CONF_API_KEY]
    pingwa_webhook_id: str = entry.data[CONF_PINGWA_WEBHOOK_ID]

    # Best-effort remote cleanup: ignore network errors and hangs.
    session = async_get_clientsession(hass)
    url = f"{api_base}/v1/webhooks/{pingwa_webhook_id}"
    headers = {"Authorization": f"Bearer {api_key}"}
    try:
        async with session.delete(
            url, headers=headers, timeout=aiohttp.ClientTimeout(total=10)
        ) as resp:
            if resp.status not in (200, 404):
                _LOGGER.debug(
                    "pingwa webhook delete returned status %s", resp.status
                )
    except (TimeoutError, aiohttp.ClientError) as err:
        _LOGGER.debug("pingwa webhook delete failed (ignored): %s", err)

    return unload_ok

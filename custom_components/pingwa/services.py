"""Services for the pingwa integration."""

from __future__ import annotations

import logging
from typing import Any

import aiohttp
import voluptuous as vol
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .action_services import async_register_action_services
from .const import (
    ATTR_BUTTONS,
    ATTR_TEXT,
    ATTR_TIMEOUT,
    DEFAULT_ASK_TIMEOUT,
    DOMAIN,
    SERVICE_ASK,
    SERVICE_CREATE_ACTION,
    SERVICE_CREATE_GUEST,
    SERVICE_REMOVE_GUEST,
)

_SERVICES = (
    SERVICE_ASK,
    SERVICE_CREATE_ACTION,
    SERVICE_CREATE_GUEST,
    SERVICE_REMOVE_GUEST,
)

_LOGGER = logging.getLogger(__name__)

# Margin on top of the ask timeout so the HTTP request outlives the
# server-side wait instead of racing it.
_HTTP_TIMEOUT_MARGIN = 30

ASK_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_TEXT): cv.string,
        vol.Optional(ATTR_BUTTONS): vol.All(
            cv.ensure_list, [cv.string], vol.Length(min=1, max=3)
        ),
        # min 5 matches the services.yaml number selector, so raw YAML calls
        # get the same bound as the UI.
        vol.Optional(ATTR_TIMEOUT): vol.All(vol.Coerce(int), vol.Range(min=5)),
    }
)


@callback
def async_register_services(hass: HomeAssistant) -> None:
    """Register the pingwa services (idempotent)."""
    async_register_action_services(hass)
    if hass.services.has_service(DOMAIN, SERVICE_ASK):
        return

    async def handle_ask(call: ServiceCall) -> ServiceResponse:
        """Send a question to WhatsApp and (optionally) wait for the answer."""
        entries = hass.config_entries.async_loaded_entries(DOMAIN)
        if not entries:
            raise HomeAssistantError("pingwa is not set up")
        runtime = entries[0].runtime_data

        payload: dict[str, Any] = {ATTR_TEXT: call.data[ATTR_TEXT]}
        if ATTR_BUTTONS in call.data:
            payload[ATTR_BUTTONS] = call.data[ATTR_BUTTONS]
        timeout: int | None = call.data.get(ATTR_TIMEOUT)
        if timeout is not None:
            payload[ATTR_TIMEOUT] = timeout

        session = async_get_clientsession(hass)
        http_timeout = aiohttp.ClientTimeout(
            total=(timeout or DEFAULT_ASK_TIMEOUT) + _HTTP_TIMEOUT_MARGIN
        )
        headers = {"Authorization": f"Bearer {runtime.api_key}"}

        try:
            async with session.post(
                f"{runtime.api_base}/v1/ask",
                headers=headers,
                json=payload,
                timeout=http_timeout,
            ) as resp:
                if resp.status == 408:
                    # No answer within the timeout: a valid outcome.
                    if call.return_response:
                        return {"answered": False}
                    return None
                if resp.status == 200:
                    body = await resp.json()
                    if call.return_response:
                        return body if isinstance(body, dict) else {"result": body}
                    return None
                message = await _error_message(resp)
                raise HomeAssistantError(
                    f"pingwa ask failed with status {resp.status}"
                    + (f": {message}" if message else "")
                )
        except TimeoutError as err:
            raise HomeAssistantError("pingwa ask timed out") from err
        except aiohttp.ClientError as err:
            raise HomeAssistantError(f"Could not reach pingwa: {err}") from err

    hass.services.async_register(
        DOMAIN,
        SERVICE_ASK,
        handle_ask,
        schema=ASK_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )


@callback
def async_remove_services(hass: HomeAssistant) -> None:
    """Remove every pingwa service (the entry is unloading)."""
    for service in _SERVICES:
        hass.services.async_remove(DOMAIN, service)


async def _error_message(resp: aiohttp.ClientResponse) -> str | None:
    """Extract the {error, message, action} message from an error body."""
    try:
        body = await resp.json()
    except (aiohttp.ClientError, ValueError):
        return None
    if isinstance(body, dict):
        return body.get("message") or body.get("error")
    return None

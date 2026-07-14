"""Config flow for the pingwa integration."""

from __future__ import annotations

import logging
from typing import Any

import aiohttp
import voluptuous as vol

from homeassistant.components import webhook
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    CONF_API_BASE,
    CONF_API_KEY,
    CONF_PINGWA_WEBHOOK_ID,
    CONF_WEBHOOK_ID,
    CONF_WEBHOOK_SECRET,
    DEFAULT_API_BASE,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

STEP_USER_SCHEMA = vol.Schema({vol.Required(CONF_API_KEY): str})

# Fixed unique id: the integration is single-instance.
UNIQUE_ID = "pingwa_account"


class PingwaConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the pingwa config flow."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step where the user pastes their API key."""
        await self.async_set_unique_id(UNIQUE_ID)
        self._abort_if_unique_id_configured()

        errors: dict[str, str] = {}
        webhook_error: str | None = None

        if user_input is not None:
            api_key = user_input[CONF_API_KEY].strip()
            api_base = DEFAULT_API_BASE
            session = async_get_clientsession(self.hass)

            try:
                await _validate_api_key(session, api_base, api_key)
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            except CannotConnect:
                errors["base"] = "cannot_connect"
            else:
                # Generate an HA webhook id + externally reachable URL.
                webhook_id = webhook.async_generate_id()
                try:
                    external_url = webhook.async_generate_url(self.hass, webhook_id)
                except Exception:  # noqa: BLE001 - surface as a friendly error
                    _LOGGER.exception("Could not build an external webhook URL")
                    errors["base"] = "webhook_rejected"
                    external_url = None

                if external_url is not None:
                    try:
                        registration = await _register_webhook(
                            session, api_base, api_key, external_url
                        )
                    except WebhookRejected as err:
                        errors["base"] = "webhook_rejected"
                        # Surface pingwa's own guidance if we have it.
                        webhook_error = err.message
                    except CannotConnect:
                        errors["base"] = "cannot_connect"
                    else:
                        pingwa_webhook_id = registration.get("id")
                        secret = registration.get("secret")
                        if not pingwa_webhook_id or not secret:
                            _LOGGER.error(
                                "pingwa webhook registration response missing"
                                " id/secret: %s",
                                list(registration),
                            )
                            errors["base"] = "cannot_connect"
                        else:
                            return self.async_create_entry(
                                title="pingwa (WhatsApp)",
                                data={
                                    CONF_API_KEY: api_key,
                                    CONF_API_BASE: api_base,
                                    CONF_WEBHOOK_ID: webhook_id,
                                    CONF_PINGWA_WEBHOOK_ID: pingwa_webhook_id,
                                    CONF_WEBHOOK_SECRET: secret,
                                },
                            )

        # Only attach the reason placeholder when the CURRENT error uses it,
        # so a later retry failing differently never shows a stale reason.
        description_placeholders: dict[str, str] | None = None
        if errors.get("base") == "webhook_rejected":
            description_placeholders = {
                "reason": webhook_error or "the URL was not accepted."
            }

        return self.async_show_form(
            step_id="user",
            data_schema=STEP_USER_SCHEMA,
            errors=errors,
            description_placeholders=description_placeholders,
        )


async def _validate_api_key(
    session: aiohttp.ClientSession, api_base: str, api_key: str
) -> dict[str, Any]:
    """Validate the API key against GET /v1/me. Raise on failure."""
    url = f"{api_base}/v1/me"
    headers = {"Authorization": f"Bearer {api_key}"}
    try:
        async with session.get(url, headers=headers) as resp:
            if resp.status == 401:
                raise InvalidAuth
            if resp.status != 200:
                _LOGGER.error("Unexpected status %s from GET /v1/me", resp.status)
                raise CannotConnect
            return await resp.json()
    except aiohttp.ClientError as err:
        raise CannotConnect from err


async def _register_webhook(
    session: aiohttp.ClientSession, api_base: str, api_key: str, url: str
) -> dict[str, Any]:
    """POST /v1/webhooks to pingwa. Return {id, secret, ...} on success."""
    endpoint = f"{api_base}/v1/webhooks"
    headers = {"Authorization": f"Bearer {api_key}"}
    try:
        async with session.post(endpoint, headers=headers, json={"url": url}) as resp:
            if resp.status == 201:
                return await resp.json()
            if resp.status in (409, 422):
                message = await _error_message(resp)
                raise WebhookRejected(message)
            _LOGGER.error(
                "Unexpected status %s registering pingwa webhook", resp.status
            )
            raise CannotConnect
    except aiohttp.ClientError as err:
        raise CannotConnect from err


async def _error_message(resp: aiohttp.ClientResponse) -> str | None:
    """Extract the {error, message, action} message from an error body."""
    try:
        body = await resp.json()
    except (aiohttp.ClientError, ValueError):
        return None
    if isinstance(body, dict):
        return body.get("message") or body.get("error")
    return None


class CannotConnect(Exception):
    """Error to indicate we cannot reach pingwa."""


class InvalidAuth(Exception):
    """Error to indicate the API key is invalid."""


class WebhookRejected(Exception):
    """Error to indicate pingwa refused to register the webhook URL."""

    def __init__(self, message: str | None = None) -> None:
        """Store the human-readable reason from pingwa, if any."""
        super().__init__(message or "webhook rejected")
        self.message = message

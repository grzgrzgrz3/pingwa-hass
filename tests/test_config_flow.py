"""Tests for the pingwa config flow."""

from __future__ import annotations

import json
from unittest.mock import patch

import aiohttp

from homeassistant.config_entries import SOURCE_USER
from homeassistant.data_entry_flow import FlowResultType

from custom_components.pingwa.const import (
    CONF_API_BASE,
    CONF_API_KEY,
    CONF_PINGWA_WEBHOOK_ID,
    CONF_WEBHOOK_ID,
    CONF_WEBHOOK_SECRET,
    DOMAIN,
)

from .conftest import API_BASE

EXTERNAL_URL = "https://ha.example.com"


async def _init_flow(hass):
    hass.config.external_url = EXTERNAL_URL
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )


async def test_happy_path(hass, aioclient_mock) -> None:
    """Full flow: valid key, webhook registered, entry created."""
    aioclient_mock.get(
        f"{API_BASE}/v1/me", json={"phone": "+48***123", "plan": "free"}
    )
    aioclient_mock.post(
        f"{API_BASE}/v1/webhooks",
        status=201,
        json={
            "id": "wh_42",
            "url": f"{EXTERNAL_URL}/api/webhook/xyz",
            "secret": "whsec_new",
            "active": True,
            "created_at": "2026-07-15T00:00:00Z",
        },
    )

    result = await _init_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    with patch(
        "custom_components.pingwa.async_setup_entry", return_value=True
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_API_KEY: "pw_valid"}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    data = result["data"]
    assert data[CONF_API_KEY] == "pw_valid"
    assert data[CONF_API_BASE] == API_BASE
    assert data[CONF_PINGWA_WEBHOOK_ID] == "wh_42"
    assert data[CONF_WEBHOOK_SECRET] == "whsec_new"
    assert data[CONF_WEBHOOK_ID]

    # The URL registered with pingwa points at the external HA webhook.
    method, url, body, headers = aioclient_mock.mock_calls[-1]
    if isinstance(body, (bytes, str)):
        body = json.loads(body)
    assert body["url"] == f"{EXTERNAL_URL}/api/webhook/{data[CONF_WEBHOOK_ID]}"
    assert headers["Authorization"] == "Bearer pw_valid"


async def test_invalid_auth(hass, aioclient_mock) -> None:
    """A 401 from /v1/me shows invalid_auth."""
    aioclient_mock.get(f"{API_BASE}/v1/me", status=401)

    result = await _init_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "pw_bad"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}


async def test_cannot_connect(hass, aioclient_mock) -> None:
    """A network error shows cannot_connect."""
    aioclient_mock.get(f"{API_BASE}/v1/me", exc=aiohttp.ClientError("boom"))

    result = await _init_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "pw_valid"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


async def test_webhook_rejected_422(hass, aioclient_mock) -> None:
    """A 422 (non-public URL) shows webhook_rejected with pingwa's reason."""
    aioclient_mock.get(f"{API_BASE}/v1/me", json={"phone": "+48***123"})
    aioclient_mock.post(
        f"{API_BASE}/v1/webhooks",
        status=422,
        json={
            "error": "invalid_url",
            "message": "URL must be a public HTTPS address.",
            "action": "Expose your Home Assistant over HTTPS.",
        },
    )

    result = await _init_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "pw_valid"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "webhook_rejected"}
    assert (
        result["description_placeholders"]["reason"]
        == "URL must be a public HTTPS address."
    )


async def test_webhook_rejected_409_cap(hass, aioclient_mock) -> None:
    """A 409 (webhook cap reached) also maps to webhook_rejected."""
    aioclient_mock.get(f"{API_BASE}/v1/me", json={"phone": "+48***123"})
    aioclient_mock.post(
        f"{API_BASE}/v1/webhooks",
        status=409,
        json={
            "error": "webhook_limit",
            "message": "Webhook limit reached (5).",
            "action": "Delete an existing webhook first.",
        },
    )

    result = await _init_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "pw_valid"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "webhook_rejected"}
    assert (
        result["description_placeholders"]["reason"]
        == "Webhook limit reached (5)."
    )


async def test_single_instance_abort(hass, config_entry) -> None:
    """A second flow aborts when pingwa is already configured."""
    config_entry.add_to_hass(hass)

    result = await _init_flow(hass)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"

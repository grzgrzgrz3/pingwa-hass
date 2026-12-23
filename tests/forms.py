"""Shared by the tests of the Configure forms (create a button, invite a guest)."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import MagicMock

import aiohttp
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.pingwa.const import (
    CONF_API_BASE,
    CONF_API_KEY,
    CONF_CURSOR,
    CONF_TRANSPORT,
    CONF_WEBHOOK_ID,
    DOMAIN,
    TRANSPORT_POLL,
)

from .conftest import API_BASE, API_KEY, WEBHOOK_ID, setup_entry

ACTIONS_URL = f"{API_BASE}/v1/actions"
GUESTS_URL = f"{API_BASE}/v1/guests"
EVENTS_URL = f"{API_BASE}/v1/actions/events"
INBOX_URL = f"{API_BASE}/v1/inbox"
EXTERNAL_URL = "https://ha.example.com"
TARGET_URL = f"{EXTERNAL_URL}/api/webhook/{WEBHOOK_ID}"

SECRET = "whsec_created_secret"
LINK = "https://wa.me/48500100200?text=join%20guest-abc123"

# The answer to a refused call: (status, body, error key, text the user must see).
SCOPE_REFUSAL = (
    403,
    {"detail": {"error": "insufficient_scope", "required": "manage",
                "message": "This API key does not have the 'manage' scope."}},
    "missing_scope",
    "This API key does not have the 'manage' scope.",
)
KEY_REFUSAL = (
    401, {"detail": {"error": "invalid_api_key", "message": "Unknown key."}},
    "invalid_auth", None,
)


def plan_refusal(message: str) -> tuple:
    return (
        402, {"detail": {"error": "plan_limit", "message": message}},
        "plan_limit", message,
    )


# Refused before anything was sent, and sent with no answer.
OFFLINE = aiohttp.ClientConnectorError(MagicMock(), OSError("offline"))
LOST_ANSWERS = [TimeoutError(), aiohttp.ServerDisconnectedError()]


async def park(method, url, data):
    """A long poll that never answers."""
    await asyncio.sleep(3600)
    raise AssertionError("unreachable")


def poll_entry(options: dict | None = None) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="pingwa (WhatsApp)",
        unique_id="pingwa_account",
        data={
            CONF_API_KEY: API_KEY,
            CONF_API_BASE: API_BASE,
            CONF_WEBHOOK_ID: WEBHOOK_ID,
            CONF_TRANSPORT: TRANSPORT_POLL,
            CONF_CURSOR: "2026-11-15T07:00:00+00:00",
        },
        options=options or {},
    )


def with_options(entry: MockConfigEntry, options: dict) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN, title=entry.title, unique_id=entry.unique_id,
        data=dict(entry.data), options=options,
    )


async def setup_transport(
    hass, aioclient_mock, config_entry, transport: str, options: dict | None = None
) -> MockConfigEntry:
    """A loaded entry on the webhook or the polling transport."""
    if transport == "poll":
        aioclient_mock.get(INBOX_URL, side_effect=park)
        aioclient_mock.get(EVENTS_URL, side_effect=park)
        entry = poll_entry(options)
    else:
        hass.config.external_url = EXTERNAL_URL
        entry = with_options(config_entry, options or {})
    await setup_entry(hass, entry)
    return entry


async def open_form(hass, entry, step: str):
    """Configure -> one menu item."""
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    return await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": step}
    )


async def submit(hass, form, data: dict | None = None):
    return await hass.config_entries.options.async_configure(
        form["flow_id"], data or {}
    )


def body(call) -> dict:
    raw = call[2]
    return json.loads(raw) if isinstance(raw, (bytes, str)) else raw


def calls(aioclient_mock, method: str, url: str) -> list:
    return [
        c for c in aioclient_mock.mock_calls
        if c[0].upper() == method and str(c[1]).split("?")[0] == url
    ]


def shown(form) -> dict:
    """What the form is filled with: suggested values, else defaults."""
    values = {}
    for key in form["data_schema"].schema:
        description = getattr(key, "description", None) or {}
        if "suggested_value" in description:
            values[str(key)] = description["suggested_value"]
        elif callable(getattr(key, "default", None)):
            values[str(key)] = key.default()
    return values


async def wait_for(cond, timeout: float = 5.0) -> None:
    async with asyncio.timeout(timeout):
        while not cond():
            await asyncio.sleep(0.01)

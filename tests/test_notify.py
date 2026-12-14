"""Tests for the pingwa notify entity."""

from __future__ import annotations

import json

import aiohttp
import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.pingwa.const import DOMAIN

from .conftest import API_BASE, API_KEY, setup_entry

NOTIFY_URL = f"{API_BASE}/v1/notify"


def _last_call_body(aioclient_mock):
    method, url, body, headers = aioclient_mock.mock_calls[-1]
    if isinstance(body, (bytes, str)):
        body = json.loads(body)
    return method, str(url), body, headers


async def test_send_message(hass, config_entry, aioclient_mock) -> None:
    """notify.send_message posts the text with the Bearer key."""
    aioclient_mock.post(NOTIFY_URL, status=202, json={"id": "msg_1"})
    await setup_entry(hass, config_entry)

    assert hass.states.get("notify.pingwa") is not None

    await hass.services.async_call(
        "notify",
        "send_message",
        {"entity_id": "notify.pingwa", "message": "washing machine done"},
        blocking=True,
    )

    method, url, body, headers = _last_call_body(aioclient_mock)
    assert method.upper() == "POST"
    assert url == NOTIFY_URL
    assert body == {"text": "washing machine done"}
    assert headers["Authorization"] == f"Bearer {API_KEY}"


async def test_send_message_with_title(hass, config_entry, aioclient_mock) -> None:
    """A title is prepended to the message body."""
    aioclient_mock.post(NOTIFY_URL, status=202, json={"id": "msg_2"})
    await setup_entry(hass, config_entry)

    await hass.services.async_call(
        "notify",
        "send_message",
        {
            "entity_id": "notify.pingwa",
            "message": "door open",
            "title": "Alarm",
        },
        blocking=True,
    )

    _, _, body, _ = _last_call_body(aioclient_mock)
    assert body == {"text": "Alarm\ndoor open"}


async def test_rate_limit_raises(hass, config_entry, aioclient_mock) -> None:
    """Nothing was sent: the automation must see the 429."""
    aioclient_mock.post(
        NOTIFY_URL,
        status=429,
        json={"detail": {"error": "rate_limited", "message": "Slow down."}},
    )
    await setup_entry(hass, config_entry)

    with pytest.raises(HomeAssistantError) as err:
        await _send(hass)
    assert err.value.translation_key == "rate_limited"


async def test_monthly_limit_raises(hass, config_entry, aioclient_mock) -> None:
    aioclient_mock.post(
        NOTIFY_URL,
        status=402,
        json={"detail": {"error": "quota_exceeded", "message": "Monthly quota exceeded."}},
    )
    await setup_entry(hass, config_entry)

    with pytest.raises(HomeAssistantError) as err:
        await _send(hass)
    assert err.value.translation_key == "monthly_limit"


async def test_rejected_key_raises_and_starts_reauth(
    hass, config_entry, aioclient_mock
) -> None:
    """A 401 raises and asks for a new key at once (not at the next poll)."""
    aioclient_mock.post(NOTIFY_URL, status=401, json={"detail": {"error": "invalid_key"}})
    await setup_entry(hass, config_entry)

    with pytest.raises(HomeAssistantError) as err:
        await _send(hass)
    assert err.value.translation_key == "invalid_auth"

    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f["context"]["source"] for f in flows] == ["reauth"]


async def _send(hass) -> None:
    await hass.services.async_call(
        "notify",
        "send_message",
        {"entity_id": "notify.pingwa", "message": "hello"},
        blocking=True,
    )


async def test_unexpected_status_raises(
    hass, config_entry, aioclient_mock
) -> None:
    """An unexpected non-202 status raises HomeAssistantError."""
    aioclient_mock.post(
        NOTIFY_URL, status=500, json={"detail": {"error": "server_error", "message": "boom"}}
    )
    await setup_entry(hass, config_entry)

    with pytest.raises(HomeAssistantError, match="status 500"):
        await _send(hass)


async def test_network_error_raises(hass, config_entry, aioclient_mock) -> None:
    """A network error raises HomeAssistantError."""
    aioclient_mock.post(NOTIFY_URL, exc=aiohttp.ClientError("unreachable"))
    await setup_entry(hass, config_entry)

    with pytest.raises(HomeAssistantError, match="Could not reach pingwa"):
        await _send(hass)


async def test_timeout_raises(hass, config_entry, aioclient_mock) -> None:
    """A hung endpoint raises HomeAssistantError, not raw TimeoutError."""
    aioclient_mock.post(NOTIFY_URL, exc=TimeoutError())
    await setup_entry(hass, config_entry)

    with pytest.raises(HomeAssistantError, match="timed out"):
        await _send(hass)

"""Tests for the pingwa.ask service."""

from __future__ import annotations

import json

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.pingwa.const import DOMAIN, SERVICE_ASK

from .conftest import API_BASE, API_KEY, setup_entry

ASK_URL = f"{API_BASE}/v1/ask"


def _last_call_body(aioclient_mock):
    method, url, body, headers = aioclient_mock.mock_calls[-1]
    if isinstance(body, (bytes, str)):
        body = json.loads(body)
    return method, str(url), body, headers


async def test_ask_returns_response(hass, config_entry, aioclient_mock) -> None:
    """pingwa.ask passes fields through and returns the API response."""
    aioclient_mock.post(
        ASK_URL,
        status=200,
        json={
            "message_id": "msg_9",
            "answered": True,
            "reply": {
                "body": "Approve",
                "button_id": "approve",
                "created_at": "2026-07-15T10:05:00Z",
            },
        },
    )
    await setup_entry(hass, config_entry)

    response = await hass.services.async_call(
        DOMAIN,
        SERVICE_ASK,
        {
            "text": "Deploy to production?",
            "buttons": ["Approve", "Reject"],
            "timeout": 60,
        },
        blocking=True,
        return_response=True,
    )

    assert response["answered"] is True
    assert response["reply"]["button_id"] == "approve"

    method, url, body, headers = _last_call_body(aioclient_mock)
    assert method.upper() == "POST"
    assert url == ASK_URL
    assert body == {
        "text": "Deploy to production?",
        "buttons": ["Approve", "Reject"],
        "timeout": 60,
    }
    assert headers["Authorization"] == f"Bearer {API_KEY}"


async def test_ask_timeout_returns_answered_false(
    hass, config_entry, aioclient_mock
) -> None:
    """A 408 (no answer within timeout) is a valid outcome, not an error."""
    aioclient_mock.post(ASK_URL, status=408, json={"detail": {"error": "timeout"}})
    await setup_entry(hass, config_entry)

    response = await hass.services.async_call(
        DOMAIN,
        SERVICE_ASK,
        {"text": "Anyone home?", "timeout": 5},
        blocking=True,
        return_response=True,
    )

    assert response == {"answered": False}


async def test_ask_without_optional_fields(
    hass, config_entry, aioclient_mock
) -> None:
    """buttons/timeout are omitted from the payload when not provided."""
    aioclient_mock.post(
        ASK_URL, status=200, json={"message_id": "msg_1", "answered": False}
    )
    await setup_entry(hass, config_entry)

    await hass.services.async_call(
        DOMAIN,
        SERVICE_ASK,
        {"text": "Ping?"},
        blocking=True,
        return_response=True,
    )

    _, _, body, _ = _last_call_body(aioclient_mock)
    assert body == {"text": "Ping?"}


async def test_ask_error_status_raises(
    hass, config_entry, aioclient_mock
) -> None:
    """A non-200/408 status raises HomeAssistantError with the API message."""
    aioclient_mock.post(
        ASK_URL,
        status=422,
        json={"detail": {"error": "invalid_buttons", "message": "Too many buttons."}},
    )
    await setup_entry(hass, config_entry)

    with pytest.raises(HomeAssistantError, match="Too many buttons."):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_ASK,
            {"text": "Deploy?"},
            blocking=True,
            return_response=True,
        )


async def test_ask_timeout_error_raises(
    hass, config_entry, aioclient_mock
) -> None:
    """A hung endpoint raises HomeAssistantError, not raw TimeoutError."""
    aioclient_mock.post(ASK_URL, exc=TimeoutError())
    await setup_entry(hass, config_entry)

    with pytest.raises(HomeAssistantError, match="timed out"):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_ASK,
            {"text": "Deploy?"},
            blocking=True,
            return_response=True,
        )

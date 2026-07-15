"""Tests for the pingwa diagnostic sensors."""

from __future__ import annotations

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.pingwa.const import (
    CONF_API_BASE,
    CONF_API_KEY,
    CONF_PINGWA_WEBHOOK_ID,
    CONF_WEBHOOK_ID,
    CONF_WEBHOOK_SECRET,
    CONF_WEBHOOK_URL,
    DOMAIN,
)

from .conftest import (
    API_BASE,
    API_KEY,
    PINGWA_WEBHOOK_ID,
    WEBHOOK_ID,
    WEBHOOK_SECRET,
    setup_entry,
)

ME_URL = f"{API_BASE}/v1/me"

ME_PAYLOAD = {
    "phone": "+*******0200",
    "plan": "free",
    "active": True,
    "window_open": True,
    "usage": {"paid_used": 2, "paid_quota": 30, "total_used": 5},
    "keys": {"active": 1, "list": "GET /v1/keys"},
}

WEBHOOK_URL = f"https://ha.example.com/api/webhook/{WEBHOOK_ID}"


def _entry_with_webhook_url() -> MockConfigEntry:
    """Return a mock pingwa config entry with CONF_WEBHOOK_URL populated."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="pingwa (WhatsApp)",
        unique_id="pingwa_account",
        data={
            CONF_API_KEY: API_KEY,
            CONF_API_BASE: API_BASE,
            CONF_WEBHOOK_ID: WEBHOOK_ID,
            CONF_PINGWA_WEBHOOK_ID: PINGWA_WEBHOOK_ID,
            CONF_WEBHOOK_SECRET: WEBHOOK_SECRET,
            CONF_WEBHOOK_URL: WEBHOOK_URL,
        },
    )


async def test_sensor_states(hass, aioclient_mock) -> None:
    """Sensors reflect the coordinator payload and static entry data."""
    aioclient_mock.get(ME_URL, json=ME_PAYLOAD)
    entry = _entry_with_webhook_url()
    await setup_entry(hass, entry)

    assert hass.states.get("sensor.pingwa_phone").state == "+*******0200"
    assert hass.states.get("sensor.pingwa_plan").state == "free"

    messages = hass.states.get("sensor.pingwa_messages_sent")
    assert messages.state == "5"
    assert messages.attributes["paid_used"] == 2
    assert messages.attributes["paid_quota"] == 30
    assert messages.attributes["state_class"] == "total"

    assert hass.states.get("sensor.pingwa_api_keys").state == "1"
    # webhook_url sensor shows the host only, not the full URL.
    assert hass.states.get("sensor.pingwa_webhook_host").state == "ha.example.com"


async def test_sensor_unavailable_when_payload_missing(
    hass, aioclient_mock
) -> None:
    """Coordinator sensors are unavailable if /v1/me is unreachable."""
    import aiohttp

    aioclient_mock.get(ME_URL, exc=aiohttp.ClientError("offline"))
    entry = _entry_with_webhook_url()
    await setup_entry(hass, entry)

    # Coordinator-backed sensors unavailable, no exception raised.
    assert hass.states.get("sensor.pingwa_phone").state == "unavailable"
    assert hass.states.get("sensor.pingwa_messages_sent").state == "unavailable"
    # The webhook_url sensor is static from the entry: still available.
    assert hass.states.get("sensor.pingwa_webhook_host").state == "ha.example.com"


async def test_sensor_partial_payload_no_exception(
    hass, aioclient_mock
) -> None:
    """A partial payload never raises; missing keys read as unknown/None."""
    aioclient_mock.get(ME_URL, json={"phone": "+*******0200"})
    entry = _entry_with_webhook_url()
    await setup_entry(hass, entry)

    assert hass.states.get("sensor.pingwa_phone").state == "+*******0200"
    # Missing usage/keys -> value None -> state "unknown".
    assert hass.states.get("sensor.pingwa_messages_sent").state == "unknown"
    assert hass.states.get("sensor.pingwa_api_keys").state == "unknown"


async def test_sensor_webhook_url_absent(hass, aioclient_mock) -> None:
    """No stored URL leaves the sensor unknown, not erroring."""
    aioclient_mock.get(ME_URL, json=ME_PAYLOAD)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="pingwa (WhatsApp)",
        unique_id="pingwa_account",
        data={
            CONF_API_KEY: API_KEY,
            CONF_API_BASE: API_BASE,
            CONF_WEBHOOK_ID: WEBHOOK_ID,
            CONF_PINGWA_WEBHOOK_ID: PINGWA_WEBHOOK_ID,
            CONF_WEBHOOK_SECRET: WEBHOOK_SECRET,
        },
    )
    await setup_entry(hass, entry)

    assert hass.states.get("sensor.pingwa_webhook_host").state == "unknown"

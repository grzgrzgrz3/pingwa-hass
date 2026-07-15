"""Tests for the pingwa diagnostic binary sensors."""

from __future__ import annotations

from .conftest import API_BASE, setup_entry

ME_URL = f"{API_BASE}/v1/me"


async def test_binary_sensors_on(hass, config_entry, aioclient_mock) -> None:
    """Both binary sensors are on when window_open + active are true."""
    aioclient_mock.get(
        ME_URL, json={"window_open": True, "active": True, "plan": "free"}
    )
    await setup_entry(hass, config_entry)

    assert hass.states.get("binary_sensor.pingwa_whatsapp_window_open").state == "on"
    assert hass.states.get("binary_sensor.pingwa_account_active").state == "on"


async def test_binary_sensors_off(hass, config_entry, aioclient_mock) -> None:
    """Both binary sensors are off when window_open + active are false."""
    aioclient_mock.get(
        ME_URL, json={"window_open": False, "active": False, "plan": "free"}
    )
    await setup_entry(hass, config_entry)

    assert hass.states.get("binary_sensor.pingwa_whatsapp_window_open").state == "off"
    assert hass.states.get("binary_sensor.pingwa_account_active").state == "off"


async def test_binary_sensors_unavailable_when_unreachable(
    hass, config_entry, aioclient_mock
) -> None:
    """Binary sensors are unavailable if /v1/me is unreachable."""
    import aiohttp

    aioclient_mock.get(ME_URL, exc=aiohttp.ClientError("offline"))
    await setup_entry(hass, config_entry)

    window = hass.states.get("binary_sensor.pingwa_whatsapp_window_open")
    assert window.state == "unavailable"

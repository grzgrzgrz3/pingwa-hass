"""Tests for the pingwa data update coordinator."""

from __future__ import annotations

import aiohttp
import pytest
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.pingwa.coordinator import PingwaCoordinator

from .conftest import API_BASE

ME_URL = f"{API_BASE}/v1/me"

ME_PAYLOAD = {
    "phone": "+*******0200",
    "wa_user_id": "opaque-id",
    "email": "x@y.z",
    "plan": "free",
    "active": True,
    "window_open": True,
    "usage": {"paid_used": 0, "paid_quota": 30, "total_used": 5},
    "keys": {"active": 1, "list": "GET /v1/keys"},
}


async def test_update_happy_path(hass, config_entry, aioclient_mock) -> None:
    """A 200 /v1/me is parsed and returned as the coordinator data."""
    aioclient_mock.get(ME_URL, json=ME_PAYLOAD)
    config_entry.add_to_hass(hass)

    coordinator = PingwaCoordinator(hass, config_entry)
    await coordinator.async_refresh()

    assert coordinator.last_update_success is True
    assert coordinator.data == ME_PAYLOAD


async def test_update_401_raises_auth_failed(
    hass, config_entry, aioclient_mock
) -> None:
    """A 401 raises ConfigEntryAuthFailed."""
    aioclient_mock.get(ME_URL, status=401)
    config_entry.add_to_hass(hass)

    coordinator = PingwaCoordinator(hass, config_entry)
    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()


async def test_update_500_raises_update_failed(
    hass, config_entry, aioclient_mock
) -> None:
    """A 500 raises UpdateFailed."""
    aioclient_mock.get(ME_URL, status=500)
    config_entry.add_to_hass(hass)

    coordinator = PingwaCoordinator(hass, config_entry)
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()


async def test_update_network_error_raises_update_failed(
    hass, config_entry, aioclient_mock
) -> None:
    """A network error raises UpdateFailed."""
    aioclient_mock.get(ME_URL, exc=aiohttp.ClientError("offline"))
    config_entry.add_to_hass(hass)

    coordinator = PingwaCoordinator(hass, config_entry)
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()


async def test_update_timeout_raises_update_failed(
    hass, config_entry, aioclient_mock
) -> None:
    """A timeout raises UpdateFailed."""
    aioclient_mock.get(ME_URL, exc=TimeoutError())
    config_entry.add_to_hass(hass)

    coordinator = PingwaCoordinator(hass, config_entry)
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()


async def test_update_gives_a_legacy_entry_its_account_id(
    hass, config_entry, aioclient_mock
) -> None:
    """An entry made before pingwa returned account_id takes it at the first poll."""
    aioclient_mock.get(ME_URL, json={**ME_PAYLOAD, "account_id": "acct_1"})
    config_entry.add_to_hass(hass)

    await PingwaCoordinator(hass, config_entry).async_refresh()

    assert config_entry.unique_id == "acct_1"


async def test_update_never_changes_a_known_account_id(
    hass, config_entry, aioclient_mock
) -> None:
    aioclient_mock.get(ME_URL, json={**ME_PAYLOAD, "account_id": "acct_2"})
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, unique_id="acct_1")

    await PingwaCoordinator(hass, config_entry).async_refresh()

    assert config_entry.unique_id == "acct_1"


@pytest.mark.parametrize("value", [None, "", "../x", 42])
async def test_update_ignores_a_missing_or_malformed_account_id(
    hass, config_entry, aioclient_mock, value
) -> None:
    aioclient_mock.get(ME_URL, json={**ME_PAYLOAD, "account_id": value})
    config_entry.add_to_hass(hass)

    await PingwaCoordinator(hass, config_entry).async_refresh()

    assert config_entry.unique_id == "pingwa_account"

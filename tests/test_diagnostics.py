"""Tests for the pingwa config-entry diagnostics."""

from __future__ import annotations

from custom_components.pingwa.diagnostics import (
    async_get_config_entry_diagnostics,
)

from .conftest import API_KEY, WEBHOOK_SECRET, setup_entry

ME_PAYLOAD = {"phone": "+*******0200", "plan": "free", "active": True}


async def test_diagnostics_redacts_secrets(
    hass, config_entry, aioclient_mock
) -> None:
    """The api_key and webhook_secret are redacted; me is present."""
    from .conftest import API_BASE

    aioclient_mock.get(f"{API_BASE}/v1/me", json=ME_PAYLOAD)
    await setup_entry(hass, config_entry)

    diag = await async_get_config_entry_diagnostics(hass, config_entry)

    entry_data = diag["entry_data"]
    assert entry_data["api_key"] != API_KEY
    assert entry_data["webhook_secret"] != WEBHOOK_SECRET
    assert entry_data["api_key"] == "**REDACTED**"
    assert entry_data["webhook_secret"] == "**REDACTED**"

    assert diag["me"] == ME_PAYLOAD


async def test_diagnostics_me_none_when_unreachable(
    hass, config_entry, aioclient_mock
) -> None:
    """me is None when the coordinator never got a payload."""
    import aiohttp

    from .conftest import API_BASE

    aioclient_mock.get(f"{API_BASE}/v1/me", exc=aiohttp.ClientError("offline"))
    await setup_entry(hass, config_entry)

    diag = await async_get_config_entry_diagnostics(hass, config_entry)
    assert diag["me"] is None

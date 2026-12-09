"""Tests for the pingwa config-entry diagnostics."""

from __future__ import annotations

from custom_components.pingwa.diagnostics import (
    async_get_config_entry_diagnostics,
)

from .conftest import API_KEY, WEBHOOK_SECRET, setup_entry

ME_PAYLOAD = {
    "phone": "+*******0200",
    "plan": "free",
    "active": True,
    "email": "user@example.com",
}


async def test_diagnostics_redacts_secrets(
    hass, config_entry, aioclient_mock
) -> None:
    """api_key + webhook_secret + me.email are redacted; rest of me present."""
    from .conftest import API_BASE

    aioclient_mock.get(f"{API_BASE}/v1/me", json=ME_PAYLOAD)
    await setup_entry(hass, config_entry)

    diag = await async_get_config_entry_diagnostics(hass, config_entry)

    entry_data = diag["entry_data"]
    assert entry_data["api_key"] != API_KEY
    assert entry_data["webhook_secret"] != WEBHOOK_SECRET
    assert entry_data["api_key"] == "**REDACTED**"
    assert entry_data["webhook_secret"] == "**REDACTED**"

    # Account email redacted from the /v1/me block, other fields intact.
    assert diag["me"]["email"] == "**REDACTED**"
    assert diag["me"]["phone"] == "+*******0200"
    assert diag["me"]["plan"] == "free"


async def test_diagnostics_redacts_buy_links(
    hass, config_entry, aioclient_mock
) -> None:
    """A buy link pays for the number with no login: never in a bug report."""
    from .conftest import API_BASE

    me = {
        **ME_PAYLOAD,
        "billing": {
            "plan": "free",
            "options": [
                {"type": "pack", "price": "$5", "url": "https://pingwa.dev/buy/t1"},
                {"type": "plan", "plan": "pro", "price": "$9/mo"},
            ],
        },
    }
    aioclient_mock.get(f"{API_BASE}/v1/me", json=me)
    await setup_entry(hass, config_entry)

    diag = await async_get_config_entry_diagnostics(hass, config_entry)

    options = diag["me"]["billing"]["options"]
    assert options[0]["url"] == "**REDACTED**"
    assert options[0]["price"] == "$5"
    assert options[1] == {"type": "plan", "plan": "pro", "price": "$9/mo"}
    assert "pingwa.dev/buy" not in str(diag)
    # The coordinator's own data is untouched.
    coordinator = config_entry.runtime_data.coordinator
    assert coordinator.data["billing"]["options"][0]["url"].startswith("https://")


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

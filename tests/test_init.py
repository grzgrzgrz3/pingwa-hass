"""Tests for pingwa setup and unload."""

from __future__ import annotations

from homeassistant.components import webhook
from homeassistant.config_entries import ConfigEntryState

from custom_components.pingwa.const import DOMAIN, SERVICE_ASK

from .conftest import API_BASE, PINGWA_WEBHOOK_ID, WEBHOOK_ID, setup_entry

DELETE_URL = f"{API_BASE}/v1/webhooks/{PINGWA_WEBHOOK_ID}"


async def test_setup_registers_service_and_entity(
    hass, config_entry, aioclient_mock
) -> None:
    """Setup registers the ask service and the notify entity."""
    await setup_entry(hass, config_entry)

    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.services.has_service(DOMAIN, SERVICE_ASK)
    assert hass.states.get("notify.pingwa") is not None


async def test_unload(hass, config_entry, aioclient_mock) -> None:
    """Unload unregisters the webhook, removes the service, DELETEs remotely."""
    aioclient_mock.delete(DELETE_URL, json={"deleted": True})
    await setup_entry(hass, config_entry)

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.NOT_LOADED
    assert not hass.services.has_service(DOMAIN, SERVICE_ASK)

    delete_calls = [
        call for call in aioclient_mock.mock_calls if call[0].upper() == "DELETE"
    ]
    assert len(delete_calls) == 1
    assert str(delete_calls[0][1]) == DELETE_URL

    # The HA webhook id is free again: re-registering does not raise, which
    # proves async_unregister ran.
    async def _dummy_handler(hass, webhook_id, request):
        return None

    webhook.async_register(hass, DOMAIN, "probe", WEBHOOK_ID, _dummy_handler)
    webhook.async_unregister(hass, WEBHOOK_ID)


async def test_unload_survives_delete_failure(
    hass, config_entry, aioclient_mock
) -> None:
    """A failing remote DELETE does not block unload (best-effort)."""
    import aiohttp

    aioclient_mock.delete(DELETE_URL, exc=aiohttp.ClientError("offline"))
    await setup_entry(hass, config_entry)

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.NOT_LOADED

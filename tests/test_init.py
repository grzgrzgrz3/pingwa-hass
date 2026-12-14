"""Tests for pingwa setup and unload."""

from __future__ import annotations

import asyncio

import pytest
from homeassistant.components import webhook
from homeassistant.config_entries import ConfigEntryState
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.pingwa.const import (
    CONF_API_BASE,
    CONF_API_KEY,
    CONF_CURSOR,
    CONF_TRANSPORT,
    CONF_WEBHOOK_ID,
    DOMAIN,
    SERVICE_ASK,
    TRANSPORT_POLL,
)

from .conftest import API_BASE, API_KEY, PINGWA_WEBHOOK_ID, WEBHOOK_ID, setup_entry

DELETE_URL = f"{API_BASE}/v1/webhooks/{PINGWA_WEBHOOK_ID}"
INBOX_URL = f"{API_BASE}/v1/inbox"


def _poll_entry() -> MockConfigEntry:
    """A poll-mode config entry (no webhook secret/id-on-pingwa/url)."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="pingwa (WhatsApp)",
        unique_id="pingwa_account",
        data={
            CONF_API_KEY: API_KEY,
            CONF_API_BASE: API_BASE,
            CONF_WEBHOOK_ID: WEBHOOK_ID,
            CONF_TRANSPORT: TRANSPORT_POLL,
            CONF_CURSOR: "2026-07-15T09:00:00+00:00",
        },
    )


def _mock_inbox_parked(aioclient_mock) -> None:
    """Mock GET /v1/inbox to park (mimics the server long-poll) so the poll
    loop yields instead of hot-spinning during the test."""

    async def _park(method, url, data):
        await asyncio.sleep(3600)
        raise AssertionError("unreachable")

    aioclient_mock.get(INBOX_URL, side_effect=_park)


async def test_setup_registers_service_and_entity(
    hass, config_entry, aioclient_mock
) -> None:
    """Setup registers the ask service and the notify entity."""
    await setup_entry(hass, config_entry)

    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.services.has_service(DOMAIN, SERVICE_ASK)
    assert hass.states.get("notify.pingwa") is not None


def _deletes(aioclient_mock) -> list:
    return [c for c in aioclient_mock.mock_calls if c[0].upper() == "DELETE"]


async def test_unload_is_local_only(hass, config_entry, aioclient_mock) -> None:
    """Unload frees the HA webhook; the pingwa subscription and services stay."""
    await setup_entry(hass, config_entry)

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.NOT_LOADED
    assert not _deletes(aioclient_mock)
    # Services stay registered and say "not set up" (Bronze action-setup).
    assert hass.services.has_service(DOMAIN, SERVICE_ASK)

    # The HA webhook id is free again: re-registering does not raise, which
    # proves async_unregister ran.
    async def _dummy_handler(hass, webhook_id, request):
        return None

    webhook.async_register(hass, DOMAIN, "probe", WEBHOOK_ID, _dummy_handler)
    webhook.async_unregister(hass, WEBHOOK_ID)


async def test_reload_keeps_the_pingwa_webhook(
    hass, config_entry, aioclient_mock
) -> None:
    """A reload (reauth, reconfigure, the Reload button) must not cut replies."""
    await setup_entry(hass, config_entry)

    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    assert not _deletes(aioclient_mock)


async def test_ask_without_a_loaded_entry_says_not_set_up(
    hass, config_entry, aioclient_mock
) -> None:
    from homeassistant.exceptions import ServiceValidationError

    await setup_entry(hass, config_entry)
    assert await hass.config_entries.async_unload(config_entry.entry_id)

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN, SERVICE_ASK, {"text": "hi"}, blocking=True
        )
    assert err.value.translation_key == "not_set_up"


async def test_remove_deletes_the_pingwa_webhook(
    hass, config_entry, aioclient_mock
) -> None:
    """Deleting the entry deletes its pingwa webhook subscription."""
    aioclient_mock.delete(DELETE_URL, json={"deleted": True})
    await setup_entry(hass, config_entry)

    assert await hass.config_entries.async_remove(config_entry.entry_id)
    await hass.async_block_till_done()

    assert [str(c[1]) for c in _deletes(aioclient_mock)] == [DELETE_URL]


async def test_remove_survives_delete_failure(
    hass, config_entry, aioclient_mock
) -> None:
    """A failing remote DELETE does not block removal (best effort)."""
    import aiohttp

    aioclient_mock.delete(DELETE_URL, exc=aiohttp.ClientError("offline"))
    await setup_entry(hass, config_entry)

    assert await hass.config_entries.async_remove(config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.config_entries.async_get_entry(config_entry.entry_id) is None


# --- poll transport --------------------------------------------------------


async def test_poll_setup_starts_poller_no_webhook(hass, aioclient_mock) -> None:
    """Poll-mode setup starts the inbox poller and registers NO HA webhook."""
    _mock_inbox_parked(aioclient_mock)
    entry = _poll_entry()
    await setup_entry(hass, entry)

    assert entry.state is ConfigEntryState.LOADED
    assert hass.services.has_service(DOMAIN, SERVICE_ASK)
    assert hass.states.get("notify.pingwa") is not None

    # The poller is running.
    poller = entry.runtime_data.poller
    assert poller is not None
    assert poller._task is not None

    # No HA webhook was registered, so the id is free to claim.
    async def _dummy_handler(hass, webhook_id, request):
        return None

    webhook.async_register(hass, DOMAIN, "probe", WEBHOOK_ID, _dummy_handler)
    webhook.async_unregister(hass, WEBHOOK_ID)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_poll_unload_cancels_poller_no_remote_delete(
    hass, aioclient_mock
) -> None:
    """Unloading a poll entry stops the poller and makes no remote DELETE."""
    _mock_inbox_parked(aioclient_mock)
    entry = _poll_entry()
    await setup_entry(hass, entry)
    poller = entry.runtime_data.poller

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.NOT_LOADED
    assert poller._task is None

    # Poll mode has no pingwa webhook subscription, so no DELETE is issued.
    delete_calls = [
        call for call in aioclient_mock.mock_calls if call[0].upper() == "DELETE"
    ]
    assert not delete_calls


async def test_legacy_entry_without_transport_uses_webhook(
    hass, config_entry, aioclient_mock
) -> None:
    """An entry saved before poll mode (no CONF_TRANSPORT) registers a webhook."""
    await setup_entry(hass, config_entry)

    assert config_entry.state is ConfigEntryState.LOADED
    # A webhook IS registered under the entry's id: re-registering raises.
    async def _dummy_handler(hass, webhook_id, request):
        return None

    import pytest

    with pytest.raises(ValueError):
        webhook.async_register(hass, DOMAIN, "probe", WEBHOOK_ID, _dummy_handler)


async def test_remove_never_deletes_a_path_that_is_not_a_webhook_id(
    hass, config_entry, aioclient_mock
) -> None:
    """The stored pingwa webhook id goes into the DELETE path: a value that is
    not an id (an old or edited entry) is skipped, no request sent."""
    entry = MockConfigEntry(
        domain=DOMAIN, title=config_entry.title, unique_id=config_entry.unique_id,
        data={**config_entry.data, "pingwa_webhook_id": "../keys/k1"},
    )
    await setup_entry(hass, entry)
    await hass.async_block_till_done()

    assert await hass.config_entries.async_remove(entry.entry_id)

    assert not [c for c in aioclient_mock.mock_calls if c[0].upper() == "DELETE"]

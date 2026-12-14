"""Shared fixtures for pingwa tests."""

from __future__ import annotations

import pytest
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

API_BASE = "https://pingwa.dev"
API_KEY = "pw_test_key"
WEBHOOK_ID = "abcd1234deadbeef"
PINGWA_WEBHOOK_ID = "wh_1"
WEBHOOK_SECRET = "whsec_test_secret"
WEBHOOK_URL = "https://ha.example.com/api/webhook/abcd1234deadbeef"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Enable loading custom integrations in all tests."""
    return


@pytest.fixture(autouse=True)
def pingwa_still_has_the_webhook(aioclient_mock) -> None:
    """Setup checks that pingwa still has the reply webhook: by default it does."""
    aioclient_mock.get(
        f"{API_BASE}/v1/webhooks", json={"webhooks": [{"id": PINGWA_WEBHOOK_ID}]}
    )


@pytest.fixture
def config_entry() -> MockConfigEntry:
    """Return a mock pingwa config entry."""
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


async def setup_entry(hass, config_entry: MockConfigEntry) -> None:
    """Add the entry to hass and set it up."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

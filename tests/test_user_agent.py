"""Every pingwa API call names the integration: pingwa-hass/<version> in User-Agent."""

from __future__ import annotations

import json
import re
from pathlib import Path

from custom_components.pingwa.const import DOMAIN, SERVICE_ASK

from .conftest import API_BASE, setup_entry

MANIFEST = Path(__file__).parent.parent / "custom_components" / "pingwa" / "manifest.json"
VERSION = json.loads(MANIFEST.read_text())["version"]
# The HomeAssistant token stays: the server's home-?assistant rule must still match.
UA = re.compile(
    rf"^pingwa-hass/{re.escape(VERSION)} HomeAssistant/\S+ aiohttp/\S+$"
)


def _ua_of(aioclient_mock, url: str) -> str:
    calls = [c for c in aioclient_mock.mock_calls if str(c[1]) == url]
    assert calls, f"no call to {url}"
    return calls[-1][3]["User-Agent"]


async def test_notify_sends_the_user_agent(hass, config_entry, aioclient_mock) -> None:
    aioclient_mock.post(f"{API_BASE}/v1/notify", status=202, json={"message_id": "m1"})
    await setup_entry(hass, config_entry)

    await hass.services.async_call(
        "notify", "send_message",
        {"entity_id": "notify.pingwa", "message": "hi"}, blocking=True,
    )

    assert UA.match(_ua_of(aioclient_mock, f"{API_BASE}/v1/notify"))


async def test_ask_sends_the_user_agent(hass, config_entry, aioclient_mock) -> None:
    aioclient_mock.post(f"{API_BASE}/v1/ask", status=200, json={"message_id": "m1"})
    await setup_entry(hass, config_entry)

    await hass.services.async_call(
        DOMAIN, SERVICE_ASK, {"text": "hi"}, blocking=True, return_response=True,
    )

    assert UA.match(_ua_of(aioclient_mock, f"{API_BASE}/v1/ask"))


async def test_status_poll_sends_the_user_agent(
    hass, config_entry, aioclient_mock
) -> None:
    aioclient_mock.get(f"{API_BASE}/v1/me", json={"plan": "team"})
    await setup_entry(hass, config_entry)

    assert UA.match(_ua_of(aioclient_mock, f"{API_BASE}/v1/me"))


async def test_webhook_delete_sends_the_user_agent(
    hass, config_entry, aioclient_mock
) -> None:
    url = f"{API_BASE}/v1/webhooks/wh_1"
    aioclient_mock.delete(url, status=200)
    await setup_entry(hass, config_entry)

    await hass.config_entries.async_unload(config_entry.entry_id)

    assert UA.match(_ua_of(aioclient_mock, url))

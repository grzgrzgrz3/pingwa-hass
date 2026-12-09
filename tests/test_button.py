"""The Upgrade button: a persistent notification with pingwa's buy links."""

from __future__ import annotations

import pytest
from homeassistant.components import persistent_notification
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.helpers import entity_registry as er

from .conftest import API_BASE, setup_entry

ME_URL = f"{API_BASE}/v1/me"
PANEL_URL = f"{API_BASE}/app"
PACK_URL = "https://pingwa.dev/buy/tok_pack"
PLAN_URL = "https://pingwa.dev/buy/tok_plan"
ENTITY_ID = "button.pingwa_upgrade"

PACK = {
    "type": "pack",
    "pack": "small",
    "name": "small",
    "price": "$5",
    "description": "about 100 messages for your number",
    "url": PACK_URL,
}
PLAN = {"type": "plan", "plan": "pro", "price": "$9/mo", "url": PLAN_URL}


def _me(options) -> dict:
    return {"plan": "free", "billing": {"plan": "free", "options": options}}


def _notifications(hass) -> dict:
    return persistent_notification._async_get_or_create_notifications(hass)


async def _press(hass) -> None:
    await hass.services.async_call(
        "button", "press", {"entity_id": ENTITY_ID}, blocking=True
    )
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    "me",
    [
        _me([]),
        _me([{k: v for k, v in PACK.items() if k != "url"}]),
        _me([{**PLAN, "url": "http://pingwa.dev/buy/tok"}]),
        _me(None),
        {"plan": "free"},
        {"plan": "free", "billing": "off"},
    ],
)
async def test_upgrade_button_unavailable_without_a_buy_link(
    hass, config_entry, aioclient_mock, me
) -> None:
    aioclient_mock.get(ME_URL, json=me)
    await setup_entry(hass, config_entry)

    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE


async def test_upgrade_button_unavailable_when_status_unreachable(
    hass, config_entry, aioclient_mock
) -> None:
    aioclient_mock.get(ME_URL, status=500)
    await setup_entry(hass, config_entry)

    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE


async def test_upgrade_button_on_the_pingwa_device(
    hass, config_entry, aioclient_mock
) -> None:
    aioclient_mock.get(ME_URL, json=_me([PACK, PLAN]))
    await setup_entry(hass, config_entry)

    assert hass.states.get(ENTITY_ID).state != STATE_UNAVAILABLE
    entity = er.async_get(hass).async_get(ENTITY_ID)
    assert entity.entity_category == "config"
    assert entity.translation_key == "upgrade"
    plan_sensor = er.async_get(hass).async_get("sensor.pingwa_plan")
    assert entity.device_id == plan_sensor.device_id


async def test_upgrade_button_press_lists_the_offers(
    hass, config_entry, aioclient_mock
) -> None:
    aioclient_mock.get(ME_URL, json=_me([PACK, PLAN]))
    await setup_entry(hass, config_entry)
    calls = len(aioclient_mock.mock_calls)

    await _press(hass)

    assert len(aioclient_mock.mock_calls) == calls
    notifications = _notifications(hass)
    assert len(notifications) == 1
    note = next(iter(notifications.values()))
    assert note["title"] == "pingwa upgrade"
    body = note["message"]
    assert "$5" in body and f"[Pay]({PACK_URL})" in body
    assert "$9/mo" in body and f"[Pay]({PLAN_URL})" in body
    assert body.index("$5") < body.index("$9/mo")
    assert PANEL_URL in body


async def test_upgrade_button_press_skips_links_it_cannot_trust(
    hass, config_entry, aioclient_mock
) -> None:
    aioclient_mock.get(
        ME_URL, json=_me([PACK, {**PLAN, "url": "javascript:alert(1)"}])
    )
    await setup_entry(hass, config_entry)

    await _press(hass)

    body = next(iter(_notifications(hass).values()))["message"]
    assert "$9/mo" in body
    assert "javascript" not in body


async def test_upgrade_button_second_press_replaces_the_notification(
    hass, config_entry, aioclient_mock
) -> None:
    aioclient_mock.get(ME_URL, json=_me([PACK, PLAN]))
    await setup_entry(hass, config_entry)

    await _press(hass)
    await _press(hass)

    assert len(_notifications(hass)) == 1

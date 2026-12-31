"""The last screen of the setup: the plan, and pingwa's two offers for a free number.

The text is the ``description`` of the created entry, so the entry exists before
anyone reads it. It comes from the GET /v1/me that names the account: no request of
its own, and no body or failure of that call can stop the setup.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from unittest.mock import patch

import aiohttp
import pytest
from homeassistant.data_entry_flow import FlowResultType

from custom_components.pingwa.const import (
    CONF_API_KEY,
    CONF_TRANSPORT,
    TRANSPORT_POLL,
    TRANSPORT_WEBHOOK,
)
from custom_components.pingwa.monthly_limit import buy_url, setup_text

from .conftest import API_BASE, setup_entry
from .test_config_flow import (
    EXTERNAL_URL,
    REG_ID,
    REG_URL,
    TOKEN_URL,
    _advance_progress,
    _drive_oauth_to_callback,
    _init_flow,
    _reg_body,
)

STRINGS = Path(__file__).parent.parent / "custom_components" / "pingwa" / "strings.json"
ME_URL = f"{API_BASE}/v1/me"
WEBHOOKS_URL = f"{API_BASE}/v1/webhooks"
PACK_URL = "https://pingwa.dev/buy/tokpack"
PRO_URL = "https://pingwa.dev/buy/tokpro"
PLANS_URL = "https://pingwa.dev/pricing"

PACK = {
    "type": "pack", "pack": "small", "price": "$5", "messages": 250,
    "approx_messages": 70, "description": "about 70 messages for your number",
    "url": PACK_URL,
}
PRO = {
    "type": "plan", "plan": "pro", "price": "$9/mo", "messages": 500,
    "approx_messages": 130, "limits": {"monthly_quota": 500}, "url": PRO_URL,
}

FREE = "Connected. You're on Free: 40 messages a month."
BUY_PACK = f"[$5 once]({PACK_URL}) for about 70 messages"
BUY_PRO = f"[Pro]({PRO_URL}) at $9/mo for about 130 messages a month"
ALL_PLANS = f"[See all plans]({PLANS_URL})."
BOTH = f"{FREE}\n\nNeed more? {BUY_PACK}, or {BUY_PRO}. {ALL_PLANS}"


def _me(options=(PACK, PRO), plan: str = "free", quota=40, **usage) -> dict:
    return {
        "account_id": "acct_1",
        "plan": plan,
        "usage": {"paid_used": 0, "paid_quota": quota, **usage},
        "billing": {"plan": plan, "options": list(options)},
    }


def _without(option: dict, key: str) -> dict:
    return {k: v for k, v in option.items() if k != key}


def _texts() -> dict[str, str]:
    return json.loads(STRINGS.read_text())["config"]["create_entry"]


def _screen(key: str, placeholders: dict[str, str]) -> str:
    """The text Home Assistant shows; KeyError when a placeholder is missing."""
    return _texts()[key].format(**placeholders)


def _shown(result) -> str:
    assert result["type"] is FlowResultType.CREATE_ENTRY
    return _screen(result["description"], result["description_placeholders"])


def _webhook_ok(aioclient_mock) -> None:
    aioclient_mock.post(
        WEBHOOKS_URL, status=201, json={"id": "wh_42", "secret": "whsec_new"}
    )


def _me_calls(aioclient_mock) -> int:
    return sum(str(call[1]) == ME_URL for call in aioclient_mock.mock_calls)


async def _paste_key(hass, *, external_url: str | None = EXTERNAL_URL):
    result = await _init_flow(hass, external_url=external_url)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "apikey"}
    )
    with patch("custom_components.pingwa.async_setup_entry", return_value=True):
        return await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_API_KEY: "pw_valid"}
        )


async def _sign_in(hass, hass_client_no_auth, aioclient_mock):
    hass.config.external_url = EXTERNAL_URL
    hass.config.internal_url = None
    aioclient_mock.post(
        TOKEN_URL,
        json={"access_token": "pw_oauth", "token_type": "Bearer", "expires_in": 9999},
    )
    result = await _drive_oauth_to_callback(
        hass, hass_client_no_auth, query="code=abcd"
    )
    with patch("custom_components.pingwa.async_setup_entry", return_value=True):
        return await hass.config_entries.flow.async_configure(result["flow_id"])


@pytest.mark.parametrize(
    ("external_url", "transport"),
    [(EXTERNAL_URL, TRANSPORT_WEBHOOK), (None, TRANSPORT_POLL)],
)
async def test_a_free_account_sees_both_offers(
    hass, aioclient_mock, caplog, external_url, transport
) -> None:
    caplog.set_level(logging.DEBUG)
    aioclient_mock.get(ME_URL, json=_me())
    _webhook_ok(aioclient_mock)

    result = await _paste_key(hass, external_url=external_url)

    assert _shown(result) == BOTH
    assert result["data"][CONF_TRANSPORT] == transport
    assert _me_calls(aioclient_mock) == 1
    # A buy link is a secret: not in the log, not in the stored entry.
    entry = result["result"]
    assert "/buy/" not in caplog.text
    assert "/buy/" not in json.dumps([dict(entry.data), dict(entry.options)])


async def test_a_refused_webhook_url_still_shows_the_offers(
    hass, aioclient_mock
) -> None:
    aioclient_mock.get(ME_URL, json=_me())
    aioclient_mock.post(WEBHOOKS_URL, status=422, json={"detail": {"error": "no"}})

    result = await _paste_key(hass)

    assert _shown(result) == BOTH
    assert result["data"][CONF_TRANSPORT] == TRANSPORT_POLL


async def test_sign_in_shows_the_offers(
    hass, hass_client_no_auth, aioclient_mock, current_request_with_host
) -> None:
    aioclient_mock.get(ME_URL, json=_me())
    _webhook_ok(aioclient_mock)

    result = await _sign_in(hass, hass_client_no_auth, aioclient_mock)

    assert _shown(result) == BOTH
    assert _me_calls(aioclient_mock) == 1


async def test_register_shows_the_offers(hass, aioclient_mock) -> None:
    poll_url = f"{REG_URL}/{REG_ID}"
    aioclient_mock.post(REG_URL, status=201, json=_reg_body())
    aioclient_mock.get(poll_url, json={"status": "verified", "phone": "+48***0123"})
    aioclient_mock.post(f"{poll_url}/claim", json={"api_key": "pw_claimed"})
    aioclient_mock.get(ME_URL, json=_me())
    _webhook_ok(aioclient_mock)

    result = await _init_flow(hass)
    with (
        patch("custom_components.pingwa.config_flow.POLL_INTERVAL", 0),
        patch("custom_components.pingwa.async_setup_entry", return_value=True),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": "register"}
        )
        result = await _advance_progress(hass, result)
        assert result["step_id"] == "confirm"
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert _shown(result) == BOTH
    assert _me_calls(aioclient_mock) == 1


@pytest.mark.parametrize(
    "failure",
    [
        {"status": 500},
        {"status": 401},
        {"exc": TimeoutError()},
        {"exc": aiohttp.ClientError("boom")},
        {"text": "not json"},
        {"json": ["not", "an", "object"]},
    ],
)
async def test_setup_succeeds_when_the_account_cannot_be_read(
    hass, hass_client_no_auth, aioclient_mock, current_request_with_host, failure
) -> None:
    aioclient_mock.get(ME_URL, **failure)
    _webhook_ok(aioclient_mock)

    result = await _sign_in(hass, hass_client_no_auth, aioclient_mock)

    assert _shown(result) == "Connected."
    assert _me_calls(aioclient_mock) == 1


@pytest.mark.parametrize(
    ("me", "text"),
    [
        # pingwa sends a paying number its packs with a link too.
        (_me(plan="pro", quota=130), "Connected. You're on Pro: 130 messages a month."),
        (_me(plan="team", quota=900), "Connected. You're on Team: 900 messages a month."),
        (_me(pack={"messages_left": 12}), FREE),
    ],
)
async def test_an_account_that_pays_sees_no_offer(
    hass, aioclient_mock, me, text
) -> None:
    aioclient_mock.get(ME_URL, json=me)
    _webhook_ok(aioclient_mock)

    result = await _paste_key(hass)

    assert _shown(result) == text
    assert "/buy/" not in str(result["description_placeholders"])


@pytest.mark.parametrize(
    ("me", "text"),
    [
        (_me([]), FREE),
        (_without(_me(), "billing"), FREE),
        ({**_me(), "billing": "off"}, FREE),
        ({**_me(), "billing": {"options": None}}, FREE),
        (_me(["pack", None]), FREE),
        (_me([_without(PACK, "url"), _without(PRO, "url")]), FREE),
        (_me([{**PACK, "url": "http://pingwa.dev/buy/tok"}]), FREE),
        (_me([{**PACK, "url": "https://pingwa.dev/buy/a)[x](y"}]), FREE),
        (_me([{**PACK, "url": "https://ping\u2100.dev/buy/tok"}]), FREE),
        (_me([_without(PACK, "price")]), FREE),
        # Never the plan's nominal 500 or the pack's 250 in place of the real count.
        (_me([_without(PACK, "approx_messages"), _without(PRO, "approx_messages")]), FREE),
        (_me([{**PACK, "approx_messages": 0}, {**PRO, "approx_messages": True}]), FREE),
        (_me([{**PRO, "plan": "scale"}]), FREE),
        # Only one of the two can be bought.
        (_me([PACK]), f"{FREE}\n\nNeed more? {BUY_PACK}. {ALL_PLANS}"),
        (_me([PRO]), f"{FREE}\n\nNeed more? {BUY_PRO}. {ALL_PLANS}"),
        # pingwa lists the plan first for a number that sends a lot.
        (_me([PRO, PACK]), BOTH),
        # Three packs: the first one is the cheapest.
        (_me([PACK, {**PACK, "price": "$15", "url": f"{PACK_URL}2"}, PRO]), BOTH),
        (_me(quota=None), "Connected."),
        (_me(quota="40"), "Connected."),
        (_without(_me(), "usage"), "Connected."),
        (_without(_without(_me(), "plan"), "billing"), "Connected."),
        ({}, "Connected."),
        (None, "Connected."),
        ("text", "Connected."),
    ],
)
def test_the_text_for_any_answer(me, text) -> None:
    assert _screen(*setup_text(me)) == text


def test_server_text_cannot_add_markup() -> None:
    me = _me([{**PACK, "price": "[x](https://evil.example)"}], plan="free")
    shown = _screen(*setup_text(me))
    assert "[x](" not in shown
    assert r"\[x\]\(https://evil.example\)" in shown


def test_a_buy_link_with_a_host_python_refuses_is_no_link() -> None:
    assert buy_url({"url": "https://ping\u2100.dev/buy/tok"}) is None


def test_every_text_is_used_and_holds_no_url() -> None:
    """hassfest refuses a URL inside a string."""
    texts = _texts()
    keys = {
        setup_text(me)[0]
        for me in (None, _me([]), _me([PACK]), _me([PRO]), _me())
    }
    assert keys == set(texts)
    assert "://" not in json.dumps(texts)
    for text in texts.values():
        assert not re.search(r"\]\((?!\{\w+_url\}\))", text), text


async def test_reauth_and_reconfigure_show_no_offer(
    hass, config_entry, aioclient_mock
) -> None:
    aioclient_mock.get(ME_URL, json=_me())
    await setup_entry(hass, config_entry)

    result = await config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "reauth_confirm"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "pw_new"}
    )
    assert (result["type"], result["reason"]) == (
        FlowResultType.ABORT, "reauth_successful")
    assert "/buy/" not in str(result)
    await hass.async_block_till_done()

    result = await config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "reconfigure_key"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "pw_newer"}
    )
    assert (result["type"], result["reason"]) == (
        FlowResultType.ABORT, "reconfigure_successful")
    assert "/buy/" not in str(result)
    await hass.async_block_till_done()

"""Configure -> Invite a guest."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta

import aiohttp
import pytest
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMockResponse,
)

from custom_components.pingwa.const import CONF_ACTIONS, CONF_NOTIFY_TO
from custom_components.pingwa.diagnostics import async_get_config_entry_diagnostics

from .forms import (
    ACTIONS_URL,
    GUESTS_URL,
    KEY_REFUSAL,
    LINK,
    LOST_ANSWERS,
    OFFLINE,
    SCOPE_REFUSAL,
    body,
    calls,
    open_form,
    plan_refusal,
    setup_transport,
    shown,
    submit,
    wait_for,
)

LISTED = {
    "actions": [
        {"id": "a1", "label": "Front door", "over_plan_limit": False},
        # Made elsewhere: this Home Assistant holds no secret of it.
        {"id": "b2", "label": "Gate", "over_plan_limit": False},
        # Neither shows in WhatsApp nor runs after a downgrade.
        {"id": "c3", "label": "Old one", "over_plan_limit": True},
    ],
    "limit": 2,
}
CREATED = {
    "guest": {"id": "g_42", "name": "Anna", "status": "invited"},
    "link": LINK, "qr_svg": "<svg/>", "text": "join guest-abc123", "code": "abc123",
}
OPTIONS = {
    CONF_ACTIONS: {"a1": {"label": "Front door", "secret": "whsec_a1"}},
    CONF_NOTIFY_TO: "team",
}
INPUT = {"name": "Anna", "buttons": ["a1", "b2"], "days": 3}


@pytest.mark.parametrize("transport", ["webhook", "poll"])
async def test_invite_a_guest(hass, config_entry, aioclient_mock, transport) -> None:
    entry = await setup_transport(
        hass, aioclient_mock, config_entry, transport, dict(OPTIONS)
    )
    aioclient_mock.get(ACTIONS_URL, json=LISTED)
    aioclient_mock.post(GUESTS_URL, status=201, json=CREATED)

    form = await open_form(hass, entry, "invite_guest")
    assert form["type"] is FlowResultType.FORM
    # No button is ticked for the user.
    assert shown(form) == {"buttons": [], "days": 7}
    selector = form["data_schema"].schema["buttons"]
    assert selector.config["multiple"] is True
    assert selector.config["options"] == [
        {"value": "a1", "label": "Front door"}, {"value": "b2", "label": "Gate"},
    ]

    before = datetime.now(UTC)
    done = await submit(hass, form, {**INPUT, "name": " Anna "})
    (post,) = calls(aioclient_mock, "POST", GUESTS_URL)
    sent = body(post)
    assert set(sent) == {"name", "actions", "expires_at"}
    assert sent["name"] == "Anna"
    assert sent["actions"] == ["a1", "b2"]
    expires = datetime.fromisoformat(sent["expires_at"])
    assert before + timedelta(days=3) <= expires <= datetime.now(UTC) + timedelta(days=3)

    assert done["type"] is FlowResultType.FORM
    assert done["step_id"] == "guest_invited"
    assert shown(done) == {"link": LINK}
    assert done["description_placeholders"]["name"] == "Anna"

    result = await submit(hass, done, {"link": LINK})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == OPTIONS
    assert LINK not in str(result)


@pytest.mark.parametrize(
    "answer", [{"actions": [], "limit": 2}, {"actions": LISTED["actions"][2:]}]
)
async def test_without_buttons_it_offers_to_create_one(
    hass, config_entry, aioclient_mock, answer
) -> None:
    entry = await setup_transport(hass, aioclient_mock, config_entry, "webhook")
    aioclient_mock.get(ACTIONS_URL, json=answer)

    result = await open_form(hass, entry, "invite_guest")
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "no_buttons"
    assert result["menu_options"] == ["create_button"]

    form = await submit(hass, result, {"next_step_id": "create_button"})
    assert form["step_id"] == "create_button"


async def test_a_double_submit_invites_one_guest(
    hass, config_entry, aioclient_mock
) -> None:
    entry = await setup_transport(hass, aioclient_mock, config_entry, "webhook")
    gate = asyncio.Event()

    async def _slow(method, url, data):
        await gate.wait()
        return AiohttpClientMockResponse(
            method="POST", url=url, status=201, json=CREATED
        )

    aioclient_mock.get(ACTIONS_URL, json=LISTED)
    aioclient_mock.post(GUESTS_URL, side_effect=_slow)
    form = await open_form(hass, entry, "invite_guest")
    first = asyncio.ensure_future(submit(hass, form, INPUT))
    second = asyncio.ensure_future(submit(hass, form, INPUT))
    await wait_for(lambda: calls(aioclient_mock, "POST", GUESTS_URL))
    await asyncio.sleep(0.01)
    gate.set()
    results = await asyncio.gather(first, second)

    assert len(calls(aioclient_mock, "POST", GUESTS_URL)) == 1
    assert [shown(r) for r in results] == [{"link": LINK}, {"link": LINK}]


GUESTS_OFF = (
    404, {"detail": {"error": "not_found", "message": "Guests are not available yet."}},
    "guests_unavailable", None,
)
TOO_MANY = (
    409, {"detail": {"error": "guests_limit", "message": "already has 10 guests"}},
    "refused", "already has 10 guests",
)
GONE = (
    422, {"detail": {"error": "unknown_action", "message": "No action 'a1' here."}},
    "refused", "No action 'a1' here.",
)


@pytest.mark.parametrize(
    ("status", "answer", "error", "text"),
    [
        plan_refusal("The Free plan allows 1 guests; this account has 1."),
        plan_refusal("The Free plan gives a guest access for at most 7 days."),
        GUESTS_OFF, TOO_MANY, GONE, SCOPE_REFUSAL, KEY_REFUSAL,
    ],
)
async def test_a_refusal_is_shown_in_the_form(
    hass, config_entry, aioclient_mock, status, answer, error, text
) -> None:
    entry = await setup_transport(hass, aioclient_mock, config_entry, "webhook")
    aioclient_mock.get(ACTIONS_URL, json=LISTED)
    aioclient_mock.post(GUESTS_URL, status=status, json=answer)
    form = await open_form(hass, entry, "invite_guest")

    result = await submit(hass, form, INPUT)

    assert result["step_id"] == "invite_guest"
    assert result["errors"] == {"base": error}
    assert shown(result) == INPUT
    if text:
        assert text in result["description_placeholders"]["message"]


@pytest.mark.parametrize(
    ("exc", "error"),
    [(OFFLINE, "cannot_connect"), *((e, "no_answer_guest") for e in LOST_ANSWERS)],
)
async def test_no_connection_on_submit(
    hass, config_entry, aioclient_mock, exc, error
) -> None:
    """After a lost answer the guest may exist: a blind retry makes another."""
    entry = await setup_transport(hass, aioclient_mock, config_entry, "webhook")
    aioclient_mock.get(ACTIONS_URL, json=LISTED)
    aioclient_mock.post(GUESTS_URL, exc=exc)
    form = await open_form(hass, entry, "invite_guest")

    result = await submit(hass, form, INPUT)

    assert result["errors"] == {"base": error}
    assert shown(result) == INPUT


@pytest.mark.parametrize(
    ("mock", "reason"),
    [
        ({"exc": aiohttp.ClientError("offline")}, "cannot_connect"),
        ({"status": SCOPE_REFUSAL[0], "json": SCOPE_REFUSAL[1]}, "missing_scope"),
        ({"status": KEY_REFUSAL[0], "json": KEY_REFUSAL[1]}, "invalid_auth"),
        ({"status": 500, "json": None}, "refused"),
        ({"json": ["not", "an", "object"]}, "refused"),
    ],
)
async def test_the_buttons_cannot_be_listed(
    hass, config_entry, aioclient_mock, mock, reason
) -> None:
    """No list, no form: the dialog says why."""
    entry = await setup_transport(hass, aioclient_mock, config_entry, "webhook")
    aioclient_mock.get(ACTIONS_URL, **mock)

    result = await open_form(hass, entry, "invite_guest")

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    assert "message" in result["description_placeholders"]


@pytest.mark.parametrize(
    ("change", "errors"),
    [
        ({"name": "  "}, {"name": "invalid_guest_name"}),
        ({"name": "x" * 65}, {"name": "invalid_guest_name"}),
        ({"buttons": []}, {"buttons": "invalid_buttons"}),
        ({"days": 0}, {"days": "invalid_days"}),
        ({"days": 2.5}, {"days": "invalid_days"}),
        ({"days": 4000}, {"days": "invalid_days"}),
    ],
)
async def test_bad_input_is_refused_before_a_request(
    hass, config_entry, aioclient_mock, change, errors
) -> None:
    entry = await setup_transport(hass, aioclient_mock, config_entry, "webhook")
    aioclient_mock.get(ACTIONS_URL, json=LISTED)
    form = await open_form(hass, entry, "invite_guest")

    result = await submit(hass, form, {**INPUT, **change})

    assert result["errors"] == errors
    assert shown(result) == {**INPUT, **change}
    assert not calls(aioclient_mock, "POST", GUESTS_URL)


async def test_a_guest_without_a_link_is_not_invited_twice(
    hass, config_entry, aioclient_mock
) -> None:
    """The guest exists: a second submit of the same form would make another one."""
    entry = await setup_transport(hass, aioclient_mock, config_entry, "webhook")
    aioclient_mock.get(ACTIONS_URL, json=LISTED)
    aioclient_mock.post(GUESTS_URL, status=201, json={"guest": CREATED["guest"]})
    form = await open_form(hass, entry, "invite_guest")

    result = await submit(hass, form, INPUT)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_link"


async def test_the_link_is_only_on_the_last_screen(
    hass, config_entry, aioclient_mock, caplog
) -> None:
    caplog.set_level(logging.DEBUG)
    entry = await setup_transport(hass, aioclient_mock, config_entry, "webhook")
    aioclient_mock.get(ACTIONS_URL, json=LISTED)
    aioclient_mock.post(GUESTS_URL, status=201, json=CREATED)
    form = await open_form(hass, entry, "invite_guest")
    done = await submit(hass, form, INPUT)
    await submit(hass, done, {"link": LINK})
    await hass.async_block_till_done()

    diagnostics = json.dumps(
        await async_get_config_entry_diagnostics(hass, entry), default=str
    )
    for text in (caplog.text, diagnostics, str(entry.options), str(entry.data)):
        assert "wa.me" not in text
        assert "abc123" not in text

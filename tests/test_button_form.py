"""Configure -> Create a button."""

from __future__ import annotations

import asyncio
import json
import logging

import pytest
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMockResponse,
)

from custom_components.pingwa.const import (
    CONF_ACTIONS,
    CONF_LISTEN_ACTIONS,
    CONF_NOTIFY_TO,
)
from custom_components.pingwa.diagnostics import async_get_config_entry_diagnostics

from .conftest import setup_entry
from .forms import (
    ACTIONS_URL,
    EVENTS_URL,
    EXTERNAL_URL,
    KEY_REFUSAL,
    LOST_ANSWERS,
    OFFLINE,
    SCOPE_REFUSAL,
    SECRET,
    TARGET_URL,
    body,
    calls,
    open_form,
    plan_refusal,
    setup_transport,
    shown,
    submit,
    wait_for,
    with_options,
)

KNOWN = {"old1": {"label": "Gate", "secret": "whsec_old"}}
INPUT = {"name": "Front door", "confirm": True, "script": "script.unlock"}


def _created(**over) -> dict:
    return {
        "id": "a1b2c3d4", "label": "Front door", "kind": "trigger",
        "target_url": TARGET_URL, "delivery": "url", "confirm": True,
        "reply_ok": None, "active": True, "secret": SECRET, **over,
    }


def _answer(transport: str) -> dict:
    if transport == "poll":
        return _created(target_url=None, delivery="listener")
    return _created()


@pytest.fixture(autouse=True)
def unlock_script(hass) -> None:
    hass.states.async_set("script.unlock", "off")


async def test_the_menu_starts_with_the_two_forms(hass, config_entry) -> None:
    await setup_entry(hass, config_entry)
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["menu_options"] == [
        "create_button", "invite_guest", "recipients", "add_action",
        "remove_action", "listen",
    ]


@pytest.mark.parametrize("transport", ["webhook", "poll"])
async def test_create_a_button_that_runs_a_script(
    hass, config_entry, aioclient_mock, transport
) -> None:
    entry = await setup_transport(
        hass, aioclient_mock, config_entry, transport,
        {CONF_ACTIONS: dict(KNOWN), CONF_NOTIFY_TO: "team"},
    )
    aioclient_mock.post(ACTIONS_URL, status=201, json=_answer(transport))

    form = await open_form(hass, entry, "create_button")
    assert form["type"] is FlowResultType.FORM
    assert shown(form) == {"confirm": True}

    done = await submit(hass, form, {**INPUT, "name": " Front door "})
    (post,) = calls(aioclient_mock, "POST", ACTIONS_URL)
    expected = {"label": "Front door", "confirm": True}
    if transport == "webhook":
        expected["target_url"] = TARGET_URL
    assert body(post) == expected
    assert done["type"] is FlowResultType.FORM
    assert done["step_id"] == "button_created"
    assert done["description_placeholders"]["name"] == "Front door"

    # Stored before the last screen is submitted, and still there after it.
    stored = {
        **KNOWN,
        "a1b2c3d4": {
            "label": "Front door", "secret": SECRET, "created": True,
            "target_url": TARGET_URL if transport == "webhook" else None,
            "script": "script.unlock",
        },
    }
    assert entry.options[CONF_ACTIONS] == stored
    result = await submit(hass, done)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_ACTIONS] == stored
    assert entry.options[CONF_NOTIFY_TO] == "team"
    assert entry.options.get(CONF_LISTEN_ACTIONS) is (
        True if transport == "poll" else None
    )
    if transport == "poll":
        await wait_for(lambda: calls(aioclient_mock, "GET", EVENTS_URL))
        assert entry.runtime_data.action_listener.running


async def test_a_button_without_a_script(hass, config_entry, aioclient_mock) -> None:
    entry = await setup_transport(hass, aioclient_mock, config_entry, "webhook")
    aioclient_mock.post(ACTIONS_URL, status=201, json=_created(confirm=False))

    form = await open_form(hass, entry, "create_button")
    done = await submit(hass, form, {"name": "Front door", "confirm": False})

    assert body(calls(aioclient_mock, "POST", ACTIONS_URL)[0])["confirm"] is False
    assert "script" not in entry.options[CONF_ACTIONS]["a1b2c3d4"]
    # Nothing runs yet: the last screen says how to use the event.
    assert done["step_id"] == "button_created_no_script"
    assert done["description_placeholders"]["action_id"] == "a1b2c3d4"
    result = await submit(hass, done)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_ACTIONS]["a1b2c3d4"]["secret"] == SECRET


@pytest.mark.parametrize(
    ("typed", "sent"),
    [
        ({"reply": " Opening the front door "}, {"reply_ok": "Opening the front door"}),
        ({"reply": "x" * 1024}, {"reply_ok": "x" * 1024}),
        ({"reply": "   "}, {}),
        ({"reply": ""}, {}),
        ({}, {}),
    ],
    ids=["text", "longest", "blank", "empty", "left out"],
)
async def test_the_message_after_a_tap(
    hass, config_entry, aioclient_mock, typed, sent
) -> None:
    """Off by default: nothing is sent and pingwa answers with its own text."""
    entry = await setup_transport(hass, aioclient_mock, config_entry, "webhook")
    aioclient_mock.post(ACTIONS_URL, status=201, json=_created())
    form = await open_form(hass, entry, "create_button")

    done = await submit(hass, form, {**INPUT, **typed})

    assert done["step_id"] == "button_created"
    assert body(calls(aioclient_mock, "POST", ACTIONS_URL)[0]) == {
        "label": "Front door", "confirm": True, "target_url": TARGET_URL, **sent,
    }


@pytest.mark.parametrize("transport", ["webhook", "poll"])
async def test_the_secret_stays_when_the_dialog_is_closed(
    hass, config_entry, aioclient_mock, transport
) -> None:
    entry = await setup_transport(hass, aioclient_mock, config_entry, transport)
    aioclient_mock.post(ACTIONS_URL, status=201, json=_answer(transport))
    form = await open_form(hass, entry, "create_button")
    done = await submit(hass, form, INPUT)

    hass.config_entries.options.async_abort(done["flow_id"])
    await hass.async_block_till_done()

    assert entry.options[CONF_ACTIONS]["a1b2c3d4"]["secret"] == SECRET


def _slow(gate: asyncio.Event, answer: dict, status: int = 201):
    async def _side_effect(method, url, data):
        await gate.wait()
        return AiohttpClientMockResponse(
            method="POST", url=url, status=status, json=answer
        )

    return _side_effect


@pytest.mark.parametrize("how", ["dialog closed", "request cancelled"])
async def test_the_secret_stays_when_the_dialog_closes_during_the_call(
    hass, config_entry, aioclient_mock, how
) -> None:
    entry = await setup_transport(hass, aioclient_mock, config_entry, "webhook")
    gate = asyncio.Event()
    aioclient_mock.post(ACTIONS_URL, side_effect=_slow(gate, _created()))
    form = await open_form(hass, entry, "create_button")
    request = asyncio.ensure_future(submit(hass, form, INPUT))
    await wait_for(lambda: calls(aioclient_mock, "POST", ACTIONS_URL))

    if how == "dialog closed":
        hass.config_entries.options.async_abort(form["flow_id"])
    else:
        request.cancel()
    await asyncio.sleep(0)
    gate.set()
    await asyncio.gather(request, return_exceptions=True)
    await hass.async_block_till_done()

    assert entry.options[CONF_ACTIONS]["a1b2c3d4"]["secret"] == SECRET


async def test_a_double_submit_creates_one_button(
    hass, config_entry, aioclient_mock
) -> None:
    entry = await setup_transport(hass, aioclient_mock, config_entry, "webhook")
    gate = asyncio.Event()
    aioclient_mock.post(ACTIONS_URL, side_effect=_slow(gate, _created()))
    form = await open_form(hass, entry, "create_button")

    first = asyncio.ensure_future(submit(hass, form, INPUT))
    second = asyncio.ensure_future(submit(hass, form, INPUT))
    await wait_for(lambda: calls(aioclient_mock, "POST", ACTIONS_URL))
    await asyncio.sleep(0.01)
    gate.set()
    results = await asyncio.gather(first, second)

    assert len(calls(aioclient_mock, "POST", ACTIONS_URL)) == 1
    assert [r["step_id"] for r in results] == ["button_created", "button_created"]
    assert (await submit(hass, results[1]))["type"] is FlowResultType.CREATE_ENTRY


async def test_a_change_made_while_the_last_screen_is_open_is_kept(
    hass, config_entry, aioclient_mock
) -> None:
    entry = await setup_transport(hass, aioclient_mock, config_entry, "webhook")
    aioclient_mock.post(ACTIONS_URL, status=201, json=_created())
    form = await open_form(hass, entry, "create_button")
    done = await submit(hass, form, INPUT)

    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_NOTIFY_TO: "team"}
    )
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    result = await submit(hass, done)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_NOTIFY_TO] == "team"
    assert entry.options[CONF_ACTIONS]["a1b2c3d4"]["secret"] == SECRET


async def test_the_poll_listener_and_the_flow_survive_a_reload(
    hass, config_entry, aioclient_mock
) -> None:
    entry = await setup_transport(hass, aioclient_mock, config_entry, "poll")
    aioclient_mock.post(ACTIONS_URL, status=201, json=_answer("poll"))
    form = await open_form(hass, entry, "create_button")
    done = await submit(hass, form, INPUT)
    await hass.async_block_till_done()
    listener = entry.runtime_data.action_listener
    assert listener.running

    # The final save changes nothing: same setup, same listener.
    assert (await submit(hass, done))["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.runtime_data.action_listener is listener and listener.running

    form = await open_form(hass, entry, "create_button")
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.action_listener.running
    assert (await submit(hass, form, INPUT))["step_id"] == "button_created"


# --- errors: in the form, with the input kept --------------------------------

NAME_TAKEN = (
    409,
    {"detail": {"error": "label_taken", "message": "Label in use."}},
    "name_taken", None,
)
LIMIT = plan_refusal("This number's plan allows 2 actions; it has 2.")
BAD_URL = (
    422,
    {"detail": {"error": "invalid_target_url",
                "message": "target_url must be a public https URL."}},
    "url_refused", None,
)
HTTP_URL = (
    422,
    {"detail": [{"loc": ["body", "target_url"],
                 "msg": "Value error, target_url must start with https://"}]},
    "url_refused", None,
)
OTHER = (
    422, {"detail": [{"msg": "Value error, label must be printable"}]},
    "refused", "label must be printable",
)
BUSY = (
    429, {"detail": {"error": "rate_limited", "message": "Slow down."}},
    "too_many_requests", None,
)
PROXY = (502, None, "refused", "502")
NO_SECRET = (201, {"id": "a1b2c3d4"}, "refused", "no id or secret")


@pytest.mark.parametrize("transport", ["webhook", "poll"])
@pytest.mark.parametrize(
    ("status", "answer", "error", "text"),
    [NAME_TAKEN, LIMIT, SCOPE_REFUSAL, KEY_REFUSAL, BAD_URL, HTTP_URL, OTHER, BUSY,
     PROXY, NO_SECRET],
)
async def test_a_refusal_is_shown_in_the_form(
    hass, config_entry, aioclient_mock, transport, status, answer, error, text
) -> None:
    entry = await setup_transport(hass, aioclient_mock, config_entry, transport)
    aioclient_mock.post(ACTIONS_URL, status=status, json=answer)
    form = await open_form(hass, entry, "create_button")
    data = {**INPUT, "confirm": False, "reply": "Opening"}

    result = await submit(hass, form, data)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "create_button"
    assert result["errors"] == {"name" if error == "name_taken" else "base": error}
    assert shown(result) == data
    if text:
        assert text in result["description_placeholders"]["message"]
    assert CONF_ACTIONS not in entry.options

    # The same form works once the cause is gone.
    aioclient_mock.clear_requests()
    aioclient_mock.post(ACTIONS_URL, status=201, json=_answer(transport))
    assert (await submit(hass, result, data))["step_id"] == "button_created"


@pytest.mark.parametrize(
    ("exc", "error"),
    [(OFFLINE, "cannot_connect"), *((e, "no_answer_button") for e in LOST_ANSWERS)],
)
async def test_no_connection(
    hass, config_entry, aioclient_mock, exc, error
) -> None:
    """After a lost answer the button may exist: the text says what to do."""
    entry = await setup_transport(hass, aioclient_mock, config_entry, "webhook")
    aioclient_mock.post(ACTIONS_URL, exc=exc)
    form = await open_form(hass, entry, "create_button")

    result = await submit(hass, form, INPUT)

    assert result["errors"] == {"base": error}
    assert shown(result) == INPUT


async def test_no_external_url(hass, config_entry, aioclient_mock) -> None:
    hass.config.external_url = None
    entry = with_options(config_entry, {})
    hass_data = {k: v for k, v in entry.data.items() if k != "webhook_url"}
    entry = type(entry)(domain=entry.domain, unique_id=entry.unique_id, data=hass_data)
    await setup_entry(hass, entry)
    form = await open_form(hass, entry, "create_button")

    result = await submit(hass, form, INPUT)

    assert result["errors"] == {"base": "no_external_url"}
    assert shown(result) == INPUT
    assert not calls(aioclient_mock, "POST", ACTIONS_URL)

    hass.config.external_url = EXTERNAL_URL
    aioclient_mock.post(ACTIONS_URL, status=201, json=_created())
    assert (await submit(hass, result, INPUT))["step_id"] == "button_created"


@pytest.mark.parametrize(
    ("change", "errors"),
    [
        ({"name": "   "}, {"name": "invalid_button_name"}),
        ({"name": "x" * 21}, {"name": "invalid_button_name"}),
        ({"reply": "x" * 1025}, {"reply": "invalid_reply"}),
        ({"script": "script.gone"}, {"script": "script_missing"}),
        ({"script": "light.kitchen"}, {"script": "script_missing"}),
    ],
)
async def test_bad_input_is_refused_before_a_request(
    hass, config_entry, aioclient_mock, change, errors
) -> None:
    hass.states.async_set("light.kitchen", "on")
    entry = await setup_transport(hass, aioclient_mock, config_entry, "webhook")
    form = await open_form(hass, entry, "create_button")

    result = await submit(hass, form, {**INPUT, **change})

    assert result["errors"] == errors
    assert shown(result) == {**INPUT, **change}
    assert not calls(aioclient_mock, "POST", ACTIONS_URL)


async def test_the_secret_is_not_in_logs_screens_or_diagnostics(
    hass, config_entry, aioclient_mock, caplog
) -> None:
    caplog.set_level(logging.DEBUG)
    entry = await setup_transport(hass, aioclient_mock, config_entry, "webhook")
    aioclient_mock.post(ACTIONS_URL, status=201, json=_created())
    form = await open_form(hass, entry, "create_button")
    done = await submit(hass, form, INPUT)
    result = await submit(hass, done)
    await hass.async_block_till_done()

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert SECRET not in json.dumps(diagnostics, default=str)
    assert SECRET not in str(done)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert SECRET not in caplog.text


async def test_pasting_a_new_secret_keeps_the_script(
    hass, config_entry, aioclient_mock
) -> None:
    """The secret was rotated on pingwa: the button must go on running its script."""
    entry = await setup_transport(
        hass, aioclient_mock, config_entry, "webhook",
        {CONF_ACTIONS: {"a1b2c3d4": {
            "label": "Front door", "secret": SECRET, "script": "script.unlock"}}},
    )
    form = await open_form(hass, entry, "add_action")
    await submit(hass, form, {"action_id": "a1b2c3d4", "secret": "whsec_new"})

    assert entry.options[CONF_ACTIONS]["a1b2c3d4"] == {
        "label": "a1b2c3d4", "secret": "whsec_new", "script": "script.unlock",
    }

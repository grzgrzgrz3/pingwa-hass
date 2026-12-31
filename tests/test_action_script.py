"""A tap starts the script stored with its button: once, and only when verified."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta

import pytest
from homeassistant.core import ServiceCall
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import async_capture_events
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMockResponse,
)

from custom_components.pingwa.const import (
    CONF_ACTIONS,
    CONF_LISTEN_ACTIONS,
    EVENT_ACTION,
)

from .conftest import WEBHOOK_ID, setup_entry
from .forms import (
    EVENTS_URL,
    INBOX_URL,
    body,
    calls,
    park,
    poll_entry,
    wait_for,
    with_options,
)

SECRET = "whsec_front_door"
RUN_ID = "4f1c9e0a2b3d4c5e6f708192a3b4c5d6"
RESULT_URL = f"{EVENTS_URL}/{RUN_ID}/result"
WITH_SCRIPT = {"a1": {"label": "Front door", "secret": SECRET, "script": "script.unlock"}}


def _event(**over) -> dict:
    return {
        "event": "action_triggered", "run_id": RUN_ID, "action_id": "a1",
        "label": "Front door", "actor": {"name": "Anna", "role": "guest"},
        "triggered_at": datetime.now(UTC).isoformat(), **over,
    }


def _errors(caplog) -> list[str]:
    return [
        r.getMessage() for r in caplog.records
        if r.levelname == "ERROR" and r.name == "custom_components.pingwa.actions"
    ]


async def _post(client, payload: dict, secret: str = SECRET):
    raw = json.dumps(payload).encode()
    signature = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return await client.post(
        f"/api/webhook/{WEBHOOK_ID}", data=raw,
        headers={"X-Pingwa-Signature": f"sha256={signature}"},
    )


@pytest.fixture
async def ran(hass) -> list[ServiceCall]:
    """script.unlock records its variables; script.broken fails."""
    seen: list[ServiceCall] = []
    hass.services.async_register("test", "record", seen.append)
    names = ("action", "action_id", "actor_name", "actor_role", "run_id")
    assert await async_setup_component(hass, "script", {"script": {
        "unlock": {"mode": "parallel", "sequence": [{
            "action": "test.record",
            "data": {name: f"{{{{ {name} }}}}" for name in names},
        }]},
        "broken": {"sequence": [{"action": "test.no_such_action"}]},
    }})
    return seen


VARIABLES = {
    "action": "Front door", "action_id": "a1", "actor_name": "Anna",
    "actor_role": "guest", "run_id": RUN_ID,
}


async def test_a_signed_tap_runs_the_script_once(
    hass, config_entry, hass_client_no_auth, ran
) -> None:
    events = async_capture_events(hass, EVENT_ACTION)
    await setup_entry(hass, with_options(config_entry, {CONF_ACTIONS: WITH_SCRIPT}))
    client = await hass_client_no_auth()

    payload = _event()
    for _ in range(2):
        assert (await _post(client, payload)).status == 200
    await hass.async_block_till_done()

    assert [dict(call.data) for call in ran] == [VARIABLES]
    assert len(events) == 1
    assert "script" not in events[0].data
    # A second real tap runs it again.
    await _post(client, _event(run_id="r2"))
    await hass.async_block_till_done()
    assert len(ran) == 2


@pytest.mark.parametrize(
    ("change", "secret", "status"),
    [
        ({}, "whsec_wrong", 401),
        ({}, "whsec_gate", 401),
        ({"triggered_at": (datetime.now(UTC) - timedelta(hours=1)).isoformat()},
         SECRET, 409),
        ({"event": "message"}, SECRET, 400),
    ],
    ids=["bad signature", "another button's secret", "replay", "another event"],
)
async def test_an_unverified_tap_runs_nothing(
    hass, config_entry, hass_client_no_auth, ran, change, secret, status
) -> None:
    events = async_capture_events(hass, EVENT_ACTION)
    actions = {**WITH_SCRIPT, "b2": {"label": "Gate", "secret": "whsec_gate"}}
    await setup_entry(hass, with_options(config_entry, {CONF_ACTIONS: actions}))
    client = await hass_client_no_auth()

    assert (await _post(client, _event(**change), secret)).status == status
    await hass.async_block_till_done()

    assert not ran
    assert not events


def _batches(*batches):
    queue = list(batches)

    async def _side_effect(method, url, data):
        if queue:
            return AiohttpClientMockResponse(
                method="GET", url=EVENTS_URL, status=200, json={"events": queue.pop(0)}
            )
        return await park(method, url, data)

    return _side_effect


async def test_a_polled_tap_runs_the_script_once(hass, aioclient_mock, ran) -> None:
    aioclient_mock.get(INBOX_URL, side_effect=park)
    aioclient_mock.get(EVENTS_URL, side_effect=_batches([_event()], [_event()]))
    aioclient_mock.post(RESULT_URL, json={"result": "ok"})
    events = async_capture_events(hass, EVENT_ACTION)

    await setup_entry(
        hass, poll_entry({CONF_ACTIONS: WITH_SCRIPT, CONF_LISTEN_ACTIONS: True})
    )
    await wait_for(lambda: len(calls(aioclient_mock, "POST", RESULT_URL)) == 2)
    await wait_for(lambda: ran)
    await hass.async_block_till_done()

    assert [dict(call.data) for call in ran] == [VARIABLES]
    assert len(events) == 1


@pytest.mark.parametrize("action_id", ["unknown", ["a1"], {"a": 1}, None])
async def test_a_polled_tap_of_another_action_runs_nothing(
    hass, aioclient_mock, ran, action_id
) -> None:
    """The event still fires, whatever the id is; the listener goes on."""
    aioclient_mock.get(INBOX_URL, side_effect=park)
    aioclient_mock.get(
        EVENTS_URL, side_effect=_batches([_event(action_id=action_id)])
    )
    aioclient_mock.post(RESULT_URL, json={"result": "ok"})
    events = async_capture_events(hass, EVENT_ACTION)

    await setup_entry(
        hass, poll_entry({CONF_ACTIONS: WITH_SCRIPT, CONF_LISTEN_ACTIONS: True})
    )
    await wait_for(lambda: calls(aioclient_mock, "POST", RESULT_URL))
    await hass.async_block_till_done()

    assert not ran
    assert len(events) == 1


@pytest.mark.parametrize("state", [None, "unavailable"])
@pytest.mark.parametrize("script_loaded", [True, False])
async def test_a_missing_script_is_logged_and_reported_and_the_event_still_fires(
    hass, config_entry, hass_client_no_auth, caplog, state, script_loaded
) -> None:
    if script_loaded:
        assert await async_setup_component(hass, "script", {"script": {}})
    if state is not None:
        hass.states.async_set("script.unlock", state)
    events = async_capture_events(hass, EVENT_ACTION)
    await setup_entry(hass, with_options(config_entry, {CONF_ACTIONS: WITH_SCRIPT}))
    client = await hass_client_no_auth()

    response = await _post(client, _event())
    await hass.async_block_till_done()

    # Not 2xx: pingwa tells the person "Could not run Front door", not "Done".
    assert response.status == 503
    assert await response.read() == b""
    assert len(events) == 1
    (error,) = _errors(caplog)
    assert "script.unlock" in error
    assert "Front door" in error


@pytest.mark.parametrize(
    ("actions", "state", "ok"),
    [
        (WITH_SCRIPT, None, False),
        (WITH_SCRIPT, "unavailable", False),
        (WITH_SCRIPT, "off", True),
        ({"a1": {"label": "Front door", "secret": SECRET}}, None, True),
        ({}, None, True),
    ],
    ids=["missing", "unavailable", "there", "no script", "unknown action"],
)
async def test_a_polled_tap_is_answered_with_whether_the_script_was_there(
    hass, aioclient_mock, actions, state, ok
) -> None:
    async def _turn_on(call: ServiceCall) -> None:
        return

    hass.services.async_register("script", "turn_on", _turn_on)
    if state is not None:
        hass.states.async_set("script.unlock", state)
    aioclient_mock.get(INBOX_URL, side_effect=park)
    aioclient_mock.get(EVENTS_URL, side_effect=_batches([_event()]))
    aioclient_mock.post(RESULT_URL, json={"result": "ok"})
    events = async_capture_events(hass, EVENT_ACTION)

    await setup_entry(
        hass, poll_entry({CONF_ACTIONS: actions, CONF_LISTEN_ACTIONS: True})
    )
    await wait_for(lambda: calls(aioclient_mock, "POST", RESULT_URL))
    await hass.async_block_till_done()

    (post,) = calls(aioclient_mock, "POST", RESULT_URL)
    # No reason is sent: a guest would read it.
    assert body(post) == {"ok": ok}
    assert len(events) == 1


async def test_a_failing_start_is_logged_and_the_event_still_fires(
    hass, config_entry, hass_client_no_auth, caplog
) -> None:
    async def _fail(call: ServiceCall) -> None:
        raise ValueError("boom")

    hass.services.async_register("script", "turn_on", _fail)
    hass.states.async_set("script.unlock", "off")
    events = async_capture_events(hass, EVENT_ACTION)
    await setup_entry(hass, with_options(config_entry, {CONF_ACTIONS: WITH_SCRIPT}))
    client = await hass_client_no_auth()

    assert (await _post(client, _event())).status == 200
    await hass.async_block_till_done()

    assert len(events) == 1
    assert "could not start script.unlock" in caplog.text


async def test_a_script_that_fails_does_not_break_the_answer(
    hass, config_entry, hass_client_no_auth, caplog, ran
) -> None:
    # Home Assistant itself leaves the failed run's exception unretrieved.
    hass.loop.set_exception_handler(lambda loop, context: None)
    actions = {"a1": {**WITH_SCRIPT["a1"], "script": "script.broken"}}
    events = async_capture_events(hass, EVENT_ACTION)
    await setup_entry(hass, with_options(config_entry, {CONF_ACTIONS: actions}))
    client = await hass_client_no_auth()

    assert (await _post(client, _event())).status == 200
    await hass.async_block_till_done()

    assert len(events) == 1
    assert "broken: Error executing script" in caplog.text


async def test_a_stored_action_without_a_script_behaves_as_before(
    hass, config_entry, hass_client_no_auth, caplog, ran
) -> None:
    actions = {"a1": {"label": "Front door", "secret": SECRET}}
    events = async_capture_events(hass, EVENT_ACTION)
    await setup_entry(hass, with_options(config_entry, {CONF_ACTIONS: actions}))
    client = await hass_client_no_auth()

    assert (await _post(client, _event())).status == 200
    await hass.async_block_till_done()

    assert len(events) == 1
    assert not ran
    assert not _errors(caplog)

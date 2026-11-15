"""Tests for the pull path of actions (control-11): GET /v1/actions/events.

LAN installs (poll transport, no public URL) create actions without target_url;
the integration long-polls the account's action events with its own key, fires
`pingwa_action`, and answers each run so the person who tapped hears reply_ok.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMockResponse,
)

from custom_components.pingwa.const import (
    CONF_API_BASE,
    CONF_API_KEY,
    CONF_CURSOR,
    CONF_LISTEN_ACTIONS,
    CONF_TRANSPORT,
    CONF_WEBHOOK_ID,
    DOMAIN,
    EVENT_ACTION,
    TRANSPORT_POLL,
)

from .conftest import API_BASE, API_KEY, setup_entry

EVENTS_URL = f"{API_BASE}/v1/actions/events"
INBOX_URL = f"{API_BASE}/v1/inbox"
RUN_ID = "9a8b7c6d5e4f30211203f4e5d6c7b8a9"
RESULT_URL = f"{API_BASE}/v1/actions/events/{RUN_ID}/result"

PULL_EVENT = {
    "event": "action_triggered",
    "run_id": RUN_ID,
    "action_id": "a1b2c3d4",
    "label": "Garage door",
    "actor": {"name": "Tom", "role": "owner"},
    "triggered_at": "2026-11-15T08:00:00+00:00",
    "expires_at": "2026-11-15T08:01:00+00:00",
    "take_deadline": "2026-11-15T08:00:15+00:00",
}


async def _wait_for(cond, timeout: float = 5.0) -> None:
    async with asyncio.timeout(timeout):
        while not cond():
            await asyncio.sleep(0.01)


async def _park(method, url, data):
    await asyncio.sleep(3600)
    raise AssertionError("unreachable")


def _poll_entry(listen: bool | None = True) -> MockConfigEntry:
    options = {} if listen is None else {CONF_LISTEN_ACTIONS: listen}
    return MockConfigEntry(
        domain=DOMAIN,
        title="pingwa (WhatsApp)",
        unique_id="pingwa_account",
        data={
            CONF_API_KEY: API_KEY,
            CONF_API_BASE: API_BASE,
            CONF_WEBHOOK_ID: "abcd1234deadbeef",
            CONF_TRANSPORT: TRANSPORT_POLL,
            CONF_CURSOR: "2026-11-15T07:00:00+00:00",
        },
        options=options,
    )


def _events_once(*batches: list[dict]):
    """GET /v1/actions/events answering each batch once, then parking."""
    queue = list(batches)

    async def _side_effect(method, url, data):
        if queue:
            return AiohttpClientMockResponse(
                method="GET", url=EVENTS_URL, status=200,
                json={"events": queue.pop(0)},
            )
        return await _park(method, url, data)

    return _side_effect


def _calls(aioclient_mock, method: str, url: str) -> list:
    return [
        call for call in aioclient_mock.mock_calls
        if call[0].upper() == method and str(call[1]).split("?")[0] == url
    ]


async def test_pull_event_fires_pingwa_action_and_answers_the_run(
    hass, aioclient_mock
) -> None:
    """Ruling 4: a pull event fires the same event and its run gets {"ok": true}."""
    aioclient_mock.get(INBOX_URL, side_effect=_park)
    aioclient_mock.get(EVENTS_URL, side_effect=_events_once([PULL_EVENT]))
    aioclient_mock.post(RESULT_URL, json={"run_id": RUN_ID, "result": "ok"})
    events = async_capture_events(hass, EVENT_ACTION)

    await setup_entry(hass, _poll_entry())
    await _wait_for(lambda: _calls(aioclient_mock, "POST", RESULT_URL))

    assert len(events) == 1
    assert events[0].data == {
        "action_id": "a1b2c3d4",
        "action": "Garage door",
        "actor": {"name": "Tom", "role": "owner"},
        "role": "owner",
        "run_id": RUN_ID,
        "triggered_at": "2026-11-15T08:00:00+00:00",
    }
    poll = _calls(aioclient_mock, "GET", EVENTS_URL)[0]
    assert poll[3]["Authorization"] == f"Bearer {API_KEY}"
    assert poll[1].query["wait"]
    result = _calls(aioclient_mock, "POST", RESULT_URL)[0]
    body = result[2] if not isinstance(result[2], (bytes, str)) else json.loads(result[2])
    assert body == {"ok": True}
    assert result[3]["Authorization"] == f"Bearer {API_KEY}"


async def test_pull_event_fires_once_per_run_id(hass, aioclient_mock) -> None:
    """The same run handed twice fires once (the run-id set is shared)."""
    aioclient_mock.get(INBOX_URL, side_effect=_park)
    aioclient_mock.get(
        EVENTS_URL, side_effect=_events_once([PULL_EVENT], [PULL_EVENT])
    )
    aioclient_mock.post(RESULT_URL, json={"run_id": RUN_ID, "result": "ok"})
    events = async_capture_events(hass, EVENT_ACTION)

    await setup_entry(hass, _poll_entry())
    await _wait_for(lambda: len(_calls(aioclient_mock, "GET", EVENTS_URL)) >= 3)

    assert len(events) == 1


@pytest.mark.parametrize("listen", [None, False])
async def test_listener_is_off_unless_the_option_is_on(
    hass, aioclient_mock, listen
) -> None:
    """Another listener (`pingwa listen`) may own this number's pull events: the
    integration takes none unless asked to."""
    aioclient_mock.get(INBOX_URL, side_effect=_park)
    aioclient_mock.get(EVENTS_URL, side_effect=_park)

    await setup_entry(hass, _poll_entry(listen=listen))
    await asyncio.sleep(0.05)

    assert not _calls(aioclient_mock, "GET", EVENTS_URL)


async def test_turning_the_option_on_and_off_starts_and_stops_the_listener(
    hass, aioclient_mock
) -> None:
    """The listener follows the option without a reload."""
    aioclient_mock.get(INBOX_URL, side_effect=_park)
    aioclient_mock.get(EVENTS_URL, side_effect=_park)
    entry = _poll_entry(listen=False)
    await setup_entry(hass, entry)

    hass.config_entries.async_update_entry(entry, options={CONF_LISTEN_ACTIONS: True})
    await _wait_for(lambda: _calls(aioclient_mock, "GET", EVENTS_URL))
    listener = entry.runtime_data.action_listener
    assert listener.running

    hass.config_entries.async_update_entry(entry, options={CONF_LISTEN_ACTIONS: False})
    await _wait_for(lambda: not listener.running)


async def test_a_key_without_the_listen_scope_does_not_crash_the_loop(
    hass, aioclient_mock, caplog
) -> None:
    """403 insufficient_scope: logged once, the loop backs off and stays alive."""
    aioclient_mock.get(INBOX_URL, side_effect=_park)
    aioclient_mock.get(
        EVENTS_URL, status=403,
        json={"detail": {"error": "insufficient_scope", "required": "actions:listen"}},
    )
    entry = _poll_entry()
    await setup_entry(hass, entry)
    await _wait_for(lambda: "actions:listen" in caplog.text)

    assert entry.runtime_data.action_listener.running


async def test_an_empty_answer_that_did_not_wait_does_not_spin(
    hass, aioclient_mock
) -> None:
    """A server answering {"events": []} at once is polled at most once a second."""
    aioclient_mock.get(INBOX_URL, side_effect=_park)
    aioclient_mock.get(EVENTS_URL, json={"events": []})

    await setup_entry(hass, _poll_entry())
    await asyncio.sleep(0.3)

    assert len(_calls(aioclient_mock, "GET", EVENTS_URL)) == 1


async def test_a_pull_event_with_a_malformed_run_id_is_ignored(
    hass, aioclient_mock
) -> None:
    """run_id goes into the result URL's path: a value that is not an id fires
    nothing and posts nothing; the next good event is handled."""
    bad = {**PULL_EVENT, "run_id": "../../keys"}
    aioclient_mock.get(INBOX_URL, side_effect=_park)
    aioclient_mock.get(EVENTS_URL, side_effect=_events_once([bad, PULL_EVENT]))
    aioclient_mock.post(RESULT_URL, json={"run_id": RUN_ID, "result": "ok"})
    events = async_capture_events(hass, EVENT_ACTION)

    await setup_entry(hass, _poll_entry())
    await _wait_for(lambda: _calls(aioclient_mock, "POST", RESULT_URL))

    assert [e.data["run_id"] for e in events] == [RUN_ID]
    posts = [c for c in aioclient_mock.mock_calls if c[0].upper() == "POST"]
    assert [str(c[1]) for c in posts] == [RESULT_URL]

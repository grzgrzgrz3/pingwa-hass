"""Tests for the pingwa poll transport (GET /v1/inbox long-poll loop)."""

from __future__ import annotations

import asyncio

import aiohttp
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
)

from custom_components.pingwa.const import (
    CONF_API_BASE,
    CONF_API_KEY,
    CONF_CURSOR,
    CONF_TRANSPORT,
    CONF_WEBHOOK_ID,
    DOMAIN,
    EVENT_FIELDS,
    EVENT_REPLY,
    TRANSPORT_POLL,
)
from custom_components.pingwa.inbox import PingwaInboxPoller

from .conftest import API_BASE, API_KEY

INBOX_URL = f"{API_BASE}/v1/inbox"

# A single inbound message as returned by GET /v1/inbox (note: `id`, no
# `window_open`).
INBOX_MSG = {
    "id": "msg_123",
    "body": "yes, go ahead",
    "button_id": "approve",
    "reply_to_message_id": "msg_100",
    "wa_message_id": "wamid.xyz",
    "created_at": "2026-07-15T10:00:00Z",
}


async def _wait_for(cond, timeout: float = 5.0) -> None:
    """Poll `cond` until true (or fail), without blocking on parked tasks."""
    async with asyncio.timeout(timeout):
        while not cond():
            await asyncio.sleep(0.01)


def _poll_entry(cursor: str | None = "2026-07-15T09:00:00+00:00") -> MockConfigEntry:
    """A poll-mode config entry."""
    data = {
        CONF_API_KEY: API_KEY,
        CONF_API_BASE: API_BASE,
        CONF_WEBHOOK_ID: "abcd1234deadbeef",
        CONF_TRANSPORT: TRANSPORT_POLL,
    }
    if cursor is not None:
        data[CONF_CURSOR] = cursor
    return MockConfigEntry(
        domain=DOMAIN,
        title="pingwa (WhatsApp)",
        unique_id="pingwa_account",
        data=data,
    )


async def test_poll_once_returns_messages_and_cursor(hass, aioclient_mock) -> None:
    """_poll_once returns (messages, cursor, retry_after) + sends since/wait/bearer."""
    aioclient_mock.get(
        INBOX_URL,
        json={"messages": [INBOX_MSG], "cursor": "2026-07-15T10:00:00+00:00"},
    )
    entry = _poll_entry()
    entry.add_to_hass(hass)
    poller = PingwaInboxPoller(hass, entry)

    messages, cursor, retry_after = await poller._poll_once()

    assert messages == [INBOX_MSG]
    assert cursor == "2026-07-15T10:00:00+00:00"
    # No Retry-After header -> no server-imposed reconnect delay (dormant).
    assert retry_after is None

    method, url, _data, headers = aioclient_mock.mock_calls[-1]
    assert method == "GET"
    assert url.query["since"] == "2026-07-15T09:00:00+00:00"
    assert url.query["wait"]
    assert headers["Authorization"] == f"Bearer {API_KEY}"


async def test_poll_once_no_cursor_omits_since(hass, aioclient_mock) -> None:
    """With no stored cursor, _poll_once sends no `since` param."""
    aioclient_mock.get(INBOX_URL, json={"messages": [], "cursor": None})
    entry = _poll_entry(cursor=None)
    entry.add_to_hass(hass)
    poller = PingwaInboxPoller(hass, entry)

    await poller._poll_once()

    _method, url, _data, _headers = aioclient_mock.mock_calls[-1]
    assert "since" not in url.query


async def test_poll_once_reads_retry_after_header(hass, aioclient_mock) -> None:
    """A Retry-After header on a 200 is surfaced as the reconnect delay."""
    aioclient_mock.get(
        INBOX_URL,
        json={"messages": [], "cursor": None},
        headers={"Retry-After": "45"},
    )
    entry = _poll_entry()
    entry.add_to_hass(hass)
    poller = PingwaInboxPoller(hass, entry)

    _messages, _cursor, retry_after = await poller._poll_once()

    assert retry_after == 45


async def test_poll_once_429_with_retry_after_is_not_an_error(
    hass, aioclient_mock
) -> None:
    """A 429 carrying Retry-After returns a delay (throttle), does not raise."""
    aioclient_mock.get(
        INBOX_URL, status=429, headers={"Retry-After": "120"}, json={}
    )
    entry = _poll_entry()
    entry.add_to_hass(hass)
    poller = PingwaInboxPoller(hass, entry)

    messages, cursor, retry_after = await poller._poll_once()

    assert messages == []
    assert cursor is None
    assert retry_after == 120


async def test_poll_once_429_without_retry_after_raises(
    hass, aioclient_mock
) -> None:
    """A bare 429 (no Retry-After) is a transient error -> backoff retry."""
    from custom_components.pingwa.inbox import PingwaInboxError

    aioclient_mock.get(INBOX_URL, status=429, json={})
    entry = _poll_entry()
    entry.add_to_hass(hass)
    poller = PingwaInboxPoller(hass, entry)

    with pytest.raises(PingwaInboxError):
        await poller._poll_once()


async def test_run_honors_retry_after_between_polls(hass, aioclient_mock) -> None:
    """After a Retry-After the loop waits it out before polling again."""
    from pytest_homeassistant_custom_component.test_util.aiohttp import (
        AiohttpClientMockResponse,
    )

    events = async_capture_events(hass, EVENT_REPLY)
    calls = {"n": 0}

    async def _side_effect(method, url, data):
        calls["n"] += 1
        # Deliver once, with a long Retry-After: the loop must then park in the
        # reconnect wait rather than immediately polling again.
        return AiohttpClientMockResponse(
            method="GET",
            url=INBOX_URL,
            status=200,
            json={"messages": [INBOX_MSG], "cursor": "2026-07-15T10:00:00+00:00"},
            headers={"Retry-After": "3600"},
        )

    aioclient_mock.get(INBOX_URL, side_effect=_side_effect)
    entry = _poll_entry()
    entry.add_to_hass(hass)
    poller = PingwaInboxPoller(hass, entry)

    poller.start()
    await _wait_for(lambda: len(events) == 1)
    # Give the loop a beat; it must be parked in the Retry-After wait, so no
    # second poll fires.
    await asyncio.sleep(0.05)
    assert calls["n"] == 1

    await poller.async_stop()


async def test_fire_reply_maps_inbox_fields(hass, aioclient_mock) -> None:
    """_fire_reply fires EVENT_REPLY with the exact webhook field set.

    id -> message_id, window_open absent -> None, everything else passes
    through. wa_message_id is NOT part of the event.
    """
    events = async_capture_events(hass, EVENT_REPLY)
    entry = _poll_entry()
    entry.add_to_hass(hass)
    poller = PingwaInboxPoller(hass, entry)

    poller._fire_reply(INBOX_MSG)
    await hass.async_block_till_done()

    assert len(events) == 1
    assert set(events[0].data) == set(EVENT_FIELDS)
    assert events[0].data == {
        "message_id": "msg_123",
        "body": "yes, go ahead",
        "button_id": "approve",
        "reply_to_message_id": "msg_100",
        "window_open": None,
        "created_at": "2026-07-15T10:00:00Z",
    }


async def test_run_fires_events_and_persists_cursor(hass, aioclient_mock) -> None:
    """The loop fires one event per message and persists the advanced cursor."""
    events = async_capture_events(hass, EVENT_REPLY)
    delivered = asyncio.Event()

    async def _side_effect(method, url, data):
        from pytest_homeassistant_custom_component.test_util.aiohttp import (
            AiohttpClientMockResponse,
        )

        if not delivered.is_set():
            delivered.set()
            return AiohttpClientMockResponse(
                method="GET",
                url=INBOX_URL,
                status=200,
                json={
                    "messages": [INBOX_MSG],
                    "cursor": "2026-07-15T10:00:00+00:00",
                },
            )
        # Park subsequent polls so the loop stays alive until we stop it.
        await asyncio.sleep(3600)
        raise AssertionError("unreachable")

    aioclient_mock.get(INBOX_URL, side_effect=_side_effect)
    entry = _poll_entry()
    entry.add_to_hass(hass)
    poller = PingwaInboxPoller(hass, entry)

    poller.start()
    await _wait_for(lambda: len(events) == 1)

    assert events[0].data["message_id"] == "msg_123"
    # Cursor advanced + persisted to the entry so a restart does not replay.
    await _wait_for(
        lambda: entry.data.get(CONF_CURSOR) == "2026-07-15T10:00:00+00:00"
    )

    await poller.async_stop()


async def test_run_backs_off_on_error_then_recovers(hass, aioclient_mock) -> None:
    """A transient error does not kill the loop: it retries and recovers."""
    from pytest_homeassistant_custom_component.test_util.aiohttp import (
        AiohttpClientMockResponse,
    )

    events = async_capture_events(hass, EVENT_REPLY)
    calls = {"n": 0}

    def _resp(payload: dict) -> AiohttpClientMockResponse:
        return AiohttpClientMockResponse(
            method="GET", url=INBOX_URL, status=200, json=payload
        )

    async def _side_effect(method, url, data):
        calls["n"] += 1
        if calls["n"] == 1:
            raise aiohttp.ClientError("boom")
        if calls["n"] == 2:
            return _resp(
                {"messages": [INBOX_MSG], "cursor": "2026-07-15T10:00:00+00:00"}
            )
        # Steady state: park (mirrors the real server's long-poll wait) so the
        # loop yields instead of hot-spinning until the test stops it.
        await asyncio.sleep(3600)
        raise AssertionError("unreachable")

    aioclient_mock.get(INBOX_URL, side_effect=_side_effect)
    entry = _poll_entry()
    entry.add_to_hass(hass)
    poller = PingwaInboxPoller(hass, entry)

    with pytest.MonkeyPatch.context() as mp:
        # Collapse the backoff to a real (yielding) zero-sleep for the test.
        mp.setattr("custom_components.pingwa.inbox.INBOX_INITIAL_BACKOFF", 0)
        poller.start()
        await _wait_for(lambda: len(events) == 1)
        await poller.async_stop()

    # Errored on the first poll, then recovered and delivered on a later one.
    assert calls["n"] >= 2
    assert len(events) == 1


async def test_stop_cancels_task(hass, aioclient_mock) -> None:
    """async_stop cancels the background poll task cleanly."""

    async def _side_effect(method, url, data):
        await asyncio.sleep(3600)
        raise AssertionError("unreachable")

    aioclient_mock.get(INBOX_URL, side_effect=_side_effect)
    entry = _poll_entry()
    entry.add_to_hass(hass)
    poller = PingwaInboxPoller(hass, entry)

    poller.start()
    await _wait_for(lambda: poller._task is not None)

    await poller.async_stop()
    assert poller._task is None

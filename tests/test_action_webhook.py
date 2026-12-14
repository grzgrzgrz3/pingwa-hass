"""Tests for action deliveries (event action_triggered) on the integration webhook.

pingwa POSTs one signed `action_triggered` body to an action's target_url per tap,
signed with THAT action's own secret (minted at POST /v1/actions), not with the
reply-webhook secret. The integration fires `pingwa_action` inside the handler.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
)

from custom_components.pingwa import actions as pingwa_actions
from custom_components.pingwa.const import (
    CONF_ACTIONS,
    DOMAIN,
    EVENT_ACTION,
    EVENT_REPLY,
)

from .conftest import WEBHOOK_ID, WEBHOOK_SECRET, setup_entry

WEBHOOK_PATH = f"/api/webhook/{WEBHOOK_ID}"
ACTION_ID = "b41a0c33"
ACTION_SECRET = "whsec_action_garage"
OTHER_ACTION_ID = "c0ffee11"
OTHER_SECRET = "whsec_action_other"


def _sign(body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _event(**over) -> dict:
    """An action_triggered body exactly as worker.post_webhook sends it."""
    body = {
        "event": "action_triggered",
        "run_id": "4f1c9e0a2b3d4c5e6f708192a3b4c5d6",
        "action_id": ACTION_ID,
        "label": "Garage door",
        "actor": {"name": "Anna", "role": "guest"},
        "triggered_at": datetime.now(UTC).isoformat(),
    }
    body.update(over)
    return body


@pytest.fixture
def action_entry(config_entry: MockConfigEntry) -> MockConfigEntry:
    """The webhook-transport entry, knowing two actions' secrets."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=config_entry.title,
        unique_id=config_entry.unique_id,
        data=dict(config_entry.data),
        options={
            CONF_ACTIONS: {
                ACTION_ID: {"label": "Garage door", "secret": ACTION_SECRET},
                OTHER_ACTION_ID: {"label": "Gate", "secret": OTHER_SECRET},
            }
        },
    )


async def _post(client, payload, secret: str = ACTION_SECRET):
    raw = json.dumps(payload).encode() if not isinstance(payload, bytes) else payload
    return await client.post(
        WEBHOOK_PATH,
        data=raw,
        headers={
            "X-Pingwa-Signature": _sign(raw, secret),
            "Content-Type": "application/json",
        },
    )


async def test_action_fires_pingwa_action_inside_the_handler_within_3s(
    hass, action_entry, hass_client_no_auth
) -> None:
    """AC 1 / ruling 8: the event is fired before the handler returns, well under 3 s,
    and the answer is an empty 200 (pingwa then sends the action's reply_ok)."""
    events = async_capture_events(hass, EVENT_ACTION)
    await setup_entry(hass, action_entry)
    client = await hass_client_no_auth()

    fired_at: list[float] = []
    real_fire = pingwa_actions.async_fire_action

    def spy(*args, **kwargs):
        fired = real_fire(*args, **kwargs)
        if fired:
            fired_at.append(time.monotonic())
        return fired

    payload = _event()
    with patch.object(pingwa_actions, "async_fire_action", side_effect=spy):
        started = time.monotonic()
        resp = await _post(client, payload)
        returned = time.monotonic()

    assert resp.status == 200
    assert await resp.read() == b""
    # Fired synchronously by the handler: already on the bus when the answer is back,
    # with no async_block_till_done in between.
    assert len(fired_at) == 1
    assert started <= fired_at[0] <= returned
    assert returned - started < 3
    assert len(events) == 1
    assert events[0].data == {
        "action_id": ACTION_ID,
        "action": "Garage door",
        "actor": {"name": "Anna", "role": "guest"},
        "role": "guest",
        "run_id": payload["run_id"],
        "triggered_at": payload["triggered_at"],
    }


async def test_action_event_never_carries_a_phone_or_unknown_fields(
    hass, action_entry, hass_client_no_auth
) -> None:
    """Ruling 1: only known non-sensitive fields; a phone anywhere is dropped."""
    events = async_capture_events(hass, EVENT_ACTION)
    await setup_entry(hass, action_entry)
    client = await hass_client_no_auth()

    payload = _event(
        phone="+48600100200",
        actor={"name": "Anna", "role": "owner", "phone": "+48600100200"},
        context={"message_id": "msg_7", "ref": "door-alert", "phone": "+48600"},
    )
    resp = await _post(client, payload)

    assert resp.status == 200
    await hass.async_block_till_done()
    data = events[0].data
    assert "+48600" not in json.dumps(data)
    assert data["actor"] == {"name": "Anna", "role": "owner"}
    assert data["context"] == {"message_id": "msg_7", "ref": "door-alert"}


async def test_action_fires_once_per_run_id(
    hass, action_entry, hass_client_no_auth
) -> None:
    """Ruling 1: a repeated delivery of one run is answered 200 but fires nothing."""
    events = async_capture_events(hass, EVENT_ACTION)
    await setup_entry(hass, action_entry)
    client = await hass_client_no_auth()

    payload = _event()
    first = await _post(client, payload)
    second = await _post(client, payload)

    assert first.status == 200
    assert second.status == 200
    await hass.async_block_till_done()
    assert len(events) == 1


async def test_action_with_unknown_secret_is_rejected(
    hass, action_entry, hass_client_no_auth
) -> None:
    """Ruling 2: never fire on an unverified body (no known secret signs it)."""
    events = async_capture_events(hass, EVENT_ACTION)
    replies = async_capture_events(hass, EVENT_REPLY)
    await setup_entry(hass, action_entry)
    client = await hass_client_no_auth()

    resp = await _post(client, _event(), secret="whsec_forged")

    assert resp.status == 401
    await hass.async_block_till_done()
    assert not events and not replies


async def test_action_signed_with_another_actions_secret_is_rejected(
    hass, action_entry, hass_client_no_auth
) -> None:
    """Ruling 2: one action's secret cannot fire another action's event."""
    events = async_capture_events(hass, EVENT_ACTION)
    await setup_entry(hass, action_entry)
    client = await hass_client_no_auth()

    resp = await _post(client, _event(action_id=ACTION_ID), secret=OTHER_SECRET)

    assert resp.status == 401
    await hass.async_block_till_done()
    assert not events


async def test_action_without_any_known_secret_is_rejected(
    hass, config_entry, hass_client_no_auth
) -> None:
    """An entry that knows no action secret refuses every action body."""
    events = async_capture_events(hass, EVENT_ACTION)
    await setup_entry(hass, config_entry)
    client = await hass_client_no_auth()

    resp = await _post(client, _event())

    assert resp.status == 401
    await hass.async_block_till_done()
    assert not events


async def test_stale_action_is_refused_as_a_replay(
    hass, action_entry, hass_client_no_auth
) -> None:
    """Ruling 2: a validly signed body older than the 5-minute window is a replay."""
    events = async_capture_events(hass, EVENT_ACTION)
    await setup_entry(hass, action_entry)
    client = await hass_client_no_auth()

    old = (datetime.now(UTC) - timedelta(minutes=6)).isoformat()
    resp = await _post(client, _event(triggered_at=old))

    assert resp.status == 409
    await hass.async_block_till_done()
    assert not events


async def test_action_from_the_future_is_refused(
    hass, action_entry, hass_client_no_auth
) -> None:
    """A triggered_at far ahead of HA's clock is outside the window too."""
    events = async_capture_events(hass, EVENT_ACTION)
    await setup_entry(hass, action_entry)
    client = await hass_client_no_auth()

    ahead = (datetime.now(UTC) + timedelta(minutes=6)).isoformat()
    resp = await _post(client, _event(triggered_at=ahead))

    assert resp.status == 409
    await hass.async_block_till_done()
    assert not events


async def test_clock_skew_warns_once_an_hour_and_raises_a_repair_issue(
    hass, action_entry, hass_client_no_auth, caplog, freezer
) -> None:
    """A signed, otherwise valid delivery refused only for its age: HA's clock
    is off. A warning (at most once an hour) states the skew, and a repair issue
    says so; the next delivery inside the window clears the issue."""
    events = async_capture_events(hass, EVENT_ACTION)
    await setup_entry(hass, action_entry)
    client = await hass_client_no_auth()
    registry = ir.async_get(hass)

    def skew_warnings() -> int:
        return sum(
            1 for r in caplog.records
            if r.levelname == "WARNING"
            and r.name.startswith("custom_components.pingwa")
            and "clock" in r.getMessage()
        )

    def issues() -> list:
        return [i for (d, _), i in registry.issues.items() if d == DOMAIN]

    def ago(seconds: int) -> str:
        return (datetime.now(UTC) - timedelta(seconds=seconds)).isoformat()

    assert (await _post(client, _event(run_id="r1", triggered_at=ago(400)))).status == 409
    assert (await _post(client, _event(run_id="r2", triggered_at=ago(400)))).status == 409

    assert skew_warnings() == 1
    assert "400 s" in next(
        r.getMessage() for r in caplog.records if "clock" in r.getMessage()
    )
    (issue,) = issues()
    assert issue.translation_key == "clock_skew"
    assert issue.translation_placeholders == {"skew": "400"}

    freezer.tick(timedelta(seconds=3601))
    assert (await _post(client, _event(run_id="r3", triggered_at=ago(400)))).status == 409
    assert skew_warnings() == 2

    assert (await _post(client, _event(run_id="r4", triggered_at=ago(0)))).status == 200
    assert issues() == []
    await hass.async_block_till_done()
    assert [e.data["run_id"] for e in events] == ["r4"]


async def test_a_bad_signature_never_raises_the_clock_issue(
    hass, action_entry, hass_client_no_auth
) -> None:
    """Only a verified body says anything about the clock."""
    await setup_entry(hass, action_entry)
    client = await hass_client_no_auth()
    old = (datetime.now(UTC) - timedelta(seconds=400)).isoformat()

    resp = await _post(client, _event(triggered_at=old), secret="whsec_wrong")

    assert resp.status == 401
    assert not [i for (d, _), i in ir.async_get(hass).issues.items() if d == DOMAIN]


async def test_signed_action_body_that_is_not_json_is_rejected(
    hass, action_entry, hass_client_no_auth
) -> None:
    """A body signed with an action secret but not JSON is a 400, no event."""
    events = async_capture_events(hass, EVENT_ACTION)
    await setup_entry(hass, action_entry)
    client = await hass_client_no_auth()

    resp = await _post(client, b"not json")

    assert resp.status == 400
    await hass.async_block_till_done()
    assert not events


async def test_signed_body_of_another_event_type_fires_nothing(
    hass, action_entry, hass_client_no_auth
) -> None:
    """An action secret only ever signs action_triggered; anything else is a 400."""
    events = async_capture_events(hass, EVENT_ACTION)
    await setup_entry(hass, action_entry)
    client = await hass_client_no_auth()

    resp = await _post(client, _event(event="action_report"))

    assert resp.status == 400
    await hass.async_block_till_done()
    assert not events


async def test_reply_deliveries_still_use_the_reply_secret(
    hass, action_entry, hass_client_no_auth
) -> None:
    """Ruling 2: the reply path is unchanged next to the action path."""
    replies = async_capture_events(hass, EVENT_REPLY)
    actions = async_capture_events(hass, EVENT_ACTION)
    await setup_entry(hass, action_entry)
    client = await hass_client_no_auth()

    reply = {"event": "inbound_message", "message_id": "msg_1", "body": "hi"}
    resp = await _post(client, reply, secret=WEBHOOK_SECRET)

    assert resp.status == 200
    await hass.async_block_till_done()
    assert len(replies) == 1 and not actions
    assert replies[0].data["message_id"] == "msg_1"


async def test_action_secret_pasted_later_is_used_without_a_reload(
    hass, config_entry, hass_client_no_auth
) -> None:
    """Secrets are read from the entry at each delivery, so a newly stored one works."""
    events = async_capture_events(hass, EVENT_ACTION)
    await setup_entry(hass, config_entry)
    client = await hass_client_no_auth()

    hass.config_entries.async_update_entry(
        config_entry,
        options={CONF_ACTIONS: {ACTION_ID: {"label": "Garage door",
                                            "secret": ACTION_SECRET}}},
    )
    resp = await _post(client, _event())

    assert resp.status == 200
    await hass.async_block_till_done()
    assert len(events) == 1


def test_recent_runs_set_is_bounded() -> None:
    """Ruling 1: the run-id memory is bounded; the oldest id is forgotten first."""
    recent = pingwa_actions.RecentRuns(size=3)
    assert all(recent.add(run) for run in ("r1", "r2", "r3"))
    assert not recent.add("r1")  # seen: refreshed, not added
    assert recent.add("r4")  # evicts r2, the oldest
    assert len(recent) == 3
    assert "r2" not in recent and "r1" in recent and "r4" in recent

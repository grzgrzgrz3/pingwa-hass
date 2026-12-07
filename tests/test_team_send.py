"""Sending to the team or chosen members: `to` on notify and ask, group answers."""

from __future__ import annotations

import json

import pytest
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.pingwa.const import CONF_NOTIFY_TO, DOMAIN, SERVICE_ASK

from .conftest import API_BASE, setup_entry

NOTIFY_URL = f"{API_BASE}/v1/notify"
ASK_URL = f"{API_BASE}/v1/ask"

# The 202 answer of a team send: no top-level message_id.
GROUP = {
    "group_id": "grp_1",
    "recipients": [
        {"member_id": None, "name": "me", "message_id": "m1",
         "billing_class": "free", "status": "accepted"},
        {"member_id": "tm_2", "name": "Member B", "message_id": "m2",
         "billing_class": "free", "status": "accepted"},
    ],
    "skipped": [],
}


def _body(call) -> dict:
    body = call[2]
    return json.loads(body) if isinstance(body, (bytes, str)) else body


def _posts(aioclient_mock, url: str) -> list:
    return [c for c in aioclient_mock.mock_calls if str(c[1]) == url]


def _entry(config_entry: MockConfigEntry, options: dict) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title=config_entry.title,
        unique_id=config_entry.unique_id,
        data=dict(config_entry.data),
        options=options,
    )


async def _notify(hass, entity_id: str = "notify.pingwa", message: str = "hello") -> None:
    await hass.services.async_call(
        "notify",
        "send_message",
        {"entity_id": entity_id, "message": message},
        blocking=True,
    )


async def _ask(hass, **data):
    return await hass.services.async_call(
        DOMAIN, SERVICE_ASK, {"text": "Anyone home?", **data},
        blocking=True, return_response=True,
    )


# notify.pingwa / notify.pingwa_team


async def test_notify_without_option_sends_to_me_only(
    hass, config_entry, aioclient_mock
) -> None:
    """No option: the body is today's {"text"} (server default "me")."""
    aioclient_mock.post(NOTIFY_URL, status=202, json={"message_id": "m1"})
    await setup_entry(hass, config_entry)

    await _notify(hass)

    assert _body(_posts(aioclient_mock, NOTIFY_URL)[-1]) == {"text": "hello"}


async def test_team_entity_sends_to_the_team(hass, config_entry, aioclient_mock) -> None:
    aioclient_mock.post(NOTIFY_URL, status=202, json=GROUP)
    await setup_entry(hass, config_entry)

    assert hass.states.get("notify.pingwa_team") is not None
    await _notify(hass, "notify.pingwa_team", "door open")

    assert _body(_posts(aioclient_mock, NOTIFY_URL)[-1]) == {
        "text": "door open", "to": "team"}


async def test_notify_follows_the_team_option(hass, config_entry, aioclient_mock) -> None:
    aioclient_mock.post(NOTIFY_URL, status=202, json=GROUP)
    await setup_entry(hass, _entry(config_entry, {CONF_NOTIFY_TO: "team"}))

    await _notify(hass)

    assert _body(_posts(aioclient_mock, NOTIFY_URL)[-1])["to"] == "team"


async def test_notify_follows_chosen_members(hass, config_entry, aioclient_mock) -> None:
    aioclient_mock.post(NOTIFY_URL, status=202, json=GROUP)
    await setup_entry(
        hass, _entry(config_entry, {CONF_NOTIFY_TO: ["me", "Member B"]})
    )

    await _notify(hass)

    assert _body(_posts(aioclient_mock, NOTIFY_URL)[-1])["to"] == ["me", "Member B"]


async def test_group_answer_with_a_skipped_member_warns(
    hass, config_entry, aioclient_mock, caplog
) -> None:
    answer = {**GROUP, "recipients": GROUP["recipients"][:1],
              "skipped": [{"member_id": "tm_2", "name": "Member B", "reason": "stopped"}]}
    aioclient_mock.post(NOTIFY_URL, status=202, json=answer)
    await setup_entry(hass, config_entry)

    await _notify(hass, "notify.pingwa_team")

    assert "Member B (stopped)" in caplog.text


async def test_group_send_with_everyone_skipped_warns_and_does_not_raise(
    hass, config_entry, aioclient_mock, caplog
) -> None:
    aioclient_mock.post(NOTIFY_URL, status=409, json={"detail": {
        "error": "no_deliverable_recipients",
        "message": "None of the recipients can get a message now.",
        "skipped": [
            {"member_id": None, "name": "me", "reason": "held"},
            {"member_id": "tm_2", "name": "Member B", "reason": "stopped"},
        ],
    }})
    await setup_entry(hass, config_entry)

    await _notify(hass, "notify.pingwa_team")

    assert "nobody got it" in caplog.text
    assert "me (held), Member B (stopped)" in caplog.text


# Options: who notify.pingwa sends to


async def _open_recipients(hass, entry):
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert "recipients" in result["menu_options"]
    return await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "recipients"}
    )


@pytest.mark.parametrize(
    ("typed", "stored"),
    [
        ("team", "team"),
        (" Team ", "team"),
        ("me", None),
        ("", None),
        ("me, Member B", ["me", "Member B"]),
        ("tm_2", ["tm_2"]),
    ],
)
async def test_options_store_who_notify_sends_to(
    hass, config_entry, typed, stored
) -> None:
    entry = _entry(config_entry, {CONF_NOTIFY_TO: "team"})
    await setup_entry(hass, entry)

    form = await _open_recipients(hass, entry)
    assert form["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(
        form["flow_id"], {CONF_NOTIFY_TO: typed}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options.get(CONF_NOTIFY_TO) == stored


async def test_options_refuse_too_many_members(hass, config_entry) -> None:
    entry = _entry(config_entry, {})
    await setup_entry(hass, entry)

    form = await _open_recipients(hass, entry)
    result = await hass.config_entries.options.async_configure(
        form["flow_id"], {CONF_NOTIFY_TO: ", ".join(f"m{i}" for i in range(26))}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_NOTIFY_TO: "invalid_recipients"}


# pingwa.ask


async def test_ask_without_to_keeps_the_body(hass, config_entry, aioclient_mock) -> None:
    aioclient_mock.post(ASK_URL, status=200, json={"message_id": "m1", "answered": False})
    await setup_entry(hass, config_entry)

    await _ask(hass)

    assert _body(_posts(aioclient_mock, ASK_URL)[-1]) == {"text": "Anyone home?"}


@pytest.mark.parametrize(
    ("given", "sent"),
    [
        ("team", "team"),
        (["team"], "team"),
        ("Member B", ["Member B"]),
        (["me", "Member B"], ["me", "Member B"]),
    ],
)
async def test_ask_passes_to(hass, config_entry, aioclient_mock, given, sent) -> None:
    aioclient_mock.post(ASK_URL, status=200, json={
        **GROUP, "message_id": "m1", "answered": False, "reply": None})
    await setup_entry(hass, config_entry)

    response = await _ask(hass, to=given)

    assert _body(_posts(aioclient_mock, ASK_URL)[-1])["to"] == sent
    assert response["group_id"] == "grp_1"


async def test_ask_to_me_is_today_body(hass, config_entry, aioclient_mock) -> None:
    aioclient_mock.post(ASK_URL, status=200, json={"message_id": "m1", "answered": False})
    await setup_entry(hass, config_entry)

    await _ask(hass, to=["me"])

    assert _body(_posts(aioclient_mock, ASK_URL)[-1]) == {"text": "Anyone home?"}


async def test_ask_with_everyone_skipped_warns_and_answers_not_delivered(
    hass, config_entry, aioclient_mock, caplog
) -> None:
    aioclient_mock.post(ASK_URL, status=409, json={"detail": {
        "error": "no_deliverable_recipients",
        "message": "None of the recipients can get a message now.",
        "skipped": [{"member_id": "tm_2", "name": "Member B", "reason": "stopped"}],
    }})
    await setup_entry(hass, config_entry)

    response = await _ask(hass, to="Member B")

    assert response == {
        "answered": False,
        "delivered": False,
        "skipped": [{"member_id": "tm_2", "name": "Member B", "reason": "stopped"}],
    }
    assert "Member B (stopped)" in caplog.text

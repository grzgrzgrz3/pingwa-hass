"""Tests for the pingwa options flow: action secrets and the pull listener.

Who notify.pingwa sends to is in test_team_send.py.
"""

from __future__ import annotations

import asyncio

from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.pingwa.const import (
    CONF_ACTIONS,
    CONF_LISTEN_ACTIONS,
    DOMAIN,
)

from .conftest import WEBHOOK_URL, setup_entry

KNOWN = {"a1": {"label": "Garage door", "secret": "whsec_known"}}


def _entry(config_entry: MockConfigEntry, options: dict) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title=config_entry.title,
        unique_id=config_entry.unique_id,
        data=dict(config_entry.data),
        options=options,
    )


async def _open(hass, entry, step: str):
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    assert set(result["menu_options"]) == {
        "create_button", "invite_guest",
        "recipients", "add_action", "remove_action", "listen"}
    return await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": step}
    )


async def test_paste_the_secret_of_an_action_made_elsewhere(
    hass, config_entry
) -> None:
    """Ruling 2: an action created outside HA (curl, the panel) is verified once its
    secret is pasted; the form shows the URL to use as its target_url."""
    entry = _entry(config_entry, {CONF_ACTIONS: dict(KNOWN), CONF_LISTEN_ACTIONS: True})
    await setup_entry(hass, entry)

    form = await _open(hass, entry, "add_action")
    assert form["type"] is FlowResultType.FORM
    assert form["description_placeholders"]["webhook_url"] == WEBHOOK_URL

    result = await hass.config_entries.options.async_configure(
        form["flow_id"],
        {"action_id": " b2 ", "secret": " whsec_pasted ", "label": "Gate"},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {
        CONF_ACTIONS: {**KNOWN, "b2": {"label": "Gate", "secret": "whsec_pasted"}},
        CONF_LISTEN_ACTIONS: True,
    }


async def test_a_pasted_secret_must_look_like_one(hass, config_entry) -> None:
    entry = _entry(config_entry, {})
    await setup_entry(hass, entry)

    form = await _open(hass, entry, "add_action")
    result = await hass.config_entries.options.async_configure(
        form["flow_id"], {"action_id": "b2", "secret": "pw_an_api_key"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"secret": "invalid_secret"}
    assert CONF_ACTIONS not in entry.options


async def test_a_pasted_action_id_must_be_a_pingwa_id(hass, config_entry) -> None:
    """The id later goes into PATCH /v1/actions/{id}: only a pingwa id is kept."""
    entry = _entry(config_entry, {})
    await setup_entry(hass, entry)

    form = await _open(hass, entry, "add_action")
    result = await hass.config_entries.options.async_configure(
        form["flow_id"], {"action_id": "../keys/k1", "secret": "whsec_pasted"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"action_id": "invalid_action_id"}
    assert CONF_ACTIONS not in entry.options


async def test_forget_an_action(hass, config_entry) -> None:
    entry = _entry(config_entry, {CONF_ACTIONS: {
        **KNOWN, "b2": {"label": "Gate", "secret": "whsec_b2"}}})
    await setup_entry(hass, entry)

    form = await _open(hass, entry, "remove_action")
    assert form["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(
        form["flow_id"], {"action_id": "a1"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_ACTIONS] == {"b2": {"label": "Gate", "secret": "whsec_b2"}}


async def test_forget_with_no_actions_aborts(hass, config_entry) -> None:
    entry = _entry(config_entry, {})
    await setup_entry(hass, entry)

    result = await _open(hass, entry, "remove_action")

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_actions"


async def test_turn_on_the_pull_listener(hass, config_entry, aioclient_mock) -> None:
    """Ruling 4: the listener is an explicit choice (one listener per number)."""
    async def _park(method, url, data):
        await asyncio.sleep(3600)

    aioclient_mock.get("https://pingwa.dev/v1/actions/events", side_effect=_park)
    entry = _entry(config_entry, {CONF_ACTIONS: dict(KNOWN)})
    await setup_entry(hass, entry)

    form = await _open(hass, entry, "listen")
    assert form["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(
        form["flow_id"], {CONF_LISTEN_ACTIONS: True}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {CONF_ACTIONS: KNOWN, CONF_LISTEN_ACTIONS: True}
    await entry.runtime_data.action_listener.async_stop()

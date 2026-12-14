"""Keeping the actions this integration created pointed at a live delivery path.

HA answers 200 for an unregistered webhook, so a push action left pointing at a
removed entry (or at an old external URL) would report success with no event.
The integration knows the ids of the actions it created (create_action stores
``created`` and the ``target_url`` pingwa accepted) and moves them with
``PATCH /v1/actions/{id}``: ``target_url: null`` makes one pull-only (secret
kept, undone by a PATCH with a URL; a tap with no listener is told nobody was
listening), a URL points it at this HA's current webhook.
"""

from __future__ import annotations

import asyncio
import json
import logging

from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.pingwa.const import (
    CONF_ACTIONS,
    CONF_API_BASE,
    CONF_API_KEY,
    CONF_CURSOR,
    CONF_LISTEN_ACTIONS,
    CONF_TRANSPORT,
    CONF_WEBHOOK_ID,
    DOMAIN,
    TRANSPORT_POLL,
)

from .conftest import (
    API_BASE,
    API_KEY,
    PINGWA_WEBHOOK_ID,
    WEBHOOK_ID,
    WEBHOOK_URL,
    setup_entry,
)

ACTIONS_URL = f"{API_BASE}/v1/actions"
INBOX_URL = f"{API_BASE}/v1/inbox"
EVENTS_URL = f"{API_BASE}/v1/actions/events"
NEW_EXTERNAL_URL = "https://new.example.com"
NEW_TARGET = f"{NEW_EXTERNAL_URL}/api/webhook/{WEBHOOK_ID}"

PUSH = {"label": "Garage door", "secret": "whsec_push", "created": True,
        "target_url": WEBHOOK_URL}
PULL = {"label": "Lights", "secret": "whsec_pull", "created": True,
        "target_url": None}
PASTED = {"label": "Gate", "secret": "whsec_pasted"}  # made elsewhere: not ours


def _entry(config_entry: MockConfigEntry, actions: dict, **data) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title=config_entry.title,
        unique_id=config_entry.unique_id,
        data={**config_entry.data, **data},
        options={CONF_ACTIONS: actions},
    )


def _poll_entry(actions: dict) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="pingwa (WhatsApp)",
        unique_id="pingwa_account",
        data={
            CONF_API_KEY: API_KEY,
            CONF_API_BASE: API_BASE,
            CONF_WEBHOOK_ID: WEBHOOK_ID,
            CONF_TRANSPORT: TRANSPORT_POLL,
            CONF_CURSOR: "2026-11-15T07:00:00+00:00",
        },
        options={CONF_ACTIONS: actions},
    )


async def _park(method, url, data):
    await asyncio.sleep(3600)
    raise AssertionError("unreachable")


def _patches(aioclient_mock) -> list[tuple[str, dict]]:
    out = []
    for method, url, body, _headers in aioclient_mock.mock_calls:
        if method.upper() == "PATCH":
            body = json.loads(body) if isinstance(body, (bytes, str)) else body
            out.append((str(url), body))
    return out


def _issues(hass) -> list[ir.IssueEntry]:
    registry = ir.async_get(hass)
    return [i for (domain, _), i in registry.issues.items() if domain == DOMAIN]


# --- (a) removal / switch to polling ------------------------------------------


async def test_removing_the_entry_moves_its_push_actions_to_pull(
    hass, config_entry, aioclient_mock
) -> None:
    """Removal: each push action this integration created gets target_url null
    (undoable); a pull one and one made elsewhere are left alone."""
    aioclient_mock.delete(f"{API_BASE}/v1/webhooks/{PINGWA_WEBHOOK_ID}", json={})
    aioclient_mock.patch(f"{ACTIONS_URL}/a1", json={"id": "a1", "target_url": None})
    entry = _entry(config_entry, {"a1": PUSH, "p1": PULL, "x1": PASTED})
    await setup_entry(hass, entry)
    assert _patches(aioclient_mock) == []

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    assert _patches(aioclient_mock) == [(f"{ACTIONS_URL}/a1", {"target_url": None})]
    patch = next(c for c in aioclient_mock.mock_calls if c[0].upper() == "PATCH")
    assert patch[3]["Authorization"] == f"Bearer {API_KEY}"


async def test_removing_the_entry_warns_when_pingwa_refuses(
    hass, config_entry, aioclient_mock, caplog
) -> None:
    """Best effort: a refusal is a warning naming the action; removal completes."""
    aioclient_mock.delete(f"{API_BASE}/v1/webhooks/{PINGWA_WEBHOOK_ID}", json={})
    aioclient_mock.patch(
        f"{ACTIONS_URL}/a1", status=500,
        json={"detail": {"error": "server_error", "message": "boom"}},
    )
    entry = _entry(config_entry, {"a1": PUSH})
    await setup_entry(hass, entry)

    with caplog.at_level(logging.WARNING):
        await hass.config_entries.async_remove(entry.entry_id)
        await hass.async_block_till_done()

    assert hass.config_entries.async_get_entry(entry.entry_id) is None
    assert "Garage door" in caplog.text and "boom" in caplog.text


async def test_removing_the_entry_survives_pingwa_being_unreachable(
    hass, config_entry, aioclient_mock, caplog
) -> None:
    aioclient_mock.delete(f"{API_BASE}/v1/webhooks/{PINGWA_WEBHOOK_ID}", json={})
    aioclient_mock.patch(f"{ACTIONS_URL}/a1", exc=TimeoutError())
    entry = _entry(config_entry, {"a1": PUSH})
    await setup_entry(hass, entry)

    with caplog.at_level(logging.WARNING):
        await hass.config_entries.async_remove(entry.entry_id)
        await hass.async_block_till_done()

    assert hass.config_entries.async_get_entry(entry.entry_id) is None
    assert "Garage door" in caplog.text


async def test_unload_and_restart_leave_the_actions_alone(
    hass, config_entry, aioclient_mock
) -> None:
    """A plain unload / restart changes nothing on pingwa."""
    aioclient_mock.delete(f"{API_BASE}/v1/webhooks/{PINGWA_WEBHOOK_ID}", json={})
    entry = _entry(config_entry, {"a1": PUSH, "p1": PULL})
    await setup_entry(hass, entry)

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert _patches(aioclient_mock) == []
    assert entry.options[CONF_ACTIONS]["a1"] == PUSH


async def test_switching_to_polling_moves_push_actions_to_pull_and_listens(
    hass, aioclient_mock
) -> None:
    """Reconfigure -> polling reloads the entry; its push actions get target_url
    null and the listener is switched on, so they keep working by polling."""
    aioclient_mock.get(INBOX_URL, side_effect=_park)
    aioclient_mock.get(EVENTS_URL, side_effect=_park)
    aioclient_mock.patch(f"{ACTIONS_URL}/a1", json={"id": "a1", "target_url": None})
    entry = _poll_entry({"a1": PUSH, "p1": PULL, "x1": PASTED})

    await setup_entry(hass, entry)

    assert _patches(aioclient_mock) == [(f"{ACTIONS_URL}/a1", {"target_url": None})]
    assert entry.options[CONF_ACTIONS]["a1"] == {**PUSH, "target_url": None}
    assert entry.options[CONF_ACTIONS]["x1"] == PASTED
    assert entry.options[CONF_LISTEN_ACTIONS] is True
    assert entry.runtime_data.action_listener.running


# --- (b) the external URL changed ---------------------------------------------


async def test_a_changed_external_url_updates_the_actions_target(
    hass, config_entry, aioclient_mock
) -> None:
    """Setup: a created action whose stored target_url is not the current
    webhook URL is PATCHed to it; a pull one and a pasted one are left alone."""
    hass.config.external_url = NEW_EXTERNAL_URL
    aioclient_mock.patch(
        f"{ACTIONS_URL}/a1", json={"id": "a1", "target_url": NEW_TARGET}
    )
    entry = _entry(config_entry, {"a1": PUSH, "p1": PULL, "x1": PASTED})

    await setup_entry(hass, entry)

    assert _patches(aioclient_mock) == [
        (f"{ACTIONS_URL}/a1", {"target_url": NEW_TARGET})
    ]
    assert entry.options[CONF_ACTIONS]["a1"] == {**PUSH, "target_url": NEW_TARGET}
    assert entry.options[CONF_ACTIONS]["p1"] == PULL
    assert entry.options[CONF_ACTIONS]["x1"] == PASTED
    assert _issues(hass) == []


async def test_a_refused_target_update_raises_a_repair_issue(
    hass, config_entry, aioclient_mock
) -> None:
    """pingwa refuses the new URL: a repair issue names the action and the fix."""
    hass.config.external_url = NEW_EXTERNAL_URL
    aioclient_mock.patch(
        f"{ACTIONS_URL}/a1", status=422,
        json={"detail": {"error": "invalid_target_url",
                         "message": "target_url must be a public https URL."}},
    )
    entry = _entry(config_entry, {"a1": PUSH})

    await setup_entry(hass, entry)

    issues = _issues(hass)
    assert len(issues) == 1
    issue = issues[0]
    assert issue.translation_key == "action_target_stale"
    assert "Garage door (a1)" in issue.translation_placeholders["actions"]
    assert issue.translation_placeholders["target_url"] == NEW_TARGET
    assert "public https URL" in issue.translation_placeholders["error"]
    # Not updated: retried at the next start.
    assert entry.options[CONF_ACTIONS]["a1"] == PUSH


async def test_the_repair_issue_clears_once_the_target_is_updated(
    hass, config_entry, aioclient_mock
) -> None:
    hass.config.external_url = NEW_EXTERNAL_URL
    aioclient_mock.patch(f"{ACTIONS_URL}/a1", status=422,
                         json={"detail": {"error": "invalid_target_url"}})
    entry = _entry(config_entry, {"a1": PUSH})
    await setup_entry(hass, entry)
    assert len(_issues(hass)) == 1

    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{API_BASE}/v1/me", json={})
    aioclient_mock.get(
        f"{API_BASE}/v1/webhooks", json={"webhooks": [{"id": PINGWA_WEBHOOK_ID}]}
    )
    aioclient_mock.patch(f"{ACTIONS_URL}/a1", json={"id": "a1"})
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    assert _issues(hass) == []
    assert entry.options[CONF_ACTIONS]["a1"]["target_url"] == NEW_TARGET


async def test_an_action_deleted_on_pingwa_is_forgotten(
    hass, config_entry, aioclient_mock
) -> None:
    """404 action_not_found: nothing to point; its useless secret is dropped."""
    hass.config.external_url = NEW_EXTERNAL_URL
    aioclient_mock.patch(
        f"{ACTIONS_URL}/a1", status=404,
        json={"detail": {"error": "action_not_found",
                         "message": "No active action with this id on this number."}},
    )
    entry = _entry(config_entry, {"a1": PUSH, "x1": PASTED})

    await setup_entry(hass, entry)

    assert entry.options[CONF_ACTIONS] == {"x1": PASTED}
    assert _issues(hass) == []


async def test_no_public_url_at_all_leaves_push_actions_alone(
    hass, config_entry, aioclient_mock
) -> None:
    """Webhook transport but no URL known: nothing to compare with, no PATCH."""
    hass.config.external_url = None
    data = {k: v for k, v in config_entry.data.items() if k != "webhook_url"}
    entry = MockConfigEntry(
        domain=DOMAIN, title=config_entry.title, unique_id=config_entry.unique_id,
        data=data, options={CONF_ACTIONS: {"a1": PUSH}},
    )

    await setup_entry(hass, entry)

    assert _patches(aioclient_mock) == []

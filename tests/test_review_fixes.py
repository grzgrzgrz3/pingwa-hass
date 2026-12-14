"""Regression tests for the v0.7.2 fixes (the HACS review checklist).

Each test names the failure it guards against.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import selector

from custom_components.pingwa import config_flow
from custom_components.pingwa.const import (
    CONF_API_KEY,
    CONF_CURSOR,
    CONF_PINGWA_WEBHOOK_ID,
    CONF_WEBHOOK_ID,
    CONF_WEBHOOK_URL,
    DOMAIN,
)
from custom_components.pingwa.diagnostics import async_get_config_entry_diagnostics
from custom_components.pingwa.inbox import PingwaInboxPoller

from .conftest import API_BASE, API_KEY, PINGWA_WEBHOOK_ID, WEBHOOK_ID, setup_entry

COMPONENT = Path(__file__).parent.parent / "custom_components" / "pingwa"
ME_URL = f"{API_BASE}/v1/me"


def _deletes(aioclient_mock) -> list[str]:
    return [str(c[1]) for c in aioclient_mock.mock_calls if c[0].upper() == "DELETE"]


# --- reload must not cut replies ---------------------------------------------


async def test_reauth_of_a_loaded_entry_reloads_with_the_new_key(
    hass, config_entry, aioclient_mock
) -> None:
    """Reauth used to reload through unload, which deleted the pingwa webhook."""
    aioclient_mock.get(ME_URL, json={"account_id": "acct_1"})
    await setup_entry(hass, config_entry)

    result = await config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "reauth_confirm"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "pw_rotated"}
    )
    await hass.async_block_till_done()

    assert result["reason"] == "reauth_successful"
    assert config_entry.state is ConfigEntryState.LOADED
    # The reloaded setup runs with the new key, and nothing was deleted.
    assert config_entry.runtime_data.api_key == "pw_rotated"
    assert not _deletes(aioclient_mock)


async def test_reauth_of_an_entry_that_is_not_loaded_loads_it(
    hass, config_entry, aioclient_mock
) -> None:
    """An entry with no update listener (not loaded) is reloaded by the flow."""
    aioclient_mock.get(ME_URL, json={"account_id": "acct_1"})
    config_entry.add_to_hass(hass)
    assert config_entry.state is ConfigEntryState.NOT_LOADED

    result = await config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "reauth_confirm"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "pw_rotated"}
    )
    await hass.async_block_till_done()

    assert result["reason"] == "reauth_successful"
    assert config_entry.state is ConfigEntryState.LOADED


async def test_reconfigure_webhook_deletes_only_the_old_subscription(
    hass, config_entry, aioclient_mock
) -> None:
    """It used to delete the old one, then the reload deleted the new one."""
    hass.config.external_url = "https://ha.example.com"
    aioclient_mock.post(
        f"{API_BASE}/v1/webhooks",
        status=201,
        json={"id": "wh_new", "secret": "whsec_new"},
    )
    aioclient_mock.delete(f"{API_BASE}/v1/webhooks/{PINGWA_WEBHOOK_ID}", status=200)
    await setup_entry(hass, config_entry)

    result = await config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "reconfigure_webhook"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"base_url": "https://new.example.com"}
    )
    await hass.async_block_till_done()

    assert result["reason"] == "reconfigure_successful"
    assert _deletes(aioclient_mock) == [
        f"{API_BASE}/v1/webhooks/{PINGWA_WEBHOOK_ID}"
    ]
    assert config_entry.data[CONF_PINGWA_WEBHOOK_ID] == "wh_new"
    assert config_entry.state is ConfigEntryState.LOADED


async def test_options_change_does_not_reload(hass, config_entry, aioclient_mock) -> None:
    await setup_entry(hass, config_entry)
    runtime = config_entry.runtime_data

    hass.config_entries.async_update_entry(
        config_entry, options={**config_entry.options, "notify_to": "team"}
    )
    hass.config_entries.async_update_entry(
        config_entry, data={**config_entry.data, CONF_CURSOR: "2026-12-15T00:00:00+00:00"}
    )
    await hass.async_block_till_done()

    assert config_entry.runtime_data is runtime


async def test_flows_do_not_mix_an_update_listener_with_reload_and_abort() -> None:
    """HA 2026.12 logs a warning (core: an error) for that mix."""
    source = (COMPONENT / "config_flow.py").read_text()
    assert "async_update_reload_and_abort" not in source


# --- reauth contract ----------------------------------------------------------


def test_auth_failures_have_a_reauth_step() -> None:
    """Raising ConfigEntryAuthFailed starts a reauth flow: the step must exist."""
    raisers = [
        path.name
        for path in COMPONENT.glob("*.py")
        if any(
            isinstance(node, ast.Raise)
            and "ConfigEntryAuthFailed" in ast.unparse(node)
            for node in ast.walk(ast.parse(path.read_text()))
        )
    ]
    assert raisers, "no ConfigEntryAuthFailed raised anywhere"
    assert hasattr(config_flow.PingwaConfigFlow, "async_step_reauth")
    assert hasattr(config_flow.PingwaConfigFlow, "async_step_reauth_confirm")


async def test_a_401_from_the_coordinator_opens_the_reauth_form(
    hass, config_entry, aioclient_mock
) -> None:
    """The whole path: 401 -> HA starts reauth -> the flow shows its menu."""
    aioclient_mock.get(ME_URL, status=401)
    await setup_entry(hass, config_entry)

    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f["context"]["source"] for f in flows] == ["reauth"]
    assert flows[0]["step_id"] == "reauth"


# --- config flow forms --------------------------------------------------------


def test_api_key_fields_are_password_fields() -> None:
    field = config_flow.STEP_APIKEY_SCHEMA.schema[CONF_API_KEY]
    assert isinstance(field, selector.TextSelector)
    assert field.config["type"] == selector.TextSelectorType.PASSWORD


async def test_reconfigure_webhook_form_has_every_placeholder(
    hass, config_entry
) -> None:
    """A missing placeholder shows "Translation Error" in the form."""
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "reconfigure_webhook"}
    )
    assert {"current_url", "reason"} <= set(result["description_placeholders"])


async def test_a_stalled_pingwa_shows_cannot_connect(
    hass, config_entry, aioclient_mock
) -> None:
    """aiohttp raises a plain TimeoutError, which is not a ClientError."""
    aioclient_mock.get(ME_URL, exc=TimeoutError())
    config_entry.add_to_hass(hass)

    result = await config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "reconfigure_key"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "pw_new"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


def test_every_config_form_field_has_a_description() -> None:
    strings = json.loads((COMPONENT / "strings.json").read_text())
    for section in ("config", "options"):
        for step_id, step in strings[section]["step"].items():
            for field in step.get("data", {}):
                assert field in step.get("data_description", {}), (section, step_id, field)


# --- diagnostics ----------------------------------------------------------------


async def test_diagnostics_redact_the_webhook_and_account_ids(
    hass, config_entry, aioclient_mock
) -> None:
    """Whoever has the webhook id can post to this Home Assistant's webhook."""
    aioclient_mock.get(
        ME_URL,
        json={"account_id": "acct_1", "wa_user_id": "US.123", "plan": "free"},
    )
    await setup_entry(hass, config_entry)

    diag = await async_get_config_entry_diagnostics(hass, config_entry)
    text = json.dumps(diag)

    for secret in (WEBHOOK_ID, PINGWA_WEBHOOK_ID, API_KEY, "acct_1", "US.123"):
        assert secret not in text, secret
    for key in (CONF_WEBHOOK_ID, CONF_WEBHOOK_URL, CONF_PINGWA_WEBHOOK_ID):
        assert diag["entry_data"][key] == "**REDACTED**"
    assert diag["me"]["plan"] == "free"


# --- robustness -------------------------------------------------------------------


async def test_non_ascii_signature_is_refused_without_a_traceback(
    hass, config_entry, hass_client_no_auth
) -> None:
    """compare_digest on str raises TypeError for non-ASCII input."""
    await setup_entry(hass, config_entry)
    client = await hass_client_no_auth()

    resp = await client.post(
        f"/api/webhook/{WEBHOOK_ID}",
        data=b"{}",
        headers={"X-Pingwa-Signature": "sha256=éé", "Content-Type": "application/json"},
    )

    assert resp.status == 401


async def test_an_odd_inbox_item_does_not_stop_the_poller(
    hass, config_entry, aioclient_mock
) -> None:
    aioclient_mock.get(
        f"{API_BASE}/v1/inbox",
        json={"messages": ["oops", 42, {"message_id": "m1", "body": "hi"}], "cursor": "c1"},
    )
    config_entry.add_to_hass(hass)
    poller = PingwaInboxPoller(hass, config_entry)

    messages, _cursor, _retry = await poller._poll_once()
    for message in messages:
        if isinstance(message, dict):
            poller._fire_reply(message)

    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{API_BASE}/v1/inbox", json={"messages": {"not": "a list"}})
    messages, _cursor, _retry = await poller._poll_once()
    assert messages == []


async def test_create_guest_with_a_non_json_answer_does_not_crash(
    hass, config_entry, aioclient_mock
) -> None:
    aioclient_mock.post(f"{API_BASE}/v1/guests", status=201, text="created")
    await setup_entry(hass, config_entry)

    response = await hass.services.async_call(
        DOMAIN,
        "create_guest",
        {"name": "Anna", "actions": ["a1b2c3d4"]},
        blocking=True,
        return_response=True,
    )

    assert response == {"guest_id": None, "link": None, "guest": {}}


@pytest.mark.parametrize("platform", ["sensor", "binary_sensor", "button", "notify"])
def test_platforms_set_parallel_updates(platform: str) -> None:
    source = (COMPONENT / f"{platform}.py").read_text()
    assert "\nPARALLEL_UPDATES = " in source


# --- review round 2 ------------------------------------------------------------


async def test_a_lost_pingwa_webhook_is_registered_again(
    hass, config_entry, aioclient_mock
) -> None:
    """0.7.1 deleted the subscription at every reload; setup repairs it."""
    aioclient_mock.clear_requests()
    aioclient_mock.get(ME_URL, json={})
    aioclient_mock.get(f"{API_BASE}/v1/webhooks", json={"webhooks": []})
    aioclient_mock.post(
        f"{API_BASE}/v1/webhooks", status=201, json={"id": "wh_2", "secret": "whsec_2"}
    )
    await setup_entry(hass, config_entry)
    await hass.async_block_till_done()

    assert config_entry.data[CONF_PINGWA_WEBHOOK_ID] == "wh_2"
    assert config_entry.data["webhook_secret"] == "whsec_2"
    # The listener reloaded the entry: it now verifies with the new secret.
    assert config_entry.state is ConfigEntryState.LOADED
    assert config_entry.runtime_data.connection["webhook_secret"] == "whsec_2"
    posted = [c for c in aioclient_mock.mock_calls if c[0].upper() == "POST"]
    assert len(posted) == 1
    assert posted[0][2] == {"url": config_entry.data[CONF_WEBHOOK_URL]}


async def test_a_present_pingwa_webhook_is_left_alone(
    hass, config_entry, aioclient_mock
) -> None:
    await setup_entry(hass, config_entry)
    await hass.async_block_till_done()

    assert not [c for c in aioclient_mock.mock_calls if c[0].upper() == "POST"]
    assert config_entry.data[CONF_PINGWA_WEBHOOK_ID] == PINGWA_WEBHOOK_ID


async def test_a_key_that_cannot_list_webhooks_changes_nothing(
    hass, config_entry, aioclient_mock
) -> None:
    aioclient_mock.clear_requests()
    aioclient_mock.get(ME_URL, json={})
    aioclient_mock.get(f"{API_BASE}/v1/webhooks", status=403, json={})
    await setup_entry(hass, config_entry)
    await hass.async_block_till_done()

    assert not [c for c in aioclient_mock.mock_calls if c[0].upper() == "POST"]
    assert config_entry.data[CONF_PINGWA_WEBHOOK_ID] == PINGWA_WEBHOOK_ID


async def test_reauth_with_the_same_key_restarts_status_polling(
    hass, config_entry, aioclient_mock
) -> None:
    """The coordinator stops after a 401; a reauth that keeps the key wakes it."""
    aioclient_mock.clear_requests()
    aioclient_mock.get(
        f"{API_BASE}/v1/webhooks", json={"webhooks": [{"id": PINGWA_WEBHOOK_ID}]}
    )
    aioclient_mock.get(ME_URL, status=401)
    await setup_entry(hass, config_entry)
    coordinator = config_entry.runtime_data.coordinator
    assert coordinator.last_update_success is False

    aioclient_mock.clear_requests()
    aioclient_mock.get(ME_URL, json={"active": True})
    (flow,) = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"next_step_id": "reauth_confirm"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: API_KEY}
    )
    await hass.async_block_till_done()

    assert result["reason"] == "reauth_successful"
    assert config_entry.runtime_data.coordinator is coordinator
    assert coordinator.last_update_success is True


async def test_an_undecodable_signature_is_refused_without_a_traceback(
    hass, config_entry, hass_client_no_auth, caplog
) -> None:
    """aiohttp keeps undecodable header bytes as surrogates."""
    await setup_entry(hass, config_entry)
    client = await hass_client_no_auth()

    resp = await client.post(
        f"/api/webhook/{WEBHOOK_ID}",
        data=b"{}",
        headers={
            "X-Pingwa-Signature": "sha256=\udcff\udcfe".encode(
                "utf-8", "surrogateescape"
            ).decode("latin-1"),
            "Content-Type": "application/json",
        },
    )

    assert resp.status == 401
    assert "Error processing webhook" not in caplog.text


def test_strings_hold_no_urls() -> None:
    """hassfest refuses URLs in strings.json: use description placeholders."""
    text = (COMPONENT / "strings.json").read_text()
    assert "http://" not in text and "https://" not in text

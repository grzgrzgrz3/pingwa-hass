"""Tests for pingwa.create_action, pingwa.create_guest and pingwa.remove_guest."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest
import voluptuous as vol
from homeassistant.core import Context
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
)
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
    SERVICE_CREATE_ACTION,
    SERVICE_CREATE_GUEST,
    SERVICE_REMOVE_GUEST,
    TRANSPORT_POLL,
)

from .conftest import API_BASE, API_KEY, WEBHOOK_ID, WEBHOOK_URL, setup_entry

ACTIONS_URL = f"{API_BASE}/v1/actions"
GUESTS_URL = f"{API_BASE}/v1/guests"
INBOX_URL = f"{API_BASE}/v1/inbox"
EXTERNAL_URL = "https://ha.example.com"

CREATED_ACTION = {
    "id": "a1b2c3d4",
    "label": "Garage door",
    "kind": "trigger",
    "target_url": f"{EXTERNAL_URL}/api/webhook/{WEBHOOK_ID}",
    "delivery": "url",
    "confirm": True,
    "reply_ok": "Opening",
    "active": True,
    "secret": "whsec_created_secret",
}

GUEST_VIEW = {
    "id": "g_42",
    "name": "Anna",
    "status": "invited",
    "actions": ["a1b2c3d4"],
    "expires_at": "2026-11-22T10:00:00+00:00",
    "hours": None,
    "phone": None,
}
CREATED_GUEST = {
    "guest": GUEST_VIEW,
    "link": "https://wa.me/48500100200?text=join%20guest-abc123",
    "qr_svg": "<svg/>",
    "text": "join guest-abc123",
    "code": "abc123",
}


def _detail(**fields) -> dict:
    """pingwa's error answer: FastAPI's envelope around {error, message, action}."""
    return {"detail": fields}


def _body(call) -> dict:
    body = call[2]
    return json.loads(body) if isinstance(body, (bytes, str)) else body


def _poll_entry() -> MockConfigEntry:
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
    )


async def _park(method, url, data):
    await asyncio.sleep(3600)
    raise AssertionError("unreachable")


async def _call(hass, service: str, data: dict):
    return await hass.services.async_call(
        DOMAIN, service, data, blocking=True, return_response=True
    )


# --- pingwa.create_action ---------------------------------------------------


async def test_create_action_points_at_this_webhook_and_stores_the_secret(
    hass, config_entry, aioclient_mock
) -> None:
    """Ruling 5: target_url = HA's external URL + the integration webhook; the
    secret is stored on the entry and never returned to the caller."""
    hass.config.external_url = EXTERNAL_URL
    aioclient_mock.post(ACTIONS_URL, status=201, json=CREATED_ACTION)
    await setup_entry(hass, config_entry)

    response = await _call(
        hass, SERVICE_CREATE_ACTION,
        {"label": "Garage door", "confirm": True, "reply_ok": "Opening"},
    )

    call = aioclient_mock.mock_calls[-1]
    assert str(call[1]) == ACTIONS_URL
    assert call[3]["Authorization"] == f"Bearer {API_KEY}"
    assert _body(call) == {
        "label": "Garage door",
        "target_url": f"{EXTERNAL_URL}/api/webhook/{WEBHOOK_ID}",
        "confirm": True,
        "reply_ok": "Opening",
    }
    assert config_entry.options[CONF_ACTIONS] == {
        "a1b2c3d4": {
            "label": "Garage door",
            "secret": "whsec_created_secret",
            # Ruling 4 (fix round 1): created here, so kept pointed at this HA.
            "created": True,
            "target_url": f"{EXTERNAL_URL}/api/webhook/{WEBHOOK_ID}",
        }
    }
    assert response == {
        "action_id": "a1b2c3d4",
        "label": "Garage door",
        "delivery": "url",
        "target_url": f"{EXTERNAL_URL}/api/webhook/{WEBHOOK_ID}",
    }
    assert "whsec_" not in json.dumps(response)


async def test_create_action_omits_optional_fields(
    hass, config_entry, aioclient_mock
) -> None:
    """confirm/reply_ok are only sent when given (server defaults otherwise)."""
    hass.config.external_url = EXTERNAL_URL
    aioclient_mock.post(ACTIONS_URL, status=201, json=CREATED_ACTION)
    await setup_entry(hass, config_entry)

    await _call(hass, SERVICE_CREATE_ACTION, {"label": "Garage door"})

    assert set(_body(aioclient_mock.mock_calls[-1])) == {"label", "target_url"}


async def test_create_action_falls_back_to_the_registered_webhook_url(
    hass, config_entry, aioclient_mock
) -> None:
    """No external URL in HA's settings: the URL pingwa already accepted is used."""
    hass.config.external_url = None
    aioclient_mock.post(ACTIONS_URL, status=201, json=CREATED_ACTION)
    await setup_entry(hass, config_entry)

    await _call(hass, SERVICE_CREATE_ACTION, {"label": "Garage door"})

    assert _body(aioclient_mock.mock_calls[-1])["target_url"] == WEBHOOK_URL


async def test_create_action_without_any_public_url_says_so(
    hass, config_entry, aioclient_mock
) -> None:
    """Ruling 5: no external URL at all: a clear error pointing to polling."""
    hass.config.external_url = None
    entry = MockConfigEntry(
        domain=DOMAIN, title=config_entry.title, unique_id=config_entry.unique_id,
        data={k: v for k, v in config_entry.data.items() if k != "webhook_url"},
    )
    aioclient_mock.post(ACTIONS_URL, status=201, json=CREATED_ACTION)
    await setup_entry(hass, entry)

    with pytest.raises(HomeAssistantError, match="no external URL") as err:
        await _call(hass, SERVICE_CREATE_ACTION, {"label": "Garage door"})

    assert "polling" in str(err.value)
    assert not [c for c in aioclient_mock.mock_calls if str(c[1]) == ACTIONS_URL]


async def test_create_action_on_a_poll_install_makes_a_pull_action(
    hass, aioclient_mock
) -> None:
    """Ruling 4/5: poll transport (LAN): no target_url, delivered by the pull path;
    the listener option is switched on."""
    aioclient_mock.get(INBOX_URL, side_effect=_park)
    aioclient_mock.get(f"{API_BASE}/v1/actions/events", side_effect=_park)
    aioclient_mock.post(
        ACTIONS_URL, status=201,
        json={**CREATED_ACTION, "target_url": None, "delivery": "listener"},
    )
    entry = _poll_entry()
    await setup_entry(hass, entry)

    response = await _call(hass, SERVICE_CREATE_ACTION, {"label": "Garage door"})

    post = [c for c in aioclient_mock.mock_calls if str(c[1]) == ACTIONS_URL][-1]
    assert _body(post) == {"label": "Garage door"}
    assert response["delivery"] == "listener"
    assert response["target_url"] is None
    assert entry.options[CONF_LISTEN_ACTIONS] is True
    assert entry.options[CONF_ACTIONS]["a1b2c3d4"]["secret"] == "whsec_created_secret"
    assert entry.options[CONF_ACTIONS]["a1b2c3d4"]["created"] is True
    assert entry.options[CONF_ACTIONS]["a1b2c3d4"]["target_url"] is None


async def test_create_action_with_a_scoped_key_explains_the_fix(
    hass, config_entry, aioclient_mock
) -> None:
    """Ruling 6: a key without 'manage' gets a clear, actionable error."""
    hass.config.external_url = EXTERNAL_URL
    aioclient_mock.post(
        ACTIONS_URL, status=403,
        json=_detail(error="insufficient_scope", required="manage",
                     message="This API key does not have the 'manage' scope.",
                     action="Use a key with the 'manage' scope."),
    )
    await setup_entry(hass, config_entry)

    with pytest.raises(HomeAssistantError, match="'manage' scope") as err:
        await _call(hass, SERVICE_CREATE_ACTION, {"label": "Garage door"})

    assert err.value.translation_key == "missing_scope"
    assert "This API key does not have the 'manage' scope." in str(err.value)
    assert "Reconfigure" in str(err.value)


async def test_create_action_passes_the_api_message_through(
    hass, config_entry, aioclient_mock
) -> None:
    """Any other refusal (plan limit, label taken) shows pingwa's own message."""
    hass.config.external_url = EXTERNAL_URL
    aioclient_mock.post(
        ACTIONS_URL, status=409,
        json=_detail(error="label_taken", message="This number already has an "
                     "active action with this label (ignoring case).",
                     action="Choose another label."),
    )
    await setup_entry(hass, config_entry)

    with pytest.raises(HomeAssistantError, match="already has an active action"):
        await _call(hass, SERVICE_CREATE_ACTION, {"label": "Garage door"})


async def test_create_action_shows_a_refused_target_url(
    hass, config_entry, aioclient_mock
) -> None:
    """422 invalid_target_url (the public-host check) carries pingwa's message."""
    hass.config.external_url = EXTERNAL_URL
    aioclient_mock.post(
        ACTIONS_URL, status=422,
        json=_detail(error="invalid_target_url",
                     message="target_url must be a public https URL.",
                     action="Use a publicly reachable https endpoint."),
    )
    await setup_entry(hass, config_entry)

    with pytest.raises(HomeAssistantError, match="must be a public https URL"):
        await _call(hass, SERVICE_CREATE_ACTION, {"label": "Garage door"})


async def test_create_action_shows_a_validation_error(
    hass, config_entry, aioclient_mock
) -> None:
    """422 from the request model (FastAPI's list of errors): its msg is shown."""
    hass.config.external_url = EXTERNAL_URL
    aioclient_mock.post(
        ACTIONS_URL, status=422,
        json={"detail": [{"type": "value_error", "loc": ["body", "target_url"],
                          "msg": "Value error, target_url must be https",
                          "input": "http://x"}]},
    )
    await setup_entry(hass, config_entry)

    with pytest.raises(HomeAssistantError, match="target_url must be https"):
        await _call(hass, SERVICE_CREATE_ACTION, {"label": "Garage door"})


async def test_create_action_still_reads_a_flat_error_body(
    hass, config_entry, aioclient_mock
) -> None:
    """A body without the envelope ({error, message}) is read the same way."""
    hass.config.external_url = EXTERNAL_URL
    aioclient_mock.post(
        ACTIONS_URL, status=409,
        json={"error": "label_taken", "message": "Label already used."},
    )
    await setup_entry(hass, config_entry)

    with pytest.raises(HomeAssistantError, match="Label already used"):
        await _call(hass, SERVICE_CREATE_ACTION, {"label": "Garage door"})


# --- pingwa.create_guest ----------------------------------------------------


async def test_create_guest_returns_the_link(
    hass, config_entry, aioclient_mock
) -> None:
    """Ruling 6: the guest's link comes back as response data; days -> expires_at."""
    aioclient_mock.post(GUESTS_URL, status=201, json=CREATED_GUEST)
    await setup_entry(hass, config_entry)
    hours = {"days": [1, 2, 3, 4, 5], "from": "08:00", "to": "16:00",
             "timezone": "Europe/Warsaw"}

    before = datetime.now(UTC)
    response = await _call(
        hass, SERVICE_CREATE_GUEST,
        {"name": "Anna", "actions": ["a1b2c3d4"], "days": 3, "hours": hours},
    )

    call = aioclient_mock.mock_calls[-1]
    assert str(call[1]) == GUESTS_URL
    assert call[3]["Authorization"] == f"Bearer {API_KEY}"
    body = _body(call)
    assert body["name"] == "Anna"
    assert body["actions"] == ["a1b2c3d4"]
    assert body["hours"] == hours
    expires = datetime.fromisoformat(body["expires_at"])
    assert before + timedelta(days=3) <= expires <= datetime.now(UTC) + timedelta(days=3)
    assert response == {
        "guest_id": "g_42",
        "link": CREATED_GUEST["link"],
        "guest": GUEST_VIEW,
    }


async def test_create_guest_takes_an_explicit_expiry(
    hass, config_entry, aioclient_mock
) -> None:
    """expires_at is sent as ISO 8601 (UTC); no hours key when not given."""
    aioclient_mock.post(GUESTS_URL, status=201, json=CREATED_GUEST)
    await setup_entry(hass, config_entry)

    await _call(
        hass, SERVICE_CREATE_GUEST,
        {"name": "Anna", "actions": ["a1b2c3d4"],
         "expires_at": "2026-12-01T18:00:00+01:00"},
    )

    body = _body(aioclient_mock.mock_calls[-1])
    assert datetime.fromisoformat(body["expires_at"]) == datetime(
        2026, 12, 1, 17, 0, tzinfo=UTC
    )
    assert "hours" not in body


async def test_create_guest_without_expiry_leaves_the_server_default(
    hass, config_entry, aioclient_mock
) -> None:
    """Neither days nor expires_at: pingwa's default access length applies."""
    aioclient_mock.post(GUESTS_URL, status=201, json=CREATED_GUEST)
    await setup_entry(hass, config_entry)

    await _call(hass, SERVICE_CREATE_GUEST, {"name": "Anna", "actions": ["a1b2c3d4"]})

    assert _body(aioclient_mock.mock_calls[-1]) == {
        "name": "Anna", "actions": ["a1b2c3d4"],
    }


async def test_create_guest_refuses_days_and_expires_at_together(
    hass, config_entry, aioclient_mock
) -> None:
    await setup_entry(hass, config_entry)

    with pytest.raises(vol.Invalid):
        await _call(
            hass, SERVICE_CREATE_GUEST,
            {"name": "Anna", "actions": ["a1b2c3d4"], "days": 2,
             "expires_at": "2026-12-01T18:00:00+01:00"},
        )


async def test_create_guest_when_guests_are_off_on_the_server(
    hass, config_entry, aioclient_mock
) -> None:
    """Ruling 6: 404 not_found (guests switched off) is a plain message."""
    aioclient_mock.post(
        GUESTS_URL, status=404,
        json=_detail(error="not_found", message="Guests are not available yet.",
                     action="Try again later."),
    )
    await setup_entry(hass, config_entry)

    with pytest.raises(
        HomeAssistantError,
        match="guests are not available on this pingwa server yet",
    ) as err:
        await _call(hass, SERVICE_CREATE_GUEST,
                    {"name": "Anna", "actions": ["a1b2c3d4"]})

    assert err.value.translation_key == "guests_unavailable"


@pytest.mark.parametrize(
    "answer",
    [
        {"error": "not_found", "message": "Guests are not available yet."},
        {"detail": "Not Found"},
    ],
    ids=["flat-body", "no-guests-route"],
)
async def test_create_guest_when_guests_are_off_other_shapes(
    hass, config_entry, aioclient_mock, answer
) -> None:
    """The flat shape, and a server without the route at all, read the same."""
    aioclient_mock.post(GUESTS_URL, status=404, json=answer)
    await setup_entry(hass, config_entry)

    with pytest.raises(HomeAssistantError) as err:
        await _call(hass, SERVICE_CREATE_GUEST,
                    {"name": "Anna", "actions": ["a1b2c3d4"]})

    assert err.value.translation_key == "guests_unavailable"


async def test_create_guest_with_a_scoped_key_explains_the_fix(
    hass, config_entry, aioclient_mock
) -> None:
    aioclient_mock.post(
        GUESTS_URL, status=403,
        json=_detail(error="insufficient_scope", required="manage",
                     message="This API key does not have the 'manage' scope."),
    )
    await setup_entry(hass, config_entry)

    with pytest.raises(HomeAssistantError, match="'manage' scope") as err:
        await _call(hass, SERVICE_CREATE_GUEST,
                    {"name": "Anna", "actions": ["a1b2c3d4"]})

    assert err.value.translation_key == "missing_scope"
    assert err.value.translation_placeholders["scope"] == "manage"


async def test_create_guest_with_a_secondary_numbers_key(
    hass, config_entry, aioclient_mock
) -> None:
    """403 root_key_required: guests need the account's main number's key."""
    message = ("Team management needs a key of the account's main number or a "
               "panel login; this key belongs to a secondary number.")
    aioclient_mock.post(
        GUESTS_URL, status=403,
        json=_detail(error="root_key_required", message=message),
    )
    await setup_entry(hass, config_entry)

    with pytest.raises(HomeAssistantError, match="main number") as err:
        await _call(hass, SERVICE_CREATE_GUEST,
                    {"name": "Anna", "actions": ["a1b2c3d4"]})

    assert err.value.translation_key == "missing_scope"
    assert message in str(err.value)


async def test_create_guest_unreachable(hass, config_entry, aioclient_mock) -> None:
    aioclient_mock.post(GUESTS_URL, exc=TimeoutError())
    await setup_entry(hass, config_entry)

    with pytest.raises(HomeAssistantError, match="Could not reach pingwa"):
        await _call(hass, SERVICE_CREATE_GUEST,
                    {"name": "Anna", "actions": ["a1b2c3d4"]})


# --- pingwa.remove_guest ----------------------------------------------------


async def test_remove_guest_deletes_it(hass, config_entry, aioclient_mock) -> None:
    aioclient_mock.delete(f"{GUESTS_URL}/g_42", json={"removed": "g_42"})
    await setup_entry(hass, config_entry)

    response = await _call(hass, SERVICE_REMOVE_GUEST, {"guest_id": "g_42"})

    call = aioclient_mock.mock_calls[-1]
    assert call[0].upper() == "DELETE"
    assert str(call[1]) == f"{GUESTS_URL}/g_42"
    assert call[3]["Authorization"] == f"Bearer {API_KEY}"
    assert response == {"removed": "g_42"}


@pytest.mark.parametrize(
    "guest_id",
    ["../actions/act_1", "g/42", "g 42", "g%2F42", "g?x=1", "", "g" * 65],
)
async def test_remove_guest_refuses_an_id_that_is_not_a_pingwa_id(
    hass, config_entry, aioclient_mock, guest_id
) -> None:
    """An id goes into the URL path: anything but [A-Za-z0-9_-]{1,64} is refused
    before a request is sent (no DELETE of another route)."""
    aioclient_mock.delete(f"{API_BASE}/v1/actions/act_1", json={"deleted": True})
    await setup_entry(hass, config_entry)
    before = len(aioclient_mock.mock_calls)

    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, SERVICE_REMOVE_GUEST, {"guest_id": guest_id})

    assert err.value.translation_key == "invalid_id"
    assert len(aioclient_mock.mock_calls) == before


async def test_remove_unknown_guest(hass, config_entry, aioclient_mock) -> None:
    aioclient_mock.delete(
        f"{GUESTS_URL}/g_nope", status=404,
        json=_detail(error="guest_not_found",
                     message="No guest with this id on this number."),
    )
    await setup_entry(hass, config_entry)

    with pytest.raises(HomeAssistantError, match="No guest with id g_nope"):
        await _call(hass, SERVICE_REMOVE_GUEST, {"guest_id": "g_nope"})


async def test_remove_guest_with_a_scoped_key(hass, config_entry, aioclient_mock) -> None:
    aioclient_mock.delete(
        f"{GUESTS_URL}/g_42", status=403,
        json=_detail(error="insufficient_scope", required="manage",
                     message="This API key does not have the 'manage' scope."),
    )
    await setup_entry(hass, config_entry)

    with pytest.raises(HomeAssistantError, match="'manage' scope"):
        await _call(hass, SERVICE_REMOVE_GUEST, {"guest_id": "g_42"})


async def test_services_stay_after_unload_and_say_not_set_up(
    hass, config_entry, aioclient_mock
) -> None:
    """Registered once in async_setup: unloaded, they raise "not set up"."""
    from homeassistant.exceptions import ServiceValidationError

    await setup_entry(hass, config_entry)
    assert await hass.config_entries.async_unload(config_entry.entry_id)

    for service in (SERVICE_CREATE_ACTION, SERVICE_CREATE_GUEST, SERVICE_REMOVE_GUEST):
        assert hass.services.has_service(DOMAIN, service)
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, SERVICE_CREATE_ACTION, {"label": "Garage door"})
    assert err.value.translation_key == "not_set_up"


@pytest.mark.parametrize(
    ("service", "data"),
    [
        (SERVICE_CREATE_ACTION, {"label": "Garage door"}),
        (SERVICE_CREATE_GUEST, {"name": "Anna", "actions": ["a1b2c3d4"]}),
        (SERVICE_REMOVE_GUEST, {"guest_id": "g_42"}),
    ],
)
async def test_action_and_guest_services_are_admin_only(
    hass, config_entry, aioclient_mock, hass_read_only_user, hass_admin_user,
    service, data,
) -> None:
    """They mint secrets and invite people: a non-admin user is refused, unsent."""
    hass.config.external_url = EXTERNAL_URL
    aioclient_mock.post(ACTIONS_URL, status=201, json=CREATED_ACTION)
    aioclient_mock.post(GUESTS_URL, status=201, json=CREATED_GUEST)
    aioclient_mock.delete(f"{GUESTS_URL}/g_42", json={"removed": "g_42"})
    await setup_entry(hass, config_entry)
    before = len(aioclient_mock.mock_calls)

    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN, service, data, blocking=True, return_response=True,
            context=Context(user_id=hass_read_only_user.id),
        )
    assert len(aioclient_mock.mock_calls) == before

    await hass.services.async_call(
        DOMAIN, service, data, blocking=True, return_response=True,
        context=Context(user_id=hass_admin_user.id),
    )
    assert len(aioclient_mock.mock_calls) == before + 1

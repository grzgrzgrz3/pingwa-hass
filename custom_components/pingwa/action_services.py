"""Services for pingwa actions and guests, and the calls behind them.

The Configure forms (config_flow.py) make the same calls through
:func:`async_create_action`, :func:`async_create_guest` and
:func:`async_list_actions`.

* ``pingwa.create_action``: ``POST /v1/actions`` pointed at this Home Assistant.
  Webhook transport: ``target_url`` is HA's external URL + the integration's own
  webhook (the same one replies arrive on). Poll transport (no public URL): no
  ``target_url``, so pingwa delivers by the pull path and the integration's
  listener is switched on. The action's signing secret, returned by pingwa only
  in this answer, is stored on the config entry and never handed to the caller.
* ``pingwa.create_guest`` / ``pingwa.remove_guest``: ``POST /v1/guests`` and
  ``DELETE /v1/guests/{id}`` with the integration's key (scope ``manage``, a key
  of the account's main number). The created guest's ``link`` is the response.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

import aiohttp
import voluptuous as vol
from homeassistant.components import webhook
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.network import NoURLAvailableError
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.util import dt as dt_util

from .actions import known_actions
from .api_errors import (
    error_fields,
    not_set_up_error,
    refusal,
    translated_error,
)
from .client import pingwa_headers
from .const import (
    CONF_ACTIONS,
    CONF_API_BASE,
    CONF_API_KEY,
    CONF_LISTEN_ACTIONS,
    CONF_TRANSPORT,
    CONF_WEBHOOK_ID,
    CONF_WEBHOOK_URL,
    DEFAULT_TRANSPORT,
    DOMAIN,
    SERVICE_CREATE_ACTION,
    SERVICE_CREATE_GUEST,
    SERVICE_REMOVE_GUEST,
    TRANSPORT_POLL,
)
from .ids import is_valid_id, path_id

_LOGGER = logging.getLogger(__name__)

_HTTP_TIMEOUT = aiohttp.ClientTimeout(total=15)

# The server's limits (actions.LABEL_MAX, actions.MENU_ROWS, guests.NAME_MAX).
LABEL_MAX = 20
MENU_ROWS = 10
NAME_MAX = 64
# The longest reply_ok (api.MAX_TEXT).
REPLY_MAX = 1024
# The longest guest access that days can ask for.
DAYS_MAX = 3650

CREATE_ACTION_SCHEMA = vol.Schema(
    {
        vol.Required("label"): vol.All(cv.string, vol.Length(min=1, max=LABEL_MAX)),
        vol.Optional("confirm"): cv.boolean,
        vol.Optional("reply_ok"): cv.string,
    }
)

CREATE_GUEST_SCHEMA = vol.Schema(
    {
        vol.Required("name"): vol.All(cv.string, vol.Length(min=1, max=NAME_MAX)),
        vol.Required("actions"): vol.All(
            cv.ensure_list, [cv.string], vol.Length(min=1, max=MENU_ROWS)
        ),
        vol.Exclusive("days", "expiry"): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=DAYS_MAX)
        ),
        vol.Exclusive("expires_at", "expiry"): cv.datetime,
        # As POST /v1/guests takes it: {"days": [1..7], "from": "08:00",
        # "to": "16:00", "timezone": "Europe/Warsaw"}; the server validates it.
        vol.Optional("hours"): dict,
    }
)

REMOVE_GUEST_SCHEMA = vol.Schema({vol.Required("guest_id"): cv.string})


_error = translated_error


def _entry(hass: HomeAssistant) -> ConfigEntry:
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    if not entries:
        raise not_set_up_error()
    return entries[0]


async def _json(resp: aiohttp.ClientResponse) -> Any:
    try:
        return await resp.json(content_type=None)
    except (aiohttp.ClientError, ValueError):
        return None


def _guests_off(status: int, body: Any) -> bool:
    """POST /v1/guests answered "guests are switched off on this server".

    settings.guests_enabled off: 404 not_found; a server without the route at
    all: FastAPI's own 404 {"detail": "Not Found"}.
    """
    if status != 404:
        return False
    fields = error_fields(body)
    return fields.get("error") == "not_found" or fields == {"message": "Not Found"}


async def api_request(
    hass: HomeAssistant,
    entry: ConfigEntry,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
) -> tuple[int, Any]:
    """One authenticated pingwa API call: (status, parsed JSON body or None)."""
    session = async_get_clientsession(hass)
    headers = pingwa_headers(entry.data[CONF_API_KEY])
    try:
        async with session.request(
            method,
            f"{entry.data[CONF_API_BASE]}{path}",
            headers=headers,
            json=payload,
            timeout=_HTTP_TIMEOUT,
        ) as resp:
            return resp.status, await _json(resp)
    except TimeoutError as err:
        raise _error("cannot_connect", error="timed out") from err
    except aiohttp.ClientError as err:
        raise _error("cannot_connect", error=err) from err


def action_target_url(hass: HomeAssistant, entry: ConfigEntry) -> str:
    """This HA's public URL for the integration webhook, or a clear error."""
    try:
        return webhook.async_generate_url(
            hass, entry.data[CONF_WEBHOOK_ID], allow_internal=False
        )
    except NoURLAvailableError:
        pass
    # The URL pingwa accepted for the reply subscription (Reconfigure may have
    # set a base URL HA's own settings do not know).
    if stored := entry.data.get(CONF_WEBHOOK_URL):
        return stored
    raise _error("no_external_url")


async def async_create_action(
    hass: HomeAssistant,
    entry: ConfigEntry,
    *,
    label: str,
    confirm: bool | None = None,
    reply_ok: str | None = None,
    script: str | None = None,
) -> dict[str, Any]:
    """Create an action on pingwa and store its secret (and script) at once.

    confirm and reply_ok are sent only when given. pingwa shows the secret only
    in this answer, so nothing may come between the answer and the entry update.
    """
    pull = entry.data.get(CONF_TRANSPORT, DEFAULT_TRANSPORT) == TRANSPORT_POLL
    payload: dict[str, Any] = {"label": label}
    if not pull:
        payload["target_url"] = action_target_url(hass, entry)
    if confirm is not None:
        payload["confirm"] = confirm
    if reply_ok is not None:
        payload["reply_ok"] = reply_ok

    status, body = await api_request(hass, entry, "POST", "/v1/actions", payload)
    if status != 201:
        raise refusal(status, body)
    action_id = body.get("id") if isinstance(body, dict) else None
    secret = body.get("secret") if isinstance(body, dict) else None
    if not action_id or not secret:
        _LOGGER.error("pingwa action create answer missing id/secret")
        raise _error("api_error", status=status, message="no id or secret")

    label = body.get("label") or label
    # created + target_url: this integration keeps the action pointed at a live
    # delivery path (action_targets.py).
    info: dict[str, Any] = {
        "label": label,
        "secret": secret,
        "created": True,
        "target_url": body.get("target_url", payload.get("target_url")),
    }
    if script:
        info["script"] = script
    options = {
        **entry.options,
        CONF_ACTIONS: {**known_actions(entry), action_id: info},
    }
    if pull:
        options[CONF_LISTEN_ACTIONS] = True
    hass.config_entries.async_update_entry(entry, options=options)

    return {
        "action_id": action_id,
        "label": label,
        "delivery": body.get("delivery") or ("listener" if pull else "url"),
        "target_url": body.get("target_url"),
    }


async def _service_create_action(
    hass: HomeAssistant, call: ServiceCall
) -> ServiceResponse:
    return await async_create_action(
        hass,
        _entry(hass),
        label=call.data["label"],
        confirm=call.data.get("confirm"),
        reply_ok=call.data.get("reply_ok"),
    )


async def async_list_actions(
    hass: HomeAssistant, entry: ConfigEntry
) -> list[dict[str, Any]]:
    """The number's actions, in menu order, wherever they were made."""
    status, body = await api_request(hass, entry, "GET", "/v1/actions")
    if status != 200:
        raise refusal(status, body)
    listed = body.get("actions") if isinstance(body, dict) else None
    if not isinstance(listed, list):
        raise _error("api_error", status=status, message="no list of actions")
    return [
        item for item in listed if isinstance(item, dict) and is_valid_id(item.get("id"))
    ]


async def async_create_guest(
    hass: HomeAssistant,
    entry: ConfigEntry,
    *,
    name: str,
    actions: list[str],
    days: int | None = None,
    expires_at: datetime | None = None,
    hours: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Invite a guest: {guest_id, link, guest}. The link is a secret: never log it."""
    payload: dict[str, Any] = {"name": name, "actions": actions}
    if days is not None:
        expires_at = dt_util.utcnow() + timedelta(days=days)
    elif expires_at is not None:
        # A time without a zone is HA's local time.
        expires_at = dt_util.as_utc(expires_at)
    if expires_at is not None:
        payload["expires_at"] = expires_at.isoformat()
    if hours is not None:
        payload["hours"] = hours

    status, body = await api_request(hass, entry, "POST", "/v1/guests", payload)
    if _guests_off(status, body):
        raise _error("guests_unavailable")
    if status != 201:
        raise refusal(status, body)
    body = body if isinstance(body, dict) else {}
    guest = body.get("guest")
    guest = guest if isinstance(guest, dict) else {}
    # Never the invite code or the QR on its own: the link carries the invite.
    return {"guest_id": guest.get("id"), "link": body.get("link"), "guest": guest}


async def _service_create_guest(
    hass: HomeAssistant, call: ServiceCall
) -> ServiceResponse:
    return await async_create_guest(
        hass,
        _entry(hass),
        name=call.data["name"],
        actions=call.data["actions"],
        days=call.data.get("days"),
        expires_at=call.data.get("expires_at"),
        hours=call.data.get("hours"),
    )


async def _service_remove_guest(
    hass: HomeAssistant, call: ServiceCall
) -> ServiceResponse:
    entry = _entry(hass)
    guest_id: str = call.data["guest_id"]
    if not is_valid_id(guest_id):
        # It goes into the URL path: never let it reach another route.
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="invalid_id",
            translation_placeholders={"field": "guest_id"},
        )
    status, body = await api_request(
        hass, entry, "DELETE", f"/v1/guests/{path_id(guest_id)}"
    )
    if status == 404:
        raise _error("guest_not_found", guest_id=guest_id)
    if status != 200:
        raise refusal(status, body)
    removed = body.get("removed") if isinstance(body, dict) else None
    return {"removed": removed or guest_id}


@callback
def async_register_action_services(hass: HomeAssistant) -> None:
    """Register the action and guest services, admin only (idempotent)."""
    for name, handler, schema in (
        (SERVICE_CREATE_ACTION, _service_create_action, CREATE_ACTION_SCHEMA),
        (SERVICE_CREATE_GUEST, _service_create_guest, CREATE_GUEST_SCHEMA),
        (SERVICE_REMOVE_GUEST, _service_remove_guest, REMOVE_GUEST_SCHEMA),
    ):
        if hass.services.has_service(DOMAIN, name):
            continue

        async def _handle(
            call: ServiceCall, handler=handler
        ) -> ServiceResponse:
            return await handler(hass, call)

        # Admin only: they mint action secrets and invite people to run actions.
        async_register_admin_service(
            hass,
            DOMAIN,
            name,
            _handle,
            schema=schema,
            supports_response=SupportsResponse.OPTIONAL,
        )

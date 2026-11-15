"""pingwa actions: the `pingwa_action` event, from either delivery path.

An action is a named button the pingwa owner (or a team member or guest) taps in
WhatsApp. Each tap is one run with its own ``run_id``. pingwa delivers it:

* **push** (the action has a ``target_url``): one POST of the ``action_triggered``
  body, signed ``X-Pingwa-Signature: sha256=<hex>`` with the ACTION's own secret
  (minted at ``POST /v1/actions``, shown once). When the target_url is this HA's
  webhook, :func:`async_handle_action_delivery` verifies it and fires the event;
* **pull** (no ``target_url``, control-11): the same body waits on the account's
  queue; :class:`PingwaActionListener` long-polls ``GET /v1/actions/events`` with
  the integration's key and answers ``POST /v1/actions/events/{run_id}/result``.

Both fire :data:`EVENT_ACTION` with the same fields, once per ``run_id``, and
never carry a phone number: only the whitelisted fields below are copied.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
from collections import OrderedDict
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Any

import aiohttp
from aiohttp.web import Response
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util

from .const import (
    ACTION_MAX_AGE,
    ACTION_TRIGGERED,
    CONF_ACTIONS,
    CONF_API_BASE,
    CONF_API_KEY,
    EVENT_ACTION,
    INBOX_HTTP_MARGIN,
    INBOX_INITIAL_BACKOFF,
    INBOX_MAX_BACKOFF,
    INBOX_WAIT,
    RECENT_RUNS_MAX,
    SIGNATURE_PREFIX,
)
from .ids import is_valid_id, path_id

_LOGGER = logging.getLogger(__name__)

# An empty events answer faster than this is followed by this pause (seconds).
_MIN_EMPTY_POLL_S = 1.0

# Top-level fields copied from the server event, as (event field, server field).
_TOP_FIELDS = (
    ("action_id", "action_id"),
    ("action", "label"),
    ("run_id", "run_id"),
    ("triggered_at", "triggered_at"),
)
_ACTOR_FIELDS = ("name", "role")
# control-08: a tap on an alert's button carries the alert's id and its ref.
_CONTEXT_FIELDS = ("message_id", "ref")


class RecentRuns:
    """A bounded set of recently seen run ids (oldest forgotten first)."""

    def __init__(self, size: int = RECENT_RUNS_MAX) -> None:
        """Remember at most `size` run ids."""
        self._size = size
        self._seen: OrderedDict[str, None] = OrderedDict()

    def add(self, run_id: str) -> bool:
        """Record run_id; False when it was already seen."""
        if run_id in self._seen:
            self._seen.move_to_end(run_id)
            return False
        self._seen[run_id] = None
        while len(self._seen) > self._size:
            self._seen.popitem(last=False)
        return True

    def __contains__(self, run_id: object) -> bool:
        """Whether run_id was seen recently."""
        return run_id in self._seen

    def __len__(self) -> int:
        """How many run ids are remembered."""
        return len(self._seen)


def _pick(source: Any, fields: tuple[str, ...]) -> dict[str, Any] | None:
    if not isinstance(source, dict):
        return None
    return {field: source.get(field) for field in fields}


def event_data(payload: dict[str, Any]) -> dict[str, Any]:
    """The `pingwa_action` event data built from a server action_triggered body.

    Whitelist only: a field the server adds later (or a phone number anywhere)
    never reaches the HA event bus.
    """
    data: dict[str, Any] = {dst: payload.get(src) for dst, src in _TOP_FIELDS}
    actor = _pick(payload.get("actor"), _ACTOR_FIELDS) or {"name": None, "role": None}
    data["actor"] = actor
    data["role"] = actor["role"]
    context = _pick(payload.get("context"), _CONTEXT_FIELDS)
    if context is not None:
        data["context"] = context
    return data


@callback
def async_fire_action(
    hass: HomeAssistant, recent: RecentRuns, payload: dict[str, Any]
) -> bool:
    """Fire EVENT_ACTION for one run, once per run_id. True when it fired."""
    run_id = payload.get("run_id")
    if not isinstance(run_id, str) or not run_id:
        return False
    if not recent.add(run_id):
        _LOGGER.debug("pingwa action run %s already handled; not fired again", run_id)
        return False
    hass.bus.async_fire(EVENT_ACTION, event_data(payload))
    return True


def known_actions(entry: ConfigEntry) -> dict[str, dict[str, Any]]:
    """The actions whose secret this entry holds: {action_id: {label, secret}}."""
    actions = entry.options.get(CONF_ACTIONS) or {}
    return actions if isinstance(actions, dict) else {}


def match_action_secret(
    entry: ConfigEntry, raw_body: bytes, signature: str
) -> str | None:
    """The id of the known action whose secret signs raw_body, else None.

    Read from the entry at every delivery, so a secret stored a moment ago (the
    create_action service, the options flow) is used without a reload.
    """
    if not signature:
        return None
    match: str | None = None
    for action_id, info in known_actions(entry).items():
        secret = info.get("secret") if isinstance(info, dict) else None
        if not isinstance(secret, str) or not secret:
            continue
        expected = SIGNATURE_PREFIX + hmac.new(
            secret.encode("utf-8"), raw_body, sha256
        ).hexdigest()
        # Check every secret (no early exit) so timing does not tell which matched.
        if hmac.compare_digest(signature, expected):
            match = action_id
    return match


def is_fresh(triggered_at: Any, now: datetime | None = None) -> bool:
    """Whether a triggered_at timestamp is inside the replay window (both ways)."""
    if not isinstance(triggered_at, str):
        return False
    try:
        at = datetime.fromisoformat(triggered_at)
    except ValueError:
        return False
    if at.tzinfo is None:
        at = at.replace(tzinfo=UTC)
    now = now or dt_util.utcnow()
    return abs(now - at) <= timedelta(seconds=ACTION_MAX_AGE)


@callback
def async_handle_action_delivery(
    hass: HomeAssistant,
    recent: RecentRuns,
    action_id: str,
    raw_body: bytes,
) -> Response:
    """Answer a push delivery whose signature matched action_id's secret.

    The event fires here, before the handler returns. An empty 200 tells pingwa
    the run succeeded, so the person who tapped hears the action's reply_ok.
    """
    try:
        payload = json.loads(raw_body)
    except ValueError:
        _LOGGER.warning("pingwa action delivery: body was not valid JSON")
        return Response(status=400)
    if not isinstance(payload, dict) or payload.get("event") != ACTION_TRIGGERED:
        _LOGGER.warning("pingwa action delivery: not an action_triggered event")
        return Response(status=400)
    if payload.get("action_id") != action_id:
        # A leaked secret of one action must not fire another action's event.
        _LOGGER.warning("pingwa action delivery: signed by another action's secret")
        return Response(status=401)
    if "triggered_at" in payload and not is_fresh(payload["triggered_at"]):
        _LOGGER.warning(
            "pingwa action delivery: triggered_at outside the %ss window; "
            "refused as a replay",
            ACTION_MAX_AGE,
        )
        return Response(status=409)
    async_fire_action(hass, recent, payload)
    return Response(status=200)


class PingwaActionListener:
    """Long-polls GET /v1/actions/events and fires EVENT_ACTION per event.

    For actions without a target_url (control-11): HA needs no public URL. The
    server hands each event to ONE listener of the number, so only one listener
    should run per number (this one, or `pingwa listen`, not both).
    """

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, recent: RecentRuns
    ) -> None:
        """Initialise the listener from the config entry."""
        self.hass = hass
        self.entry = entry
        self._recent = recent
        self._api_base: str = entry.data[CONF_API_BASE]
        self._api_key: str = entry.data[CONF_API_KEY]
        self._task: asyncio.Task[None] | None = None
        self._warned_scope = False

    @property
    def running(self) -> bool:
        """Whether the poll loop is running."""
        return self._task is not None and not self._task.done()

    @callback
    def start(self) -> None:
        """Start the background loop, tied to the config entry lifecycle."""
        if self.running:
            return
        self._task = self.entry.async_create_background_task(
            self.hass,
            self._run(),
            name=f"pingwa action listener {self.entry.entry_id}",
        )

    async def async_stop(self) -> None:
        """Cancel the loop and wait for it to unwind."""
        if self._task is None:
            return
        self._task.cancel()
        with suppress(asyncio.CancelledError):
            await self._task
        self._task = None

    async def _run(self) -> None:
        backoff = INBOX_INITIAL_BACKOFF
        loop = self.hass.loop
        while True:
            started = loop.time()
            try:
                events = await self._poll_once()
            except asyncio.CancelledError:
                raise
            except PingwaScopeError as err:
                if not self._warned_scope:
                    _LOGGER.warning(
                        "pingwa: %s. Pull actions are not received until the "
                        "integration uses a key with the 'actions:listen' or "
                        "'manage' scope (or a full-access key)",
                        err,
                    )
                    self._warned_scope = True
                await asyncio.sleep(INBOX_MAX_BACKOFF)
                continue
            except Exception as err:  # noqa: BLE001 - loop must never die
                _LOGGER.debug(
                    "pingwa action events poll failed, backing off %.0fs: %s",
                    backoff,
                    err,
                )
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, INBOX_MAX_BACKOFF)
                continue
            backoff = INBOX_INITIAL_BACKOFF
            for event in events:
                if isinstance(event, dict):
                    await self._handle(event)
            if not events and loop.time() - started < _MIN_EMPTY_POLL_S:
                # An empty answer that did not wait: never spin on the API.
                await asyncio.sleep(_MIN_EMPTY_POLL_S)

    async def _poll_once(self) -> list[Any]:
        session = async_get_clientsession(self.hass)
        async with session.get(
            f"{self._api_base}/v1/actions/events",
            params={"wait": INBOX_WAIT},
            headers=self._headers,
            timeout=aiohttp.ClientTimeout(total=INBOX_WAIT + INBOX_HTTP_MARGIN),
        ) as resp:
            if resp.status in (401, 403):
                raise PingwaScopeError(
                    f"GET /v1/actions/events returned {resp.status}"
                )
            if resp.status != 200:
                raise PingwaActionEventsError(
                    f"GET /v1/actions/events returned {resp.status}"
                )
            body = await resp.json()
        if not isinstance(body, dict):
            raise PingwaActionEventsError("GET /v1/actions/events: not an object")
        events = body.get("events") or []
        return events if isinstance(events, list) else []

    async def _handle(self, event: dict[str, Any]) -> None:
        """Fire the event, then answer the run so the person who tapped hears it.

        The body came over the authenticated API (TLS + the integration's key),
        so it needs no signature. ok with no reply: pingwa sends reply_ok.
        """
        if event.get("event", ACTION_TRIGGERED) != ACTION_TRIGGERED:
            return
        run_id = event.get("run_id")
        if not is_valid_id(run_id):
            # It goes into the result URL's path: not an id, not handled.
            _LOGGER.warning("pingwa action event with a malformed run_id ignored")
            return
        async_fire_action(self.hass, self._recent, event)
        session = async_get_clientsession(self.hass)
        try:
            async with session.post(
                f"{self._api_base}/v1/actions/events/{path_id(run_id)}/result",
                headers=self._headers,
                json={"ok": True},
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                if resp.status != 200:
                    _LOGGER.debug(
                        "pingwa action result for run %s returned %s",
                        run_id,
                        resp.status,
                    )
        except (TimeoutError, aiohttp.ClientError) as err:
            _LOGGER.debug("pingwa action result for run %s failed: %s", run_id, err)

    @property
    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._api_key}"}


class PingwaActionEventsError(Exception):
    """A recoverable error polling GET /v1/actions/events (backoff retry)."""


class PingwaScopeError(PingwaActionEventsError):
    """The key may not listen for action events (401/403)."""

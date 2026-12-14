"""Poll transport for the pingwa integration.

For a Home Assistant with no public HTTPS URL, pingwa cannot push replies to an
inbound webhook. Instead this runs a resilient background loop that long-polls
``GET /v1/inbox`` and fires the same ``pingwa_reply`` (:data:`EVENT_REPLY`)
event the webhook handler fires — so automations and services are identical
regardless of transport.

The inbox cursor is persisted on the config entry after each advance, so a
restart resumes where it left off instead of replaying old replies.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress
from typing import Any

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .client import pingwa_headers
from .const import (
    CONF_API_BASE,
    CONF_API_KEY,
    CONF_CURSOR,
    EVENT_FIELDS,
    EVENT_REPLY,
    INBOX_HTTP_MARGIN,
    INBOX_INITIAL_BACKOFF,
    INBOX_MAX_BACKOFF,
    INBOX_WAIT,
)

_LOGGER = logging.getLogger(__name__)

# Upper bound on a server-supplied Retry-After (seconds), so a bad/huge value
# can never park the loop effectively forever.
MAX_RETRY_AFTER = 3600


def _parse_retry_after(value: str | None) -> int | None:
    """Parse a Retry-After header (delta-seconds only) into a clamped int.

    We only ever emit delta-seconds from pingwa, so an HTTP-date or garbage is
    treated as absent. This is the seam that lets the server throttle poll
    clients per tier in the future without any client change — today the server
    sends no Retry-After, so this stays dormant (returns None).
    """
    if value is None:
        return None
    try:
        seconds = int(value.strip())
    except (AttributeError, ValueError):
        return None
    return max(0, min(seconds, MAX_RETRY_AFTER))


# Maps each EVENT_REPLY field to the GET /v1/inbox message key it comes from.
# `window_open` has no inbox equivalent (webhook-only) and is handled below.
_INBOX_FIELD_MAP = {
    "message_id": "id",
    "body": "body",
    "button_id": "button_id",
    "reply_to_message_id": "reply_to_message_id",
    "created_at": "created_at",
}


def _event_from_inbox(message: dict[str, Any]) -> dict[str, Any]:
    """Build the EVENT_REPLY payload from a GET /v1/inbox message.

    Produces exactly :data:`EVENT_FIELDS`. ``window_open`` is not part of the
    inbox payload, so it is ``None`` — no downstream consumer reads it off the
    reply event (it is a coordinator/`/v1/me` field only).
    """
    data: dict[str, Any] = {
        field: message.get(src) for field, src in _INBOX_FIELD_MAP.items()
    }
    data["window_open"] = None
    # Guard the runtime contract: identical field set to the webhook handler.
    assert set(data) == set(EVENT_FIELDS)
    return data


class PingwaInboxPoller:
    """Long-polls GET /v1/inbox and fires EVENT_REPLY per inbound message."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialise the poller from the config entry."""
        self.hass = hass
        self.entry = entry
        self._api_base: str = entry.data[CONF_API_BASE]
        self._api_key: str = entry.data[CONF_API_KEY]
        self._cursor: str | None = entry.data.get(CONF_CURSOR)
        self._task: asyncio.Task[None] | None = None

    @callback
    def start(self) -> None:
        """Start the background poll loop, tied to the config entry lifecycle."""
        self._task = self.entry.async_create_background_task(
            self.hass,
            self._run(),
            name=f"pingwa inbox poller {self.entry.entry_id}",
        )

    async def async_stop(self) -> None:
        """Cancel the poll loop and wait for it to unwind."""
        if self._task is None:
            return
        self._task.cancel()
        with suppress(asyncio.CancelledError):
            await self._task
        self._task = None

    async def _run(self) -> None:
        """Poll forever, firing replies and advancing the cursor, until cancelled."""
        backoff = INBOX_INITIAL_BACKOFF
        while True:
            try:
                messages, cursor, retry_after = await self._poll_once()
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001 - loop must never die
                _LOGGER.debug(
                    "pingwa inbox poll failed, backing off %.0fs: %s",
                    backoff,
                    err,
                )
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, INBOX_MAX_BACKOFF)
                continue

            backoff = INBOX_INITIAL_BACKOFF
            for message in messages:
                # One odd item must not end the loop (and with it, replies).
                if isinstance(message, dict):
                    self._fire_reply(message)
            if cursor and cursor != self._cursor:
                self._cursor = cursor
                self._persist_cursor(cursor)
            if retry_after:
                # Server asked us to slow down (future per-tier throttling).
                # Dormant while the server sends no Retry-After.
                _LOGGER.debug(
                    "pingwa inbox: honoring Retry-After %ss", retry_after
                )
                await asyncio.sleep(retry_after)

    async def _poll_once(
        self,
    ) -> tuple[list[dict[str, Any]], str | None, int | None]:
        """Long-poll GET /v1/inbox once.

        Returns (messages, next cursor, retry_after). ``retry_after`` is a
        server-requested delay (seconds) before the next poll, or None. A 429
        that carries Retry-After is treated as throttling (not an error) so it
        does not trip the error backoff.
        """
        session = async_get_clientsession(self.hass)
        params: dict[str, Any] = {"wait": INBOX_WAIT}
        if self._cursor:
            params["since"] = self._cursor
        headers = pingwa_headers(self._api_key)
        async with session.get(
            f"{self._api_base}/v1/inbox",
            params=params,
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=INBOX_WAIT + INBOX_HTTP_MARGIN),
        ) as resp:
            retry_after = _parse_retry_after(resp.headers.get("Retry-After"))
            if resp.status == 429:
                if retry_after is None:
                    raise PingwaInboxError("GET /v1/inbox returned 429")
                return [], None, retry_after
            if resp.status != 200:
                raise PingwaInboxError(f"GET /v1/inbox returned {resp.status}")
            body = await resp.json()
        if not isinstance(body, dict):
            raise PingwaInboxError("GET /v1/inbox body was not an object")
        messages = body.get("messages")
        if not isinstance(messages, list):
            messages = []
        cursor = body.get("cursor")
        return messages, cursor, retry_after

    @callback
    def _fire_reply(self, message: dict[str, Any]) -> None:
        """Fire EVENT_REPLY for a single inbox message."""
        self.hass.bus.async_fire(EVENT_REPLY, _event_from_inbox(message))

    @callback
    def _persist_cursor(self, cursor: str) -> None:
        """Persist the advanced cursor onto the config entry."""
        self.hass.config_entries.async_update_entry(
            self.entry,
            data={**self.entry.data, CONF_CURSOR: cursor},
        )


class PingwaInboxError(Exception):
    """A recoverable error polling GET /v1/inbox (triggers a backoff retry)."""

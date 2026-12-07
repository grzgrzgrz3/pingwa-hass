"""The pingwa (WhatsApp) integration.

Registers an HA webhook that pingwa delivers replies to, verifies the HMAC
signature, and fires a `pingwa_reply` HA event. The same webhook receives action
deliveries (signed with each action's own secret) and fires `pingwa_action`.
Provides a `notify.pingwa` entity for outbound messages, a `pingwa.ask` service
for question / approval round-trips, and services for actions and guests.
"""

from __future__ import annotations

import hmac
import logging
from dataclasses import dataclass, field
from hashlib import sha256

import aiohttp
from aiohttp.web import Request, Response
from homeassistant.components import webhook
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .action_targets import async_release_action_targets, async_sync_action_targets
from .actions import (
    ClockSkew,
    PingwaActionListener,
    RecentRuns,
    async_handle_action_delivery,
    match_action_secret,
)
from .client import pingwa_headers
from .const import (
    CONF_API_BASE,
    CONF_API_KEY,
    CONF_LISTEN_ACTIONS,
    CONF_PINGWA_WEBHOOK_ID,
    CONF_TRANSPORT,
    CONF_WEBHOOK_ID,
    CONF_WEBHOOK_SECRET,
    DEFAULT_TRANSPORT,
    DOMAIN,
    EVENT_FIELDS,
    EVENT_REPLY,
    MAX_BODY_BYTES,
    SIGNATURE_HEADER,
    SIGNATURE_PREFIX,
    TRANSPORT_POLL,
)
from .coordinator import PingwaCoordinator
from .ids import is_valid_id, path_id
from .inbox import PingwaInboxPoller
from .monthly_limit import MonthlyLimit
from .services import async_register_services, async_remove_services

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.BUTTON,
    Platform.NOTIFY,
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
]


@dataclass(slots=True)
class PingwaRuntimeData:
    """Runtime data for a pingwa config entry."""

    api_base: str
    api_key: str
    coordinator: PingwaCoordinator
    # The repair issue raised when a send hits the monthly limit.
    monthly_limit: MonthlyLimit
    # Only set in poll transport; None for the webhook transport.
    poller: PingwaInboxPoller | None = None
    # Run ids already fired as pingwa_action (both delivery paths share it).
    recent_runs: RecentRuns = field(default_factory=RecentRuns)
    # GET /v1/actions/events loop; running only while the listen option is on.
    action_listener: PingwaActionListener | None = None
    # Says so when signed action deliveries are refused for HA's clock.
    clock: ClockSkew | None = None


type PingwaConfigEntry = ConfigEntry[PingwaRuntimeData]


async def async_setup_entry(hass: HomeAssistant, entry: PingwaConfigEntry) -> bool:
    """Set up pingwa from a config entry."""
    coordinator = PingwaCoordinator(hass, entry)
    # Deliberately NOT async_config_entry_first_refresh: status polling must
    # not block or fail setup if pingwa is unreachable. Entities simply show
    # unavailable until the first successful poll.
    await coordinator.async_refresh()

    entry.runtime_data = PingwaRuntimeData(
        api_base=entry.data[CONF_API_BASE],
        api_key=entry.data[CONF_API_KEY],
        coordinator=coordinator,
        monthly_limit=MonthlyLimit(entry, coordinator),
        clock=ClockSkew(entry.entry_id),
    )
    entry.async_on_unload(
        coordinator.async_add_listener(
            entry.runtime_data.monthly_limit.async_coordinator_updated
        )
    )

    transport = entry.data.get(CONF_TRANSPORT, DEFAULT_TRANSPORT)
    if transport == TRANSPORT_POLL:
        # LAN-only HA: no public webhook. Long-poll GET /v1/inbox instead.
        poller = PingwaInboxPoller(hass, entry)
        poller.start()
        entry.runtime_data.poller = poller
        _LOGGER.debug("Started pingwa inbox poller (poll transport)")
    else:
        _setup_webhook(hass, entry)

    entry.runtime_data.action_listener = PingwaActionListener(
        hass, entry, entry.runtime_data.recent_runs
    )
    _sync_action_listener(hass, entry)
    entry.async_on_unload(entry.add_update_listener(_async_entry_updated))
    # Push actions created here follow this HA's current delivery path (an
    # external URL change, a switch to polling); never blocks setup.
    entry.async_create_task(
        hass, async_sync_action_targets(hass, entry), "pingwa action targets"
    )

    async_register_services(hass)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    return True


@callback
def _sync_action_listener(hass: HomeAssistant, entry: PingwaConfigEntry) -> None:
    """Run the pull-actions listener exactly while the listen option is on."""
    listener = entry.runtime_data.action_listener
    if listener is None:
        return
    if entry.options.get(CONF_LISTEN_ACTIONS, False):
        listener.start()
    elif listener.running:
        entry.async_create_background_task(
            hass,
            listener.async_stop(),
            name="pingwa action listener stop",
        )


async def _async_entry_updated(hass: HomeAssistant, entry: PingwaConfigEntry) -> None:
    """Options (or data) changed: no reload, only the listener follows the option.

    Action secrets are read from the entry at each delivery, so a stored one is
    used at once; the inbox cursor updates on data land here too (idempotent).
    """
    _sync_action_listener(hass, entry)


def _setup_webhook(hass: HomeAssistant, entry: PingwaConfigEntry) -> None:
    """Register the inbound webhook for the webhook transport."""
    webhook_id: str = entry.data[CONF_WEBHOOK_ID]
    secret: str = entry.data[CONF_WEBHOOK_SECRET]

    async def handle_webhook(
        hass: HomeAssistant, webhook_id: str, request: Request
    ) -> Response:
        """Handle an inbound pingwa delivery."""
        # Pre-auth DoS guard: reject before reading the body. pingwa always
        # sends Content-Length, so a missing header is rejected too.
        if (
            request.content_length is None
            or request.content_length > MAX_BODY_BYTES
        ):
            _LOGGER.warning(
                "pingwa webhook: missing or oversize body (Content-Length=%s)",
                request.content_length,
            )
            return Response(status=413)

        raw_body = await request.read()

        signature = request.headers.get(SIGNATURE_HEADER, "")
        expected = SIGNATURE_PREFIX + hmac.new(
            secret.encode("utf-8"), raw_body, sha256
        ).hexdigest()

        if not signature or not hmac.compare_digest(signature, expected):
            # Not the reply subscription: an action delivery is signed with that
            # action's own secret. Unverified by every known secret: 401.
            action_id = match_action_secret(entry, raw_body, signature)
            if action_id is not None:
                return async_handle_action_delivery(
                    hass,
                    entry.runtime_data.recent_runs,
                    action_id,
                    raw_body,
                    entry.runtime_data.clock,
                )
            _LOGGER.warning("pingwa webhook: bad or missing signature; rejecting")
            return Response(status=401)

        try:
            payload = await request.json()
        except ValueError:
            _LOGGER.warning("pingwa webhook: body was not valid JSON")
            return Response(status=400)

        if not isinstance(payload, dict):
            _LOGGER.warning("pingwa webhook: JSON body was not an object")
            return Response(status=400)

        event_data = {field: payload.get(field) for field in EVENT_FIELDS}
        hass.bus.async_fire(EVENT_REPLY, event_data)

        # Return 200 quickly so pingwa does not retry.
        return Response(status=200)

    webhook.async_register(
        hass,
        DOMAIN,
        "pingwa (WhatsApp)",
        webhook_id,
        handle_webhook,
        # cloud_push: deliveries come from pingwa's servers, never the LAN.
        local_only=False,
        allowed_methods=["POST"],
    )
    _LOGGER.debug("Registered pingwa webhook %s", webhook_id)


async def async_unload_entry(hass: HomeAssistant, entry: PingwaConfigEntry) -> bool:
    """Unload a config entry: tear down the active transport."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    async_remove_services(hass)

    monthly_limit = getattr(entry.runtime_data, "monthly_limit", None)
    if monthly_limit is not None:
        monthly_limit.clear(hass)

    listener = getattr(entry.runtime_data, "action_listener", None)
    if listener is not None:
        await listener.async_stop()

    poller = getattr(entry.runtime_data, "poller", None)
    if poller is not None:
        # Poll transport: cancel the loop. No remote subscription to delete.
        await poller.async_stop()
        return unload_ok

    # Webhook transport: unregister the HA webhook and delete it on pingwa.
    webhook.async_unregister(hass, entry.data[CONF_WEBHOOK_ID])

    api_base: str = entry.data[CONF_API_BASE]
    api_key: str = entry.data[CONF_API_KEY]
    pingwa_webhook_id = entry.data.get(CONF_PINGWA_WEBHOOK_ID)
    if not is_valid_id(pingwa_webhook_id):
        # It goes into the DELETE path: never let it reach another route.
        _LOGGER.warning("pingwa webhook id is malformed; remote delete skipped")
        return unload_ok

    # Best-effort remote cleanup: ignore network errors and hangs.
    session = async_get_clientsession(hass)
    url = f"{api_base}/v1/webhooks/{path_id(pingwa_webhook_id)}"
    headers = pingwa_headers(api_key)
    try:
        async with session.delete(
            url, headers=headers, timeout=aiohttp.ClientTimeout(total=10)
        ) as resp:
            if resp.status not in (200, 404):
                _LOGGER.debug(
                    "pingwa webhook delete returned status %s", resp.status
                )
    except (TimeoutError, aiohttp.ClientError) as err:
        _LOGGER.debug("pingwa webhook delete failed (ignored): %s", err)

    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: PingwaConfigEntry) -> None:
    """Entry deleted: its push actions would answer "done" into a dead webhook.

    HA answers 200 for an unregistered webhook, so each push action this
    integration created is made pull-only on pingwa (undoable, best effort).
    """
    await async_release_action_targets(hass, entry)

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
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.network import NoURLAvailableError
from homeassistant.helpers.typing import ConfigType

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
    CONF_WEBHOOK_URL,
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
from .services import async_register_services

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

# hass.data key: entry ids whose pingwa webhook was registered again this run.
_RESTORED_KEY = f"{DOMAIN}_restored_webhooks"

# entry.data keys the running setup is built from. A change to one of them
# (new key, other transport, new webhook) reloads the entry; the inbox cursor
# and the options do not.
_CONNECTION_KEYS = (
    CONF_API_BASE,
    CONF_API_KEY,
    CONF_TRANSPORT,
    CONF_WEBHOOK_ID,
    CONF_WEBHOOK_SECRET,
    CONF_PINGWA_WEBHOOK_ID,
    CONF_WEBHOOK_URL,
)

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
    # The _CONNECTION_KEYS values this setup runs with.
    connection: dict[str, object] = field(default_factory=dict)


type PingwaConfigEntry = ConfigEntry[PingwaRuntimeData]


def _connection(entry: ConfigEntry) -> dict[str, object]:
    return {key: entry.data.get(key) for key in _CONNECTION_KEYS}


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the services once; they answer "not set up" without an entry."""
    async_register_services(hass)
    return True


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
        connection=_connection(entry),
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

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    if transport != TRANSPORT_POLL:
        # Last: a repaired subscription updates the entry, and the update
        # listener (added above) must be there to reload it.
        entry.async_create_background_task(
            hass,
            _async_restore_pingwa_webhook(hass, entry),
            "pingwa webhook check",
        )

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
    """Entry changed: reload for a new connection, else follow the options.

    Reauth and reconfigure change the key, the transport or the webhook: the
    entry reloads to use them. Options and the inbox cursor need no reload:
    action secrets are read at each delivery, and only the listener follows
    the listen option.
    """
    if _connection(entry) != entry.runtime_data.connection:
        hass.config_entries.async_schedule_reload(entry.entry_id)
        return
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

        # Bytes: compare_digest refuses a str with non-ASCII characters, and
        # aiohttp keeps undecodable header bytes as surrogates.
        if not signature or not hmac.compare_digest(
            signature.encode(errors="surrogateescape"), expected.encode()
        ):
            # Not the reply subscription: an action delivery is signed with that
            # action's own secret. Unverified by every known secret: 401.
            action_id = match_action_secret(entry, raw_body, signature)
            if action_id is not None:
                return async_handle_action_delivery(
                    hass,
                    entry,
                    entry.runtime_data.recent_runs,
                    action_id,
                    raw_body,
                    entry.runtime_data.clock,
                )
            # Debug: anyone who knows the webhook URL can send these.
            _LOGGER.debug("pingwa webhook: bad or missing signature; rejecting")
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


async def _async_restore_pingwa_webhook(
    hass: HomeAssistant, entry: PingwaConfigEntry
) -> None:
    """Register the reply webhook on pingwa again when pingwa no longer has it.

    pingwa-hass 0.7.1 and older deleted it at every reload (reauth, reconfigure,
    the Reload button) while the entry kept its id, so replies stopped with no
    error. Best effort: any failure leaves things as they are.
    """
    pingwa_webhook_id = entry.data.get(CONF_PINGWA_WEBHOOK_ID)
    if not is_valid_id(pingwa_webhook_id):
        # Poll transport, or an edited entry: nothing to compare with.
        return
    restored: set[str] = hass.data.setdefault(_RESTORED_KEY, set())
    if entry.entry_id in restored:
        # Once per run: the reload after a repair must not repair again.
        return
    url = entry.data.get(CONF_WEBHOOK_URL)
    if not url:
        try:
            url = webhook.async_generate_url(
                hass, entry.data[CONF_WEBHOOK_ID], allow_internal=False
            )
        except NoURLAvailableError:
            return

    session = async_get_clientsession(hass)
    api_base: str = entry.data[CONF_API_BASE]
    headers = pingwa_headers(entry.data[CONF_API_KEY])
    timeout = aiohttp.ClientTimeout(total=15)
    try:
        async with session.get(
            f"{api_base}/v1/webhooks", headers=headers, timeout=timeout
        ) as resp:
            if resp.status != 200:
                # 403: a key without the inbox scope cannot list them.
                _LOGGER.debug("pingwa webhook check: status %s", resp.status)
                return
            body = await resp.json(content_type=None)
        listed = body.get("webhooks") if isinstance(body, dict) else None
        if not isinstance(listed, list):
            return
        if any(
            isinstance(item, dict) and item.get("id") == pingwa_webhook_id
            for item in listed
        ):
            return

        async with session.post(
            f"{api_base}/v1/webhooks",
            headers=headers,
            json={"url": url},
            timeout=timeout,
        ) as resp:
            created = await resp.json(content_type=None) if resp.status == 201 else None
            status = resp.status
    except (TimeoutError, aiohttp.ClientError, ValueError) as err:
        _LOGGER.debug("pingwa webhook check failed: %s", type(err).__name__)
        return

    new_id = created.get("id") if isinstance(created, dict) else None
    secret = created.get("secret") if isinstance(created, dict) else None
    if not is_valid_id(new_id) or not secret:
        _LOGGER.warning(
            "pingwa no longer has this Home Assistant's reply webhook, and "
            "registering it again failed (status %s). Replies do not arrive: "
            "use Reconfigure → Use a public webhook, or switch to polling",
            status,
        )
        return
    restored.add(entry.entry_id)
    _LOGGER.warning(
        "pingwa no longer had this Home Assistant's reply webhook (an older "
        "pingwa-hass removed it at a reload); registered it again"
    )
    # A new webhook id and secret: the update listener reloads the entry.
    hass.config_entries.async_update_entry(
        entry,
        data={
            **entry.data,
            CONF_PINGWA_WEBHOOK_ID: new_id,
            CONF_WEBHOOK_SECRET: secret,
            CONF_WEBHOOK_URL: url,
        },
    )


async def async_unload_entry(hass: HomeAssistant, entry: PingwaConfigEntry) -> bool:
    """Unload a config entry: stop the local transport.

    Nothing changes on pingwa: a reload (reauth, reconfigure, the Reload
    button) sets the entry up again with the same webhook subscription.
    async_remove_entry deletes it when the entry itself is deleted.
    """
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    monthly_limit = getattr(entry.runtime_data, "monthly_limit", None)
    if monthly_limit is not None:
        monthly_limit.clear(hass)

    listener = getattr(entry.runtime_data, "action_listener", None)
    if listener is not None:
        await listener.async_stop()

    poller = getattr(entry.runtime_data, "poller", None)
    if poller is not None:
        await poller.async_stop()
    else:
        webhook.async_unregister(hass, entry.data[CONF_WEBHOOK_ID])

    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: PingwaConfigEntry) -> None:
    """Entry deleted: stop pingwa from delivering to this Home Assistant.

    Deletes the reply webhook subscription, and makes each push action this
    integration created pull-only (HA answers 200 for an unregistered webhook,
    so they would answer "done" into a dead webhook). Both are best effort.
    """
    await _async_delete_pingwa_webhook(hass, entry)
    await async_release_action_targets(hass, entry)


async def _async_delete_pingwa_webhook(
    hass: HomeAssistant, entry: PingwaConfigEntry
) -> None:
    """Best-effort DELETE of the entry's pingwa webhook subscription."""
    pingwa_webhook_id = entry.data.get(CONF_PINGWA_WEBHOOK_ID)
    if pingwa_webhook_id is None:
        # Poll transport: there is no subscription.
        return
    if not is_valid_id(pingwa_webhook_id):
        # It goes into the DELETE path: never let it reach another route.
        _LOGGER.warning("pingwa webhook id is malformed; remote delete skipped")
        return

    session = async_get_clientsession(hass)
    url = f"{entry.data[CONF_API_BASE]}/v1/webhooks/{path_id(pingwa_webhook_id)}"
    try:
        async with session.delete(
            url,
            headers=pingwa_headers(entry.data[CONF_API_KEY]),
            timeout=aiohttp.ClientTimeout(total=10),
        ) as resp:
            if resp.status not in (200, 204, 404):
                _LOGGER.debug("pingwa webhook delete returned status %s", resp.status)
    except (TimeoutError, aiohttp.ClientError) as err:
        _LOGGER.debug("pingwa webhook delete failed (ignored): %s", type(err).__name__)

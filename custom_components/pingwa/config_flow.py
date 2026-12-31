"""Config flow for the pingwa integration.

New users onboard code-first: the flow registers a pending account with pingwa
(no phone number needed), the user confirms via a WhatsApp deep link, and the
flow polls until pingwa reports the account verified — capturing the WhatsApp
number that verified. The user confirms that (masked) number, and the flow
claims a fresh API key. A paste-key path remains as a fallback for users who
already have a key.

Either path ends in a shared webhook-setup step that registers HA's inbound
webhook URL with pingwa (asking the user for a public HTTPS URL when HA has no
externally reachable one of its own).
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
from collections.abc import Coroutine, Mapping
from typing import Any
from urllib.parse import urlsplit

import aiohttp
import voluptuous as vol
from homeassistant.components import webhook
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigEntryState,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_entry_oauth2_flow
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.http import current_request
from homeassistant.helpers.network import NoURLAvailableError
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntityFilterSelectorConfig,
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.util import dt as dt_util

from .action_services import (
    DAYS_MAX,
    LABEL_MAX,
    MENU_ROWS,
    NAME_MAX,
    REPLY_MAX,
    async_create_action,
    async_create_guest,
    async_list_actions,
)
from .api_errors import PingwaRefusal, response_error_message
from .client import pingwa_headers
from .const import (
    AUTHORIZE_URL,
    CONF_ACTIONS,
    CONF_API_BASE,
    CONF_API_KEY,
    CONF_CURSOR,
    CONF_LISTEN_ACTIONS,
    CONF_NOTIFY_TO,
    CONF_PINGWA_WEBHOOK_ID,
    CONF_TRANSPORT,
    CONF_WEBHOOK_ID,
    CONF_WEBHOOK_SECRET,
    CONF_WEBHOOK_URL,
    DEFAULT_API_BASE,
    DEFAULT_KEY_NAME,
    DOMAIN,
    LEGACY_UNIQUE_ID,
    OAUTH_CLIENT_ID,
    POLL_INTERVAL,
    TOKEN_URL,
    TRANSPORT_POLL,
    TRANSPORT_WEBHOOK,
    VERIFY_TIMEOUT,
)
from .ids import account_id, is_valid_id, path_id
from .monthly_limit import setup_text
from .send import parse_to_text, to_text

_LOGGER = logging.getLogger(__name__)

STEP_CONFIRM_SCHEMA = vol.Schema({})
STEP_APIKEY_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_API_KEY): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        )
    }
)
STEP_WEBHOOK_URL_SCHEMA = vol.Schema({vol.Required("base_url"): str})

# Every pingwa call from the flow: a stalled server must not hang the form for
# aiohttp's default 5 minutes.
_HTTP_TIMEOUT = aiohttp.ClientTimeout(total=15)

class _PingwaPkceImplementation(
    config_entry_oauth2_flow.LocalOAuth2ImplementationWithPkce
):
    """PKCE implementation that redirects straight back to this Home Assistant
    instance rather than routing the authorization code through the
    ``my.home-assistant.io`` relay.

    pingwa accepts any public-HTTPS redirect URI, so the relay is unnecessary
    when Home Assistant is reachable at a public HTTPS URL — and keeping the
    OAuth code on the user's own domain suits a self-hosted, privacy-first
    setup (no third party ever sees it). When the frontend is only reachable at
    a private/LAN address — which pingwa would reject — fall back to Home
    Assistant's default, which uses the relay so onboarding still works.
    """

    @property
    def redirect_uri(self) -> str:
        """Prefer this instance's own callback URL when it is public HTTPS."""
        if (req := current_request.get()) is not None:
            base = req.headers.get(config_entry_oauth2_flow.HEADER_FRONTEND_BASE)
            if base and _is_public_https(base):
                return f"{base}{config_entry_oauth2_flow.AUTH_CALLBACK_PATH}"
        return config_entry_oauth2_flow.async_get_redirect_uri(self.hass)


class PingwaConfigFlow(
    config_entry_oauth2_flow.AbstractOAuth2FlowHandler, domain=DOMAIN
):
    """Handle the pingwa config flow."""

    DOMAIN = DOMAIN
    VERSION = 1

    @property
    def logger(self) -> logging.Logger:
        """Return the logger for the OAuth base handler."""
        return _LOGGER

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Options: action secrets and the pull-actions listener."""
        return PingwaOptionsFlow()

    def __init__(self) -> None:
        """Initialise per-flow state."""
        super().__init__()
        self._api_base = DEFAULT_API_BASE
        self._api_key: str | None = None
        # Registration-by-phone state.
        self._reg_id: str | None = None
        self._claim_token: str | None = None
        self._wa_link: str | None = None
        self._verify_code: str | None = None
        self._qr_svg: str | None = None
        self._qr_png: str | None = None
        # Masked WhatsApp number captured from the verify poll.
        self._verified_phone: str | None = None
        # Verify polling task + its outcome.
        self._verify_task: asyncio.Task[str] | None = None
        self._verify_error: str | None = None
        # HA webhook id minted at finish (reused if the entry later switches
        # to the webhook transport).
        self._webhook_id: str | None = None
        # Full public URL registered with pingwa, stored in entry.data.
        self._webhook_url: str | None = None
        # GET /v1/me body for the new key, once a step fetched it: it names the
        # account and fills the last screen.
        self._me: dict[str, Any] | None = None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Offer the two onboarding paths: register by phone or paste a key."""
        # manifest single_config_entry keeps it to one entry; finish swaps in
        # the pingwa account id once a key is known.
        await self.async_set_unique_id(LEGACY_UNIQUE_ID)
        self._abort_if_unique_id_configured()

        return self.async_show_menu(
            step_id="user",
            menu_options=["oauth", "register", "apikey"],
        )

    async def async_step_oauth(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Enter the OAuth2 browser flow (pingwa consent + Google + number picker).

        The public PKCE implementation is built here, per flow, rather than
        registered once at component setup: Home Assistant does not run the
        integration's ``async_setup`` before the first config flow (it only
        imports the ``config_flow`` platform), so a setup-time registration is
        absent on a fresh install and the flow would abort ``missing_configuration``.
        A per-flow instance is also correct for PKCE — it mints a fresh
        ``code_verifier`` for each authorization instead of reusing one for the
        lifetime of the process.
        """
        self.flow_impl = _PingwaPkceImplementation(
            self.hass,
            DOMAIN,
            OAUTH_CLIENT_ID,
            client_secret="",  # public client: no secret is sent
            authorize_url=AUTHORIZE_URL,
            token_url=TOKEN_URL,
        )
        return await self.async_step_auth()

    async def async_oauth_create_entry(self, data: dict[str, Any]) -> ConfigFlowResult:
        """Called by the OAuth base handler after a successful token exchange.

        The access token IS the pingwa API key. Store it and continue to the
        shared transport-setup step, exactly like the register/apikey paths.
        """
        api_key = data["token"].get("access_token")
        if not api_key:
            return self.async_abort(reason="oauth_error")
        if self.source == SOURCE_REAUTH:
            # Signing in again only replaces the rejected key; the transport
            # and webhook set up for the entry stay as they are.
            entry = self._get_reauth_entry()
            session = async_get_clientsession(self.hass)
            try:
                me = await _validate_api_key(
                    session, entry.data[CONF_API_BASE], api_key
                )
            except InvalidAuth:
                return self.async_abort(reason="oauth_unauthorized")
            except CannotConnect:
                return self.async_abort(reason="cannot_connect")
            return await self._replace_key(entry, api_key, me)
        self._api_key = api_key
        self._api_base = DEFAULT_API_BASE
        return await self.async_step_finish()

    async def async_step_register(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Create a pending registration (no phone) and enter the verify loop.

        The register menu choice takes no input: pingwa captures the user's
        WhatsApp number from their verification message, so this step just
        creates the registration and shows the verify progress. Failure to
        create it has no form to re-show, so we abort with a clear reason.
        """
        session = async_get_clientsession(self.hass)
        try:
            reg = await _create_registration(session, self._api_base)
        except RateLimited:
            return self.async_abort(reason="rate_limited")
        except CannotConnect:
            return self.async_abort(reason="cannot_connect")

        self._reg_id = reg.get("id")
        self._claim_token = reg.get("claim_token")
        self._wa_link = reg.get("wa_link")
        self._verify_code = reg.get("verify_code")
        self._qr_svg = reg.get("qr_svg")
        self._qr_png = reg.get("qr_png")
        if not is_valid_id(self._reg_id) or not self._claim_token:
            _LOGGER.error(
                "pingwa registration response missing id/claim_token: %s",
                list(reg),
            )
            return self.async_abort(reason="cannot_connect")

        # Reset any prior verify/confirm state before entering the loop.
        self._verified_phone = None
        self._verify_task = None
        self._verify_error = None
        return await self.async_step_verify()

    async def async_step_verify(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Poll pingwa until the account is verified, then show confirm."""
        if self._verify_task is None:
            self._verify_task = self.hass.async_create_task(
                self._poll_until_verified(), eager_start=False
            )

        if not self._verify_task.done():
            # Every placeholder the text uses, always: a missing one shows
            # "Translation Error" in the form.
            placeholders: dict[str, str] = {
                "wa_link": self._wa_link or "",
                "verify_code": self._verify_code or "",
            }
            if self._qr_svg:
                placeholders["qr_svg"] = self._qr_svg
            # Inline PNG data-URI renders directly in the config-flow markdown;
            # fall back to the svg link when the backend didn't supply it.
            placeholders["qr_png"] = self._qr_png or self._qr_svg or ""
            return self.async_show_progress(
                step_id="verify",
                progress_action="verifying",
                progress_task=self._verify_task,
                description_placeholders=placeholders,
            )

        task = self._verify_task
        self._verify_task = None
        try:
            self._verified_phone = task.result()
        except _VerifyFailed as err:
            self._verify_error = err.reason
            return self.async_show_progress_done(next_step_id="verify_failed")
        except Exception:
            _LOGGER.exception("pingwa verify failed")
            self._verify_error = "cannot_connect"
            return self.async_show_progress_done(next_step_id="verify_failed")

        return self.async_show_progress_done(next_step_id="confirm")

    async def async_step_verify_failed(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Abort a failed verification: register takes no input to re-show."""
        reason = self._verify_error or "registration_expired"
        return self.async_abort(reason=reason)

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm the verified WhatsApp number, then claim the API key.

        The form is a bare Submit button (empty schema). The user cancels the
        flow via HA's built-in cancel if the shown number is not theirs.
        """
        if user_input is not None:
            assert self._reg_id is not None
            assert self._claim_token is not None
            session = async_get_clientsession(self.hass)
            try:
                self._api_key = await _claim_registration(
                    session, self._api_base, self._reg_id, self._claim_token
                )
            except _VerifyFailed:
                # 410/409 race or expiry: start a fresh registration so the
                # user gets a new code and confirmation loop.
                return await self.async_step_register()
            except CannotConnect:
                return self.async_abort(reason="cannot_connect")
            return await self.async_step_finish()

        return self.async_show_form(
            step_id="confirm",
            data_schema=STEP_CONFIRM_SCHEMA,
            description_placeholders={"phone": self._verified_phone or ""},
        )

    async def _poll_until_verified(self) -> str:
        """Poll the registration until verified; return the masked phone.

        Raises ``_VerifyFailed`` on expiry/timeout, and ``CannotConnect`` on
        unrecoverable network errors.
        """
        assert self._reg_id is not None
        assert self._claim_token is not None
        session = async_get_clientsession(self.hass)
        loop = self.hass.loop
        deadline = loop.time() + VERIFY_TIMEOUT

        while True:
            status, phone = await _poll_registration(
                session, self._api_base, self._reg_id, self._claim_token
            )
            if status == "expired":
                raise _VerifyFailed("registration_expired")
            if status in ("verified", "claimed"):
                return phone or ""
            if loop.time() >= deadline:
                raise _VerifyFailed("registration_expired")
            await asyncio.sleep(POLL_INTERVAL)

    async def async_step_apikey(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Fallback: validate a pasted API key."""
        errors: dict[str, str] = {}

        if user_input is not None:
            api_key = user_input[CONF_API_KEY].strip()
            session = async_get_clientsession(self.hass)
            try:
                self._me = await _validate_api_key(session, self._api_base, api_key)
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            except CannotConnect:
                errors["base"] = "cannot_connect"
            else:
                self._api_key = api_key
                return await self.async_step_finish()

        return self.async_show_form(
            step_id="apikey",
            data_schema=STEP_APIKEY_SCHEMA,
            errors=errors,
        )

    async def async_step_finish(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick a transport and create the entry.

        A public HTTPS URL gets the lower-latency webhook transport. Anything
        else (LAN-only HA, or an auto-derived URL pingwa refuses) falls back to
        the poll transport, which works everywhere without a public URL — so
        onboarding never blocks on the user finding one.
        """
        assert self._api_key is not None
        await self._set_account_unique_id()
        self._webhook_id = webhook.async_generate_id()

        try:
            url = webhook.async_generate_url(
                self.hass, self._webhook_id, allow_internal=False
            )
        except NoURLAvailableError:
            url = None

        if url is None or not _is_public_https(url):
            return self._create_poll_entry()

        session = async_get_clientsession(self.hass)
        try:
            registration = await _register_webhook(
                session, self._api_base, self._api_key, url
            )
        except WebhookRejected:
            # Auto-derived URL was refused: polling works without a public URL.
            return self._create_poll_entry()
        except CannotConnect:
            return self.async_abort(reason="cannot_connect")

        self._webhook_url = url
        return self._create_entry_from_webhook(registration)

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """pingwa rejected the stored API key: offer a new key or a new sign-in.

        Users who onboarded by sign-in or by registration never saw a key, so
        the menu also offers the OAuth sign-in, which mints a fresh one.
        """
        return self.async_show_menu(
            step_id="reauth",
            menu_options=["reauth_confirm", "oauth"],
        )

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a new API key, validate it, then update the entry."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            api_key = user_input[CONF_API_KEY].strip()
            session = async_get_clientsession(self.hass)
            try:
                me = await _validate_api_key(
                    session, entry.data[CONF_API_BASE], api_key
                )
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            except CannotConnect:
                errors["base"] = "cannot_connect"
            else:
                return await self._replace_key(entry, api_key, me)

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=STEP_APIKEY_SCHEMA,
            errors=errors,
            description_placeholders={
                "current_key": _mask_key(entry.data.get(CONF_API_KEY))
            },
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Reconfigure entry point: change transport or the API key."""
        return self.async_show_menu(
            step_id="reconfigure",
            menu_options=[
                "reconfigure_webhook",
                "reconfigure_poll",
                "reconfigure_key",
            ],
        )

    async def async_step_reconfigure_webhook(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the public webhook URL: register a new subscription."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        reason: str | None = None

        if user_input is not None:
            base_url = user_input["base_url"].strip().rstrip("/")
            url = base_url + webhook.async_generate_path(
                entry.data[CONF_WEBHOOK_ID]
            )
            session = async_get_clientsession(self.hass)
            try:
                registration = await _register_webhook(
                    session,
                    entry.data[CONF_API_BASE],
                    entry.data[CONF_API_KEY],
                    url,
                )
            except WebhookRejected as err:
                errors["base"] = "webhook_rejected"
                reason = err.message or "no reason given."
            except CannotConnect:
                errors["base"] = "cannot_connect"
            else:
                pingwa_webhook_id = registration.get("id")
                secret = registration.get("secret")
                if not is_valid_id(pingwa_webhook_id) or not secret:
                    _LOGGER.error(
                        "pingwa webhook registration response missing "
                        "id/secret: %s",
                        list(registration),
                    )
                    return self.async_abort(reason="cannot_connect")

                # Best-effort delete of the OLD subscription (only if the entry
                # already had one — a poll entry switching to webhook has none).
                old_pingwa_webhook_id = entry.data.get(CONF_PINGWA_WEBHOOK_ID)
                if old_pingwa_webhook_id:
                    await self._delete_pingwa_webhook(
                        entry.data[CONF_API_BASE],
                        entry.data[CONF_API_KEY],
                        old_pingwa_webhook_id,
                    )

                data = {
                    **entry.data,
                    CONF_TRANSPORT: TRANSPORT_WEBHOOK,
                    CONF_PINGWA_WEBHOOK_ID: pingwa_webhook_id,
                    CONF_WEBHOOK_SECRET: secret,
                    CONF_WEBHOOK_URL: url,
                }
                # Leaving poll mode: the inbox cursor no longer applies.
                data.pop(CONF_CURSOR, None)
                return self._update_entry_and_abort(entry, data=data)

        current_url = entry.data.get(CONF_WEBHOOK_URL) or "not set"
        # Every placeholder the texts use, always: a missing one shows
        # "Translation Error" in the form.
        description_placeholders = {
            "current_url": current_url,
            "reason": reason or "",
        }

        return self.async_show_form(
            step_id="reconfigure_webhook",
            data_schema=STEP_WEBHOOK_URL_SCHEMA,
            errors=errors,
            description_placeholders=description_placeholders,
        )

    async def async_step_reconfigure_poll(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Switch the entry to the poll transport (works without a public URL)."""
        entry = self._get_reconfigure_entry()

        if user_input is not None:
            # Best-effort delete of any existing remote webhook subscription.
            old_pingwa_webhook_id = entry.data.get(CONF_PINGWA_WEBHOOK_ID)
            if old_pingwa_webhook_id:
                await self._delete_pingwa_webhook(
                    entry.data[CONF_API_BASE],
                    entry.data[CONF_API_KEY],
                    old_pingwa_webhook_id,
                )

            data = {**entry.data, CONF_TRANSPORT: TRANSPORT_POLL}
            # Drop webhook artefacts; start the cursor at "now" so old replies
            # are not replayed.
            for key in (
                CONF_PINGWA_WEBHOOK_ID,
                CONF_WEBHOOK_SECRET,
                CONF_WEBHOOK_URL,
            ):
                data.pop(key, None)
            data[CONF_CURSOR] = dt_util.utcnow().isoformat()
            return self._update_entry_and_abort(entry, data=data)

        current = entry.data.get(CONF_TRANSPORT, TRANSPORT_WEBHOOK)
        return self.async_show_form(
            step_id="reconfigure_poll",
            data_schema=vol.Schema({}),
            description_placeholders={"current": current},
        )

    async def async_step_reconfigure_key(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the API key: validate it, then update the entry."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            api_key = user_input[CONF_API_KEY].strip()
            session = async_get_clientsession(self.hass)
            try:
                me = await _validate_api_key(
                    session, entry.data[CONF_API_BASE], api_key
                )
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            except CannotConnect:
                errors["base"] = "cannot_connect"
            else:
                return await self._replace_key(entry, api_key, me)

        return self.async_show_form(
            step_id="reconfigure_key",
            data_schema=STEP_APIKEY_SCHEMA,
            errors=errors,
            description_placeholders={
                "current_key": _mask_key(entry.data.get(CONF_API_KEY))
            },
        )

    async def _set_account_unique_id(self) -> None:
        """Make the new entry's unique_id the pingwa account id of its key.

        Best effort: when pingwa cannot be reached, or is a server without
        account_id, the entry keeps LEGACY_UNIQUE_ID and the coordinator sets
        the account id at its first successful poll.
        """
        assert self._api_key is not None
        me = self._me
        if me is None:
            session = async_get_clientsession(self.hass)
            try:
                me = await _validate_api_key(session, self._api_base, self._api_key)
            except (InvalidAuth, CannotConnect):
                return
            self._me = me
        if (new_id := account_id(me)) is not None:
            await self.async_set_unique_id(new_id, raise_on_progress=False)
            self._abort_if_unique_id_configured()

    async def _replace_key(
        self, entry: ConfigEntry, api_key: str, me: dict[str, Any]
    ) -> ConfigFlowResult:
        """Store a new API key, but only for the pingwa account of the entry.

        An entry made before pingwa returned account_id has no account to
        compare with: it takes the account id of the new key.
        """
        new_id = account_id(me)
        if new_id is not None and entry.unique_id != LEGACY_UNIQUE_ID:
            await self.async_set_unique_id(new_id)
            self._abort_if_unique_id_mismatch(reason="wrong_account")
        return self._update_entry_and_abort(
            entry,
            unique_id=new_id or entry.unique_id,
            data={**entry.data, CONF_API_KEY: api_key},
        )

    def _update_entry_and_abort(
        self, entry: ConfigEntry, **changes: Any
    ) -> ConfigFlowResult:
        """Update the entry and finish the flow; the entry reloads if it must.

        A loaded entry reloads from its update listener when the key, the
        transport or the webhook changed. An entry that is not loaded (its
        setup failed, for example on the rejected key) has no listener, so it
        is reloaded here. A reauth that keeps the key refreshes the status.
        """
        # Not self.async_update_and_abort: ConfigFlow lacks it in HA 2025.6.
        self.hass.config_entries.async_update_entry(entry, **changes)
        if entry.state is not ConfigEntryState.LOADED:
            self.hass.config_entries.async_schedule_reload(entry.entry_id)
        elif (
            self.source == SOURCE_REAUTH
            and entry.runtime_data.api_key == entry.data[CONF_API_KEY]
        ):
            # The same key works again (a passing 401): no reload follows, and
            # the coordinator stopped polling at the 401. Wake it up.
            self.hass.async_create_task(
                entry.runtime_data.coordinator.async_request_refresh()
            )
        reason = (
            "reconfigure_successful"
            if self.source == SOURCE_RECONFIGURE
            else "reauth_successful"
        )
        return self.async_abort(reason=reason)

    async def _delete_pingwa_webhook(
        self, api_base: str, api_key: str, pingwa_webhook_id: str
    ) -> None:
        """Best-effort DELETE of a pingwa webhook subscription (ignore errors)."""
        if not is_valid_id(pingwa_webhook_id):
            _LOGGER.warning("pingwa webhook id is malformed; remote delete skipped")
            return
        session = async_get_clientsession(self.hass)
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

    def _create_entry_from_webhook(
        self, registration: dict[str, Any]
    ) -> ConfigFlowResult:
        """Create the config entry from a successful webhook registration."""
        assert self._api_key is not None
        assert self._webhook_id is not None
        pingwa_webhook_id = registration.get("id")
        secret = registration.get("secret")
        if not is_valid_id(pingwa_webhook_id) or not secret:
            _LOGGER.error(
                "pingwa webhook registration response missing id/secret: %s",
                list(registration),
            )
            return self.async_abort(reason="cannot_connect")

        return self._create_entry(
            {
                CONF_API_KEY: self._api_key,
                CONF_API_BASE: self._api_base,
                CONF_TRANSPORT: TRANSPORT_WEBHOOK,
                CONF_WEBHOOK_ID: self._webhook_id,
                CONF_PINGWA_WEBHOOK_ID: pingwa_webhook_id,
                CONF_WEBHOOK_SECRET: secret,
                CONF_WEBHOOK_URL: self._webhook_url,
            }
        )

    def _create_poll_entry(self) -> ConfigFlowResult:
        """Create a poll-transport entry (no public URL required).

        The cursor starts at "now" so the first poll does not replay history.
        A HA webhook id is still generated so a later switch to the webhook
        transport can reuse a stable path.
        """
        assert self._api_key is not None
        return self._create_entry(
            {
                CONF_API_KEY: self._api_key,
                CONF_API_BASE: self._api_base,
                CONF_TRANSPORT: TRANSPORT_POLL,
                CONF_WEBHOOK_ID: self._webhook_id or webhook.async_generate_id(),
                CONF_CURSOR: dt_util.utcnow().isoformat(),
            }
        )

    def _create_entry(self, data: dict[str, Any]) -> ConfigFlowResult:
        """Create the entry; its description is the last screen of the setup.

        The plan and the offers go there and not into a step of their own: a
        dialog closed on a step before this one would lose the claimed key and
        leave the webhook registered at pingwa.
        """
        description, placeholders = setup_text(self._me)
        return self.async_create_entry(
            title="pingwa (WhatsApp)",
            data=data,
            description=description,
            description_placeholders=placeholders,
        )


ACTION_SECRET_PREFIX = "whsec_"


# How long a guest's access lasts unless the user changes it.
GUEST_DAYS = 7

# Form errors for the exceptions the calls raise (exceptions.<key>); any other
# one is shown as "refused" with pingwa's own message.
_FORM_ERRORS = {
    "cannot_connect": "cannot_connect",
    "guests_unavailable": "guests_unavailable",
    "invalid_auth": "invalid_auth",
    "missing_scope": "missing_scope",
    # 402 on these routes is a plan limit, never the monthly messages.
    "monthly_limit": "plan_limit",
    "no_external_url": "no_external_url",
    "rate_limited": "too_many_requests",
}


def _form_error(err: HomeAssistantError) -> tuple[str, dict[str, str]]:
    """The form's error key for a failed call, and its placeholders."""
    message = (err.translation_placeholders or {}).get("message") or ""
    if isinstance(err, PingwaRefusal):
        message = err.message
        if err.code == "label_taken":
            return "name_taken", {"message": message}
        # A private host has its own code; plain http fails the request model.
        if err.code == "invalid_target_url" or (
            err.status == 422 and "target_url" in message
        ):
            return "url_refused", {"message": message}
    if (key := _FORM_ERRORS.get(err.translation_key or "")) is not None:
        return key, {"message": message}
    if isinstance(err, PingwaRefusal):
        message = f"{message} (status {err.status})"
    return "refused", {"message": message or str(err)}


def _answer_lost(err: HomeAssistantError) -> bool:
    """Whether the request may have reached pingwa, though no answer came back.

    pingwa may then have created the button or the guest: a plain "try again"
    would make a second guest, or fail on the button's own name.
    """
    return err.translation_key == "cannot_connect" and not isinstance(
        err.__cause__, (aiohttp.ClientConnectorError, aiohttp.ConnectionTimeoutError)
    )


class PingwaOptionsFlow(OptionsFlow):
    """Options for pingwa: buttons, guests, and who notify.pingwa sends to.

    * create_button: make an action and choose the script a tap on it runs;
    * invite_guest: let another person tap chosen buttons for some days;
    * recipients: who notify.pingwa sends to (me, team or chosen members);
    * add_action: paste the id and secret of an action made outside HA (curl,
      the panel), so its signed deliveries to this webhook are verified;
    * remove_action: forget an action's secret (its deliveries are then refused);
    * listen: long-poll GET /v1/actions/events for actions without target_url.
    """

    def __init__(self) -> None:
        """Initialise per-flow state."""
        # The create call of this flow: running, or done and successful.
        self._create: asyncio.Task[dict[str, Any]] | None = None
        # The buttons the guest form offers.
        self._buttons: list[SelectOptionDict] = []
        # What the last screen shows.
        self._name = ""
        self._action_id = ""
        self._link = ""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick what to change."""
        return self.async_show_menu(
            step_id="init",
            menu_options=[
                "create_button",
                "invite_guest",
                "recipients",
                "add_action",
                "remove_action",
                "listen",
            ],
        )

    async def _create_once(
        self, call: Coroutine[Any, Any, dict[str, Any]]
    ) -> dict[str, Any]:
        """Run the flow's one create call; a second submit gets the same answer.

        Home Assistant does not queue the submits of one form. The call runs in a
        task of its own, so a closed dialog cannot stop it between pingwa's
        answer and the save of the secret. A failed call can be tried again.
        """
        if self._create is None:
            self._create = self.hass.async_create_task(call, "pingwa create")
        else:
            call.close()
        task = self._create
        try:
            return await asyncio.shield(task)
        except Exception:
            if self._create is task:
                self._create = None
            raise

    async def async_step_create_button(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Create an action and store the script its taps run."""
        errors: dict[str, str] = {}
        placeholders = {"message": ""}
        if user_input is not None:
            name = user_input["name"].strip()
            script: str | None = user_input.get("script")
            # Empty: not sent, so pingwa answers a tap with its own "Done".
            reply = (user_input.get("reply") or "").strip() or None
            if not 1 <= len(name) <= LABEL_MAX:
                errors["name"] = "invalid_button_name"
            if reply and len(reply) > REPLY_MAX:
                errors["reply"] = "invalid_reply"
            if script and (
                not script.startswith("script.") or self.hass.states.get(script) is None
            ):
                errors["script"] = "script_missing"
            if not errors:
                try:
                    created = await self._create_once(
                        async_create_action(
                            self.hass,
                            self.config_entry,
                            label=name,
                            confirm=user_input["confirm"],
                            reply_ok=reply,
                            script=script,
                        )
                    )
                except HomeAssistantError as err:
                    error, placeholders = _form_error(err)
                    if _answer_lost(err):
                        error = "no_answer_button"
                    errors["name" if error == "name_taken" else "base"] = error
                else:
                    self._name = created["label"]
                    self._action_id = created["action_id"]
                    if script:
                        return await self.async_step_button_created()
                    return await self.async_step_button_created_no_script()

        return self.async_show_form(
            step_id="create_button",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(
                    {
                        vol.Required("name"): TextSelector(),
                        vol.Required("confirm", default=True): BooleanSelector(),
                        vol.Optional("script"): EntitySelector(
                            EntitySelectorConfig(
                                filter=EntityFilterSelectorConfig(domain="script")
                            )
                        ),
                        vol.Optional("reply"): TextSelector(),
                    }
                ),
                user_input,
            ),
            errors=errors,
            description_placeholders=placeholders,
        )

    def _finish(self) -> ConfigFlowResult:
        """Close the dialog and change nothing.

        async_create_entry replaces all options, so it gets the current ones:
        they hold the secret that the create call has just stored.
        """
        return self.async_create_entry(data=dict(self.config_entry.options))

    async def async_step_button_created(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Say how to use the new button."""
        if user_input is not None:
            return self._finish()
        return self.async_show_form(
            step_id="button_created",
            data_schema=vol.Schema({}),
            description_placeholders={"name": self._name},
        )

    async def async_step_button_created_no_script(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Say how to use the new button, which runs nothing by itself."""
        if user_input is not None:
            return self._finish()
        return self.async_show_form(
            step_id="button_created_no_script",
            data_schema=vol.Schema({}),
            description_placeholders={
                "name": self._name,
                "action_id": self._action_id,
            },
        )

    async def async_step_invite_guest(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Invite a guest to some of the number's buttons."""
        errors: dict[str, str] = {}
        placeholders = {"message": ""}
        if user_input is None:
            try:
                actions = await async_list_actions(self.hass, self.config_entry)
            except HomeAssistantError as err:
                reason, placeholders = _form_error(err)
                return self.async_abort(
                    reason=reason, description_placeholders=placeholders
                )
            self._buttons = [
                SelectOptionDict(
                    value=action["id"], label=str(action.get("label") or action["id"])
                )
                for action in actions
                # Past the plan's limit a button neither shows nor runs.
                if action.get("over_plan_limit") is not True
            ]
            if not self._buttons:
                return await self.async_step_no_buttons()
        else:
            name = user_input["name"].strip()
            days = user_input["days"]
            if not 1 <= len(name) <= NAME_MAX:
                errors["name"] = "invalid_guest_name"
            if not 1 <= len(user_input["buttons"]) <= MENU_ROWS:
                errors["buttons"] = "invalid_buttons"
            if not 1 <= days <= DAYS_MAX or days != int(days):
                errors["days"] = "invalid_days"
            if not errors:
                try:
                    created = await self._create_once(
                        async_create_guest(
                            self.hass,
                            self.config_entry,
                            name=name,
                            actions=user_input["buttons"],
                            days=int(days),
                        )
                    )
                except HomeAssistantError as err:
                    errors["base"], placeholders = _form_error(err)
                    if _answer_lost(err):
                        errors["base"] = "no_answer_guest"
                else:
                    if not (link := created["link"]):
                        # The guest exists: another submit would invite a second.
                        return self.async_abort(reason="no_link")
                    self._name = name
                    self._link = link
                    return await self.async_step_guest_invited()

        return self.async_show_form(
            step_id="invite_guest",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(
                    {
                        vol.Required("name"): TextSelector(),
                        # Without a default the frontend ticks the first button:
                        # the user must choose what a guest may open.
                        vol.Required("buttons", default=[]): SelectSelector(
                            SelectSelectorConfig(
                                options=self._buttons,
                                multiple=True,
                                mode=SelectSelectorMode.LIST,
                            )
                        ),
                        vol.Required("days", default=GUEST_DAYS): NumberSelector(
                            NumberSelectorConfig(mode=NumberSelectorMode.BOX, step=1)
                        ),
                    }
                ),
                user_input,
            ),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_no_buttons(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """A guest needs a button: offer to create one."""
        return self.async_show_menu(
            step_id="no_buttons", menu_options=["create_button"]
        )

    async def async_step_guest_invited(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the invite link, which pingwa gives only once."""
        if user_input is not None:
            return self._finish()
        return self.async_show_form(
            step_id="guest_invited",
            # A text field, not a link in the text: easy to copy, and the owner
            # does not open (and use) the guest's invite by accident.
            data_schema=vol.Schema(
                {vol.Optional("link", default=self._link): TextSelector()}
            ),
            description_placeholders={"name": self._name},
        )

    def _actions(self) -> dict[str, dict[str, Any]]:
        actions = self.config_entry.options.get(CONF_ACTIONS) or {}
        return dict(actions) if isinstance(actions, dict) else {}

    def _save(self, **changes: Any) -> ConfigFlowResult:
        return self.async_create_entry(data={**self.config_entry.options, **changes})

    def _webhook_url(self) -> str:
        entry = self.config_entry
        if entry.data.get(CONF_TRANSPORT, TRANSPORT_WEBHOOK) == TRANSPORT_POLL:
            return "none (polling)"
        if url := entry.data.get(CONF_WEBHOOK_URL):
            return url
        try:
            return webhook.async_generate_url(
                self.hass, entry.data[CONF_WEBHOOK_ID], allow_internal=False
            )
        except NoURLAvailableError:
            return "none (no external URL)"

    async def async_step_recipients(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Who notify.pingwa sends to: me, team, or member names / ids."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                to = parse_to_text(user_input.get(CONF_NOTIFY_TO) or "")
            except ValueError:
                errors[CONF_NOTIFY_TO] = "invalid_recipients"
            else:
                options = {
                    k: v for k, v in self.config_entry.options.items()
                    if k != CONF_NOTIFY_TO
                }
                if to is not None:
                    options[CONF_NOTIFY_TO] = to
                return self.async_create_entry(data=options)

        current = to_text(self.config_entry.options.get(CONF_NOTIFY_TO))
        return self.async_show_form(
            step_id="recipients",
            data_schema=vol.Schema(
                # suggested, not default: a cleared field means "me".
                {
                    vol.Optional(
                        CONF_NOTIFY_TO, description={"suggested_value": current}
                    ): str
                }
            ),
            errors=errors,
        )

    async def async_step_add_action(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Store the secret of an action created elsewhere."""
        errors: dict[str, str] = {}
        if user_input is not None:
            action_id = user_input["action_id"].strip()
            secret = user_input["secret"].strip()
            label = (user_input.get("label") or "").strip() or action_id
            if not is_valid_id(action_id):
                errors["action_id"] = "invalid_action_id"
            elif not secret.startswith(ACTION_SECRET_PREFIX) or len(secret) <= len(
                ACTION_SECRET_PREFIX
            ):
                errors["secret"] = "invalid_secret"
            else:
                actions = self._actions()
                info = {"label": label, "secret": secret}
                # A new secret for a known button: it goes on running its script.
                if script := (actions.get(action_id) or {}).get("script"):
                    info["script"] = script
                actions[action_id] = info
                return self._save(**{CONF_ACTIONS: actions})

        return self.async_show_form(
            step_id="add_action",
            data_schema=vol.Schema(
                {
                    vol.Required("action_id"): str,
                    vol.Required("secret"): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.PASSWORD)
                    ),
                    vol.Optional("label"): str,
                }
            ),
            errors=errors,
            description_placeholders={"webhook_url": self._webhook_url()},
        )

    async def async_step_remove_action(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Forget an action's secret."""
        actions = self._actions()
        if not actions:
            return self.async_abort(reason="no_actions")
        if user_input is not None:
            actions.pop(user_input["action_id"], None)
            return self._save(**{CONF_ACTIONS: actions})

        options = [
            SelectOptionDict(
                value=action_id, label=f"{info.get('label') or action_id} ({action_id})"
            )
            for action_id, info in actions.items()
        ]
        return self.async_show_form(
            step_id="remove_action",
            data_schema=vol.Schema(
                {
                    vol.Required("action_id"): SelectSelector(
                        SelectSelectorConfig(options=options)
                    )
                }
            ),
        )

    async def async_step_listen(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Turn the pull-actions listener on or off."""
        if user_input is not None:
            return self._save(
                **{CONF_LISTEN_ACTIONS: bool(user_input[CONF_LISTEN_ACTIONS])}
            )
        current = bool(self.config_entry.options.get(CONF_LISTEN_ACTIONS, False))
        return self.async_show_form(
            step_id="listen",
            data_schema=vol.Schema(
                {vol.Required(CONF_LISTEN_ACTIONS, default=current): bool}
            ),
        )


def _mask_key(api_key: str | None) -> str:
    """Return a display-safe masked form of an API key: ``pw_…<last4>``.

    Never reveals the full key. Falls back to a generic mask for short or
    missing values.
    """
    if not api_key:
        return "not set"
    last4 = api_key[-4:]
    return f"pw_…{last4}"


def _is_public_https(url: str) -> bool:
    """Return True if url is https and its host is not a private/loopback IP."""
    parts = urlsplit(url)
    if parts.scheme != "https":
        return False
    host = parts.hostname
    if not host:
        return False
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        # A hostname (not a bare IP): assume it can be public.
        return True
    return not (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


async def _create_registration(
    session: aiohttp.ClientSession, api_base: str
) -> dict[str, Any]:
    """POST /v1/registrations (no phone). Return the registration body on 201."""
    url = f"{api_base}/v1/registrations"
    body = {"key_name": DEFAULT_KEY_NAME}
    try:
        async with session.post(
            url, headers=pingwa_headers(), json=body, timeout=_HTTP_TIMEOUT
        ) as resp:
            if resp.status == 201:
                return await resp.json()
            if resp.status == 429:
                raise RateLimited
            _LOGGER.error(
                "Unexpected status %s from POST /v1/registrations", resp.status
            )
            raise CannotConnect
    except (aiohttp.ClientError, TimeoutError, ValueError) as err:
        # ValueError: a 2xx body that is not JSON.
        raise CannotConnect from err


async def _poll_registration(
    session: aiohttp.ClientSession,
    api_base: str,
    reg_id: str,
    claim_token: str,
) -> tuple[str, str | None]:
    """GET /v1/registrations/{id}. Return (status, masked phone or None)."""
    url = f"{api_base}/v1/registrations/{path_id(reg_id)}"
    headers = {**pingwa_headers(), "X-Claim-Token": claim_token}
    try:
        async with session.get(url, headers=headers, timeout=_HTTP_TIMEOUT) as resp:
            if resp.status == 404:
                raise _VerifyFailed("registration_expired")
            if resp.status == 403:
                raise _VerifyFailed("registration_expired")
            if resp.status != 200:
                _LOGGER.error(
                    "Unexpected status %s polling registration", resp.status
                )
                raise CannotConnect
            body = await resp.json()
    except (aiohttp.ClientError, TimeoutError, ValueError) as err:
        # ValueError: a 2xx body that is not JSON.
        raise CannotConnect from err
    if not isinstance(body, dict):
        return "pending", None
    status = body.get("status") or "pending"
    phone = body.get("phone")
    return status, phone if isinstance(phone, str) else None


async def _claim_registration(
    session: aiohttp.ClientSession,
    api_base: str,
    reg_id: str,
    claim_token: str,
) -> str:
    """POST /v1/registrations/{id}/claim. Return the api_key on 200."""
    url = f"{api_base}/v1/registrations/{path_id(reg_id)}/claim"
    headers = {**pingwa_headers(), "X-Claim-Token": claim_token}
    try:
        async with session.post(url, headers=headers, timeout=_HTTP_TIMEOUT) as resp:
            if resp.status == 200:
                body = await resp.json()
                api_key = body.get("api_key") if isinstance(body, dict) else None
                if not api_key:
                    _LOGGER.error("pingwa claim response missing api_key")
                    raise CannotConnect
                return api_key
            if resp.status == 410:
                raise _VerifyFailed("registration_expired")
            if resp.status == 409:
                # Not verified yet: treat as an expiry-style failure so the
                # user is routed back to retry rather than looping forever.
                raise _VerifyFailed("registration_expired")
            _LOGGER.error(
                "Unexpected status %s claiming registration", resp.status
            )
            raise CannotConnect
    except (aiohttp.ClientError, TimeoutError, ValueError) as err:
        # ValueError: a 2xx body that is not JSON.
        raise CannotConnect from err


async def _validate_api_key(
    session: aiohttp.ClientSession, api_base: str, api_key: str
) -> dict[str, Any]:
    """Validate the API key against GET /v1/me. Raise on failure."""
    url = f"{api_base}/v1/me"
    headers = pingwa_headers(api_key)
    try:
        async with session.get(url, headers=headers, timeout=_HTTP_TIMEOUT) as resp:
            if resp.status == 401:
                raise InvalidAuth
            if resp.status != 200:
                _LOGGER.error("Unexpected status %s from GET /v1/me", resp.status)
                raise CannotConnect
            return await resp.json()
    except (aiohttp.ClientError, TimeoutError, ValueError) as err:
        # ValueError: a 2xx body that is not JSON.
        raise CannotConnect from err


async def _register_webhook(
    session: aiohttp.ClientSession, api_base: str, api_key: str, url: str
) -> dict[str, Any]:
    """POST /v1/webhooks to pingwa. Return {id, secret, ...} on success."""
    endpoint = f"{api_base}/v1/webhooks"
    headers = pingwa_headers(api_key)
    try:
        async with session.post(
            endpoint, headers=headers, json={"url": url}, timeout=_HTTP_TIMEOUT
        ) as resp:
            if resp.status == 201:
                return await resp.json()
            if resp.status in (409, 422):
                message = await response_error_message(resp)
                raise WebhookRejected(message)
            _LOGGER.error(
                "Unexpected status %s registering pingwa webhook", resp.status
            )
            raise CannotConnect
    except (aiohttp.ClientError, TimeoutError, ValueError) as err:
        # ValueError: a 2xx body that is not JSON.
        raise CannotConnect from err




class CannotConnect(Exception):
    """Error to indicate we cannot reach pingwa."""


class InvalidAuth(Exception):
    """Error to indicate the API key is invalid."""


class RateLimited(Exception):
    """Error to indicate pingwa rate-limited the registration request."""


class WebhookRejected(Exception):
    """Error to indicate pingwa refused to register the webhook URL."""

    def __init__(self, message: str | None = None) -> None:
        """Store the human-readable reason from pingwa, if any."""
        super().__init__(message or "webhook rejected")
        self.message = message


class _VerifyFailed(Exception):
    """Internal: the verify loop failed with a user-facing reason string."""

    def __init__(self, reason: str) -> None:
        """Store the error key to surface on the register form."""
        super().__init__(reason)
        self.reason = reason

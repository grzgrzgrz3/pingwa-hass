"""Tests for the pingwa config flow."""

from __future__ import annotations

import json
from unittest.mock import patch

import aiohttp
from homeassistant.config_entries import SOURCE_USER
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import config_entry_oauth2_flow
from homeassistant.setup import async_setup_component

from custom_components.pingwa.const import (
    CONF_API_BASE,
    CONF_API_KEY,
    CONF_CURSOR,
    CONF_PINGWA_WEBHOOK_ID,
    CONF_TRANSPORT,
    CONF_WEBHOOK_ID,
    CONF_WEBHOOK_SECRET,
    CONF_WEBHOOK_URL,
    DOMAIN,
    TRANSPORT_POLL,
    TRANSPORT_WEBHOOK,
)

from .conftest import (
    API_BASE,
    API_KEY,
    PINGWA_WEBHOOK_ID,
    WEBHOOK_ID,
    WEBHOOK_SECRET,
)

EXTERNAL_URL = "https://ha.example.com"

REG_URL = f"{API_BASE}/v1/registrations"
REG_ID = "reg_1"
CLAIM_TOKEN = "ct_secret"

TOKEN_URL = f"{API_BASE}/oauth/token"
# HA generates this redirect when external_url is set and My HA is off.
OAUTH_REDIRECT = f"{EXTERNAL_URL}/auth/external/callback"


def _find_call_full(aioclient_mock, method, url):
    """Return (method, url, body-as-dict, headers) for the first matching call."""
    for m, u, body, headers in aioclient_mock.mock_calls:
        if m == method and str(u) == url:
            if isinstance(body, (bytes, str)):
                from urllib.parse import parse_qs
                parsed = parse_qs(body.decode() if isinstance(body, bytes) else body)
                body = {k: v[0] for k, v in parsed.items()}
            return m, u, body, headers
    raise AssertionError(f"no {method} {url} call")


def _reg_body() -> dict:
    """A successful 201 registration body."""
    return {
        "id": REG_ID,
        "claim_token": CLAIM_TOKEN,
        "verify_code": "482913",
        "wa_link": "https://wa.me/1234?text=verify",
        "qr_svg": f"{API_BASE}/v1/registrations/{REG_ID}/qr.svg",
        "qr_png": "data:image/png;base64,iVBORw0KGgoAAAANSUhEUg==",
        "poll": f"{API_BASE}/v1/registrations/{REG_ID}",
        "claim": f"{API_BASE}/v1/registrations/{REG_ID}/claim",
        "expires_at": "2026-07-15T01:00:00Z",
        "status": "pending",
    }


async def _init_flow(hass, *, external_url: str | None = EXTERNAL_URL):
    hass.config.external_url = external_url
    hass.config.internal_url = None
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )


async def _open_menu(hass):
    """Start the flow and assert the menu is shown."""
    result = await _init_flow(hass)
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "user"
    assert set(result["menu_options"]) == {"oauth", "register", "apikey"}
    return result


async def test_menu_shown(hass) -> None:
    """The user step shows a menu with register + apikey."""
    await _open_menu(hass)


async def test_register_happy_path(hass, aioclient_mock) -> None:
    """Register (code-first): 201 -> poll -> confirm masked phone -> claim -> webhook."""
    aioclient_mock.post(REG_URL, status=201, json=_reg_body())

    poll_url = f"{API_BASE}/v1/registrations/{REG_ID}"
    statuses = iter(
        [{"status": "pending", "phone": None}, {"status": "verified", "phone": "+48***0123"}]
    )

    async def _poll_side_effect(method, url, data):
        payload = next(statuses, {"status": "verified", "phone": "+48***0123"})
        return _mk_json_response(payload)

    aioclient_mock.get(poll_url, side_effect=_poll_side_effect)
    aioclient_mock.post(
        f"{poll_url}/claim",
        status=200,
        json={
            "api_key": "pw_claimed",
            "key_name": "home-assistant",
            "phone": "+48555000123",
            "user_id": "u_1",
        },
    )
    aioclient_mock.get(f"{API_BASE}/v1/me", json={"account_id": "acct_reg"})
    aioclient_mock.post(
        f"{API_BASE}/v1/webhooks",
        status=201,
        json={
            "id": "wh_42",
            "url": f"{EXTERNAL_URL}/api/webhook/xyz",
            "secret": "whsec_new",
            "active": True,
            "created_at": "2026-07-15T00:00:00Z",
        },
    )

    result = await _open_menu(hass)

    with (
        patch("custom_components.pingwa.config_flow.POLL_INTERVAL", 0),
        patch("custom_components.pingwa.async_setup_entry", return_value=True),
    ):
        # Selecting "register" goes straight to the verify progress step;
        # there is no phone form anymore.
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": "register"}
        )
        assert result["type"] is FlowResultType.SHOW_PROGRESS
        assert result["step_id"] == "verify"
        # Runtime placeholders drive the WhatsApp confirmation UI.
        assert result["description_placeholders"]["verify_code"] == "482913"
        assert result["description_placeholders"]["wa_link"]
        assert result["description_placeholders"]["qr_png"].startswith(
            "data:image/png;base64,"
        )

        # Progress finishes -> confirm step shows the masked phone.
        result = await _advance_progress(hass, result)
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "confirm"
        assert result["description_placeholders"]["phone"] == "+48***0123"

        # Submit the (empty) confirm form -> claim -> webhook -> entry.
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    # The entry is keyed by the pingwa account of the claimed key.
    assert result["result"].unique_id == "acct_reg"
    data = result["data"]
    assert data[CONF_API_KEY] == "pw_claimed"
    assert data[CONF_API_BASE] == API_BASE
    assert data[CONF_TRANSPORT] == TRANSPORT_WEBHOOK
    assert data[CONF_PINGWA_WEBHOOK_ID] == "wh_42"
    assert data[CONF_WEBHOOK_SECRET] == "whsec_new"
    assert data[CONF_WEBHOOK_ID]
    # The full public webhook URL is persisted for the status view.
    assert data[CONF_WEBHOOK_URL] == (
        f"{EXTERNAL_URL}/api/webhook/{data[CONF_WEBHOOK_ID]}"
    )

    # Registration body carried the key name but NO phone.
    reg_call = _find_call(aioclient_mock, "POST", REG_URL)
    assert "phone_e164" not in reg_call
    assert "phone" not in reg_call
    assert reg_call["key_name"] == "home-assistant"

    # Poll + claim carried the claim token header.
    for method, url in (
        ("GET", poll_url),
        ("POST", f"{poll_url}/claim"),
    ):
        headers = _find_headers(aioclient_mock, method, url)
        assert headers["X-Claim-Token"] == CLAIM_TOKEN, (method, url)

    # Webhook registered with the external URL + Bearer auth.
    method, url, body, headers = aioclient_mock.mock_calls[-1]
    if isinstance(body, (bytes, str)):
        body = json.loads(body)
    assert body["url"] == f"{EXTERNAL_URL}/api/webhook/{data[CONF_WEBHOOK_ID]}"
    assert headers["Authorization"] == "Bearer pw_claimed"


async def test_register_rate_limited(hass, aioclient_mock) -> None:
    """A 429 on registration aborts with rate_limited (no form to re-show)."""
    aioclient_mock.post(REG_URL, status=429, json={"detail": {"error": "rate_limited"}})

    result = await _open_menu(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "register"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "rate_limited"


async def test_register_answer_with_a_malformed_id_aborts(
    hass, aioclient_mock
) -> None:
    """The registration id goes into the poll/claim paths: a value that is not
    an id aborts (cannot_connect) and is never requested."""
    aioclient_mock.post(REG_URL, status=201, json={**_reg_body(), "id": "../me"})

    result = await _open_menu(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "register"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"
    assert [str(c[1]) for c in aioclient_mock.mock_calls] == [REG_URL]


async def test_register_create_cannot_connect(hass, aioclient_mock) -> None:
    """A network error creating the registration aborts with cannot_connect."""
    aioclient_mock.post(REG_URL, exc=aiohttp.ClientError("boom"))

    result = await _open_menu(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "register"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"


async def test_register_expired_during_verify(hass, aioclient_mock) -> None:
    """Registration expiring during polling routes back to a fresh register."""
    aioclient_mock.post(REG_URL, status=201, json=_reg_body())
    poll_url = f"{API_BASE}/v1/registrations/{REG_ID}"
    aioclient_mock.get(poll_url, json={"status": "expired", "phone": None})

    result = await _open_menu(hass)

    with patch("custom_components.pingwa.config_flow.POLL_INTERVAL", 0):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": "register"}
        )
        assert result["type"] is FlowResultType.SHOW_PROGRESS
        # Expiry during verify aborts with registration_expired: there is no
        # form to re-show since register no longer takes input.
        result = await _advance_progress(hass, result)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "registration_expired"


async def test_apikey_happy_path(hass, aioclient_mock) -> None:
    """Paste-key fallback: valid key -> webhook -> entry."""
    aioclient_mock.get(
        f"{API_BASE}/v1/me",
        json={"account_id": "acct_key", "phone": "+48***123", "plan": "free"},
    )
    aioclient_mock.post(
        f"{API_BASE}/v1/webhooks",
        status=201,
        json={
            "id": "wh_42",
            "url": f"{EXTERNAL_URL}/api/webhook/xyz",
            "secret": "whsec_new",
            "active": True,
            "created_at": "2026-07-15T00:00:00Z",
        },
    )

    result = await _open_menu(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "apikey"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "apikey"

    with patch("custom_components.pingwa.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_API_KEY: "pw_valid"}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "acct_key"
    # finish reuses the /v1/me body of the key check: one call, not two.
    me_calls = [c for c in aioclient_mock.mock_calls if str(c[1]).endswith("/v1/me")]
    assert len(me_calls) == 1
    data = result["data"]
    assert data[CONF_API_KEY] == "pw_valid"
    assert data[CONF_TRANSPORT] == TRANSPORT_WEBHOOK
    assert data[CONF_PINGWA_WEBHOOK_ID] == "wh_42"

    _method, _url, body, headers = aioclient_mock.mock_calls[-1]
    if isinstance(body, (bytes, str)):
        body = json.loads(body)
    assert body["url"] == f"{EXTERNAL_URL}/api/webhook/{data[CONF_WEBHOOK_ID]}"
    assert headers["Authorization"] == "Bearer pw_valid"


async def test_apikey_invalid_auth(hass, aioclient_mock) -> None:
    """A 401 from /v1/me shows invalid_auth."""
    aioclient_mock.get(f"{API_BASE}/v1/me", status=401)

    result = await _open_menu(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "apikey"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "pw_bad"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}


async def test_apikey_cannot_connect(hass, aioclient_mock) -> None:
    """A network error shows cannot_connect."""
    aioclient_mock.get(f"{API_BASE}/v1/me", exc=aiohttp.ClientError("boom"))

    result = await _open_menu(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "apikey"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "pw_valid"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


def _assert_poll_entry(data: dict) -> None:
    """Assert a config entry is a valid poll-transport entry."""
    from datetime import datetime

    assert data[CONF_TRANSPORT] == TRANSPORT_POLL
    # A cursor initialised to "now" (tz-aware ISO-8601) so old history is not
    # replayed on first poll.
    cursor = data[CONF_CURSOR]
    parsed = datetime.fromisoformat(cursor)
    assert parsed.tzinfo is not None
    # No webhook artefacts leak into a poll entry.
    assert CONF_WEBHOOK_SECRET not in data
    assert CONF_PINGWA_WEBHOOK_ID not in data
    assert CONF_WEBHOOK_URL not in data


async def test_finish_no_public_url_creates_poll_entry(hass, aioclient_mock) -> None:
    """No public URL -> poll transport (no webhook POST, no URL form)."""
    aioclient_mock.get(f"{API_BASE}/v1/me", json={"phone": "+48***123"})

    # No external/internal URL known: async_generate_url(allow_internal=False)
    # raises NoURLAvailableError -> poll transport.
    result = await _init_flow(hass, external_url=None)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "apikey"}
    )
    with patch("custom_components.pingwa.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_API_KEY: "pw_valid"}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    data = result["data"]
    assert data[CONF_API_KEY] == "pw_valid"
    _assert_poll_entry(data)

    # No webhook was registered with pingwa.
    assert not any(
        m == "POST" and str(u) == f"{API_BASE}/v1/webhooks"
        for m, u, _b, _h in aioclient_mock.mock_calls
    )


async def test_claim_expired_at_confirm(hass, aioclient_mock) -> None:
    """Claim returning 410 at confirm routes back to a fresh registration."""
    aioclient_mock.post(REG_URL, status=201, json=_reg_body())
    poll_url = f"{API_BASE}/v1/registrations/{REG_ID}"
    aioclient_mock.get(
        poll_url, json={"status": "verified", "phone": "+48***0123"}
    )
    aioclient_mock.post(
        f"{poll_url}/claim",
        status=410,
        json={
            "detail": {
                "error": "registration_expired",
                "message": "The API key was already issued once.",
                "action": "Register again.",
            },
        },
    )

    result = await _open_menu(hass)

    with patch("custom_components.pingwa.config_flow.POLL_INTERVAL", 0):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": "register"}
        )
        assert result["type"] is FlowResultType.SHOW_PROGRESS
        # Poll succeeds -> confirm step.
        result = await _advance_progress(hass, result)
        assert result["step_id"] == "confirm"

        # Submitting confirm hits a 410 claim; the flow starts a fresh
        # registration (a new POST) and re-enters the verify progress step.
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {}
        )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "verify"


async def test_finish_webhook_rejected_falls_back_to_poll(
    hass, aioclient_mock
) -> None:
    """A 422 on the auto-derived URL falls back to the poll transport."""
    aioclient_mock.get(f"{API_BASE}/v1/me", json={"phone": "+48***123"})
    aioclient_mock.post(
        f"{API_BASE}/v1/webhooks",
        status=422,
        json={
            "detail": {
                "error": "invalid_url",
                "message": "URL must be a public HTTPS address.",
                "action": "Expose your Home Assistant over HTTPS.",
            },
        },
    )

    # external_url is set, so finish auto-derives a public URL and tries the
    # webhook first; on rejection it falls back to polling (works anywhere).
    result = await _init_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "apikey"}
    )
    with patch("custom_components.pingwa.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_API_KEY: "pw_valid"}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    _assert_poll_entry(result["data"])


def test_strings_have_oauth_menu_and_aborts():
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "custom_components" / "pingwa"
    for name in ("strings.json", "translations/en.json"):
        data = json.loads((root / name).read_text())
        cfg = data["config"]
        assert cfg["step"]["user"]["menu_options"]["oauth"]
        for reason in (
            "no_url_available",
            "user_rejected_authorize",
            "oauth_failed",
            "oauth_timeout",
            "oauth_unauthorized",
            "oauth_error",
        ):
            assert reason in cfg["abort"], f"{name} missing abort/{reason}"


async def test_single_instance_abort(hass, config_entry) -> None:
    """A second flow aborts when pingwa is already configured.

    With ``single_config_entry`` in the manifest, HA blocks the second flow at
    the framework level (reason ``single_instance_allowed``) before any step
    runs — a stronger guard than the per-step unique_id check, which matters
    because the OAuth path holds a flow open while the user is in the browser.
    """
    config_entry.add_to_hass(hass)

    result = await _init_flow(hass)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"


# --- oauth -----------------------------------------------------------------


async def test_user_menu_offers_oauth(hass) -> None:
    # Fresh install: no async_setup_component priming.
    result = await _init_flow(hass)
    assert result["type"] is FlowResultType.MENU
    assert "oauth" in result["menu_options"]


async def _drive_oauth_to_callback(hass, hass_client_no_auth, *, query: str):
    """Start the OAuth flow, ride the external step, hit the callback view."""
    # The auth component registers /auth/external/callback (the OAuth redirect
    # target). Without it the callback GET 404s.
    await async_setup_component(hass, "auth", {})
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "oauth"}
    )
    assert result["type"] is FlowResultType.EXTERNAL_STEP

    state = config_entry_oauth2_flow._encode_jwt(
        hass, {"flow_id": result["flow_id"], "redirect_uri": OAUTH_REDIRECT}
    )
    client = await hass_client_no_auth()
    resp = await client.get(f"/auth/external/callback?{query}&state={state}")
    assert resp.status == 200
    return result


async def test_oauth_happy_path_creates_entry(
    hass, hass_client_no_auth, aioclient_mock, current_request_with_host
) -> None:
    # No async_setup_component(DOMAIN) priming: HA does not run the integration's
    # async_setup before the first config flow, so this exercises the real
    # fresh-install path (the OAuth impl is built per-flow in async_step_oauth).
    hass.config.external_url = EXTERNAL_URL
    hass.config.internal_url = None

    aioclient_mock.post(
        TOKEN_URL,
        json={
            "access_token": "pw_oauth_key",
            "token_type": "Bearer",
            "expires_in": 3153600000,
            "scope": "send inbox",
        },
    )
    aioclient_mock.get(f"{API_BASE}/v1/me", json={"account_id": "acct_oauth"})
    aioclient_mock.post(
        f"{API_BASE}/v1/webhooks",
        status=201,
        json={
            "id": "wh_oauth",
            "url": f"{EXTERNAL_URL}/api/webhook/z",
            "secret": "whsec_oauth",
            "active": True,
            "created_at": "2026-07-15T00:00:00Z",
        },
    )

    result = await _drive_oauth_to_callback(hass, hass_client_no_auth, query="code=abcd")
    with patch("custom_components.pingwa.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "acct_oauth"
    data = result["data"]
    assert data[CONF_API_KEY] == "pw_oauth_key"
    assert data[CONF_API_BASE] == API_BASE
    assert data[CONF_TRANSPORT] == TRANSPORT_WEBHOOK
    assert data[CONF_PINGWA_WEBHOOK_ID] == "wh_oauth"

    _method, _url, body, _headers = _find_call_full(aioclient_mock, "POST", TOKEN_URL)
    assert "code_verifier" in body
    assert "client_secret" not in body


async def test_oauth_rejected_aborts(
    hass, hass_client_no_auth, aioclient_mock, current_request_with_host
) -> None:
    # No async_setup_component(DOMAIN) priming: HA does not run the integration's
    # async_setup before the first config flow, so this exercises the real
    # fresh-install path (the OAuth impl is built per-flow in async_step_oauth).
    hass.config.external_url = EXTERNAL_URL
    hass.config.internal_url = None

    result = await _drive_oauth_to_callback(
        hass, hass_client_no_auth, query="error=access_denied"
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "user_rejected_authorize"


async def test_oauth_redirect_uri_is_direct_not_relay(
    hass, current_request_with_host
) -> None:
    """A public-HTTPS instance redirects to its own callback, not the
    my.home-assistant.io relay."""
    from custom_components.pingwa.config_flow import _PingwaPkceImplementation

    impl = _PingwaPkceImplementation(
        hass,
        DOMAIN,
        "home_assistant",
        client_secret="",
        authorize_url=f"{API_BASE}/oauth/authorize",
        token_url=TOKEN_URL,
    )
    redirect = impl.redirect_uri
    assert redirect.startswith("https://")
    assert redirect.endswith("/auth/external/callback")
    assert "my.home-assistant.io" not in redirect


# --- reconfigure -----------------------------------------------------------


async def test_reconfigure_menu_shown(hass, config_entry) -> None:
    """The reconfigure entry point shows the webhook/key menu."""
    config_entry.add_to_hass(hass)

    result = await config_entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "reconfigure"
    assert set(result["menu_options"]) == {
        "reconfigure_webhook",
        "reconfigure_poll",
        "reconfigure_key",
    }


async def test_reconfigure_webhook_happy(hass, config_entry, aioclient_mock) -> None:
    """Changing the webhook URL registers a new subscription and deletes the old."""
    config_entry.add_to_hass(hass)

    aioclient_mock.post(
        f"{API_BASE}/v1/webhooks",
        status=201,
        json={
            "id": "wh_new",
            "url": "https://tunnel.example/api/webhook/xyz",
            "secret": "whsec_reconf",
            "active": True,
            "created_at": "2026-07-15T00:00:00Z",
        },
    )
    aioclient_mock.delete(
        f"{API_BASE}/v1/webhooks/{PINGWA_WEBHOOK_ID}", status=200
    )

    result = await config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "reconfigure_webhook"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure_webhook"

    with patch("custom_components.pingwa.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"base_url": "https://tunnel.example/"}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"

    data = config_entry.data
    assert data[CONF_TRANSPORT] == TRANSPORT_WEBHOOK
    assert data[CONF_PINGWA_WEBHOOK_ID] == "wh_new"
    assert data[CONF_WEBHOOK_SECRET] == "whsec_reconf"
    # HA-side webhook id is unchanged (reuses the existing one).
    assert data[CONF_WEBHOOK_ID] == WEBHOOK_ID
    assert data[CONF_API_KEY] == API_KEY
    # The new public webhook URL is persisted.
    assert data[CONF_WEBHOOK_URL] == (
        f"https://tunnel.example/api/webhook/{WEBHOOK_ID}"
    )

    # New subscription registered at the reused HA webhook path.
    reg_body = _find_call(aioclient_mock, "POST", f"{API_BASE}/v1/webhooks")
    assert reg_body["url"] == f"https://tunnel.example/api/webhook/{WEBHOOK_ID}"

    # OLD subscription was DELETEd.
    delete_urls = [
        str(u)
        for m, u, _b, _h in aioclient_mock.mock_calls
        if m == "DELETE"
    ]
    assert f"{API_BASE}/v1/webhooks/{PINGWA_WEBHOOK_ID}" in delete_urls


async def test_reconfigure_webhook_delete_error_ignored(
    hass, config_entry, aioclient_mock
) -> None:
    """A failing DELETE of the old subscription does not block the update."""
    config_entry.add_to_hass(hass)

    aioclient_mock.post(
        f"{API_BASE}/v1/webhooks",
        status=201,
        json={"id": "wh_new", "secret": "whsec_reconf"},
    )
    aioclient_mock.delete(
        f"{API_BASE}/v1/webhooks/{PINGWA_WEBHOOK_ID}",
        exc=aiohttp.ClientError("boom"),
    )

    result = await config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "reconfigure_webhook"}
    )
    with patch("custom_components.pingwa.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"base_url": "https://tunnel.example"}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data[CONF_PINGWA_WEBHOOK_ID] == "wh_new"


async def test_reconfigure_webhook_rejected(
    hass, config_entry, aioclient_mock
) -> None:
    """A 422 registering the new URL re-shows the form with the reason."""
    config_entry.add_to_hass(hass)

    aioclient_mock.post(
        f"{API_BASE}/v1/webhooks",
        status=422,
        json={
            "detail": {
                "error": "invalid_url",
                "message": "URL must be a public HTTPS address.",
                "action": "Expose HA over HTTPS.",
            },
        },
    )

    result = await config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "reconfigure_webhook"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"base_url": "http://192.168.1.5:8123"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure_webhook"
    assert result["errors"] == {"base": "webhook_rejected"}
    assert (
        result["description_placeholders"]["reason"]
        == "URL must be a public HTTPS address."
    )
    # Entry unchanged.
    assert config_entry.data[CONF_PINGWA_WEBHOOK_ID] == PINGWA_WEBHOOK_ID
    assert config_entry.data[CONF_WEBHOOK_SECRET] == WEBHOOK_SECRET


async def test_reconfigure_key_happy(hass, config_entry, aioclient_mock) -> None:
    """Changing the API key validates it and updates the entry."""
    config_entry.add_to_hass(hass)

    aioclient_mock.get(f"{API_BASE}/v1/me", json={"phone": "+48***123"})

    result = await config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "reconfigure_key"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure_key"

    with patch("custom_components.pingwa.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_API_KEY: "pw_rotated"}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"

    data = config_entry.data
    assert data[CONF_API_KEY] == "pw_rotated"
    # Everything else unchanged.
    assert data[CONF_WEBHOOK_ID] == WEBHOOK_ID
    assert data[CONF_PINGWA_WEBHOOK_ID] == PINGWA_WEBHOOK_ID
    assert data[CONF_WEBHOOK_SECRET] == WEBHOOK_SECRET


async def test_reconfigure_key_invalid_auth(
    hass, config_entry, aioclient_mock
) -> None:
    """A 401 validating the new key re-shows the form with invalid_auth."""
    config_entry.add_to_hass(hass)

    aioclient_mock.get(f"{API_BASE}/v1/me", status=401)

    result = await config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "reconfigure_key"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "pw_bad"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure_key"
    assert result["errors"] == {"base": "invalid_auth"}
    # Entry unchanged.
    assert config_entry.data[CONF_API_KEY] == API_KEY


async def test_reconfigure_key_shows_masked_current_key(
    hass, config_entry
) -> None:
    """The reconfigure_key form shows the masked current key, never in full."""
    config_entry.add_to_hass(hass)

    result = await config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "reconfigure_key"}
    )

    assert result["type"] is FlowResultType.FORM
    current = result["description_placeholders"]["current_key"]
    # Masked form: pw_…<last4>. Full key never present.
    assert current == "pw_…_key"
    assert API_KEY not in current


async def test_reconfigure_webhook_shows_current_url(
    hass, aioclient_mock
) -> None:
    """The reconfigure_webhook form shows the stored current URL."""
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    stored_url = f"https://ha.example.com/api/webhook/{WEBHOOK_ID}"
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="pingwa (WhatsApp)",
        unique_id="pingwa_account",
        data={
            CONF_API_KEY: API_KEY,
            CONF_API_BASE: API_BASE,
            CONF_WEBHOOK_ID: WEBHOOK_ID,
            CONF_PINGWA_WEBHOOK_ID: PINGWA_WEBHOOK_ID,
            CONF_WEBHOOK_SECRET: WEBHOOK_SECRET,
            CONF_WEBHOOK_URL: stored_url,
        },
    )
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "reconfigure_webhook"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["description_placeholders"]["current_url"] == stored_url


async def test_reconfigure_switch_to_poll(hass, config_entry, aioclient_mock) -> None:
    """Switching a webhook entry to poll deletes the remote sub + drops fields."""
    config_entry.add_to_hass(hass)
    aioclient_mock.delete(
        f"{API_BASE}/v1/webhooks/{PINGWA_WEBHOOK_ID}", status=200
    )

    result = await config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "reconfigure_poll"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure_poll"

    with patch("custom_components.pingwa.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"

    _assert_poll_entry(config_entry.data)
    assert config_entry.data[CONF_API_KEY] == API_KEY

    # The old pingwa webhook subscription was DELETEd.
    delete_urls = [
        str(u) for m, u, _b, _h in aioclient_mock.mock_calls if m == "DELETE"
    ]
    assert f"{API_BASE}/v1/webhooks/{PINGWA_WEBHOOK_ID}" in delete_urls


async def test_reconfigure_poll_to_webhook(hass, aioclient_mock) -> None:
    """A poll entry can switch to webhook: registers a sub, no old sub to delete."""
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="pingwa (WhatsApp)",
        unique_id="pingwa_account",
        data={
            CONF_API_KEY: API_KEY,
            CONF_API_BASE: API_BASE,
            CONF_WEBHOOK_ID: WEBHOOK_ID,
            CONF_TRANSPORT: TRANSPORT_POLL,
            CONF_CURSOR: "2026-07-15T09:00:00+00:00",
        },
    )
    entry.add_to_hass(hass)

    aioclient_mock.post(
        f"{API_BASE}/v1/webhooks",
        status=201,
        json={"id": "wh_from_poll", "secret": "whsec_fp"},
    )

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "reconfigure_webhook"}
    )
    with patch("custom_components.pingwa.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"base_url": "https://tunnel.example"}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"

    data = entry.data
    assert data[CONF_TRANSPORT] == TRANSPORT_WEBHOOK
    assert data[CONF_PINGWA_WEBHOOK_ID] == "wh_from_poll"
    assert data[CONF_WEBHOOK_SECRET] == "whsec_fp"
    # Switching away from poll clears the cursor.
    assert CONF_CURSOR not in data
    # No DELETE: a poll entry had no remote subscription.
    assert not any(m == "DELETE" for m, _u, _b, _h in aioclient_mock.mock_calls)


# --- helpers ---------------------------------------------------------------


def _mk_json_response(payload: dict):
    """Build an AiohttpClientMockResponse for a 200 JSON body."""
    from pytest_homeassistant_custom_component.test_util.aiohttp import (
        AiohttpClientMockResponse,
    )

    return AiohttpClientMockResponse(
        method="GET",
        url="https://placeholder",
        status=200,
        json=payload,
    )


async def _advance_progress(hass, result):
    """Let the progress task finish and advance the flow to its next step."""
    # The flow manager schedules a re-configure via the task's done callback.
    await hass.async_block_till_done()
    return await hass.config_entries.flow.async_configure(result["flow_id"])


def _iter_calls(aioclient_mock, method: str, url: str):
    for m, u, body, headers in aioclient_mock.mock_calls:
        if m == method and str(u) == url:
            yield body, headers


def _find_call(aioclient_mock, method: str, url: str) -> dict:
    for body, _headers in _iter_calls(aioclient_mock, method, url):
        if isinstance(body, (bytes, str)):
            body = json.loads(body)
        return body
    raise AssertionError(f"no {method} call to {url}")


def _find_headers(aioclient_mock, method: str, url: str) -> dict:
    for _body, headers in _iter_calls(aioclient_mock, method, url):
        return headers
    raise AssertionError(f"no {method} call to {url}")


# --- reauth ----------------------------------------------------------------


async def test_reauth_offers_key_and_sign_in(hass, config_entry) -> None:
    """A rejected key opens a reauth menu: paste a key or sign in again."""
    config_entry.add_to_hass(hass)

    result = await config_entry.start_reauth_flow(hass)

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "reauth"
    assert set(result["menu_options"]) == {"reauth_confirm", "oauth"}


async def test_reauth_new_key_updates_entry(
    hass, config_entry, aioclient_mock
) -> None:
    """A valid new key replaces the rejected one; the rest of the entry stays."""
    config_entry.add_to_hass(hass)
    aioclient_mock.get(f"{API_BASE}/v1/me", json={"phone": "+48***123"})

    result = await config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "reauth_confirm"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["description_placeholders"]["current_key"] == "pw_…_key"

    with patch("custom_components.pingwa.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_API_KEY: " pw_rotated "}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.data[CONF_API_KEY] == "pw_rotated"
    assert config_entry.data[CONF_WEBHOOK_ID] == WEBHOOK_ID
    assert config_entry.data[CONF_PINGWA_WEBHOOK_ID] == PINGWA_WEBHOOK_ID
    assert config_entry.data[CONF_WEBHOOK_SECRET] == WEBHOOK_SECRET
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


async def test_reauth_rejected_key_shows_error(
    hass, config_entry, aioclient_mock
) -> None:
    """A key pingwa also rejects re-shows the form and keeps the entry."""
    config_entry.add_to_hass(hass)
    aioclient_mock.get(f"{API_BASE}/v1/me", status=401)

    result = await config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "reauth_confirm"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "pw_bad"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": "invalid_auth"}
    assert config_entry.data[CONF_API_KEY] == API_KEY


async def test_reauth_cannot_connect_shows_error(
    hass, config_entry, aioclient_mock
) -> None:
    """A network failure re-shows the form with cannot_connect."""
    config_entry.add_to_hass(hass)
    aioclient_mock.get(f"{API_BASE}/v1/me", exc=aiohttp.ClientError())

    result = await config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "reauth_confirm"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "pw_new"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}
    assert config_entry.data[CONF_API_KEY] == API_KEY


async def test_reauth_sign_in_updates_entry(
    hass,
    config_entry,
    hass_client_no_auth,
    aioclient_mock,
    current_request_with_host,
) -> None:
    """Signing in again stores the new token as the key, no new entry or webhook."""
    hass.config.external_url = EXTERNAL_URL
    hass.config.internal_url = None
    await async_setup_component(hass, "auth", {})
    config_entry.add_to_hass(hass)
    aioclient_mock.post(
        TOKEN_URL,
        json={
            "access_token": "pw_oauth_key",
            "token_type": "Bearer",
            "expires_in": 3153600000,
            "scope": "send inbox",
        },
    )
    aioclient_mock.get(f"{API_BASE}/v1/me", json={"account_id": "acct_1"})

    result = await config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "oauth"}
    )
    assert result["type"] is FlowResultType.EXTERNAL_STEP

    state = config_entry_oauth2_flow._encode_jwt(
        hass, {"flow_id": result["flow_id"], "redirect_uri": OAUTH_REDIRECT}
    )
    client = await hass_client_no_auth()
    resp = await client.get(f"/auth/external/callback?code=abcd&state={state}")
    assert resp.status == 200

    with patch("custom_components.pingwa.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(result["flow_id"])
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.data[CONF_API_KEY] == "pw_oauth_key"
    # An entry from before account_id takes the account of the new key.
    assert config_entry.unique_id == "acct_1"
    assert config_entry.data[CONF_PINGWA_WEBHOOK_ID] == PINGWA_WEBHOOK_ID
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert not any(
        str(url) == f"{API_BASE}/v1/webhooks"
        for _m, url, _b, _h in aioclient_mock.mock_calls
    )


# --- account check ---------------------------------------------------------


def _entry_of(config_entry, unique_id: str):
    """The fixture entry, keyed by a pingwa account id."""
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    return MockConfigEntry(
        domain=DOMAIN,
        title=config_entry.title,
        unique_id=unique_id,
        data=dict(config_entry.data),
    )


async def _reauth_with_key(hass, entry, api_key: str):
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "reauth_confirm"}
    )
    with patch("custom_components.pingwa.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_API_KEY: api_key}
        )
        await hass.async_block_till_done()
    return result


async def test_reauth_refuses_a_key_of_another_account(
    hass, config_entry, aioclient_mock
) -> None:
    """A valid key of a different pingwa account aborts and keeps the old key."""
    entry = _entry_of(config_entry, "acct_1")
    entry.add_to_hass(hass)
    aioclient_mock.get(f"{API_BASE}/v1/me", json={"account_id": "acct_2"})

    result = await _reauth_with_key(hass, entry, "pw_other")

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_account"
    assert entry.data[CONF_API_KEY] == API_KEY
    assert entry.unique_id == "acct_1"


async def test_reauth_accepts_a_key_of_the_same_account(
    hass, config_entry, aioclient_mock
) -> None:
    entry = _entry_of(config_entry, "acct_1")
    entry.add_to_hass(hass)
    aioclient_mock.get(f"{API_BASE}/v1/me", json={"account_id": "acct_1"})

    result = await _reauth_with_key(hass, entry, "pw_rotated")

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_API_KEY] == "pw_rotated"


async def test_reauth_without_account_id_from_pingwa_skips_the_check(
    hass, config_entry, aioclient_mock
) -> None:
    """A pingwa server without account_id cannot be checked: the key is taken."""
    entry = _entry_of(config_entry, "acct_1")
    entry.add_to_hass(hass)
    aioclient_mock.get(f"{API_BASE}/v1/me", json={"phone": "+48***123"})

    result = await _reauth_with_key(hass, entry, "pw_rotated")

    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_API_KEY] == "pw_rotated"
    assert entry.unique_id == "acct_1"


async def test_reauth_legacy_entry_takes_the_account_of_the_key(
    hass, config_entry, aioclient_mock
) -> None:
    config_entry.add_to_hass(hass)
    aioclient_mock.get(f"{API_BASE}/v1/me", json={"account_id": "acct_9"})

    result = await _reauth_with_key(hass, config_entry, "pw_rotated")

    assert result["reason"] == "reauth_successful"
    assert config_entry.unique_id == "acct_9"


async def test_reauth_sign_in_to_another_account_aborts(
    hass,
    config_entry,
    hass_client_no_auth,
    aioclient_mock,
    current_request_with_host,
) -> None:
    hass.config.external_url = EXTERNAL_URL
    hass.config.internal_url = None
    await async_setup_component(hass, "auth", {})
    entry = _entry_of(config_entry, "acct_1")
    entry.add_to_hass(hass)
    aioclient_mock.post(
        TOKEN_URL,
        json={"access_token": "pw_other", "token_type": "Bearer", "expires_in": 60},
    )
    aioclient_mock.get(f"{API_BASE}/v1/me", json={"account_id": "acct_2"})

    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "oauth"}
    )
    state = config_entry_oauth2_flow._encode_jwt(
        hass, {"flow_id": result["flow_id"], "redirect_uri": OAUTH_REDIRECT}
    )
    client = await hass_client_no_auth()
    resp = await client.get(f"/auth/external/callback?code=abcd&state={state}")
    assert resp.status == 200
    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_account"
    assert entry.data[CONF_API_KEY] == API_KEY


async def test_reconfigure_key_refuses_a_key_of_another_account(
    hass, config_entry, aioclient_mock
) -> None:
    entry = _entry_of(config_entry, "acct_1")
    entry.add_to_hass(hass)
    aioclient_mock.get(f"{API_BASE}/v1/me", json={"account_id": "acct_2"})

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "reconfigure_key"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "pw_other"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_account"
    assert entry.data[CONF_API_KEY] == API_KEY


async def test_new_entry_keeps_legacy_id_when_me_is_unreachable(
    hass, hass_client_no_auth, aioclient_mock, current_request_with_host
) -> None:
    """The account id is best effort at setup: the coordinator sets it later."""
    hass.config.external_url = EXTERNAL_URL
    hass.config.internal_url = None
    aioclient_mock.post(
        TOKEN_URL,
        json={"access_token": "pw_oauth_key", "token_type": "Bearer", "expires_in": 60},
    )
    aioclient_mock.get(f"{API_BASE}/v1/me", exc=aiohttp.ClientError())
    aioclient_mock.post(
        f"{API_BASE}/v1/webhooks",
        status=201,
        json={"id": "wh_oauth", "secret": "whsec_oauth"},
    )

    result = await _drive_oauth_to_callback(hass, hass_client_no_auth, query="code=abcd")
    with patch("custom_components.pingwa.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "pingwa_account"

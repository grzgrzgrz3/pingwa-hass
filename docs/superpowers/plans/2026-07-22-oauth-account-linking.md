# Home Assistant OAuth2 Account Linking — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a "Sign in to pingwa" onboarding path to the Home Assistant integration that runs the same OAuth2 + PKCE flow as the n8n node, so the user signs in (Google), picks an existing number, and HA joins that pingwa account.

**Architecture:** pingwa's Authorization Server gains a second allowed public client (`home_assistant`) and returns `expires_in`; HA registers HA 2026.2's built-in `LocalOAuth2ImplementationWithPkce` (no secret) and adds an OAuth branch to the existing config flow that hands the returned `pw_` key to the current transport-setup step. The browser reuses all of pingwa's existing consent/Google/picker pages.

**Tech Stack:** Two git repos. Server: `/home/grzgrzgrz3/git/pingwa/server` (FastAPI, pydantic-settings, pytest; branch `feat/oauth-multi-client`). HA: `/home/grzgrzgrz3/git/pingwa/hass` (Home Assistant custom component, pytest-homeassistant-custom-component; branch `feat/oauth-account-linking`).

**Test commands:**
- Server: `rtk proxy uv run --directory /home/grzgrzgrz3/git/pingwa/server pytest tests/<file> -q`
- HA: `rtk proxy uv run --directory /home/grzgrzgrz3/git/pingwa/hass pytest tests/<file> -q`

**Repo note:** Tasks 1–2 are in the **server** repo. Tasks 3–6 are in the **hass** repo. Do them in order; the HA OAuth tests (Task 5) assume the server contract from Tasks 1–2 but are mocked, so they do not need a live server.

---

## File Structure

**Server (`server/`):**
- Modify `src/pingwa_server/config.py` — add `oauth_as_client_id_set` property + `oauth_as_extra_client_ids` field.
- Modify `src/pingwa_server/oauth_as_api.py` — `_validate_authorize` and `token()` use the set; `token()` mints `name=client_id` and returns `expires_in`.
- Test `tests/test_oauth_as_authorize.py`, `tests/test_oauth_as_token.py` — extend.

**HA (`hass/custom_components/pingwa/`):**
- Modify `const.py` — OAuth endpoint constants.
- Modify `__init__.py` — `async_setup` registering the PKCE implementation.
- Modify `config_flow.py` — base-class swap, `logger`, menu option, `async_step_oauth`, `async_oauth_create_entry`.
- Modify `strings.json` + `translations/en.json` — menu label + OAuth abort reasons.
- Test `tests/test_config_flow.py`, `tests/test_init.py` — extend.

---

## Task 1: Server — accept `home_assistant` as an OAuth client (authorize path)

**Repo:** `/home/grzgrzgrz3/git/pingwa/server`

**Files:**
- Modify: `src/pingwa_server/config.py:87` (add field + property near `oauth_as_client_id`)
- Modify: `src/pingwa_server/oauth_as_api.py:98-103` (`_validate_authorize`)
- Test: `tests/test_oauth_as_authorize.py`

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_oauth_as_authorize.py`:

```python
async def test_authorize_accepts_home_assistant_client(client: httpx.AsyncClient):
    p = _params()
    p["client_id"] = "home_assistant"
    r = await client.get("/oauth/authorize", params=p)
    assert r.status_code == 200


async def test_authorize_still_accepts_n8n_client(client: httpx.AsyncClient):
    r = await client.get("/oauth/authorize", params=_params())  # client_id=n8n
    assert r.status_code == 200


async def test_authorize_rejects_unknown_client(client: httpx.AsyncClient):
    p = _params()
    p["client_id"] = "evil_app"
    r = await client.get("/oauth/authorize", params=p)
    assert r.status_code == 400
```

- [ ] **Step 2: Run to verify failure**

Run: `rtk proxy uv run --directory /home/grzgrzgrz3/git/pingwa/server pytest tests/test_oauth_as_authorize.py -q`
Expected: `test_authorize_accepts_home_assistant_client` FAILS (400, not 200); the other two pass already.

- [ ] **Step 3: Add the allowed-client set to config**

In `src/pingwa_server/config.py`, immediately after line 87 (`oauth_as_client_id: str = "n8n"`), add the field:

```python
    # Additional public clients allowed at /oauth/authorize + /oauth/token beyond
    # oauth_as_client_id (comma-separated). Each is a PKCE public client (no secret).
    # home_assistant = the Home Assistant custom integration's OAuth onboarding.
    oauth_as_extra_client_ids: str = "home_assistant"
```

Then add a property on the `Settings` class (place it after the last field, before the class ends — find the end of the field list and add a method):

```python
    @property
    def oauth_as_client_id_set(self) -> set[str]:
        """All client_ids accepted by the OAuth Authorization Server."""
        extra = {c.strip() for c in self.oauth_as_extra_client_ids.split(",") if c.strip()}
        return {self.oauth_as_client_id} | extra
```

- [ ] **Step 4: Use the set in `_validate_authorize`**

In `src/pingwa_server/oauth_as_api.py`, change `_validate_authorize` (line 100):

```python
    if (response_type != "code" or client_id not in settings.oauth_as_client_id_set
            or not code_challenge or code_challenge_method != "S256"
            or not redirect_uri.startswith("https://") or not _callback_host_is_safe(redirect_uri)):
        raise HTTPException(400, detail={"error": "invalid_request"})
```

- [ ] **Step 5: Run to verify pass**

Run: `rtk proxy uv run --directory /home/grzgrzgrz3/git/pingwa/server pytest tests/test_oauth_as_authorize.py -q`
Expected: all pass, including the two `authorize_direct` and social flows that call `_validate_authorize`.

- [ ] **Step 6: Lint + commit**

```bash
rtk proxy uv run --directory /home/grzgrzgrz3/git/pingwa/server ruff check src/ tests/
git -C /home/grzgrzgrz3/git/pingwa/server add src/pingwa_server/config.py src/pingwa_server/oauth_as_api.py tests/test_oauth_as_authorize.py
git -C /home/grzgrzgrz3/git/pingwa/server commit -m "oauth-as: accept home_assistant public client at /oauth/authorize" -m "Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

## Task 2: Server — token endpoint: multi-client, client-named key, `expires_in`

**Repo:** `/home/grzgrzgrz3/git/pingwa/server`

**Files:**
- Modify: `src/pingwa_server/oauth_as_api.py:170-191` (`token()`)
- Test: `tests/test_oauth_as_token.py`

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_oauth_as_token.py` (imports at top already include `oauth`, `oauth_as`, `SessionLocal`, `User`; add `select` + `ApiKey`):

```python
from sqlalchemy import select

from pingwa_server.models import ApiKey


async def _exchange(client, uid, client_id):
    verifier = oauth.new_code_verifier()
    code = oauth_as.issue_code(uid=uid, cc=oauth.code_challenge(verifier),
                               redirect_uri="https://example.com/cb")
    return await client.post("/oauth/token", data={
        "grant_type": "authorization_code", "code": code,
        "redirect_uri": "https://example.com/cb",
        "code_verifier": verifier, "client_id": client_id})


async def test_token_home_assistant_client_names_key(client: httpx.AsyncClient):
    uid = await _make_user()
    r = await _exchange(client, uid, "home_assistant")
    assert r.status_code == 200
    async with SessionLocal() as s:
        key = (await s.execute(select(ApiKey).where(ApiKey.user_id == uid))).scalars().one()
        assert key.name == "home_assistant"


async def test_token_n8n_client_still_names_key_n8n(client: httpx.AsyncClient):
    uid = await _make_user()
    r = await _exchange(client, uid, "n8n")
    assert r.status_code == 200
    async with SessionLocal() as s:
        key = (await s.execute(select(ApiKey).where(ApiKey.user_id == uid))).scalars().one()
        assert key.name == "n8n"


async def test_token_response_has_positive_int_expires_in(client: httpx.AsyncClient):
    uid = await _make_user()
    r = await _exchange(client, uid, "home_assistant")
    assert r.status_code == 200
    exp = r.json()["expires_in"]
    assert isinstance(exp, int) and exp > 0


async def test_token_rejects_unknown_client(client: httpx.AsyncClient):
    uid = await _make_user()
    r = await _exchange(client, uid, "evil_app")
    assert r.status_code == 400
```

- [ ] **Step 2: Run to verify failure**

Run: `rtk proxy uv run --directory /home/grzgrzgrz3/git/pingwa/server pytest tests/test_oauth_as_token.py -q`
Expected: the four new tests FAIL (`home_assistant` → 400 wrong-client; `expires_in` KeyError; key-name assertions unreached).

- [ ] **Step 3: Update `token()`**

In `src/pingwa_server/oauth_as_api.py`, `token()`:

Change the client check (line 170) from `client_id != settings.oauth_as_client_id` to set membership:

```python
    if grant_type != "authorization_code" or client_id not in settings.oauth_as_client_id_set:
        raise HTTPException(400, detail=_INVALID_GRANT)
```

Change the mint (line 183) to name the key after the client:

```python
        key, _row = await mint_key(session, user, name=client_id)
```

Change the return (line 191) to include `expires_in` (~100 years; `pw_` keys never expire):

```python
    return {"access_token": key, "token_type": "Bearer",
            "expires_in": 3153600000, "scope": "send inbox"}
```

- [ ] **Step 4: Run to verify pass**

Run: `rtk proxy uv run --directory /home/grzgrzgrz3/git/pingwa/server pytest tests/test_oauth_as_token.py -q`
Expected: all pass (existing n8n exchange test still green — it does not assert on key name or expires_in).

- [ ] **Step 5: Full server suite + lint + commit**

```bash
rtk proxy uv run --directory /home/grzgrzgrz3/git/pingwa/server pytest tests/ -q
rtk proxy uv run --directory /home/grzgrzgrz3/git/pingwa/server ruff check src/ tests/
git -C /home/grzgrzgrz3/git/pingwa/server add src/pingwa_server/oauth_as_api.py tests/test_oauth_as_token.py
git -C /home/grzgrzgrz3/git/pingwa/server commit -m "oauth-as: token endpoint multi-client, client-named key, expires_in" -m "Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

## Task 3: HA — OAuth endpoint constants

**Repo:** `/home/grzgrzgrz3/git/pingwa/hass`

**Files:**
- Modify: `custom_components/pingwa/const.py` (after line 8, near `DEFAULT_API_BASE`)
- Test: none (constants asserted indirectly in Task 4/5)

- [ ] **Step 1: Add the constants**

In `custom_components/pingwa/const.py`, immediately after `DEFAULT_API_BASE = "https://pingwa.dev"` (line 8), add:

```python

# OAuth2 account-linking (public PKCE client; mirrors the n8n node's flow).
OAUTH_CLIENT_ID = "home_assistant"
AUTHORIZE_URL = f"{DEFAULT_API_BASE}/oauth/authorize"
TOKEN_URL = f"{DEFAULT_API_BASE}/oauth/token"
```

- [ ] **Step 2: Verify import**

Run: `rtk proxy uv run --directory /home/grzgrzgrz3/git/pingwa/hass python -c "from custom_components.pingwa.const import OAUTH_CLIENT_ID, AUTHORIZE_URL, TOKEN_URL; print(AUTHORIZE_URL)"`
Expected: prints `https://pingwa.dev/oauth/authorize`

- [ ] **Step 3: Commit**

```bash
git -C /home/grzgrzgrz3/git/pingwa/hass add custom_components/pingwa/const.py
git -C /home/grzgrzgrz3/git/pingwa/hass commit -m "const: add OAuth2 endpoint constants" -m "Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

## Task 4: HA — register the PKCE implementation in `async_setup`

**Repo:** `/home/grzgrzgrz3/git/pingwa/hass`

**Files:**
- Modify: `custom_components/pingwa/__init__.py` (add `async_setup`; add imports)
- Test: `tests/test_init.py`

- [ ] **Step 1: Write the failing test**

Add to `tests/test_init.py`:

```python
async def test_async_setup_registers_oauth_implementation(hass):
    from homeassistant.setup import async_setup_component
    from homeassistant.helpers import config_entry_oauth2_flow
    from custom_components.pingwa.const import DOMAIN

    assert await async_setup_component(hass, DOMAIN, {})
    impls = await config_entry_oauth2_flow.async_get_implementations(hass, DOMAIN)
    assert len(impls) == 1
    impl = next(iter(impls.values()))
    assert impl.client_id == "home_assistant"
    assert impl.client_secret == ""  # public client: no secret is sent
```

- [ ] **Step 2: Run to verify failure**

Run: `rtk proxy uv run --directory /home/grzgrzgrz3/git/pingwa/hass pytest tests/test_init.py::test_async_setup_registers_oauth_implementation -q`
Expected: FAIL — `async_get_implementations` returns 0 (no `async_setup` yet).

- [ ] **Step 3: Add `async_setup`**

In `custom_components/pingwa/__init__.py`:

Add to the imports (after the existing `from homeassistant.helpers.aiohttp_client import async_get_clientsession` line):

```python
from homeassistant.helpers import config_entry_oauth2_flow
from homeassistant.helpers.typing import ConfigType
```

Add these names to the `from .const import (...)` block: `AUTHORIZE_URL`, `OAUTH_CLIENT_ID`, `TOKEN_URL`.

Add the function just before `async_setup_entry` (after the `PingwaConfigEntry` type alias, ~line 67):

```python
async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the pingwa OAuth2 PKCE implementation (public client, no secret).

    A static implementation (not application_credentials) so the user never
    pastes a client id or secret: the client is public and PKCE-protected, so a
    shipped secret would only leak. Mirrors the n8n node's public `pkce` client.
    """
    config_entry_oauth2_flow.async_register_implementation(
        hass,
        DOMAIN,
        config_entry_oauth2_flow.LocalOAuth2ImplementationWithPkce(
            hass,
            DOMAIN,
            OAUTH_CLIENT_ID,
            client_secret="",
            authorize_url=AUTHORIZE_URL,
            token_url=TOKEN_URL,
        ),
    )
    return True
```

- [ ] **Step 4: Run to verify pass**

Run: `rtk proxy uv run --directory /home/grzgrzgrz3/git/pingwa/hass pytest tests/test_init.py -q`
Expected: all pass.

- [ ] **Step 5: Lint + commit**

```bash
rtk proxy uv run --directory /home/grzgrzgrz3/git/pingwa/hass ruff check custom_components/ tests/
git -C /home/grzgrzgrz3/git/pingwa/hass add custom_components/pingwa/__init__.py tests/test_init.py
git -C /home/grzgrzgrz3/git/pingwa/hass commit -m "init: register OAuth2 PKCE implementation in async_setup" -m "Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

## Task 5: HA — add the OAuth branch to the config flow

**Repo:** `/home/grzgrzgrz3/git/pingwa/hass`

**Files:**
- Modify: `custom_components/pingwa/config_flow.py` (base class, `logger`, `async_step_user` menu, `async_step_oauth`, `async_oauth_create_entry`)
- Test: `tests/test_config_flow.py`

**Context:** The existing `PingwaConfigFlow(ConfigFlow, domain=DOMAIN)` keeps all its steps. We change only the base class to `AbstractOAuth2FlowHandler` (itself a `ConfigFlow`), add the OAuth entry points, and route the resulting `pw_` key into the existing `async_step_finish`. In the HA test environment there is no external URL, so `async_step_finish` lands on `_create_poll_entry` (no webhook network needed).

- [ ] **Step 1a: Update the shared `_open_menu` helper for the new menu option**

The existing `_open_menu` helper (near line 66) asserts the exact menu set `{"register", "apikey"}`. Adding `oauth` breaks it and every test that calls it. Change that one assertion:

```python
    assert set(result["menu_options"]) == {"oauth", "register", "apikey"}
```

This single edit fixes all existing register/apikey tests that route through `_open_menu`.

- [ ] **Step 1b: Write the failing OAuth tests**

Add to `tests/test_config_flow.py` (add imports at top: `from homeassistant.helpers import config_entry_oauth2_flow`, `from homeassistant.setup import async_setup_component`). Add module constants near the other URL constants (top of file):

```python
TOKEN_URL = f"{API_BASE}/oauth/token"
# HA generates this redirect when external_url is set and My HA is off.
OAUTH_REDIRECT = f"{EXTERNAL_URL}/auth/external/callback"
```

Tests:

```python
async def test_user_menu_offers_oauth(hass) -> None:
    await async_setup_component(hass, DOMAIN, {})
    result = await _init_flow(hass)
    assert result["type"] is FlowResultType.MENU
    assert "oauth" in result["menu_options"]


async def _drive_oauth_to_callback(hass, hass_client_no_auth, *, query: str):
    """Start the OAuth flow, ride the external step, hit the callback view.

    Returns the flow result sitting at the external-step boundary (ready for a
    final async_configure). `query` is the callback query string (code or error).
    """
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
    await async_setup_component(hass, DOMAIN, {})
    hass.config.external_url = EXTERNAL_URL
    hass.config.internal_url = None

    # Token exchange returns the pingwa key; finish registers a webhook
    # (external_url is public https, so async_step_finish takes the webhook path).
    aioclient_mock.post(
        TOKEN_URL,
        json={
            "access_token": "pw_oauth_key",
            "token_type": "Bearer",
            "expires_in": 3153600000,
            "scope": "send inbox",
        },
    )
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

    result = await _drive_oauth_to_callback(
        hass, hass_client_no_auth, query="code=abcd"
    )
    with patch("custom_components.pingwa.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.CREATE_ENTRY
    data = result["data"]
    assert data[CONF_API_KEY] == "pw_oauth_key"
    assert data[CONF_API_BASE] == API_BASE
    assert data[CONF_TRANSPORT] == TRANSPORT_WEBHOOK
    assert data[CONF_PINGWA_WEBHOOK_ID] == "wh_oauth"

    # The token request carried the PKCE verifier and NO client_secret.
    method, url, body, headers = _find_call_full(aioclient_mock, "POST", TOKEN_URL)
    assert "code_verifier" in body
    assert "client_secret" not in body


async def test_oauth_rejected_aborts(
    hass, hass_client_no_auth, aioclient_mock, current_request_with_host
) -> None:
    await async_setup_component(hass, DOMAIN, {})
    hass.config.external_url = EXTERNAL_URL
    hass.config.internal_url = None

    result = await _drive_oauth_to_callback(
        hass, hass_client_no_auth, query="error=access_denied"
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "user_rejected_authorize"
```

The `_find_call_full` helper (returns the full `(method, url, body, headers)` tuple with the body parsed as a form dict) may not exist yet. If the file has a `_find_call`/`_find_headers` helper, add a sibling:

```python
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
```

(The token request is form-encoded, not JSON — `LocalOAuth2Implementation._token_request` posts `data=`, so parse it as a query string.)

- [ ] **Step 2: Run to verify failure**

Run: `rtk proxy uv run --directory /home/grzgrzgrz3/git/pingwa/hass pytest tests/test_config_flow.py -q -k oauth`
Expected: FAIL — `oauth` not in menu; no `async_step_oauth`.

- [ ] **Step 3: Swap the base class and imports**

In `custom_components/pingwa/config_flow.py`:

Replace the `from homeassistant.config_entries import ConfigFlow, ConfigFlowResult` import with:

```python
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.helpers import config_entry_oauth2_flow
```

Add `DEFAULT_API_BASE` to the `from .const import (...)` block (it is already imported via `DEFAULT_API_BASE` — confirm; if not present, add it).

Change the class declaration (line 60):

```python
class PingwaConfigFlow(
    config_entry_oauth2_flow.AbstractOAuth2FlowHandler, domain=DOMAIN
):
    """Handle the pingwa config flow."""

    VERSION = 1

    @property
    def logger(self) -> logging.Logger:
        """Return the logger for the OAuth base handler."""
        return _LOGGER
```

Note: `AbstractOAuth2FlowHandler.__init__` sets `self.external_data`/`self.flow_impl`. Keep the existing `__init__` but call `super().__init__()` first:

```python
    def __init__(self) -> None:
        """Initialise per-flow state."""
        super().__init__()
        self._api_base = DEFAULT_API_BASE
        # ... (rest of the existing __init__ body unchanged)
```

- [ ] **Step 4: Add `oauth` to the menu**

In `async_step_user`, change the menu to list `oauth` first:

```python
        return self.async_show_menu(
            step_id="user",
            menu_options=["oauth", "register", "apikey"],
        )
```

- [ ] **Step 5: Add `async_step_oauth` and `async_oauth_create_entry`**

Add these two methods to the class (e.g. right after `async_step_user`):

```python
    async def async_step_oauth(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Enter the OAuth2 browser flow (pingwa consent + Google + number picker)."""
        return await self.async_step_pick_implementation()

    async def async_oauth_create_entry(self, data: dict[str, Any]) -> ConfigFlowResult:
        """Called by the OAuth base handler after a successful token exchange.

        The access token IS the pingwa API key. Store it and continue to the
        shared transport-setup step, exactly like the register/apikey paths.
        """
        self._api_key = data["token"]["access_token"]
        self._api_base = DEFAULT_API_BASE
        return await self.async_step_finish()
```

- [ ] **Step 6: Run to verify pass**

Run: `rtk proxy uv run --directory /home/grzgrzgrz3/git/pingwa/hass pytest tests/test_config_flow.py -q`
Expected: all pass — the three new OAuth tests AND every existing register/apikey/reconfigure test (base-class swap must not regress them).

- [ ] **Step 7: Lint + commit**

```bash
rtk proxy uv run --directory /home/grzgrzgrz3/git/pingwa/hass ruff check custom_components/ tests/
git -C /home/grzgrzgrz3/git/pingwa/hass add custom_components/pingwa/config_flow.py tests/test_config_flow.py
git -C /home/grzgrzgrz3/git/pingwa/hass commit -m "config_flow: add OAuth2 account-linking onboarding path" -m "Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

## Task 6: HA — strings + translations for the OAuth path

**Repo:** `/home/grzgrzgrz3/git/pingwa/hass`

**Files:**
- Modify: `custom_components/pingwa/strings.json`
- Modify: `custom_components/pingwa/translations/en.json`
- Test: `tests/test_config_flow.py` (a JSON-shape guard)

- [ ] **Step 1: Write the failing test**

Add to `tests/test_config_flow.py`:

```python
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
```

- [ ] **Step 2: Run to verify failure**

Run: `rtk proxy uv run --directory /home/grzgrzgrz3/git/pingwa/hass pytest tests/test_config_flow.py::test_strings_have_oauth_menu_and_aborts -q`
Expected: FAIL — `oauth` menu key and OAuth abort reasons absent.

- [ ] **Step 3: Edit `strings.json`**

In `custom_components/pingwa/strings.json`:

Change `config.step.user` to add the oauth option and reword the description:

```json
      "user": {
        "title": "Connect pingwa",
        "description": "How would you like to connect? Sign in to link an existing pingwa account and pick a number, register a brand-new account on WhatsApp, or paste an existing pingwa API key.",
        "menu_options": {
          "oauth": "Sign in to pingwa (recommended)",
          "register": "Register a new account on WhatsApp",
          "apikey": "I already have a pingwa API key"
        }
      },
```

Add these keys to the existing `config.abort` object (alongside `already_configured` etc.):

```json
      "no_url_available": "Home Assistant has no public URL for the sign-in redirect. Enable Home Assistant Cloud (Nabu Casa) or keep My Home Assistant on, or use \"Register a new account\" instead (no public URL needed).",
      "user_rejected_authorize": "Sign-in was cancelled. Start again to retry. [{error}]",
      "oauth_failed": "Could not finish sign-in with pingwa. Start again to retry.",
      "oauth_timeout": "Sign-in with pingwa timed out. Start again to retry.",
      "oauth_unauthorized": "pingwa rejected the sign-in. Start again to retry.",
      "oauth_error": "Sign-in returned an unexpected response. Start again to retry.",
      "authorize_url_timeout": "Timed out building the sign-in link. Start again to retry.",
      "oauth_implementation_unavailable": "The pingwa sign-in provider is not available. Restart Home Assistant and try again."
```

- [ ] **Step 4: Mirror into `translations/en.json`**

Apply the exact same two edits (the reworded `user` step + the added `abort` keys) to `custom_components/pingwa/translations/en.json`. The two files must stay identical for the `config` block.

- [ ] **Step 5: Run to verify pass**

Run: `rtk proxy uv run --directory /home/grzgrzgrz3/git/pingwa/hass pytest tests/test_config_flow.py -q`
Expected: all pass, including the new JSON guard.

- [ ] **Step 6: Commit**

```bash
git -C /home/grzgrzgrz3/git/pingwa/hass add custom_components/pingwa/strings.json custom_components/pingwa/translations/en.json tests/test_config_flow.py
git -C /home/grzgrzgrz3/git/pingwa/hass commit -m "strings: OAuth sign-in menu option + abort reasons" -m "Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

## Task 7: Full suites green on both repos

**Repos:** both

- [ ] **Step 1: Server suite**

Run: `rtk proxy uv run --directory /home/grzgrzgrz3/git/pingwa/server pytest tests/ -q`
Expected: all pass.

- [ ] **Step 2: HA suite**

Run: `rtk proxy uv run --directory /home/grzgrzgrz3/git/pingwa/hass pytest tests/ -q`
Expected: all pass.

- [ ] **Step 3: Lint both**

Run: `rtk proxy uv run --directory /home/grzgrzgrz3/git/pingwa/server ruff check src/ tests/`
Run: `rtk proxy uv run --directory /home/grzgrzgrz3/git/pingwa/hass ruff check custom_components/ tests/`
Expected: clean.

---

## Notes for the implementer

- **Do not** touch pingwa's consent/Google/picker/verify pages — the browser reuses them unchanged.
- The server change ships the `home_assistant` client via the release pipeline (`server/scripts/release.sh`) — that is a **separate** step the human runs after these tasks land; do not run it. The HA integration reads `pingwa.dev`, so its OAuth path only works end-to-end once the server change is on prod.
- `LocalOAuth2ImplementationWithPkce` and `AbstractOAuth2FlowHandler` are from `homeassistant.helpers.config_entry_oauth2_flow` (HA 2026.2.3, already installed in `hass/.venv`). No new dependency.
- If the base-class swap makes an existing config-flow test fail because the flow now has extra OAuth steps, fix the test to match the new menu order (`oauth` is first) — do not remove OAuth from the menu.

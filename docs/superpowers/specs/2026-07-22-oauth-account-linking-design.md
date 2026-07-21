# Home Assistant OAuth2 Account Linking — Design

**Goal:** Give the Home Assistant integration a third onboarding path — "Sign in to
pingwa" — that runs the *same* OAuth2 + PKCE flow the n8n node uses, so a user signs
in (Google), picks an existing pingwa number, and HA joins that account instead of
spawning a fresh standalone one.

**Architecture:** The browser redirect does the heavy lifting. HA opens pingwa's
existing `/oauth/authorize` in a browser; pingwa serves its own consent, Google
sign-in, and number-picker pages; pingwa redirects the authorization code back through
`my.home-assistant.io`; HA exchanges it (PKCE, no secret) for the `pw_` key and feeds
that key into the integration's existing transport-setup step. HA renders none of
pingwa's pages — account linking and the picker come for free by delegating to the
browser.

**Tech Stack:** pingwa server (FastAPI OAuth2 Authorization Server, already built).
Home Assistant `homeassistant.helpers.config_entry_oauth2_flow` — HA 2026.2 ships
`LocalOAuth2ImplementationWithPkce`, so there is **no custom OAuth protocol code**; the
work is wiring built-in classes into the existing config flow.

---

## Background — current state

The HA integration (`hass/custom_components/pingwa/`, v0.3.1) already onboards two ways
via `config_flow.py`:

1. **register** — POST `/v1/registrations` (code-first, no phone), poll, confirm the
   verified number, claim a `pw_` key. Always creates a **new standalone account**.
2. **apikey** — paste an existing `pw_` key.

Both end in `async_step_finish`, which picks a transport (webhook if a public HTTPS URL
exists, else poll) and creates the single-instance config entry.

The n8n node authenticates completely differently: OAuth2 `authorization_code` + PKCE,
public client `n8n`, no secret (`n8n-nodes/credentials/PingwaOAuth2Api.credentials.ts`:
`grantType: 'pkce'`, `clientId: 'n8n'`). pingwa's Authorization Server
(`server/src/pingwa_server/oauth_as_api.py`) serves the consent/Google/picker pages and
issues the code; `/oauth/token` exchanges it for a `pw_` key.

**The gap OAuth closes:** the native HA `register` path can only make a new account. It
cannot let a returning user authenticate as an existing account owner and pick a number
already on that account. Only the OAuth flow (Google sign-in in the browser) can, and it
is exactly the flow n8n already uses.

## The OAuth flow (data flow)

```
HA config flow → user picks "Sign in to pingwa"
  → HA base handler builds authorize URL and opens the browser:
      https://pingwa.dev/oauth/authorize
        ?response_type=code
        &client_id=home_assistant
        &redirect_uri=https://my.home-assistant.io/redirect/oauth
        &state=<jwt: flow_id + redirect_uri>
        &code_challenge=<S256>&code_challenge_method=S256
  → pingwa serves consent → Google sign-in → number picker   (ALL existing pages)
  → pingwa redirects code back via my.home-assistant.io → HA local callback view
  → HA POST https://pingwa.dev/oauth/token
        grant_type=authorization_code, code=…, code_verifier=…, client_id=home_assistant
        (NO client_secret)
  → pingwa returns {access_token: "pw_…", token_type: "Bearer", scope, expires_in}
  → HA extracts access_token → CONF_API_KEY → async_step_finish (webhook/poll setup)
  → single-instance config entry created
```

`redirect_uri` is `https://my.home-assistant.io/redirect/oauth` (HA's account-linking
relay). It is public HTTPS, so it already passes pingwa's `_callback_host_is_safe` and
`_validate_authorize` checks with no server allowlist change. The relay works even for a
LAN-only HA (it bounces through the public relay, then deep-links back to the local
instance), as long as "My Home Assistant" is enabled (HA default).

## Component 1 — pingwa server changes

Two small changes, both in the Authorization Server. No new pages, no new endpoints.

### 1a. Accept a second client_id

`config.py` today: `oauth_as_client_id: str = "n8n"`. Change to accept a set:

- Keep `oauth_as_client_id: str = "n8n"` (primary/back-compat).
- Add `oauth_as_extra_client_ids: str = "home_assistant"` (comma-separated).
- Add a computed helper on the settings object returning the allowed set:
  `{oauth_as_client_id} | {c.strip() for c in oauth_as_extra_client_ids.split(",") if c.strip()}`.

`oauth_as_api.py`:
- `_validate_authorize`: replace `client_id != settings.oauth_as_client_id` with
  `client_id not in settings.oauth_as_client_id_set`.
- `token()`: replace the same equality check with set membership; mint the key with
  `name=client_id` (so the user's key list distinguishes `home_assistant` from `n8n`)
  instead of the hardcoded `name="n8n"`.

Redirect handling is unchanged — any public-HTTPS host is already accepted; the
consent screen naming the host remains the phishing control.

### 1b. Add `expires_in` to the token response

HA's `config_entry_oauth2_flow.async_step_creation` **aborts with `oauth_error` if
`expires_in` is absent** (`config_entry_oauth2_flow.py:470`). pingwa currently returns
`{access_token, token_type, scope}` with no `expires_in`.

`token()` adds `"expires_in": 3153600000` (~100 years). `pw_` keys never expire, so a
huge value is truthful. There is no `refresh_token` and none is added.

**n8n impact: none in practice.** n8n's `oAuth2Api` credential tolerated the missing
field before; with a 100-year expiry and no `refresh_token` it never triggers a refresh.

## Component 2 — Home Assistant integration changes

### 2a. `const.py`

Add derived OAuth endpoint constants:

```python
OAUTH_CLIENT_ID = "home_assistant"
AUTHORIZE_URL = f"{DEFAULT_API_BASE}/oauth/authorize"
TOKEN_URL = f"{DEFAULT_API_BASE}/oauth/token"
```

### 2b. `__init__.py` — register the PKCE implementation

Add an `async_setup(hass, config)` (component-level, runs at HA start before any config
flow) that registers a static public-client PKCE implementation:

```python
from homeassistant.helpers import config_entry_oauth2_flow
from .const import AUTHORIZE_URL, DOMAIN, OAUTH_CLIENT_ID, TOKEN_URL

async def async_setup(hass, config):
    config_entry_oauth2_flow.async_register_implementation(
        hass,
        DOMAIN,
        config_entry_oauth2_flow.LocalOAuth2ImplementationWithPkce(
            hass, DOMAIN, OAUTH_CLIENT_ID,
            client_secret="",            # public client: no secret is sent
            authorize_url=AUTHORIZE_URL,
            token_url=TOKEN_URL,
        ),
    )
    return True
```

`LocalOAuth2Implementation._token_request` only sends `client_secret` when it is truthy
(`config_entry_oauth2_flow.py:230`), so `client_secret=""` yields a pure PKCE public
client. `LocalOAuth2ImplementationWithPkce` generates the `code_verifier`, computes the
S256 `code_challenge`, and includes the verifier in the token request automatically.

### 2c. `config_flow.py` — add the OAuth path

- Change the base class:
  `class PingwaConfigFlow(config_entry_oauth2_flow.AbstractOAuth2FlowHandler, domain=DOMAIN)`.
  `AbstractOAuth2FlowHandler` is itself a `ConfigFlow`, so the existing `register`,
  `apikey`, `confirm`, `verify`, `finish`, and all `reconfigure_*` steps stay verbatim.
- Add the required `logger` property returning the module logger.
- `async_step_user`: add `"oauth"` as the first menu option; keep `register` and
  `apikey`. Set the single-instance `unique_id` here as today.
- Add `async_step_oauth` that enters the base OAuth machinery:
  `return await self.async_step_pick_implementation()`. With exactly one registered
  implementation and a live user request, the base handler auto-selects it and opens the
  browser (`async_step_pick_implementation` → `async_step_auth`).
- Override `async_oauth_create_entry(data)` (called by the base handler after a
  successful token exchange): pull the key and hand off to the existing finish step:

  ```python
  async def async_oauth_create_entry(self, data):
      await self.async_set_unique_id(UNIQUE_ID)
      self._abort_if_unique_id_configured()
      self._api_key = data["token"]["access_token"]
      self._api_base = DEFAULT_API_BASE
      return await self.async_step_finish()
  ```

  This reuses `async_step_finish` unchanged: transport selection, webhook registration,
  entry creation. The rest of `data["token"]` (token_type, scope, expires_in) is
  discarded — pingwa auth is a non-expiring Bearer `pw_` key, so HA never uses its
  `OAuth2Session`.

### 2d. `strings.json` + `translations/en.json`

- `step.user.menu_options.oauth`: `"Sign in to pingwa (recommended)"`.
- Reword `step.user.description` to name three paths and note sign-in links to an
  existing account.
- Add OAuth abort reasons: `no_url_available`, `authorize_url_timeout`,
  `user_rejected_authorize`, `oauth_failed`, `oauth_timeout`, `oauth_unauthorized`,
  `oauth_error`, `oauth_implementation_unavailable` — short, user-facing copy. (Most are
  raised by the base handler; HA shows the domain's translation when present.)

## Edge cases & error handling

- **No public callback URL** (LAN-only HA with "My Home Assistant" disabled):
  `async_generate_authorize_url` raises `NoURLAvailableError`; the base handler aborts
  `no_url_available`. The `register` and `apikey` paths still work with no public URL, so
  onboarding is never blocked — the menu copy points the user there.
- **User cancels consent:** pingwa redirects with `?error=...`; base handler routes to
  `async_step_authorize_rejected` → abort `user_rejected_authorize`.
- **Key limit reached** at token mint: pingwa returns HTTP 400 `key_limit`;
  `async_step_creation` catches the `ClientResponseError` and aborts `oauth_failed`.
  (The user revokes a key in the pingwa panel and retries.)
- **Single instance preserved:** `async_oauth_create_entry` sets `unique_id` and calls
  `_abort_if_unique_id_configured`, matching the other paths (`already_configured`).
- **Token missing `access_token`:** guarded — treat as `oauth_failed` (defensive; should
  not happen once 1b ships).

## Testing

**pingwa server** (`server/tests/`):
- `home_assistant` client_id is accepted by `/oauth/authorize` and `/oauth/token`;
  `n8n` still works; an unknown client_id still returns 400.
- `/oauth/token` response includes `expires_in` (and it is a positive int).
- Minted key name equals the request's `client_id` (`home_assistant` vs `n8n`).
- Extend the existing `test_oauth_as_authorize.py` / token tests rather than adding a
  parallel suite; keep every current n8n assertion green.

**HA integration** (`hass/tests/test_config_flow.py`):
- OAuth happy path: mock the external auth step and the `/oauth/token` response
  (`access_token=pw_…`, `expires_in`), assert the flow reaches `finish`, that
  `CONF_API_KEY` holds the returned key, and a single entry is created.
- `no_url_available` abort when no public URL is available.
- `user_rejected_authorize` abort when the redirect carries `error`.
- Existing `register` and `apikey` tests stay unchanged and green (base-class swap must
  not regress them).
- Follow HA's config-flow OAuth test pattern (`hass_client_no_auth`, `aioclient_mock`,
  `current_request_with_host`) used across core integrations.

## Out of scope

- No change to pingwa's consent / Google / picker / verify pages — reused as-is.
- No `application_credentials` UI (the user never pastes a client id or secret; the
  public client is registered statically in code).
- No `refresh_token` handling — `pw_` keys do not expire.
- Apple / other social providers on the consent page — orthogonal, tracked separately.

## Resolved decisions

1. **Distinct `home_assistant` client_id** (not reusing `n8n`): the minted key is named
   after the client, so the user's key list in the pingwa panel shows which integration
   owns which key. Cost is widening one equality check to set membership.
2. **Huge `expires_in` on the shared token endpoint** (not an HA-only workaround): makes
   the endpoint OAuth2-compliant for any client, is truthful (keys never expire), and
   leaves n8n unaffected.
3. **PKCE public client, no secret** (not a confidential client + `application_credentials`):
   a shipped secret in the open-source HACS repo would leak — the same reason pingwa
   chose PKCE for the public npm n8n node. HA 2026.2's built-in
   `LocalOAuth2ImplementationWithPkce` makes this the lower-code option anyway.

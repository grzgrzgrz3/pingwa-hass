"""Constants for the pingwa integration."""

from __future__ import annotations

DOMAIN = "pingwa"

# Default pingwa API base URL. Overridable in tests, but not exposed in the UI.
DEFAULT_API_BASE = "https://pingwa.dev"

# The page with every plan, linked from the last screen of the setup.
PLANS_URL = f"{DEFAULT_API_BASE}/pricing"
# Plan names in GET /v1/me.
FREE_PLAN = "free"
PRO_PLAN = "pro"

# OAuth2 account-linking (public PKCE client; mirrors the n8n node's flow).
OAUTH_CLIENT_ID = "home_assistant"
AUTHORIZE_URL = f"{DEFAULT_API_BASE}/oauth/authorize"
TOKEN_URL = f"{DEFAULT_API_BASE}/oauth/token"

# HA event fired when pingwa delivers an inbound (reply) message.
EVENT_REPLY = "pingwa_reply"

# Fields carried on the EVENT_REPLY event. Both transports (webhook + poll)
# MUST fire this exact field set so downstream automations/services never see
# a difference between them.
EVENT_FIELDS = (
    "message_id",
    "body",
    "button_id",
    "reply_to_message_id",
    "window_open",
    "created_at",
)

# HA event fired when a pingwa action is tapped (server event action_triggered),
# from the webhook (an action whose target_url is this HA) or, with the
# listener on, from the pull path (an action without target_url).
EVENT_ACTION = "pingwa_action"
# The server's event name on an action delivery.
ACTION_TRIGGERED = "action_triggered"
# A signed action body older (or newer) than this is a replay: the window the
# server's own receiver example (/control) uses. Seconds.
ACTION_MAX_AGE = 300
# How many recent run ids are remembered to fire once per run.
RECENT_RUNS_MAX = 512

# Config entry options keys.
# Actions whose deliveries this HA verifies: {action_id: {"label", "secret"}},
# plus "script" (an entity id) when a tap on it runs a script.
# The secret is the action's own signing secret (whsec_...), returned by pingwa
# only when the action is created; never the reply-webhook secret.
CONF_ACTIONS = "actions"
# Whether HA long-polls GET /v1/actions/events (pull actions, no public URL).
CONF_LISTEN_ACTIONS = "listen_actions"

# Config entry data keys.
CONF_API_KEY = "api_key"
CONF_API_BASE = "api_base"
CONF_WEBHOOK_ID = "webhook_id"
CONF_PINGWA_WEBHOOK_ID = "pingwa_webhook_id"
CONF_WEBHOOK_SECRET = "webhook_secret"
# Full public URL registered with pingwa for inbound deliveries. None for the
# API-key-only path where no webhook was registered.
CONF_WEBHOOK_URL = "webhook_url"

# How inbound replies reach HA. "webhook": pingwa pushes to a public HTTPS URL
# (lower latency, needs a public URL). "poll": HA long-polls GET /v1/inbox
# (works on any LAN-only HA, no public URL required).
CONF_TRANSPORT = "transport"
TRANSPORT_WEBHOOK = "webhook"
TRANSPORT_POLL = "poll"
# Entries created before the poll transport existed have no CONF_TRANSPORT key;
# they are always webhook installs.
DEFAULT_TRANSPORT = TRANSPORT_WEBHOOK
# ISO-8601 inbox cursor for the poll transport; persisted so replies are not
# replayed across restarts. Absent for webhook installs.
CONF_CURSOR = "cursor"

# Poll transport tuning.
# Long-poll wait requested from GET /v1/inbox (seconds); the server clamps it.
INBOX_WAIT = 25
# Extra HTTP client timeout on top of the long-poll wait so the request
# outlives the server-side wait instead of racing it.
INBOX_HTTP_MARGIN = 10
# Error backoff bounds for the poll loop (seconds).
INBOX_INITIAL_BACKOFF = 5.0
INBOX_MAX_BACKOFF = 300.0

# Delivery signature header sent by pingwa.
SIGNATURE_HEADER = "X-Pingwa-Signature"
SIGNATURE_PREFIX = "sha256="

# Maximum accepted webhook delivery body. pingwa payloads are tiny; anything
# larger is rejected before the body is read (pre-auth DoS guard).
MAX_BODY_BYTES = 256 * 1024

# Config flow: onboarding.
# Name attached to a newly minted key when registering by phone number.
DEFAULT_KEY_NAME = "home-assistant"
# How often the verify step polls the registration status (seconds).
POLL_INTERVAL = 3.0
# Wall-clock cap on the verify polling loop (seconds) before giving up.
VERIFY_TIMEOUT = 300.0

# Services.
SERVICE_ASK = "ask"
ATTR_TEXT = "text"
ATTR_BUTTONS = "buttons"
ATTR_TIMEOUT = "timeout"

SERVICE_CREATE_ACTION = "create_action"
SERVICE_CREATE_GUEST = "create_guest"
SERVICE_REMOVE_GUEST = "remove_guest"

# Default /v1/ask wait when the caller does not pass a timeout (seconds).
DEFAULT_ASK_TIMEOUT = 300

# Who a send goes to (`to` of POST /v1/notify and /v1/ask): "me" (the server
# default: this number's own phone), "team" (it plus every active member of
# the team) or a list of member ids / names / "me" (at most TO_MAX).
ATTR_TO = "to"
TO_ME = "me"
TO_TEAM = "team"
TO_MAX = 25
# Options key: who notify.pingwa sends to ("team" or a list; absent = "me").
CONF_NOTIFY_TO = "notify_to"

# unique_id of entries made before GET /v1/me returned account_id. Such an
# entry takes its account id at the first successful /v1/me poll.
LEGACY_UNIQUE_ID = "pingwa_account"

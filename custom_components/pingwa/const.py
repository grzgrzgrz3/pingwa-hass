"""Constants for the pingwa integration."""

from __future__ import annotations

DOMAIN = "pingwa"

# Default pingwa API base URL. Overridable in tests, but not exposed in the UI.
DEFAULT_API_BASE = "https://pingwa.dev"

# HA event fired when pingwa delivers an inbound (reply) message.
EVENT_REPLY = "pingwa_reply"

# Config entry data keys.
CONF_API_KEY = "api_key"
CONF_API_BASE = "api_base"
CONF_WEBHOOK_ID = "webhook_id"
CONF_PINGWA_WEBHOOK_ID = "pingwa_webhook_id"
CONF_WEBHOOK_SECRET = "webhook_secret"
# Full public URL registered with pingwa for inbound deliveries. None for the
# API-key-only path where no webhook was registered.
CONF_WEBHOOK_URL = "webhook_url"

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

# Default /v1/ask wait when the caller does not pass a timeout (seconds).
DEFAULT_ASK_TIMEOUT = 300

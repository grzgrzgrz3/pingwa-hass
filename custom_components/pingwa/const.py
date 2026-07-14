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

# Delivery signature header sent by pingwa.
SIGNATURE_HEADER = "X-Pingwa-Signature"
SIGNATURE_PREFIX = "sha256="

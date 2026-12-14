"""Config-entry diagnostics for the pingwa integration."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .const import (
    CONF_API_KEY,
    CONF_CURSOR,
    CONF_PINGWA_WEBHOOK_ID,
    CONF_WEBHOOK_ID,
    CONF_WEBHOOK_SECRET,
    CONF_WEBHOOK_URL,
)

# Redacted anywhere in the payload (async_redact_data recurses), since
# diagnostics downloads are often pasted into public bug reports:
# - secrets: the API key and the webhook signing secret;
# - the webhook id, and the URL that carries it: whoever has it can post to
#   this Home Assistant's webhook;
# - the ids and contact data of the account and the person.
TO_REDACT = {
    CONF_API_KEY,
    CONF_WEBHOOK_SECRET,
    CONF_WEBHOOK_ID,
    CONF_WEBHOOK_URL,
    CONF_PINGWA_WEBHOOK_ID,
    CONF_CURSOR,
    "account_id",
    "wa_user_id",
    "email",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant,
    entry,  # PingwaConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a pingwa config entry."""
    coordinator = getattr(entry.runtime_data, "coordinator", None)
    me = coordinator.data if coordinator is not None else None
    billing = me.get("billing") if isinstance(me, dict) else None
    if isinstance(billing, dict) and "options" in billing:
        # A buy link pays for the number with no login.
        me = {
            **me,
            "billing": {
                **billing,
                "options": async_redact_data(billing.get("options"), {"url"}),
            },
        }
    return async_redact_data(
        {"entry_data": dict(entry.data), "me": me},
        TO_REDACT,
    )

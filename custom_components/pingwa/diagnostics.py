"""Config-entry diagnostics for the pingwa integration."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .const import CONF_API_KEY, CONF_WEBHOOK_SECRET

# Redacted anywhere in the payload (async_redact_data recurses): secrets from
# entry.data plus the account email from the /v1/me block, since diagnostics
# downloads are frequently pasted into public bug reports.
TO_REDACT = {CONF_API_KEY, CONF_WEBHOOK_SECRET, "email"}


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

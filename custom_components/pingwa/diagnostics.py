"""Config-entry diagnostics for the pingwa integration."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .const import CONF_API_KEY, CONF_WEBHOOK_SECRET

TO_REDACT = {CONF_API_KEY, CONF_WEBHOOK_SECRET}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant,
    entry,  # PingwaConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a pingwa config entry."""
    coordinator = getattr(entry.runtime_data, "coordinator", None)
    me = coordinator.data if coordinator is not None else None
    return {
        "entry_data": async_redact_data(entry.data, TO_REDACT),
        "me": me,
    }

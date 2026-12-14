"""Diagnostic sensors for the pingwa integration.

All sensors are backed by the shared :class:`PingwaCoordinator` (GET /v1/me)
except ``webhook_url``, which is static from the config entry. Every sensor is
tolerant of a missing / partial payload: it reports unavailable rather than
raising.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from homeassistant.components.sensor import (
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_WEBHOOK_URL
from .coordinator import PingwaCoordinator, pingwa_device_info

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class PingwaSensorDescription(SensorEntityDescription):
    """Describes a pingwa sensor: how to read its value from a /me payload."""

    # Returns the value from the coordinator payload, or None if unavailable.
    value_fn: Callable[[dict[str, Any]], Any]
    # Returns extra state attributes from the coordinator payload.
    attrs_fn: Callable[[dict[str, Any]], dict[str, Any] | None] | None = None
    # True when this sensor reads from the config entry, not the coordinator.
    from_entry: bool = False


def _webhook_host(data: dict[str, Any]) -> str | None:
    """Return just the host of the stored webhook URL.

    The full URL is long and embeds the webhook id (a path secret that should
    not land in recorder history or a shared screenshot). The host alone tells
    the user which public endpoint pingwa delivers to; the full URL lives in
    the reconfigure form and the diagnostics download.
    """
    url = data.get(CONF_WEBHOOK_URL)
    if not url:
        return None
    return urlsplit(url).netloc or None


def _usage_attrs(data: dict[str, Any]) -> dict[str, Any] | None:
    usage = data.get("usage")
    if not isinstance(usage, dict):
        return None
    return {
        "paid_used": usage.get("paid_used"),
        "paid_quota": usage.get("paid_quota"),
    }


SENSORS: tuple[PingwaSensorDescription, ...] = (
    PingwaSensorDescription(
        key="phone",
        translation_key="phone",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.get("phone"),
    ),
    PingwaSensorDescription(
        key="plan",
        translation_key="plan",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.get("plan"),
    ),
    PingwaSensorDescription(
        key="messages_sent",
        translation_key="messages_sent",
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.TOTAL,
        value_fn=lambda data: (data.get("usage") or {}).get("total_used"),
        attrs_fn=_usage_attrs,
    ),
    PingwaSensorDescription(
        key="api_keys",
        translation_key="api_keys",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: (data.get("keys") or {}).get("active"),
    ),
    PingwaSensorDescription(
        key="webhook_url",
        translation_key="webhook_url",
        entity_category=EntityCategory.DIAGNOSTIC,
        from_entry=True,
        # Read from entry.data, not the coordinator payload. Show host only.
        value_fn=_webhook_host,
    ),
)


# Coordinator entities: no per-entity update calls to limit.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry,  # PingwaConfigEntry; untyped to avoid a circular import
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the pingwa diagnostic sensors."""
    coordinator = entry.runtime_data.coordinator
    async_add_entities(
        PingwaSensor(coordinator, entry, description) for description in SENSORS
    )


class PingwaSensor(CoordinatorEntity[PingwaCoordinator], SensorEntity):
    """A single diagnostic sensor backed by GET /v1/me (or the config entry)."""

    _attr_has_entity_name = True
    entity_description: PingwaSensorDescription

    def __init__(
        self,
        coordinator: PingwaCoordinator,
        entry,
        description: PingwaSensorDescription,
    ) -> None:
        """Initialise the sensor from its description."""
        super().__init__(coordinator)
        self.entity_description = description
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = pingwa_device_info(entry)

    def _source(self) -> dict[str, Any] | None:
        """Return the dict this sensor reads its value from."""
        if self.entity_description.from_entry:
            return dict(self._entry.data)
        return self.coordinator.data

    @property
    def available(self) -> bool:
        """Available only when the backing data is present."""
        if self.entity_description.from_entry:
            # Static from the entry; available as long as HA loaded the entry.
            return True
        # AND the coordinator's own availability with a payload presence check.
        return super().available and self.coordinator.data is not None

    @property
    def native_value(self) -> Any:
        """Return the current value, or None if the payload is missing."""
        source = self._source()
        if source is None:
            return None
        return self.entity_description.value_fn(source)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return extra attributes, if any, from the backing payload."""
        if self.entity_description.attrs_fn is None:
            return None
        source = self._source()
        if source is None:
            return None
        return self.entity_description.attrs_fn(source)

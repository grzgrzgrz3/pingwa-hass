"""Diagnostic binary sensors for the pingwa integration.

Backed by the shared :class:`PingwaCoordinator` (GET /v1/me). Tolerant of a
missing / partial payload: reports unavailable rather than raising.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import PingwaCoordinator, pingwa_device_info

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class PingwaBinarySensorDescription(BinarySensorEntityDescription):
    """Describes a pingwa binary sensor and the key it reads from /me."""

    # Reads the raw payload key; returns None when absent.
    value_fn: Callable[[dict[str, Any]], bool | None]


BINARY_SENSORS: tuple[PingwaBinarySensorDescription, ...] = (
    PingwaBinarySensorDescription(
        key="whatsapp_window",
        translation_key="whatsapp_window",
        entity_category=EntityCategory.DIAGNOSTIC,
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        value_fn=lambda data: data.get("window_open"),
    ),
    # CONNECTIVITY (non-inverted) is the honest mapping: is_on == active. An
    # active account is "connected"; PROBLEM/inverted would falsely flag a
    # normal, intentionally-inactive account as a problem.
    PingwaBinarySensorDescription(
        key="account_active",
        translation_key="account_active",
        entity_category=EntityCategory.DIAGNOSTIC,
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        value_fn=lambda data: data.get("active"),
    ),
)


# Coordinator entities: no per-entity update calls to limit.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry,  # PingwaConfigEntry; untyped to avoid a circular import
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the pingwa diagnostic binary sensors."""
    coordinator = entry.runtime_data.coordinator
    async_add_entities(
        PingwaBinarySensor(coordinator, entry, description)
        for description in BINARY_SENSORS
    )


class PingwaBinarySensor(
    CoordinatorEntity[PingwaCoordinator], BinarySensorEntity
):
    """A diagnostic binary sensor backed by GET /v1/me."""

    _attr_has_entity_name = True
    entity_description: PingwaBinarySensorDescription

    def __init__(
        self,
        coordinator: PingwaCoordinator,
        entry,
        description: PingwaBinarySensorDescription,
    ) -> None:
        """Initialise the binary sensor from its description."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = pingwa_device_info(entry)

    @property
    def available(self) -> bool:
        """Available only when the coordinator payload is present."""
        return super().available and self.coordinator.data is not None

    @property
    def is_on(self) -> bool | None:
        """Return the boolean state, or None if the payload is missing."""
        data = self.coordinator.data
        if data is None:
            return None
        value = self.entity_description.value_fn(data)
        if value is None:
            return None
        return bool(value)

"""The Upgrade button of the pingwa device.

A button entity cannot open a browser on the device of the person who pressed
it: Home Assistant runs the press on the server. So the press creates a
persistent notification instead, which every Home Assistant front end shows. It
lists the ways to send more (``billing.options`` of the last ``GET /v1/me``,
cheapest first), each with a Pay link to pingwa's payment page on Stripe (no
pingwa login), and a link to the pingwa panel. Nothing is bought until the
person pays there, and the press sends no request.

The button is unavailable unless at least one offer has a buy link: an older
server sends none, a top plan or a server without billing has no offers. The
notification has one id per entry, so a second press replaces the first.

Home Assistant has no translations for a custom integration's notification
text, so its body is English built here; the button's name is translated.
"""

from __future__ import annotations

import re

from homeassistant.components import persistent_notification
from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import PingwaCoordinator, pingwa_device_info
from .monthly_limit import billing_options, buy_url, offer_text, panel_url

NOTIFICATION_TITLE = "pingwa upgrade"

_MARKDOWN = re.compile(r"([\\`*_{}\[\]()<>#+!|~])")


def _md(text: str) -> str:
    """Server text as plain markdown text (no links, no markup)."""
    return _MARKDOWN.sub(r"\\\1", text)


# A press only shows a notification: nothing to limit.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry,  # PingwaConfigEntry; untyped to avoid a circular import
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the pingwa Upgrade button."""
    async_add_entities([PingwaUpgradeButton(entry.runtime_data.coordinator, entry)])


class PingwaUpgradeButton(CoordinatorEntity[PingwaCoordinator], ButtonEntity):
    """Shows pingwa's buy links in a persistent notification."""

    _attr_has_entity_name = True
    _attr_translation_key = "upgrade"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: PingwaCoordinator, entry) -> None:
        """Initialise the button for the pingwa device."""
        super().__init__(coordinator)
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_upgrade"
        self._attr_device_info = pingwa_device_info(entry)

    @property
    def available(self) -> bool:
        """Available only while some offer has a buy link."""
        return super().available and any(
            buy_url(option) for option in billing_options(self.coordinator.data)
        )

    async def async_press(self) -> None:
        """Create (or replace) the notification listing the offers."""
        lines = []
        for option in billing_options(self.coordinator.data):
            offer = offer_text(option)
            if offer is None:
                continue
            url = buy_url(option)
            lines.append(f"- {_md(offer)}" + (f": [Pay]({url})" if url else ""))
        panel = panel_url(self._entry)
        message = "\n".join(
            [
                "Ways to send more with pingwa, cheapest first:",
                "",
                *lines,
                "",
                (
                    "Pay opens pingwa's payment page on Stripe; no pingwa login is"
                    " needed and nothing is bought until you pay there."
                ),
                f"Your plan and usage: [pingwa panel]({panel}).",
            ]
        )
        persistent_notification.async_create(
            self.hass,
            message,
            title=NOTIFICATION_TITLE,
            notification_id=f"pingwa_upgrade_{self._entry.entry_id}",
        )

"""The repair issue for pingwa's monthly limit, and the offers that lift it.

pingwa refuses a send past the number's monthly limit with a 402
``quota_exceeded`` whose ``options`` list the ways to keep sending, cheapest
first: a prepaid pack or a higher plan, each with a ``price`` and, on newer
servers, a ``url`` a person opens to pay on Stripe with no pingwa login (a
payment capability: diagnostics redact it). ``GET /v1/me`` carries the same list
under ``billing.options``.

On that refusal a repair issue names the cheapest offer; its Learn more link is
the offer's ``url``, else the pingwa panel. A 402 ``plan_limit`` is a capability
limit, not this one. Server text reaches the issue only as a placeholder.

The issue goes when a later send goes through, when the coordinator sees another
plan than the one at the refusal or pack messages left, or when the entry
unloads. It is not persistent: a restart drops it with the in-memory state.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir

from .api_errors import error_fields
from .const import CONF_API_BASE, DOMAIN
from .coordinator import PingwaCoordinator

ISSUE_MONTHLY_LIMIT = "monthly_limit"
# An offer, but no buy link to open: Learn more goes to the panel.
ISSUE_MONTHLY_LIMIT_PANEL = "monthly_limit_panel"
ISSUE_MONTHLY_LIMIT_NO_OFFER = "monthly_limit_no_offer"

QUOTA_EXCEEDED = "quota_exceeded"

_URL_FORBIDDEN = set(" \t\r\n\"'<>()[]\\`")


def _text(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip()


def buy_url(option: Any) -> str | None:
    """The option's buy link when it is a plain https URL, else None."""
    url = option.get("url") if isinstance(option, dict) else None
    if not isinstance(url, str) or not url.startswith("https://"):
        return None
    if any(ch in _URL_FORBIDDEN or not ch.isprintable() for ch in url):
        return None
    return url if urlsplit(url).netloc else None


def offer_text(option: Any) -> str | None:
    """What the option is and its price, e.g. "the pro plan at $9/mo"."""
    if not isinstance(option, dict):
        return None
    price = _text(option.get("price"))
    if price is None:
        return None
    if option.get("type") == "pack":
        description = _text(option.get("description"))
        return f"a {price} pack ({description})" if description else f"a {price} pack"
    if option.get("type") == "plan":
        plan = _text(option.get("plan"))
        return f"the {plan} plan at {price}" if plan else None
    return None


def billing_options(data: Any) -> list[dict[str, Any]]:
    """The offers in a GET /v1/me payload, cheapest first ([] when none)."""
    billing = data.get("billing") if isinstance(data, dict) else None
    options = billing.get("options") if isinstance(billing, dict) else None
    if not isinstance(options, list):
        return []
    return [option for option in options if isinstance(option, dict)]


def panel_url(entry: ConfigEntry) -> str:
    """The pingwa panel on the server this entry talks to."""
    return f"{entry.data[CONF_API_BASE].rstrip('/')}/app"


def _plan(data: Any) -> str | None:
    if not isinstance(data, dict):
        return None
    billing = data.get("billing")
    plan = data.get("plan")
    if plan is None and isinstance(billing, dict):
        plan = billing.get("plan")
    return plan if isinstance(plan, str) else None


def _pack_messages_left(data: Any) -> int:
    usage = data.get("usage") if isinstance(data, dict) else None
    pack = usage.get("pack") if isinstance(usage, dict) else None
    left = pack.get("messages_left") if isinstance(pack, dict) else None
    if isinstance(left, bool) or not isinstance(left, int):
        return 0
    return left


class MonthlyLimit:
    """Raises and clears the monthly-limit repair issue of one config entry."""

    def __init__(self, entry: ConfigEntry, coordinator: PingwaCoordinator) -> None:
        """One per config entry."""
        self._entry = entry
        self._coordinator = coordinator
        self._issue_id = f"{ISSUE_MONTHLY_LIMIT}_{entry.entry_id}"
        self._issue_up = False
        # The plan when the limit was hit; None while not known yet.
        self._plan: str | None = None

    @callback
    def refused(self, hass: HomeAssistant, body: Any) -> None:
        """A send was refused with a 402 carrying this body."""
        fields = error_fields(body)
        if fields.get("error") != QUOTA_EXCEEDED:
            return
        options = fields.get("options")
        offers = options if isinstance(options, list) else []
        offer = next((o for o in offers if offer_text(o) is not None), None)
        url = buy_url(offer)
        if offer is None:
            key, placeholders = ISSUE_MONTHLY_LIMIT_NO_OFFER, None
        else:
            key = ISSUE_MONTHLY_LIMIT if url else ISSUE_MONTHLY_LIMIT_PANEL
            placeholders = {"offer": offer_text(offer)}
        ir.async_create_issue(
            hass,
            DOMAIN,
            self._issue_id,
            is_fixable=False,
            is_persistent=False,
            learn_more_url=url or panel_url(self._entry),
            severity=ir.IssueSeverity.WARNING,
            translation_key=key,
            translation_placeholders=placeholders,
        )
        self._issue_up = True
        self._plan = _plan(self._coordinator.data)
        self._entry.async_create_task(
            hass,
            self._coordinator.async_request_refresh(),
            "pingwa status after the monthly limit",
        )

    @callback
    def sent(self, hass: HomeAssistant) -> None:
        """A send went through: the limit no longer holds."""
        self.clear(hass)

    @callback
    def clear(self, hass: HomeAssistant) -> None:
        """Remove the issue (when it is up)."""
        if self._issue_up:
            ir.async_delete_issue(hass, DOMAIN, self._issue_id)
            self._issue_up = False
            self._plan = None

    @callback
    def async_coordinator_updated(self) -> None:
        """A new plan or pack messages lift the limit."""
        data = self._coordinator.data
        if not self._issue_up or not isinstance(data, dict):
            return
        plan = _plan(data)
        if self._plan is None:
            self._plan = plan
        if _pack_messages_left(data) > 0 or (plan is not None and plan != self._plan):
            self.clear(self._coordinator.hass)

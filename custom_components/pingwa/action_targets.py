"""Keep the actions this integration created pointed at a live delivery path.

Home Assistant answers 200 for a webhook nobody registered, so a push action
left pointing at a removed entry (or at an external URL HA no longer has) would
be reported to the person who tapped as a success, with no event fired.

create_action stores ``created: True`` and the ``target_url`` pingwa accepted on
each action it makes (an action pasted in the options flow was made elsewhere and
is never touched). They are moved with ``PATCH /v1/actions/{id}``, which keeps the
secret and can be undone by the owner with another PATCH:

* entry removed: each push action gets ``target_url: null``, pull-only: a tap is
  then told nobody was listening instead of a false "Done" (best effort, a
  warning when pingwa refuses or cannot be reached);
* setup with the poll transport (Reconfigure -> polling reloads the entry): the
  same, and the pull listener is switched on so the actions keep working;
* setup with the webhook transport: a push action whose stored target_url is not
  this HA's current webhook URL (the external URL changed) is pointed at it; when
  pingwa refuses, a repair issue names the actions and the fix.

A plain unload or restart changes nothing: every stored target_url still matches.
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir

from .action_services import action_target_url, api_request
from .actions import known_actions
from .api_errors import error_message
from .const import (
    CONF_ACTIONS,
    CONF_LISTEN_ACTIONS,
    CONF_TRANSPORT,
    DEFAULT_TRANSPORT,
    DOMAIN,
    TRANSPORT_POLL,
)
from .ids import is_valid_id, path_id

_LOGGER = logging.getLogger(__name__)

ISSUE_TARGET_STALE = "action_target_stale"

# The outcome of one PATCH.
_UPDATED = "updated"
_GONE = "gone"  # 404: deleted on pingwa (or another number's)


def created_actions(entry: ConfigEntry) -> dict[str, dict[str, Any]]:
    """The actions this integration created: {action_id: stored info}."""
    return {
        action_id: info
        for action_id, info in known_actions(entry).items()
        if isinstance(info, dict) and info.get("created") is True
    }


def _name(action_id: str, info: dict[str, Any]) -> str:
    return f"{info.get('label') or action_id} ({action_id})"


def _issue_id(entry: ConfigEntry) -> str:
    return f"{ISSUE_TARGET_STALE}_{entry.entry_id}"


async def _async_patch_target(
    hass: HomeAssistant, entry: ConfigEntry, action_id: str, target_url: str | None
) -> str:
    """PATCH one action's target_url: _UPDATED, _GONE, or raise HomeAssistantError."""
    if not is_valid_id(action_id):
        raise HomeAssistantError(f"not a pingwa action id: {action_id!r}")
    status, body = await api_request(
        hass,
        entry,
        "PATCH",
        f"/v1/actions/{path_id(action_id)}",
        {"target_url": target_url},
    )
    if status == 200:
        return _UPDATED
    if status == 404:
        return _GONE
    raise HomeAssistantError(
        f"status {status}: {error_message(body) or 'no details'}"
    )


async def async_sync_action_targets(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """On setup: point every push action this entry created at the current path."""
    poll = entry.data.get(CONF_TRANSPORT, DEFAULT_TRANSPORT) == TRANSPORT_POLL
    desired: str | None = None
    if not poll:
        try:
            desired = action_target_url(hass, entry)
        except HomeAssistantError:
            # No public URL known at all: nothing to compare with.
            return

    stale = {
        action_id: info
        for action_id, info in created_actions(entry).items()
        # Pull actions are only ever moved by their owner.
        if info.get("target_url") is not None and info.get("target_url") != desired
    }
    if not stale:
        ir.async_delete_issue(hass, DOMAIN, _issue_id(entry))
        return

    updated: dict[str, dict[str, Any]] = {}
    gone: list[str] = []
    failed: dict[str, str] = {}
    for action_id, info in stale.items():
        try:
            outcome = await _async_patch_target(hass, entry, action_id, desired)
        except HomeAssistantError as err:
            failed[action_id] = str(err)
            continue
        if outcome == _GONE:
            gone.append(action_id)
        else:
            updated[action_id] = {**info, "target_url": desired}

    if updated or gone:
        actions = {**known_actions(entry), **updated}
        for action_id in gone:
            _LOGGER.info(
                "pingwa action %s no longer exists on pingwa; forgotten",
                _name(action_id, stale[action_id]),
            )
            actions.pop(action_id, None)
        options = {**entry.options, CONF_ACTIONS: actions}
        if poll and updated:
            # They are pull actions now: this HA takes their taps by polling.
            options[CONF_LISTEN_ACTIONS] = True
        hass.config_entries.async_update_entry(entry, options=options)

    if not failed:
        ir.async_delete_issue(hass, DOMAIN, _issue_id(entry))
        return

    names = ", ".join(_name(a, stale[a]) for a in failed)
    errors = "; ".join(failed.values())
    _LOGGER.warning(
        "pingwa could not point action(s) %s at %s: %s",
        names,
        desired or "polling (no target_url)",
        errors,
    )
    ir.async_create_issue(
        hass,
        DOMAIN,
        _issue_id(entry),
        is_fixable=False,
        is_persistent=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE_TARGET_STALE,
        translation_placeholders={
            "actions": names,
            "target_url": desired or "none (polling)",
            "error": errors,
        },
    )


async def async_release_action_targets(
    hass: HomeAssistant, entry: ConfigEntry
) -> None:
    """Entry removed: make its push actions pull-only (best effort, undoable)."""
    ir.async_delete_issue(hass, DOMAIN, _issue_id(entry))
    for action_id, info in created_actions(entry).items():
        if info.get("target_url") is None:
            continue
        try:
            await _async_patch_target(hass, entry, action_id, None)
        except HomeAssistantError as err:
            _LOGGER.warning(
                "pingwa action %s still points at this Home Assistant, which no "
                "longer handles it (%s). Remove it or change its target_url in "
                "the pingwa panel",
                _name(action_id, info),
                err,
            )

"""Who a send goes to (`to`), and reading the answer of a send.

pingwa's POST /v1/notify and /v1/ask take an optional `to`:
"me" (the default: this number's own phone), "team" (it plus every active
member of the team) or a list of member ids / names / "me".

A send to "me" answers with a top-level `message_id`. A send to the team or to
members answers {group_id, recipients: [{member_id, name, message_id, ...}],
skipped: [{member_id, name, reason}]} and has no top-level `message_id` on
/v1/notify (/v1/ask adds the first recipient's). When nobody can get it, pingwa
answers 409 no_deliverable_recipients with the same `skipped` list.

Nothing here reads `message_id` from a send's answer: notify returns nothing
and pingwa.ask returns pingwa's answer as it is, in either shape.
"""

from __future__ import annotations

from typing import Any

from .const import TO_MAX, TO_ME, TO_TEAM

NO_DELIVERABLE = "no_deliverable_recipients"


def normalize_to(value: Any) -> str | list[str] | None:
    """The `to` to send: None for "me" (leave the body as it was), "team" or a list.

    A text selector with `multiple` gives a list even for one word, so ["team"]
    is "team" and ["me"] is "me". A single other word is one member.
    """
    if value is None:
        return None
    entries = [value] if isinstance(value, str) else list(value)
    entries = [str(e).strip() for e in entries if str(e).strip()]
    if not entries:
        return None
    if len(entries) == 1 and entries[0].lower() in (TO_ME, TO_TEAM):
        return None if entries[0].lower() == TO_ME else TO_TEAM
    if all(e.lower() == TO_ME for e in entries):
        return None
    return entries


def parse_to_text(text: str) -> str | list[str] | None:
    """`to` typed in the options form: "me", "team" or names / ids split by commas.

    Raises ValueError for more than TO_MAX entries.
    """
    value = normalize_to(text.split(","))
    if isinstance(value, list) and len(value) > TO_MAX:
        raise ValueError(f"at most {TO_MAX} members")
    return value


def to_text(value: Any) -> str:
    """The options form's text for a stored `to`."""
    if value is None:
        return TO_ME
    if isinstance(value, str):
        return value
    return ", ".join(value)


def skipped_of(body: Any) -> list[dict[str, Any]]:
    """The `skipped` list of a group answer or of a 409 error detail ([] if none)."""
    if not isinstance(body, dict):
        return []
    skipped = body.get("skipped")
    return [s for s in skipped if isinstance(s, dict)] if isinstance(skipped, list) else []


def describe_skipped(skipped: list[dict[str, Any]]) -> str:
    """'Name (reason), ...' for a log line. Never holds a phone number: pingwa
    names a recipient only by member id and name."""
    return ", ".join(
        f"{s.get('name') or s.get('member_id') or '?'} ({s.get('reason') or 'unknown'})"
        for s in skipped
    )

"""Ids that go into pingwa API paths (DELETE /v1/guests/{id} and the like).

pingwa's own ids are ``uuid4().hex`` (models._uuid; run ids: worker.run_action),
so a value outside ``[A-Za-z0-9_-]{1,64}`` is never one of them. Any id placed in
a URL path is checked against that first, so a value such as
``../actions/act_1`` can never reach another route, and is then quoted.
"""

from __future__ import annotations

import re
from urllib.parse import quote

ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,64}")


def is_valid_id(value: object) -> bool:
    """Whether value has the shape of a pingwa id."""
    return isinstance(value, str) and ID_PATTERN.fullmatch(value) is not None


def path_id(value: object) -> str:
    """value as a URL path segment; ValueError when it is not a pingwa id."""
    if not is_valid_id(value):
        raise ValueError(f"not a pingwa id: {value!r}")
    assert isinstance(value, str)
    return quote(value, safe="")


def account_id(me: object) -> str | None:
    """The pingwa account id in a GET /v1/me body, or None.

    The config entry's unique_id. A pingwa server without the field, or a
    malformed value, gives None.
    """
    value = me.get("account_id") if isinstance(me, dict) else None
    return value if is_valid_id(value) else None

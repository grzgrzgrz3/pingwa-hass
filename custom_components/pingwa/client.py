"""Headers for every call to the pingwa API.

The User-Agent names this integration and its version, so pingwa can tell it
apart from hand-written Home Assistant REST calls (which send HA's default
aiohttp User-Agent). The HomeAssistant token stays in it: servers that only
know the home-assistant rule still classify the traffic as Home Assistant.

VERSION is a constant, not read from manifest.json, so importing this module
does no file I/O; tests/test_user_agent.py keeps the two equal.
"""

from __future__ import annotations

import aiohttp
from homeassistant.const import __version__ as HA_VERSION

VERSION = "0.7.2"

USER_AGENT = f"pingwa-hass/{VERSION} HomeAssistant/{HA_VERSION} aiohttp/{aiohttp.__version__}"


def pingwa_headers(api_key: str | None = None) -> dict[str, str]:
    """Headers for one pingwa API call: User-Agent and the Bearer key (if any)."""
    headers = {"User-Agent": USER_AGENT}
    if api_key is not None:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers

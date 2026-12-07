"""Headers for every call to the pingwa API.

The User-Agent names this integration and its version, so pingwa can tell it
apart from hand-written Home Assistant REST calls (which send HA's default
aiohttp User-Agent). The HomeAssistant token stays in it: servers that only
know the home-assistant rule still classify the traffic as Home Assistant.

The version has one source of truth: manifest.json, read once at import.
"""

from __future__ import annotations

import json
from pathlib import Path

import aiohttp
from homeassistant.const import __version__ as HA_VERSION

VERSION: str = json.loads(
    (Path(__file__).parent / "manifest.json").read_text(encoding="utf-8")
)["version"]

USER_AGENT = f"pingwa-hass/{VERSION} HomeAssistant/{HA_VERSION} aiohttp/{aiohttp.__version__}"


def pingwa_headers(api_key: str | None = None) -> dict[str, str]:
    """Headers for one pingwa API call: User-Agent and the Bearer key (if any)."""
    headers = {"User-Agent": USER_AGENT}
    if api_key is not None:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers

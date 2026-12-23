"""Reading pingwa's error answers.

pingwa raises ``HTTPException(status, detail={"error", "message", "action", ...})``,
so FastAPI answers ``{"detail": {"error": ..., "message": ...}}``. A request-model
error (422) is FastAPI's ``{"detail": [{"loc": [...], "msg": ...}, ...]}`` and an
unknown route is ``{"detail": "Not Found"}``. A flat ``{"error", "message"}`` body
is read the same way, for any server or proxy that answers without the envelope.
"""

from __future__ import annotations

from typing import Any

import aiohttp
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .const import DOMAIN


def error_fields(body: Any) -> dict[str, Any]:
    """The {error, message, ...} fields of a pingwa error body ({} if none)."""
    if not isinstance(body, dict):
        return {}
    if "detail" not in body:
        return body
    detail = body["detail"]
    if isinstance(detail, dict):
        return detail
    if isinstance(detail, str):
        return {"message": detail}
    if isinstance(detail, list):
        msgs = [
            str(item["msg"])
            for item in detail
            if isinstance(item, dict) and item.get("msg")
        ]
        return {"error": "invalid_request", "message": "; ".join(msgs)} if msgs else {}
    return {}


def error_message(body: Any) -> str | None:
    """pingwa's message for an error body (else its error code, else None)."""
    fields = error_fields(body)
    return fields.get("message") or fields.get("error") or None


async def response_body(resp: aiohttp.ClientResponse) -> Any:
    """A response's JSON body (None when it is not JSON)."""
    try:
        return await resp.json(content_type=None)
    except (aiohttp.ClientError, ValueError):
        return None


async def response_error_message(resp: aiohttp.ClientResponse) -> str | None:
    """error_message of a response's JSON body (None when it is not JSON)."""
    return error_message(await response_body(resp))


def translated_error(key: str, **placeholders: Any) -> HomeAssistantError:
    """A HomeAssistantError with the text of exceptions.<key> in strings.json."""
    return HomeAssistantError(
        translation_domain=DOMAIN,
        translation_key=key,
        translation_placeholders={k: str(v) for k, v in placeholders.items()},
    )


def not_set_up_error() -> ServiceValidationError:
    """The caller asked for pingwa while no pingwa entry is loaded."""
    return ServiceValidationError(translation_domain=DOMAIN, translation_key="not_set_up")


class PingwaRefusal(HomeAssistantError):
    """pingwa answered with an error: the readable text plus what it was made of."""

    def __init__(self, error: HomeAssistantError, status: int, code: Any, message: str) -> None:
        """Wrap the translated error; the forms read status, code and message."""
        super().__init__(
            translation_domain=error.translation_domain,
            translation_key=error.translation_key,
            translation_placeholders=error.translation_placeholders,
        )
        self.status = status
        self.code = code
        self.message = message


def refusal(status: int, body: Any) -> PingwaRefusal:
    """A readable HomeAssistantError for a pingwa error answer."""
    return PingwaRefusal(
        _refusal_text(status, body),
        status,
        error_fields(body).get("error"),
        error_message(body) or "no details",
    )


def _refusal_text(status: int, body: Any) -> HomeAssistantError:
    fields = error_fields(body)
    code = fields.get("error")
    message = error_message(body) or "no details"
    if status == 401:
        return translated_error("invalid_auth")
    if status == 402:
        return translated_error("monthly_limit", message=message)
    if status == 429:
        return translated_error("rate_limited", message=message)
    if status == 403 and code in ("insufficient_scope", "root_key_required"):
        scope = fields.get("required") if code == "insufficient_scope" else None
        return translated_error("missing_scope", scope=scope or "manage", message=message)
    return translated_error("api_error", status=status, message=message)

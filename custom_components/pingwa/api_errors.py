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

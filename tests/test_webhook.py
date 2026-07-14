"""Tests for the pingwa inbound webhook handler."""

from __future__ import annotations

import hashlib
import hmac
import json

from pytest_homeassistant_custom_component.common import async_capture_events

from custom_components.pingwa.const import EVENT_REPLY, MAX_BODY_BYTES

from .conftest import WEBHOOK_ID, WEBHOOK_SECRET, setup_entry

WEBHOOK_PATH = f"/api/webhook/{WEBHOOK_ID}"

DELIVERY = {
    "event": "inbound_message",
    "message_id": "msg_123",
    "body": "yes, go ahead",
    "button_id": "approve",
    "reply_to_message_id": "msg_100",
    "wa_message_id": "wamid.xyz",
    "window_open": True,
    "created_at": "2026-07-15T10:00:00Z",
}


def _sign(body: bytes, secret: str = WEBHOOK_SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


async def test_valid_signature_fires_event(
    hass, config_entry, hass_client_no_auth
) -> None:
    """A correctly signed delivery fires pingwa_reply with exact fields."""
    events = async_capture_events(hass, EVENT_REPLY)
    await setup_entry(hass, config_entry)
    client = await hass_client_no_auth()

    body = json.dumps(DELIVERY).encode("utf-8")
    resp = await client.post(
        WEBHOOK_PATH,
        data=body,
        headers={
            "X-Pingwa-Signature": _sign(body),
            "Content-Type": "application/json",
        },
    )

    assert resp.status == 200
    await hass.async_block_till_done()
    assert len(events) == 1
    assert events[0].data == {
        "message_id": "msg_123",
        "body": "yes, go ahead",
        "button_id": "approve",
        "reply_to_message_id": "msg_100",
        "window_open": True,
        "created_at": "2026-07-15T10:00:00Z",
    }


async def test_bad_signature_rejected(
    hass, config_entry, hass_client_no_auth
) -> None:
    """A wrong signature returns 401 and fires no event."""
    events = async_capture_events(hass, EVENT_REPLY)
    await setup_entry(hass, config_entry)
    client = await hass_client_no_auth()

    body = json.dumps(DELIVERY).encode("utf-8")
    resp = await client.post(
        WEBHOOK_PATH,
        data=body,
        headers={"X-Pingwa-Signature": _sign(body, secret="whsec_wrong")},
    )

    assert resp.status == 401
    await hass.async_block_till_done()
    assert not events


async def test_missing_signature_rejected(
    hass, config_entry, hass_client_no_auth
) -> None:
    """A missing signature header returns 401 and fires no event."""
    events = async_capture_events(hass, EVENT_REPLY)
    await setup_entry(hass, config_entry)
    client = await hass_client_no_auth()

    body = json.dumps(DELIVERY).encode("utf-8")
    resp = await client.post(WEBHOOK_PATH, data=body)

    assert resp.status == 401
    await hass.async_block_till_done()
    assert not events


async def test_non_post_rejected(hass, config_entry, hass_client_no_auth) -> None:
    """Non-POST methods are rejected by allowed_methods."""
    await setup_entry(hass, config_entry)
    client = await hass_client_no_auth()

    resp = await client.get(WEBHOOK_PATH)

    assert resp.status == 405


async def test_oversize_body_rejected(
    hass, config_entry, hass_client_no_auth
) -> None:
    """A body over MAX_BODY_BYTES returns 413 without firing an event."""
    events = async_capture_events(hass, EVENT_REPLY)
    await setup_entry(hass, config_entry)
    client = await hass_client_no_auth()

    body = b"x" * (MAX_BODY_BYTES + 1)
    resp = await client.post(
        WEBHOOK_PATH, data=body, headers={"X-Pingwa-Signature": _sign(body)}
    )

    assert resp.status == 413
    await hass.async_block_till_done()
    assert not events


async def test_malformed_json_rejected(
    hass, config_entry, hass_client_no_auth
) -> None:
    """A signed but non-JSON body returns 400 and fires no event."""
    events = async_capture_events(hass, EVENT_REPLY)
    await setup_entry(hass, config_entry)
    client = await hass_client_no_auth()

    body = b"this is not json"
    resp = await client.post(
        WEBHOOK_PATH, data=body, headers={"X-Pingwa-Signature": _sign(body)}
    )

    assert resp.status == 400
    await hass.async_block_till_done()
    assert not events


async def test_missing_content_length_rejected(
    hass, config_entry, hass_client_no_auth
) -> None:
    """A chunked delivery without Content-Length returns 413 pre-read."""
    events = async_capture_events(hass, EVENT_REPLY)
    await setup_entry(hass, config_entry)
    client = await hass_client_no_auth()

    body = json.dumps(DELIVERY).encode("utf-8")

    async def chunked_body():
        yield body

    resp = await client.post(
        WEBHOOK_PATH,
        data=chunked_body(),
        headers={"X-Pingwa-Signature": _sign(body)},
    )

    assert resp.status == 413
    await hass.async_block_till_done()
    assert not events

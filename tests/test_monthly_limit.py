"""The repair issue raised when pingwa refuses a send for the monthly limit.

A 402 ``quota_exceeded`` from a send raises ``monthly_limit_<entry_id>`` with the
cheapest way to keep sending (the first of the answer's ``options``) and, as its
Learn more link, that option's buy link (or the pingwa panel). A later send that
goes through, a new plan or pack messages seen by the coordinator, or an unload
clear it. A 402 ``plan_limit`` or a 429 is not the monthly limit.
"""

from __future__ import annotations

import contextlib

import pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir

from custom_components.pingwa.const import DOMAIN, SERVICE_ASK

from .conftest import API_BASE, PINGWA_WEBHOOK_ID, setup_entry

NOTIFY_URL = f"{API_BASE}/v1/notify"
ASK_URL = f"{API_BASE}/v1/ask"
ME_URL = f"{API_BASE}/v1/me"
PANEL_URL = f"{API_BASE}/app"
PACK_URL = "https://pingwa.dev/buy/tok_pack"
PLAN_URL = "https://pingwa.dev/buy/tok_plan"

PACK = {
    "type": "pack",
    "pack": "small",
    "name": "small",
    "price": "$5",
    "messages": 100,
    "approx_messages": 100,
    "valid_days": 365,
    "description": "about 100 messages for your number",
    "action": "POST /v1/billing/packs/checkout?pack=small",
    "url": PACK_URL,
}
PLAN = {
    "type": "plan",
    "plan": "pro",
    "price": "$9/mo",
    "action": "POST /v1/billing/checkout",
    "url": PLAN_URL,
}


def _me(plan: str = "free", messages_left: int = 0) -> dict:
    return {
        "plan": plan,
        "usage": {"pack": {"messages_left": messages_left}},
        "billing": {"plan": plan, "options": [PACK, PLAN]},
    }


def _quota_body(options=None) -> dict:
    detail = {
        "error": "quota_exceeded",
        "message": "Monthly limit reached.",
        "action": "Buy a pack or upgrade.",
    }
    if options is not None:
        detail["options"] = options
    return {"detail": detail}


def _issue(hass, config_entry):
    return ir.async_get(hass).async_get_issue(
        DOMAIN, f"monthly_limit_{config_entry.entry_id}"
    )


async def _send(hass) -> None:
    """notify.send_message; a refusal (402 / 429) raises, as nothing was sent."""
    with contextlib.suppress(HomeAssistantError):
        await hass.services.async_call(
            "notify",
            "send_message",
            {"entity_id": "notify.pingwa", "message": "hello"},
            blocking=True,
        )
    await hass.async_block_till_done()


async def _refused(hass, config_entry, aioclient_mock, body, me=None) -> None:
    aioclient_mock.get(ME_URL, json=me or _me())
    aioclient_mock.post(NOTIFY_URL, status=402, json=body)
    await setup_entry(hass, config_entry)
    await _send(hass)


async def test_monthly_limit_raises_an_issue_with_the_cheapest_offer(
    hass, config_entry, aioclient_mock
) -> None:
    await _refused(hass, config_entry, aioclient_mock, _quota_body([PACK, PLAN]))

    issue = _issue(hass, config_entry)
    assert issue is not None
    assert issue.translation_key == "monthly_limit"
    assert issue.severity == ir.IssueSeverity.WARNING
    assert issue.is_fixable is False
    assert issue.is_persistent is False
    assert issue.learn_more_url == PACK_URL
    assert issue.translation_placeholders == {
        "offer": "a $5 pack (about 100 messages for your number)"
    }


async def test_monthly_limit_with_a_plan_first(
    hass, config_entry, aioclient_mock
) -> None:
    await _refused(hass, config_entry, aioclient_mock, _quota_body([PLAN, PACK]))

    issue = _issue(hass, config_entry)
    assert issue.translation_placeholders == {"offer": "the pro plan at $9/mo"}
    assert issue.learn_more_url == PLAN_URL


@pytest.mark.parametrize(
    "url",
    [None, "http://pingwa.dev/buy/tok", "javascript:alert(1)", 42, ["https://x"]],
)
async def test_monthly_limit_without_a_usable_url_links_the_panel(
    hass, config_entry, aioclient_mock, url
) -> None:
    pack = {k: v for k, v in PACK.items() if k != "url"}
    if url is not None:
        pack["url"] = url
    await _refused(hass, config_entry, aioclient_mock, _quota_body([pack]))

    issue = _issue(hass, config_entry)
    assert issue.translation_key == "monthly_limit_panel"
    assert issue.learn_more_url == PANEL_URL
    assert issue.translation_placeholders == {
        "offer": "a $5 pack (about 100 messages for your number)"
    }


@pytest.mark.parametrize("options", [None, [], ["pack"], [{"type": "pack"}]])
async def test_monthly_limit_without_an_offer(
    hass, config_entry, aioclient_mock, options
) -> None:
    await _refused(hass, config_entry, aioclient_mock, _quota_body(options))

    issue = _issue(hass, config_entry)
    assert issue.translation_key == "monthly_limit_no_offer"
    assert issue.learn_more_url == PANEL_URL
    assert not issue.translation_placeholders


async def test_monthly_limit_from_a_flat_body(
    hass, config_entry, aioclient_mock
) -> None:
    """A body without FastAPI's detail envelope is read the same way."""
    await _refused(
        hass, config_entry, aioclient_mock, _quota_body([PACK])["detail"]
    )

    assert _issue(hass, config_entry).learn_more_url == PACK_URL


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (402, {"detail": {"error": "plan_limit", "message": "Too many actions."}}),
        (429, {"detail": {"error": "rate_limited", "message": "Slow down."}}),
        (429, _quota_body([PACK])),
        (402, {"detail": "Payment required"}),
        (402, None),
    ],
)
async def test_other_refusals_raise_no_monthly_limit_issue(
    hass, config_entry, aioclient_mock, status, body
) -> None:
    aioclient_mock.get(ME_URL, json=_me())
    aioclient_mock.post(NOTIFY_URL, status=status, json=body)
    await setup_entry(hass, config_entry)
    await _send(hass)

    assert _issue(hass, config_entry) is None


async def test_monthly_limit_requests_a_status_refresh(
    hass, config_entry, aioclient_mock
) -> None:
    await _refused(hass, config_entry, aioclient_mock, _quota_body([PACK]))

    me_calls = [c for c in aioclient_mock.mock_calls if str(c[1]) == ME_URL]
    # One at setup, one after the refusal.
    assert len(me_calls) == 2


async def test_monthly_limit_from_ask(hass, config_entry, aioclient_mock) -> None:
    aioclient_mock.get(ME_URL, json=_me())
    aioclient_mock.post(ASK_URL, status=402, json=_quota_body([PACK]))
    await setup_entry(hass, config_entry)

    with pytest.raises(HomeAssistantError, match="Monthly limit reached."):
        await hass.services.async_call(
            DOMAIN, SERVICE_ASK, {"text": "Deploy?"}, blocking=True,
            return_response=True,
        )
    await hass.async_block_till_done()

    assert _issue(hass, config_entry).learn_more_url == PACK_URL


async def test_monthly_limit_cleared_by_a_later_send(
    hass, config_entry, aioclient_mock
) -> None:
    await _refused(hass, config_entry, aioclient_mock, _quota_body([PACK]))
    assert _issue(hass, config_entry) is not None

    aioclient_mock.clear_requests()
    aioclient_mock.get(ME_URL, json=_me())
    aioclient_mock.post(NOTIFY_URL, status=202, json={"id": "msg_1"})
    await _send(hass)

    assert _issue(hass, config_entry) is None


async def test_monthly_limit_cleared_by_a_later_ask(
    hass, config_entry, aioclient_mock
) -> None:
    await _refused(hass, config_entry, aioclient_mock, _quota_body([PACK]))

    aioclient_mock.clear_requests()
    aioclient_mock.post(ASK_URL, status=408, json={"detail": {"error": "timeout"}})
    await hass.services.async_call(
        DOMAIN, SERVICE_ASK, {"text": "Anyone?", "timeout": 5}, blocking=True,
        return_response=True,
    )

    assert _issue(hass, config_entry) is None


async def _refresh(hass, config_entry, aioclient_mock, me) -> None:
    aioclient_mock.clear_requests()
    aioclient_mock.get(ME_URL, json=me)
    await config_entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()


async def test_monthly_limit_kept_while_nothing_changed(
    hass, config_entry, aioclient_mock
) -> None:
    await _refused(hass, config_entry, aioclient_mock, _quota_body([PACK]))
    await _refresh(hass, config_entry, aioclient_mock, _me())

    assert _issue(hass, config_entry) is not None


async def test_monthly_limit_cleared_by_a_new_plan(
    hass, config_entry, aioclient_mock
) -> None:
    await _refused(hass, config_entry, aioclient_mock, _quota_body([PACK]))
    await _refresh(hass, config_entry, aioclient_mock, _me(plan="pro"))

    assert _issue(hass, config_entry) is None


async def test_monthly_limit_cleared_by_pack_messages(
    hass, config_entry, aioclient_mock
) -> None:
    await _refused(hass, config_entry, aioclient_mock, _quota_body([PACK]))
    await _refresh(hass, config_entry, aioclient_mock, _me(messages_left=100))

    assert _issue(hass, config_entry) is None


async def test_monthly_limit_plan_unknown_at_refusal(
    hass, config_entry, aioclient_mock
) -> None:
    """With no status when refused, the next status is the baseline, not a change."""
    aioclient_mock.get(ME_URL, status=500)
    aioclient_mock.post(NOTIFY_URL, status=402, json=_quota_body([PACK]))
    await setup_entry(hass, config_entry)
    await _send(hass)

    await _refresh(hass, config_entry, aioclient_mock, _me())
    assert _issue(hass, config_entry) is not None

    await _refresh(hass, config_entry, aioclient_mock, _me(plan="pro"))
    assert _issue(hass, config_entry) is None


async def test_monthly_limit_cleared_on_unload(
    hass, config_entry, aioclient_mock
) -> None:
    await _refused(hass, config_entry, aioclient_mock, _quota_body([PACK]))
    aioclient_mock.delete(f"{API_BASE}/v1/webhooks/{PINGWA_WEBHOOK_ID}", json={})

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()

    assert _issue(hass, config_entry) is None

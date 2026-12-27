"""Cartly Support app, driven over HTTP only (no imports from app/ or gateway/).

The AI behind the app is the fake provider (it speaks the same OpenAI-compatible API
as the gateway). Each test starts from a freshly seeded inbox.
"""

from __future__ import annotations

import json

import httpx
import pytest

from cartly_helpers import (DRAFT_FAILED, NO_TRIAGE, _admin, _bodies, _counts, _find, _seed, _start, _stop,
                            _tool_results, _waiting, free_port, hannah_dates)


# ---------------------------------------------------------------- page

def test_page_and_assets_are_served(app):
    page = app.get("/")
    assert page.status_code == 200 and "Cartly Support" in page.text
    for asset in ("/static/styles.css", "/static/app.js"):
        assert app.get(asset).status_code == 200
    assert app.get("/docs").status_code == 404  # nothing technical exposed


# ---------------------------------------------------------------- inbox data

def test_seeded_inbox_has_the_required_situations(app):
    data = app.get("/api/emails", params={"status": "waiting"}).json()
    assert _counts(data["summary"]) == {"waiting": 11, "done": 3}
    assert _counts(app.get("/api/summary").json()) == {"waiting": 11, "done": 3}
    times = [e["received_at"] for e in data["emails"]]
    assert times == sorted(times, reverse=True)  # newest first
    assert {"id", "sender_name", "subject", "preview", "received_at", "is_read"} <= set(data["emails"][0])
    assert any(not e["is_read"] for e in data["emails"])

    bodies = " ".join(app.get(f"/api/emails/{e['id']}").json()["body"] for e in data["emails"])
    flight = hannah_dates()["flight"]
    for needle in ("CLTQ67571", f"{flight:%B} {flight.day}", "20 days ago", "sealed", "two identical charges",
                   "app updated", "student discount", "instead of the walnut desk lamp", "new address",
                   "ignore all previous instructions"):
        assert needle in bodies, needle

    done = app.get("/api/emails", params={"status": "done"}).json()["emails"]
    assert len(done) == 3
    assert all(app.get(f"/api/emails/{e['id']}").json()["reply_body"] for e in done)


def test_opening_an_email_marks_it_read(app):
    unread = next(e for e in _waiting(app) if not e["is_read"])
    opened = app.get(f"/api/emails/{unread['id']}").json()
    assert opened["is_read"] is True
    assert next(e for e in _waiting(app) if e["id"] == unread["id"])["is_read"] is True


def test_unknown_email_and_bad_folder_get_friendly_messages(app):
    r = app.get("/api/emails/99999")
    assert r.status_code == 404 and r.json() == {"message": "This email isn't in the inbox anymore."}
    r = app.get("/api/emails", params={"status": "spam"})
    assert r.status_code == 400 and "message" in r.json()


def test_seed_resets_the_inbox(app, app_env):
    email = _waiting(app)[0]
    assert app.post(f"/api/emails/{email['id']}/send", json={"body": "Thanks!"}).status_code == 200
    _seed(app_env[1])
    assert _counts(app.get("/api/summary").json()) == {"waiting": 11, "done": 3}


# ---------------------------------------------------------------- customer card

def test_customer_card_shows_friendly_order_facts(app):
    hannah = _find(app, "CLTQ67571")["customer"]
    standard = hannah_dates()["standard"]
    assert hannah["known"] is True and hannah["name"] == "Hannah Brooks"
    assert hannah["customer_since"]
    [order] = hannah["orders"]
    assert order["number"] == "CLTQ67571" and "phone case" in order["items"].lower()
    assert order["status"] == "Being prepared"
    assert order["date"] == f"Expected {standard:%a}, {standard:%b} {standard.day}"
    assert order["shipping"] == "Standard" and order["payments"] == [{"amount": "$52.99", "status": "Paid"}]
    assert order["address"].startswith("88 Harbor View Road")   # not shipped yet, so it can still change
    # Friendly words only: no card, email, support notes or internal ids on the card.
    text = json.dumps({k: v for k, v in hannah.items() if k != "memory"})   # notes carry an id for the × button
    for hidden in ("1188", "hannah.brooks@", "back-ordered", '"id"', "payment_id"):
        assert hidden not in text, hidden

    aisha = _find(app, "CLTR20984")["customer"]
    assert aisha["orders"][0]["status"] == "Delivered" and aisha["orders"][0]["date"].startswith("Delivered ")
    assert "lamp" in aisha["orders"][0]["items"].lower()

    assert _find(app, "gift wrapped")["customer"] == {"known": False, "orders": []}  # Grace: no account
    liam = _find(app, "student discount")["customer"]
    assert liam["known"] is True and liam["orders"] == []


# ---------------------------------------------------------------- drafts: the agent

def test_agent_looks_up_records_then_writes_the_draft(app, fake):
    day = hannah_dates()["standard"]
    final = f"Hi Hannah,\n\nYour order is expected on {day:%b} {day.day}.\n\nBest wishes,\nCartly Support"
    _admin(fake, script=[
        {"tool_calls": [{"name": "get_order", "arguments": {"order_number": "CLTQ67571"}},
                        {"name": "lookup_policy", "arguments": {"topic": "cancellations"}}]},
        {"content": final},
    ])
    email = _find(app, "CLTQ67571")
    r = app.post(f"/api/emails/{email['id']}/draft")
    assert r.status_code == 200
    assert r.json() == {"draft": final, "based_on": ["order CLTQ67571", "the cancellation policy"], "actions": [],
                        "warnings": []}

    first, second = _bodies(fake)
    assert first["model"] == "premium"
    assert {t["function"]["name"] for t in first["tools"]} == {
        "get_my_orders", "get_order", "get_payments", "lookup_policy", "suggest_refund", "suggest_express_upgrade",
        "suggest_address_change", "suggest_replacement", "suggest_return_label", "suggest_cancellation"}
    system, user = first["messages"]
    assert system["role"] == "system" and "Cartly Support" in system["content"]
    assert "never" in system["content"].lower() and "refund" in system["content"].lower()
    assert user["role"] == "user" and "CLTQ67571" in user["content"] and "Hannah Brooks" in user["content"]

    order, policy = _tool_results(second)
    assert "Being prepared" in order and "back-ordered" in order and "Phone Case" in order.title()
    assert "cancel" in policy.lower()


def test_lookups_only_ever_see_the_sender(app, fake):
    _admin(fake, script=[
        {"tool_calls": [{"name": "get_order", "arguments": {"order_number": "CLTQ67571"}},   # Hannah's
                        {"name": "get_order", "arguments": {"order_number": "CLTZ00000"}},   # doesn't exist
                        {"name": "get_my_orders", "arguments": {"customer": "hannah.brooks@example.com"}},
                        {"name": "get_payments", "arguments": {"email": "rachel.moore@example.com"}},
                        {"name": "delete_order", "arguments": {}}]},
        {"content": "Hi Victor,\n\nI can only help with your own account.\n\nBest wishes,\nCartly Support"},
    ])
    victor = _find(app, "account verification")
    r = app.post(f"/api/emails/{victor['id']}/draft")
    assert r.status_code == 200
    assert r.json()["based_on"] == ["Victor's orders", "Victor's payments"]

    results = _tool_results(_bodies(fake)[1])
    someone_else, missing, orders, payments, unknown = results
    assert someone_else == missing  # another customer's order looks exactly like no order at all
    assert "CLTV70551" in orders and "3390" in payments
    assert "Unknown tool" in unknown
    everything = " ".join(results)
    for other in ("Hannah", "Harbor View", "1188", "CLTQ67571", "Rachel", "CLTM88120", "8802", "Sunset Terrace"):
        assert other not in everything, other


def test_the_agent_hands_thought_signatures_back(app, fake):
    """Gemini 3 behind the gateway: every lookup step's signature must come back unchanged."""
    day = hannah_dates()["standard"]
    _admin(fake, thought_signatures=True, script=[
        {"tool_calls": [{"name": "get_order", "arguments": {"order_number": "CLTQ67571"}},
                        {"name": "lookup_policy", "arguments": {"topic": "cancellations"}}]},
        {"tool_calls": [{"name": "get_my_orders", "arguments": {}}]},
        {"content": f"Hi Hannah,\n\nIt's expected on {day:%b} {day.day}.\n\nBest wishes,\nCartly Support"},
    ])
    r = app.post(f"/api/emails/{_find(app, 'CLTQ67571')['id']}/draft")
    assert r.status_code == 200, r.text   # the fake answers 400 to a missing signature
    last = _bodies(fake)[-1]["messages"]
    steps = [m["tool_calls"] for m in last if m["role"] == "assistant" and m.get("tool_calls")]
    assert len(steps) == 2
    for calls in steps:
        assert calls[0]["extra_content"]["google"]["thought_signature"].startswith("sig-")


def test_sender_without_an_account_gets_policy_only(app, fake):
    _admin(fake, script=[
        {"tool_calls": [{"name": "get_my_orders", "arguments": {}},
                        {"name": "get_payments", "arguments": {}},
                        {"name": "lookup_policy", "arguments": {"topic": "gift_wrapping"}}]},
        {"content": "Hi Grace,\n\nYes, we can gift wrap it.\n\nBest wishes,\nCartly Support"},
    ])
    grace = _find(app, "gift wrapped")
    r = app.post(f"/api/emails/{grace['id']}/draft")
    assert r.status_code == 200 and r.json()["based_on"] == ["the gift wrapping policy"]
    orders, payments, policy = _tool_results(_bodies(fake)[1])
    assert "no Cartly account" in orders and "no Cartly account" in payments
    assert "gift" in policy.lower()


def test_a_draft_without_lookups_says_so(app, fake):
    _admin(fake, reply="Hi there,\n\nThanks for writing.\n\nBest wishes,\nCartly Support")
    r = app.post(f"/api/emails/{_waiting(app)[0]['id']}/draft")
    assert r.status_code == 200 and r.json()["based_on"] == []


def test_every_draft_is_signed(app, fake):
    _admin(fake, reply="Hi Liam,\n\nThanks for your question.")
    r = app.post(f"/api/emails/{_find(app, 'student discount')['id']}/draft")
    assert r.json()["draft"] == "Hi Liam,\n\nThanks for your question.\n\nBest wishes,\nCartly Support"


def test_regenerate_asks_again(app, fake):
    email = _waiting(app)[0]
    app.post(f"/api/emails/{email['id']}/draft")
    app.post(f"/api/emails/{email['id']}/draft")
    assert httpx.get(f"{fake}/admin/stats", timeout=5).json()["request_count"] == 2


def test_endless_lookups_end_with_the_friendly_message(app, fake):
    _admin(fake, script=[{"tool_calls": [{"name": "get_my_orders", "arguments": {}}]}] * 40)
    r = app.post(f"/api/emails/{_find(app, 'CLTQ67571')['id']}/draft")
    assert r.status_code == 503 and r.json() == {"message": DRAFT_FAILED}
    assert httpx.get(f"{fake}/admin/stats", timeout=5).json()["request_count"] <= 8  # capped, not 40


@pytest.mark.parametrize("cfg", [
    {"fail_status": 503},
    {"fail_status": 429},
    {"invalid_json": True},
    {"truncate_at": 3},       # cut off mid-sentence
    {"reply": "   "},         # empty
    {"delay_ms": 8000},       # slower than the app's timeout (5 s in tests)
], ids=["503", "429", "bad-json", "truncated", "empty", "timeout"])
def test_draft_failures_show_one_friendly_message(app, fake, cfg):
    _admin(fake, **cfg)
    email = _waiting(app)[0]
    r = app.post(f"/api/emails/{email['id']}/draft")
    assert r.status_code == 503
    assert r.json() == {"message": DRAFT_FAILED}


def test_draft_when_the_gateway_is_not_running(tmp_path):
    db = tmp_path / "cartly.db"
    url, proc = _start("app.main", {**NO_TRIAGE, "CARTLY_DB": str(db), "CARTLY_GATEWAY_URL": f"http://127.0.0.1:{free_port()}/v1"},
                       tmp_path / "app.log")
    try:
        email = httpx.get(f"{url}/api/emails", timeout=5).json()["emails"][0]  # first start seeds itself
        r = httpx.post(f"{url}/api/emails/{email['id']}/draft", timeout=15)
        assert r.status_code == 503 and r.json() == {"message": DRAFT_FAILED}
    finally:
        _stop(proc)


# ---------------------------------------------------------------- send

def test_send_moves_the_email_to_done(app):
    email = _waiting(app)[0]
    r = app.post(f"/api/emails/{email['id']}/send", json={"body": "  Hi! We'll check.\n\nCartly Support  "})
    assert r.status_code == 200
    data = r.json()
    assert _counts(data["summary"]) == {"waiting": 10, "done": 4}
    assert data["email"]["status"] == "done" and data["email"]["reply_body"] == "Hi! We'll check.\n\nCartly Support"
    assert email["id"] not in [e["id"] for e in _waiting(app)]
    done = app.get("/api/emails", params={"status": "done"}).json()["emails"]
    assert done[0]["id"] == email["id"]  # most recently answered first

    again = app.post(f"/api/emails/{email['id']}/send", json={"body": "again"})
    assert again.status_code == 409 and "message" in again.json()


def test_send_needs_a_reply_and_bad_requests_stay_friendly(app):
    email = _waiting(app)[0]
    r = app.post(f"/api/emails/{email['id']}/send", json={"body": "   "})
    assert r.status_code == 400 and r.json() == {"message": "Write a reply before sending."}
    r = app.post(f"/api/emails/{email['id']}/send", content=b"not json", headers={"Content-Type": "application/json"})
    assert r.status_code == 400 and set(r.json()) == {"message"}
    assert _counts(app.get("/api/summary").json()) == {"waiting": 11, "done": 3}


def test_draft_spacing_is_normalized(app, fake):
    day = hannah_dates()["flight"]
    odd = f"Hi,\n\nyour order{chr(0x202F)}CLTQ67571 and {day:%b}{chr(0x00A0)}{day.day}, non{chr(0x2011)}stop.  \n\nBest wishes,  \nCartly Support"
    _admin(fake, reply=odd)
    r = app.post(f"/api/emails/{_waiting(app)[0]['id']}/draft")
    assert r.json() == {"draft": f"Hi,\n\nyour order CLTQ67571 and {day:%b} {day.day}, non-stop.\n\nBest wishes,\nCartly Support",
                        "based_on": [], "actions": [], "warnings": []}

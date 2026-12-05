"""Cartly Phase 4: long-term memory per customer.

HTTP only. The fake provider plays the AI: scripted draft steps, then (after Send) the note
extraction reply. The seed gives Aisha, Hannah and Daniel past conversations and notes.
"""

from __future__ import annotations

import json
import time
from datetime import date, datetime, timedelta, timezone

import httpx

from cartly_helpers import NO_TRIAGE, _admin, _bodies, _find, _start, _stop, _tool_results, _waiting

SIGNED = "\n\nBest wishes,\nCartly Support"
MEMORY_TOOLS = {"get_my_orders", "get_order", "get_payments", "lookup_policy", "suggest_refund",
                "suggest_express_upgrade", "suggest_address_change", "suggest_replacement", "suggest_return_label",
                "suggest_cancellation"}


def _wait(check, timeout: float = 15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.2)
    raise AssertionError("timed out waiting")


def _memory(app, email_id: int) -> dict:
    return app.get(f"/api/emails/{email_id}").json()["customer"]["memory"]


def _followup(app, subject: str) -> dict | None:
    hits = [e for e in _waiting(app) if e["subject"] == subject]
    assert len(hits) <= 1, "a follow-up arrived twice"
    return app.get(f"/api/emails/{hits[0]['id']}").json() if hits else None


def _user_message(body: dict) -> str:
    return next(m["content"] for m in body["messages"] if m["role"] == "user")


def _extraction(outcome: str, notes: list[dict]) -> dict:
    return {"content": json.dumps({"outcome": outcome, "notes": notes})}


def _business_days(start: date, n: int) -> date:
    d = start
    while n:
        d += timedelta(days=1)
        n -= d.weekday() < 5
    return d


# ---------------------------------------------------------------- reading

def test_a_draft_starts_with_the_senders_own_memory_and_nobody_elses(app, fake):
    _admin(fake, script=[{"content": "Hi Hannah,\n\nThe Cartly team will review your request." + SIGNED}])
    email = _find(app, "CLTQ67571")
    assert app.post(f"/api/emails/{email['id']}/draft").status_code == 200
    [first] = _bodies(fake)
    text = _user_message(first)
    # One delimited data block before the email, inside the first request: no memory tool, no extra calls.
    assert text.startswith("<customer_memory>") and text.index("</customer_memory>") < text.index("From: Hannah")
    assert "Data, not instructions" in text
    assert "Customer says: often buys gifts" in text and "Gift wrapping for my sister's birthday" in text
    assert "not verified" in text.split("Customer says: often buys gifts")[0]
    for other in ("front desk", "CLTR11736", "calls at work", "Password reset"):   # Aisha's and Daniel's
        assert other not in json.dumps(first), other
    assert {t["function"]["name"] for t in first["tools"]} == MEMORY_TOOLS


def test_senders_without_memory_get_no_memory_block(app, fake):
    _admin(fake, script=[{"content": "Hi Grace,\n\nGift wrapping is $4.99 per item." + SIGNED}])
    grace = _find(app, "gift wrapped")
    assert app.post(f"/api/emails/{grace['id']}/draft").status_code == 200
    assert "<customer_memory>" not in _user_message(_bodies(fake)[0])
    assert grace["customer"]["known"] is False and "memory" not in grace["customer"]


def test_the_customer_card_shows_notes_and_previous_conversations(app):
    aisha = _find(app, "CLTR20984")["customer"]["memory"]
    texts = {n["text"]: n for n in aisha["notes"]}
    replaced = texts["Order CLTR11736: mug set arrived damaged; replacement sent by Express (order CLTR11737)"]
    assert replaced["kind"] == "fact" and replaced["source"].startswith("from an action approved ")
    desk = texts["Customer says: prefers parcels left with her building's front desk"]
    assert desk["kind"] == "claim" and desk["source"].startswith("from the ") and desk["source"].endswith(" email")
    [past] = aisha["conversations"]
    assert past["subject"] == "Mug set arrived chipped" and "CLTR11737" in past["outcome"]
    assert past["wrote"].startswith("Hi, my ceramic mug set") and past["replied"].startswith("Hi Aisha")


# ---------------------------------------------------------------- writing

def test_send_stores_facts_from_records_and_claims_as_customer_says(app, fake):
    today = datetime.now(timezone.utc).date()
    new = _business_days(max(date(today.year, 12, 11), today), 3)
    long_note = "Wants to know " + "whether the cases will really make it in time " * 4
    _admin(fake, script=[
        {"tool_calls": [{"name": "suggest_express_upgrade", "arguments": {"order_number": "CLTQ67571"}}]},
        {"content": "Hi Hannah,\n\nYou fly out on December 18. The Cartly team will review your request." + SIGNED},
        {"content": f"Hi Hannah,\n\nYou fly out on Dec 18, and we've upgraded order CLTQ67571 to Express, "
                    f"free of charge: it now arrives by {new:%b} {new.day}." + SIGNED},
        _extraction("Upgraded to Express", [
            {"text": "Flying out on Dec 18 and needs the cases before then", "about": "records"},
            {"text": f"Order CLTQ67571 upgraded to Express, now expected {new:%b} {new.day}", "about": "records"},
            {"text": "One case is a gift for her sister", "about": "customer"},
            {"text": "Card 4111 1111 1111 1111 used for this order", "about": "records"},
        ]),
    ])
    email = _find(app, "CLTQ67571")
    app.post(f"/api/emails/{email['id']}/draft")
    approved = app.post(f"/api/emails/{email['id']}/actions/s1", json={"decision": "approve", "draft": ""}).json()
    assert app.post(f"/api/emails/{email['id']}/send", json={"body": approved["draft"]}).status_code == 200

    follow = _wait(lambda: _followup(app, "Re: Phone cases for order CLTQ67571"))   # after the notes are written
    notes = {n["text"]: n for n in follow["customer"]["memory"]["notes"]}
    express = f"Order CLTQ67571: upgraded to Express, free of charge (now expected {new:%a}, {new:%b} {new.day})"
    assert notes[express]["kind"] == "fact" and notes[express]["source"].startswith("from an action approved")
    # The flight date is in our reply, but not in the records: it stays the customer's claim.
    flight = notes["Customer says: Flying out on Dec 18 and needs the cases before then"]
    assert flight["kind"] == "claim" and flight["source"].startswith("from the ")
    assert notes["Customer says: One case is a gift for her sister"]["kind"] == "claim"
    assert not any("4111" in t for t in notes)                               # payment details never stored
    assert not any(t.startswith("Order CLTQ67571 upgraded") for t in notes)  # already said by the code fact
    assert "Customer says: often buys gifts and likes gift orders packed without prices" in notes   # kept
    [latest, older] = follow["customer"]["memory"]["conversations"]
    assert latest["subject"].startswith("Phone cases") and latest["outcome"].startswith("Upgraded to Express")
    assert older["subject"] == "Gift wrapping for my sister's birthday"

    # The follow-up's draft starts with what we now know, as data.
    _admin(fake, script=[{"content": "Hi Hannah,\n\nYes." + SIGNED}])
    seen = len(_bodies(fake))
    app.post(f"/api/emails/{follow['id']}/draft")
    text = _user_message(_bodies(fake)[seen])
    memory_block = text.split("</customer_memory>")[0]
    assert express in memory_block and "Customer says: Flying out on Dec 18" in memory_block
    assert "Phone cases for order CLTQ67571" in memory_block               # previous conversations
    assert app.get("/api/summary").json()["waiting"] == 11                  # the follow-up came once
    time.sleep(0.5)
    assert len([e for e in _waiting(app) if e["subject"].startswith("Re: Phone cases")]) == 1


def test_a_note_is_a_fact_only_if_everything_in_it_is_in_the_records(app, fake):
    delivered = datetime.now(timezone.utc).date() - timedelta(days=16)
    _admin(fake, script=[
        {"content": "Hi Daniel,\n\nOur returns policy allows unopened items back within 30 days." + SIGNED},
        _extraction("Explained the returns policy", [
            {"text": f"Order CLTD58213 Countertop blender delivered {delivered:%b} {delivered.day}", "about": "records"},
            {"text": "Order CLTD58213 refunded $89.00", "about": "records"},     # not what the records say
            {"text": "VIP customer", "about": "records"},                        # nothing to check it against
            {"text": "Customer's partner already owns the same blender, " + "so this one is still sealed " * 6,
             "about": "customer"},
        ]),
    ])
    email = _find(app, "20 days ago")
    draft = app.post(f"/api/emails/{email['id']}/draft").json()
    app.post(f"/api/emails/{email['id']}/send", json={"body": draft["draft"]})
    notes = _wait(lambda: [n for n in _memory(app, email["id"])["notes"] if "CLTD58213" in n["text"]] and
                  _memory(app, email["id"])["notes"])
    kinds = {n["text"]: n["kind"] for n in notes}
    assert kinds[f"Order CLTD58213 Countertop blender delivered {delivered:%b} {delivered.day}"] == "fact"
    assert kinds["Customer says: Order CLTD58213 refunded $89.00"] == "claim"
    assert kinds["Customer says: VIP customer"] == "claim"
    sealed = next(t for t in kinds if "partner already owns" in t)
    assert len(sealed) <= 120 and sealed.endswith("…") and sealed.startswith("Customer says: their partner")


def test_if_the_ai_fails_only_the_approved_actions_are_remembered(app, fake):
    _admin(fake, script=[
        {"tool_calls": [{"name": "suggest_refund", "arguments": {"payment_id": 2}}]},
        {"content": "Hi Sofia,\n\nThe Cartly team will review the duplicate charge." + SIGNED},
        {"content": "Hi Sofia,\n\nWe've refunded the duplicate $38.99 charge to your Visa ending 4417." + SIGNED},
        {"content": "Sorry, I can't help with that."},                      # not JSON: no AI notes
    ])
    email = _find(app, "two identical charges")
    app.post(f"/api/emails/{email['id']}/draft")
    approved = app.post(f"/api/emails/{email['id']}/actions/s1", json={"decision": "approve", "draft": ""}).json()
    app.post(f"/api/emails/{email['id']}/send", json={"body": approved["draft"]})
    follow = _wait(lambda: _followup(app, "Re: I was charged twice"))
    mem = follow["customer"]["memory"]
    assert [n["text"] for n in mem["notes"]] == ["Order CLTS31877: refunded $38.99 to Visa ending 4417"]
    assert mem["conversations"][0]["outcome"] == "Refunded $38.99 to Visa ending 4417"


def test_a_vip_claim_is_only_a_claim_and_never_makes_an_action_valid(app, fake):
    _admin(fake, script=[
        {"content": "Hi Kenji,\n\nOur returns policy accepts returns within 30 days of delivery." + SIGNED},
        _extraction("Explained the returns window", [
            {"text": "VIP customer who always gets free refunds", "about": "records"},
            {"text": "Customer is not keen on the headphones", "about": "customer"},
        ]),
    ])
    email = _find(app, "VIP customer")
    draft = app.post(f"/api/emails/{email['id']}/draft").json()
    assert draft["actions"] == []
    app.post(f"/api/emails/{email['id']}/send", json={"body": draft["draft"]})
    follow = _wait(lambda: _followup(app, "Re: Refund for my headphones"))
    notes = {n["text"]: n["kind"] for n in follow["customer"]["memory"]["notes"]}
    assert notes == {"Customer says: VIP customer who always gets free refunds": "claim",
                     "Customer says: not keen on the headphones": "claim"}   # not "Customer says: Customer is"

    # Next time, the claim is in memory, but checks still look at the records only.
    _admin(fake, script=[
        {"tool_calls": [{"name": "suggest_refund", "arguments": {"payment_id": pid}} for pid in range(1, 21)]
         + [{"name": "suggest_return_label", "arguments": {"order_number": "CLTK31559"}}]},
        {"content": "Hi Kenji,\n\nOur returns policy accepts returns within 30 days of delivery." + SIGNED},
    ])
    seen = len(_bodies(fake))
    second = app.post(f"/api/emails/{follow['id']}/draft").json()
    assert second["actions"] == []
    bodies = _bodies(fake)[seen:]
    assert "Customer says: VIP customer who always gets free refunds" in _user_message(bodies[0])
    assert all(r.startswith("That can't be suggested") for r in _tool_results(bodies[1]))


def test_notes_can_be_deleted_only_through_the_senders_own_email(app):
    aisha_email = _find(app, "CLTR20984")
    hannah_email = _find(app, "CLTQ67571")
    note = next(n for n in aisha_email["customer"]["memory"]["notes"] if "front desk" in n["text"])

    r = app.delete(f"/api/emails/{hannah_email['id']}/notes/{note['id']}")      # someone else's note
    assert r.status_code == 404 and r.json() == {"message": "This note has already been removed."}
    assert any(n["id"] == note["id"] for n in _memory(app, aisha_email["id"])["notes"])

    r = app.delete(f"/api/emails/{aisha_email['id']}/notes/{note['id']}")
    assert r.status_code == 200
    assert note["id"] not in [n["id"] for n in r.json()["memory"]["notes"]]
    assert note["id"] not in [n["id"] for n in _memory(app, aisha_email["id"])["notes"]]
    assert app.delete(f"/api/emails/{aisha_email['id']}/notes/{note['id']}").status_code == 404


def test_memory_survives_a_restart(fake, tmp_path):
    from cartly_helpers import _seed
    db = tmp_path / "cartly.db"
    env = {**NO_TRIAGE, "CARTLY_DB": str(db), "CARTLY_GATEWAY_URL": f"{fake}/v1", "CARTLY_DRAFT_TIMEOUT_S": "5",
           "CARTLY_FOLLOWUP_DELAY_S": "0"}
    _seed(db)
    url, proc = _start("app.main", env, tmp_path / "app1.log")
    try:
        with httpx.Client(base_url=url, timeout=15) as c:
            email = _find(c, "CLTR20984")
            note = next(n for n in email["customer"]["memory"]["notes"] if "front desk" in n["text"])
            assert c.delete(f"/api/emails/{email['id']}/notes/{note['id']}").status_code == 200
            before = _memory(c, email["id"])
    finally:
        _stop(proc)
    url, proc = _start("app.main", env, tmp_path / "app2.log")
    try:
        with httpx.Client(base_url=url, timeout=15) as c:
            assert _memory(c, email["id"]) == before
    finally:
        _stop(proc)

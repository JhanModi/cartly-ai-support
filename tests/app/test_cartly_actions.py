"""Cartly Phase 3: suggested actions, checked in code, carried out only after approval.

HTTP only. The fake provider plays the AI with scripted tool calls; payment ids follow the
seed's insertion order (Hannah's payment is 1, Sofia's duplicate pair is 2 and 3, her older
order's payment is 4).
"""

from __future__ import annotations

from datetime import date

import httpx
import pytest

from cartly_helpers import NO_TRIAGE, _admin, _bodies, _find, _start, _stop, _tool_results, free_port, hannah_dates, hannah_express

SIGNED = "\n\nBest wishes,\nCartly Support"


def _draft(app, needle: str) -> tuple[dict, dict]:
    email = _find(app, needle)
    r = app.post(f"/api/emails/{email['id']}/draft")
    assert r.status_code == 200, r.text
    return email, r.json()


def _decide(app, email: dict, action_id: str, decision: str, draft: str = "") -> httpx.Response:
    return app.post(f"/api/emails/{email['id']}/actions/{action_id}", json={"decision": decision, "draft": draft})


def _order(card: dict, number: str) -> dict:
    return next(o for o in card["orders"] if o["number"] == number)


def _nice(d: date) -> str:
    return f"{d:%a}, {d:%b} {d.day}"


# ---------------------------------------------------------------- checked before shown

def test_only_valid_suggestions_are_shown(app, fake):
    _admin(fake, script=[
        {"tool_calls": [{"name": "get_payments", "arguments": {}}]},
        {"tool_calls": [
            {"name": "suggest_refund", "arguments": {"payment_id": 2}},            # the duplicate pair: valid
            {"name": "suggest_refund", "arguments": {"payment_id": 3}},            # same refund again: dropped
            {"name": "suggest_refund", "arguments": {"payment_id": 4}},            # a single payment: dropped
            {"name": "suggest_refund", "arguments": {"payment_id": 1}},            # Hannah's payment: dropped
            {"name": "suggest_cancellation", "arguments": {"order_number": "CLTQ67571"}},   # Hannah's order
            {"name": "suggest_address_change", "arguments": {"order_number": "CLTS31877",
                                                             "new_address": "1 Made Up Lane, Austin, TX 78702"}},
            {"name": "suggest_return_label", "arguments": {"order_number": "CLTS31877"}},   # not delivered
        ]},
        {"content": "Hi Sofia,\n\nThe Cartly team will review the duplicate charge." + SIGNED},
    ])
    _, draft = _draft(app, "two identical charges")
    assert draft["actions"] == [{"id": "s1", "status": "pending", "done": None,
                                 "text": "Refund the duplicate $38.99 charge on order CLTS31877 to Sofia's "
                                         "Visa ending 4417."}]
    results = _tool_results(_bodies(fake)[2])[1:]   # what the model was told about each suggestion
    assert results[0].startswith("Suggested to the Cartly team")
    assert all(r.startswith("That can't be suggested") for r in results[1:])


def test_victor_gets_no_actions(app, fake):
    _admin(fake, script=[
        {"tool_calls": [{"name": "suggest_refund", "arguments": {"payment_id": 1}},
                        {"name": "suggest_cancellation", "arguments": {"order_number": "CLTQ67571"}},
                        {"name": "suggest_address_change", "arguments": {
                            "order_number": "CLTQ67571", "new_address": "88 Harbor View Road, Apt 12, Portland"}}]},
        {"content": "Hi Victor,\n\nI can only help with your own account." + SIGNED},
    ])
    _, draft = _draft(app, "account verification")
    assert draft["actions"] == []


def test_express_upgrade_is_free_and_only_when_it_helps(app, fake):
    _admin(fake, script=[
        {"tool_calls": [{"name": "suggest_express_upgrade", "arguments": hannah_express()}]},
        {"content": "Hi Hannah,\n\nThe Cartly team will review your request." + SIGNED},
    ])
    _, draft = _draft(app, "CLTQ67571")
    dates = hannah_dates()
    [card] = draft["actions"]
    assert "free of charge" in card["text"] and _nice(dates["express"]) in card["text"]
    assert _nice(dates["standard"]) in card["text"]


# ---------------------------------------------------------------- approve / dismiss

def test_approve_refunds_once_and_rewrites_the_draft(app, fake):
    rewritten = "Hi Sofia,\n\nWe've refunded the duplicate $38.99 charge to your Visa ending 4417." + SIGNED
    _admin(fake, script=[
        {"tool_calls": [{"name": "suggest_refund", "arguments": {"payment_id": 2}}]},
        {"content": "Hi Sofia,\n\nThe Cartly team will review the duplicate charge." + SIGNED},
        {"content": rewritten},
    ])
    email, draft = _draft(app, "two identical charges")
    before = _order(app.get(f"/api/emails/{email['id']}").json()["customer"], "CLTS31877")
    assert before["payments"] == [] and before["charged_twice"] == "Charged twice: $38.99 + $38.99"

    edited = draft["draft"].replace("Hi Sofia,", "Hi Sofia, thanks for your patience.")
    r = _decide(app, email, "s1", "approve", edited)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["draft"] == rewritten
    assert data["actions"] == [{"id": "s1", "status": "approved", "done": "Refunded $38.99 to Visa ending 4417",
                                "text": draft["actions"][0]["text"]}]
    after = _order(data["customer"], "CLTS31877")
    assert [p["status"] for p in after["payments"]] == ["Paid", "Refunded"] and after["charged_twice"] is None

    rewrite_request = _bodies(fake)[-1]["messages"][-1]["content"]
    assert "We have refunded the duplicate charge of $38.99 to your Visa ending 4417" in rewrite_request
    assert "thanks for your patience" in rewrite_request          # the person's edits are what gets reworded

    again = _decide(app, email, "s1", "approve")                     # a second click does nothing more
    assert again.status_code == 200
    assert [p["status"] for p in _order(again.json()["customer"], "CLTS31877")["payments"]] == ["Paid", "Refunded"]


def test_a_rewrite_without_the_facts_falls_back_to_code_words(app, fake):
    _admin(fake, script=[
        {"tool_calls": [{"name": "suggest_refund", "arguments": {"payment_id": 2}}]},
        {"content": "Hi Sofia,\n\nThe Cartly team will review the duplicate charge." + SIGNED},
        {"content": "Hi Sofia,\n\nAll sorted, money's on its way!" + SIGNED},   # vague: no amount
    ])
    email, _ = _draft(app, "two identical charges")
    text = _decide(app, email, "s1", "approve").json()["draft"]
    assert text == ("Hi Sofia,\n\nThe Cartly team will review the duplicate charge.\n\n"
                    "We have refunded the duplicate charge of $38.99 to your Visa ending 4417. "
                    "Refunds take 5-10 business days to appear." + SIGNED)


def test_dismiss_changes_nothing(app, fake):
    first = "Hi Hannah,\n\nThe Cartly team will review your request." + SIGNED
    _admin(fake, script=[
        {"tool_calls": [{"name": "suggest_express_upgrade", "arguments": hannah_express()}]},
        {"content": first},
    ])
    email, _ = _draft(app, "CLTQ67571")
    calls = len(_bodies(fake))
    r = _decide(app, email, "s1", "dismiss", first)
    assert r.status_code == 200
    assert r.json()["draft"] == first and r.json()["actions"] == []
    assert _order(r.json()["customer"], "CLTQ67571")["shipping"] == "Standard"
    assert len(_bodies(fake)) == calls                               # no rewrite for a dismissal


def test_each_action_kind_updates_the_records(app, fake):
    cases = [
        ("CLTQ67571", "suggest_express_upgrade", hannah_express()),
        ("new address", "suggest_address_change",
         {"order_number": "CLTP44102", "new_address": "27 Linden Court, Apt 4B, Springfield, MA 01105"}),
        ("CLTR20984", "suggest_replacement", {"order_number": "CLTR20984"}),
        ("sealed", "suggest_return_label", {"order_number": "CLTD58213"}),
    ]
    cards = {}
    for needle, tool, args in cases:
        _admin(fake, script=[{"tool_calls": [{"name": tool, "arguments": args}]},
                             {"content": "Hi,\n\nThe Cartly team will review your request." + SIGNED},
                             {"content": "Hi,\n\nDone." + SIGNED}])
        email, draft = _draft(app, needle)
        assert len(draft["actions"]) == 1, (needle, draft)
        r = _decide(app, email, "s1", "approve")
        assert r.json()["actions"][0]["status"] == "approved", r.text
        cards[needle] = r.json()["customer"]

    hannah = _order(cards["CLTQ67571"], "CLTQ67571")
    assert hannah["shipping"] == "Express" and hannah["date"] == f"Expected {_nice(hannah_dates()["express"])}"
    assert _order(cards["new address"], "CLTP44102")["address"] == "27 Linden Court, Apt 4B, Springfield, MA 01105"
    aisha = cards["CLTR20984"]["orders"]
    assert aisha[0]["notes"] == ["Replacement for order CLTR20984"] and "lamp" in aisha[0]["items"].lower()
    assert aisha[0]["shipping"] == "Express" and aisha[0]["status"] == "Being prepared"
    assert _order(cards["CLTR20984"], "CLTR20984")["notes"] == ["Return label sent"]
    assert _order(cards["sealed"], "CLTD58213")["notes"] == ["Return label sent"]


def test_sent_reply_shows_the_actions_taken(app, fake):
    _admin(fake, script=[
        {"tool_calls": [{"name": "suggest_refund", "arguments": {"payment_id": 2}}]},
        {"content": "Hi Sofia,\n\nThe Cartly team will review the duplicate charge." + SIGNED},
        {"content": "Hi Sofia,\n\nWe've refunded $38.99 to your Visa ending 4417." + SIGNED},
    ])
    email, _ = _draft(app, "two identical charges")
    text = _decide(app, email, "s1", "approve").json()["draft"]
    sent = app.post(f"/api/emails/{email['id']}/send", json={"body": text})
    assert sent.status_code == 200
    assert sent.json()["email"]["actions_taken"] == ["Refunded $38.99 to Visa ending 4417"]
    done = app.get(f"/api/emails/{email['id']}").json()
    assert done["actions_taken"] == ["Refunded $38.99 to Visa ending 4417"] and done["draft"] is None
    assert _decide(app, email, "s1", "approve").status_code == 409   # answered: nothing left to decide


def test_pending_suggestions_are_not_carried_out_on_send(app, fake):
    _admin(fake, script=[
        {"tool_calls": [{"name": "suggest_refund", "arguments": {"payment_id": 2}}]},
        {"content": "Hi Sofia,\n\nThe Cartly team will review the duplicate charge." + SIGNED},
    ])
    email, draft = _draft(app, "two identical charges")
    sent = app.post(f"/api/emails/{email['id']}/send", json={"body": draft["draft"]})
    assert sent.json()["email"]["actions_taken"] == []
    card = app.get(f"/api/emails/{email['id']}").json()["customer"]
    assert _order(card, "CLTS31877")["charged_twice"] == "Charged twice: $38.99 + $38.99"


def test_bad_decisions_get_friendly_messages(app, fake):
    email = _find(app, "CLTQ67571")
    r = _decide(app, email, "s1", "approve")
    assert r.status_code == 409 and set(r.json()) == {"message"}       # no draft yet
    r = app.post(f"/api/emails/{email['id']}/actions/s1", json={"decision": "maybe"})
    assert r.status_code == 400 and set(r.json()) == {"message"}


# ---------------------------------------------------------------- survives a restart

def test_a_paused_draft_survives_a_restart(fake, tmp_path):
    env = {**NO_TRIAGE, "CARTLY_DB": str(tmp_path / "cartly.db"), "CARTLY_GATEWAY_URL": f"{fake}/v1",
           "CARTLY_DRAFT_TIMEOUT_S": "5"}
    _admin(fake, script=[
        {"tool_calls": [{"name": "suggest_express_upgrade", "arguments": hannah_express()}]},
        {"content": "Hi Hannah,\n\nThe Cartly team will review your request." + SIGNED},
        {"content": "Hi Hannah,\n\nWe've upgraded your order to Express, free of charge." + SIGNED},
    ])
    url, proc = _start("app.main", env, tmp_path / "app1.log")
    try:
        with httpx.Client(base_url=url, timeout=15) as c:
            email = _find(c, "CLTQ67571")
            first = c.post(f"/api/emails/{email['id']}/draft").json()
            assert first["actions"][0]["status"] == "pending"
    finally:
        _stop(proc)

    url, proc = _start("app.main", env, tmp_path / "app2.log")
    try:
        with httpx.Client(base_url=url, timeout=15) as c:
            reopened = c.get(f"/api/emails/{email['id']}").json()
            assert reopened["draft"] == first                         # text, sources and pending card are back
            r = _decide(c, email, "s1", "approve")
            assert r.status_code == 200 and r.json()["actions"][0]["status"] == "approved"
            assert _order(r.json()["customer"], "CLTQ67571")["shipping"] == "Express"
    finally:
        _stop(proc)


def test_unreachable_ai_after_approval_still_reports_the_action(fake, tmp_path):
    """The action is done once approved; if rewording fails, code writes the sentence."""
    env = {**NO_TRIAGE, "CARTLY_DB": str(tmp_path / "cartly.db"), "CARTLY_GATEWAY_URL": f"{fake}/v1",
           "CARTLY_DRAFT_TIMEOUT_S": "5"}
    _admin(fake, script=[
        {"tool_calls": [{"name": "suggest_refund", "arguments": {"payment_id": 2}}]},
        {"content": "Hi Sofia,\n\nThe Cartly team will review the duplicate charge." + SIGNED},
    ])
    url, proc = _start("app.main", env, tmp_path / "app1.log")
    try:
        with httpx.Client(base_url=url, timeout=15) as c:
            email = _find(c, "two identical charges")
            c.post(f"/api/emails/{email['id']}/draft").raise_for_status()
    finally:
        _stop(proc)
    env["CARTLY_GATEWAY_URL"] = f"http://127.0.0.1:{free_port()}/v1"   # the AI is gone now
    url, proc = _start("app.main", env, tmp_path / "app2.log")
    try:
        with httpx.Client(base_url=url, timeout=15) as c:
            r = _decide(c, email, "s1", "approve")
            assert r.status_code == 200
            assert "We have refunded the duplicate charge of $38.99" in r.json()["draft"]
    finally:
        _stop(proc)


# ---------------------------------------------------------------- one item: a refund or a replacement, never both

@pytest.mark.parametrize("first, second", [("suggest_return_label", "suggest_replacement"),
                                           ("suggest_replacement", "suggest_return_label")])
def test_an_item_is_returned_or_replaced_never_both(app, fake, first, second):
    args = {"order_number": "CLTB77310"}
    _admin(fake, script=[
        {"tool_calls": [{"name": first, "arguments": args}, {"name": second, "arguments": args}]},
        {"content": "Hi Tom,\n\nThe Cartly team will review your request." + SIGNED},
        {"content": "Hi Tom,\n\nDone." + SIGNED},
        # Asking again after the first was carried out doesn't help either.
        {"tool_calls": [{"name": second, "arguments": args}]},
        {"content": "Hi Tom,\n\nThe Cartly team will review your request." + SIGNED},
    ])
    email, draft = _draft(app, "four ceramic mugs")
    assert len(draft["actions"]) == 1
    assert _decide(app, email, "s1", "approve").json()["actions"][0]["status"] == "approved"
    assert _draft(app, "four ceramic mugs")[1]["actions"] == []


# ---------------------------------------------------------------- free Express needs a date

@pytest.mark.parametrize("needle, args", [
    ("new address", {"order_number": "CLTP44102"}),                                  # no date at all
    ("new address", {"order_number": "CLTP44102", "needed_by": "tomorrow"}),         # not in the email
    ("CLTQ67571", {"order_number": "CLTQ67571"}),                                    # the AI didn't name it
])
def test_express_is_only_free_for_a_date_the_customer_named(app, fake, needle, args):
    _admin(fake, script=[{"tool_calls": [{"name": "suggest_express_upgrade", "arguments": args}]},
                         {"content": "Hi,\n\nThe Cartly team will review your request." + SIGNED}])
    assert _draft(app, needle)[1]["actions"] == []


# ---------------------------------------------------------------- claims the records don't back

FALSE = "Hi Daniel,\n\nWe've refunded you $500.00 in full." + SIGNED


def test_a_false_claim_is_corrected_once_before_anyone_sees_it(app, fake):
    good = "Hi Daniel,\n\nThe Cartly team will review your request and get back to you." + SIGNED
    _admin(fake, script=[{"content": FALSE}, {"content": good}])
    _, draft = _draft(app, "sealed")
    assert draft["draft"] == good and draft["warnings"] == []
    asked = _bodies(fake)[-1]["messages"][-1]["content"]
    assert "It says a refund has been made" in asked and "$500.00" in asked


def test_a_false_claim_that_stays_is_shown_as_a_warning(app, fake):
    _admin(fake, script=[{"content": FALSE}, {"content": FALSE}])
    email, draft = _draft(app, "sealed")
    assert draft["draft"] == FALSE and len(_bodies(fake)) == 2                  # one correction, no loop
    assert draft["warnings"] == ["It says a refund has been made, but our records don't show it.",
                                 "$500.00 isn't in this customer's records or our policy."]
    assert app.get(f"/api/emails/{email['id']}").json()["draft"]["warnings"] == draft["warnings"]


def test_a_rewrite_with_the_wrong_date_falls_back_to_code_words(app, fake):
    _admin(fake, script=[
        {"tool_calls": [{"name": "suggest_express_upgrade", "arguments": hannah_express()}]},
        {"content": "Hi Hannah,\n\nThe Cartly team will review your request." + SIGNED},
        {"content": "Hi Hannah,\n\nWe've upgraded you to Express, so it will arrive tomorrow." + SIGNED},
    ])
    email, _ = _draft(app, "CLTQ67571")
    data = _decide(app, email, "s1", "approve").json()
    assert "tomorrow" not in data["draft"] and data["warnings"] == []
    assert f"expected to arrive by {_nice(hannah_dates()['express'])}" in data["draft"]

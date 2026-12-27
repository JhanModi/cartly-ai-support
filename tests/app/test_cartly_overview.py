"""Cartly Phase 6: the manager's Overview, draft acceptance, AI cost and returns arriving.

HTTP only. The fake provider plays the AI; with `gateway_provider` and `usage` it also plays the
gateway's provider header and token counts, so AI cost can be checked exactly.
"""

from __future__ import annotations

import json
import time
from datetime import date, datetime, timedelta

import httpx
import pytest

from cartly_helpers import _admin, _find, _seed, _start, _stop, hannah_dates, hannah_express

SIGNED = "\n\nBest wishes,\nCartly Support"
MILLION = {"prompt_tokens": 1_000_000, "completion_tokens": 1_000_000}
GROQ_PER_CALL = 0.33 + 0.71          # one request of 1M in + 1M out at the groq list price


def _draft(app, needle: str) -> tuple[dict, dict]:
    email = _find(app, needle)
    r = app.post(f"/api/emails/{email['id']}/draft")
    assert r.status_code == 200, r.text
    return email, r.json()


def _send(app, email: dict, body: str) -> None:
    r = app.post(f"/api/emails/{email['id']}/send", json={"body": body})
    assert r.status_code == 200, r.text


def _overview(app) -> dict:
    r = app.get("/api/overview")
    assert r.status_code == 200, r.text
    return r.json()


def _stats(fake: str) -> int:
    return httpx.get(f"{fake}/admin/stats", timeout=5).json()["request_count"]


def _settle(fake: str, quiet: float = 1.0, timeout: float = 30) -> int:
    """Wait until the fake has had no requests for `quiet` seconds (background notes/triage done)."""
    deadline = time.monotonic() + timeout
    last, since = _stats(fake), time.monotonic()
    while time.monotonic() < deadline:
        time.sleep(0.2)
        now = _stats(fake)
        if now != last:
            last, since = now, time.monotonic()
        elif time.monotonic() - since >= quiet:
            return now
    raise AssertionError("the app kept calling the AI")


EXPRESS_DAY = f"{hannah_dates()['express']:%b} {hannah_dates()['express'].day}"
DRAFT_H = ("Hi Hannah,\n\nThanks for letting us know about your trip. Our policy offers free Express shipping on order "
           "CLTQ67571 when it helps you meet a date. The Cartly team will review this and email you shortly." + SIGNED)
DRAFT_S = ("Hi Sofia,\n\nI'm sorry about the duplicate charge on order CLTS31877. The Cartly team will review "
           "the two payments of $38.99 and get back to you shortly with an update." + SIGNED)
DRAFT_A = ("Hi Aisha,\n\nI'm sorry you received a kettle instead of the walnut desk lamp from order CLTR20984. "
           "The Cartly team will review this and arrange the right item for you." + SIGNED)


# ---------------------------------------------------------------- draft acceptance

def test_sent_replies_are_measured_against_the_ai_draft(app, fake):
    drafted = {}
    for needle, text in (("CLTQ67571", DRAFT_H), ("two identical charges", DRAFT_S), ("CLTR20984", DRAFT_A)):
        _admin(fake, script=[{"content": text}])
        drafted[needle] = _draft(app, needle)
    _send(app, drafted["CLTQ67571"][0], drafted["CLTQ67571"][1]["draft"])                     # unchanged
    _send(app, drafted["two identical charges"][0],
          drafted["two identical charges"][1]["draft"].replace("shortly", "today"))          # one word: light
    _send(app, drafted["CLTR20984"][0], "Hi Aisha,\n\nSorry! A new lamp ships tomorrow.\n\nMaya")  # rewrite: heavy
    _send(app, _find(app, "new address"), "Hi Marco,\n\nDone, your order goes to the new address.\n\nMaya")

    d = _overview(app)["today"]["drafts"]
    assert d["counts"] == {"unchanged": 1, "light": 1, "heavy": 1}
    assert d["percent"] == {"unchanged": 33, "light": 33, "heavy": 33}
    assert d["no_draft"] == 1 and d["sent_with_draft"] == 3
    assert d["regenerated"] == 0 and d["regenerated_one_in"] is None
    assert _overview(app)["today"]["value"]["replies_used"] == 2       # unchanged + light only


def test_whitespace_only_changes_count_as_unchanged(app, fake):
    _admin(fake, script=[{"content": DRAFT_H}])
    email, draft = _draft(app, "CLTQ67571")
    _send(app, email, "  " + draft["draft"].replace("\n\n", "\n\n\n") + "\n")
    assert _overview(app)["today"]["drafts"]["counts"]["unchanged"] == 1


def test_regenerate_moves_the_comparison_point_and_is_counted(app, fake):
    second = DRAFT_H.replace("Thanks for letting us know about your trip.", "Good news about your order.")
    _admin(fake, script=[{"content": "Hi Hannah,\n\nWe'll look into it." + SIGNED}, {"content": second}])
    email, first = _draft(app, "CLTQ67571")
    r = app.post(f"/api/emails/{email['id']}/draft")                 # Regenerate
    assert r.status_code == 200 and r.json()["draft"] == second
    _send(app, email, second)                                       # the new draft, unchanged
    d = _overview(app)["today"]["drafts"]
    assert d["counts"]["unchanged"] == 1 and d["regenerated"] == 1 and d["regenerated_one_in"] == 1


def test_sending_the_older_draft_after_regenerating_is_an_edit(app, fake):
    first = "Hi Hannah,\n\nWe'll look into it." + SIGNED
    _admin(fake, script=[{"content": first}, {"content": DRAFT_H}])
    email, _ = _draft(app, "CLTQ67571")
    app.post(f"/api/emails/{email['id']}/draft")
    _send(app, email, first)                                        # compared with the latest draft shown
    assert _overview(app)["today"]["drafts"]["counts"]["heavy"] == 1


def _approve_flow(app, fake, needle, tool, args, before_edit, rewritten):
    _admin(fake, script=[{"tool_calls": [{"name": tool, "arguments": args}]},
                         {"content": DRAFT_S if "charges" in needle else DRAFT_H}, {"content": rewritten}])
    email, draft = _draft(app, needle)
    r = app.post(f"/api/emails/{email['id']}/actions/s1",
                 json={"decision": "approve", "draft": before_edit(draft["draft"])})
    assert r.status_code == 200 and r.json()["draft"] == rewritten, r.text
    return email


def test_edits_before_an_approval_are_not_absorbed_by_the_rewrite(app, fake):
    rewritten = "Hi Sofia,\n\nWe've refunded the duplicate $38.99 charge to your Visa ending 4417." + SIGNED
    email = _approve_flow(app, fake, "two identical charges", "suggest_refund", {"payment_id": 2},
                          lambda _: "Hi Sofia,\n\nMy own words entirely: refund coming, sorry!\n\nMaya", rewritten)
    _send(app, email, rewritten)                                    # the rewrite, sent unchanged
    assert _overview(app)["today"]["drafts"]["counts"] == {"unchanged": 0, "light": 0, "heavy": 1}


def test_light_edits_before_and_none_after_an_approval_are_light(app, fake):
    rewritten = f"Hi Hannah,\n\nWe've upgraded order CLTQ67571 to Express, arriving by {EXPRESS_DAY}." + SIGNED
    email = _approve_flow(app, fake, "CLTQ67571", "suggest_express_upgrade", hannah_express(),
                          lambda t: t.replace("Best wishes", "Best wishes and safe travels"), rewritten)
    _send(app, email, rewritten)
    assert _overview(app)["today"]["drafts"]["counts"] == {"unchanged": 0, "light": 1, "heavy": 0}


def test_edits_after_an_approval_are_measured_against_the_rewrite(app, fake):
    rewritten = f"Hi Hannah,\n\nWe've upgraded order CLTQ67571 to Express, arriving by {EXPRESS_DAY}." + SIGNED
    email = _approve_flow(app, fake, "CLTQ67571", "suggest_express_upgrade", hannah_express(),
                          lambda t: t, rewritten)
    _send(app, email, "Hi Hannah, it's sorted and arrives Wednesday. Have a great trip!\n\nMaya")
    assert _overview(app)["today"]["drafts"]["counts"]["heavy"] == 1


# ---------------------------------------------------------------- AI cost

def test_ai_cost_is_tokens_times_list_price(app, fake):
    _settle(fake)
    before_calls, before_cost = _stats(fake), _overview(app)["today"]["value"]["ai_cost"]
    assert before_cost == 0
    _admin(fake, gateway_provider="groq", usage=MILLION, script=[{"content": DRAFT_H}])
    email, draft = _draft(app, "CLTQ67571")
    calls = _stats(fake) - before_calls
    assert calls >= 1
    assert _overview(app)["today"]["value"]["ai_cost"] == pytest.approx(calls * GROQ_PER_CALL)

    # Writing notes after a reply is AI work too, and counts.
    _send(app, email, draft["draft"])
    total = _settle(fake) - before_calls
    assert total > calls
    assert _overview(app)["today"]["value"]["ai_cost"] == pytest.approx(total * GROQ_PER_CALL)


def test_local_and_unknown_providers_cost_nothing(app, fake):
    _settle(fake)
    _admin(fake, gateway_provider="ollama", usage=MILLION, script=[{"content": DRAFT_H}])
    _draft(app, "CLTQ67571")
    _admin(fake, gateway_provider="none", usage=MILLION, script=[{"content": DRAFT_S}])
    _draft(app, "two identical charges")
    assert _overview(app)["today"]["value"]["ai_cost"] == 0


def test_failed_ai_requests_cost_nothing(app, fake):
    _settle(fake)
    _admin(fake, gateway_provider="groq", usage=MILLION, fail_status=503)
    email = _find(app, "CLTQ67571")
    assert app.post(f"/api/emails/{email['id']}/draft").status_code != 200
    assert _overview(app)["today"]["value"]["ai_cost"] == 0


@pytest.fixture
def triage_app(tmp_path):
    fake, fake_proc = _start("fake_provider.app", {"FAKE_FAIL_STATUS": "", "FAKE_DELAY_MS": ""}, tmp_path / "f.log")
    _admin(fake, gateway_provider="groq", usage=MILLION, script=[])
    db = tmp_path / "cartly.db"
    _seed(db)
    env = {"CARTLY_DB": str(db), "CARTLY_GATEWAY_URL": "http://127.0.0.1:9/v1", "CARTLY_TRIAGE_URL": f"{fake}/v1",
           "CARTLY_DRAFT_TIMEOUT_S": "5", "CARTLY_FOLLOWUP_DELAY_S": "0", "CARTLY_TRIAGE_PACE_S": "0"}
    url, proc = _start("app.main", env, tmp_path / "app.log")
    with httpx.Client(base_url=url, timeout=15) as client:
        yield client, fake
    _stop(proc)
    _stop(fake_proc)


def test_triage_requests_count_towards_ai_cost(triage_app):
    client, fake = triage_app
    calls = _settle(fake, quiet=2.0, timeout=90)          # every email tried twice, all fail (plain text)
    assert calls > 0
    assert _overview(client)["today"]["value"]["ai_cost"] == pytest.approx(calls * GROQ_PER_CALL)


# ---------------------------------------------------------------- the overview's numbers

def test_overview_adds_sample_history_and_today(app):
    o = _overview(app)
    chart = o["chart"]
    assert len(chart) == 15
    assert chart[-1]["sample"] is False and all(c["sample"] for c in chart[:-1])   # seeded today
    assert o["sample_before"] == chart[-1]["label"]
    week_days = chart[-(len(chart) - next(i for i, c in enumerate(chart)
                                          if c["date"] >= _monday(chart[-1]["date"]))):]
    assert o["week"]["received"] == sum(c["received"] for c in week_days)
    assert o["week"]["answered"] == sum(c["answered"] for c in week_days)
    assert o["week"]["value"]["staff_saved"] == pytest.approx(sum(c["staff_saved"] for c in week_days), abs=0.05)
    assert o["week"]["includes_sample"] is (len(week_days) > 1)
    arrived_today = sum(1 for e in _all_emails(app)
                        if datetime.fromisoformat(e["received_at"]).astimezone().date().isoformat() == chart[-1]["date"])
    assert o["today"]["received"] == chart[-1]["received"] == arrived_today    # seeded emails from today
    assert o["today"]["answered"] == 0 and o["today"]["value"]["ai_cost"] == 0


def _all_emails(app) -> list[dict]:
    return [e for status in ("waiting", "done") for e in app.get("/api/emails", params={"status": status}).json()["emails"]]


def _monday(iso: str) -> str:
    d = date.fromisoformat(iso)
    return (d - timedelta(days=d.weekday())).isoformat()


def test_waiting_numbers_match_the_inbox(app):
    o = _overview(app)
    assert o["waiting"] == app.get("/api/summary").json()["waiting"]
    assert o["urgent_waiting"] == 0                                 # triage is off in these tests
    _send(app, _find(app, "CLTQ67571"), "Hi, on it.\n\nMaya")
    assert _overview(app)["waiting"] == o["waiting"] - 1
    assert _overview(app)["today"]["answered"] == 1


def test_sample_history_is_the_same_after_every_reset(app_env):
    url, db = app_env
    with httpx.Client(base_url=url, timeout=15) as c:
        first = c.get("/api/overview").json()["chart"][:-1]           # the sample days
        _seed(db)
        assert c.get("/api/overview").json()["chart"][:-1] == first


def test_nothing_technical_in_the_overview(app):
    text = json.dumps(_overview(app)).lower()
    for word in ("token", "groq", "gemini", "ollama", "gpt", "model", "provider", "prompt", "completion"):
        assert word not in text, word


def test_assumptions_change_staff_time_saved(app):
    o = _overview(app)
    used = o["week"]["value"]["replies_used"]
    assert o["settings"] == {"minutes_per_reply": 6.0, "hourly_cost": 25.0}
    assert o["week"]["value"]["staff_saved"] == pytest.approx(used * 6 / 60 * 25, abs=0.006)     # shown to the cent
    r = app.put("/api/overview/settings", json={"minutes_per_reply": 10, "hourly_cost": 40})
    assert r.status_code == 200
    assert r.json()["week"]["value"]["staff_saved"] == pytest.approx(used * 10 / 60 * 40, abs=0.006)
    assert _overview(app)["settings"] == {"minutes_per_reply": 10.0, "hourly_cost": 40.0}    # saved


@pytest.mark.parametrize("body", [{"minutes_per_reply": -1}, {"minutes_per_reply": 61}, {"hourly_cost": 501},
                                  {"hourly_cost": -5}])
def test_assumptions_are_validated(app, body):
    r = app.put("/api/overview/settings", json=body)
    assert r.status_code == 400 and r.json()["message"]
    assert _overview(app)["settings"] == {"minutes_per_reply": 6.0, "hourly_cost": 25.0}


# ---------------------------------------------------------------- returns arriving

def _returns(app) -> dict[str, dict]:
    return {r["item"]: r for r in _overview(app)["returns"]}


def _received(app, r: dict, condition: str) -> httpx.Response:
    return app.post(f"/api/returns/{r['id']}/received", json={"condition": condition})


def _decide(app, r: dict, decision: str) -> httpx.Response:
    return app.post(f"/api/returns/{r['id']}/decision", json={"decision": decision})


def test_two_returns_are_on_their_way_after_a_reset(app):
    items = _returns(app)
    assert set(items) == {"Knitted throw blanket", "Bamboo desk organizer"}
    assert {r["state"] for r in items.values()} == {"on_the_way"}
    assert items["Knitted throw blanket"]["customer"] == "Rachel Moore"


def test_opened_return_is_refunded_per_the_policy_once(app):
    item = _returns(app)["Bamboo desk organizer"]
    refunds_before = _overview(app)["today"]["actions"]
    r = _received(app, item, "opened")
    assert r.status_code == 200
    row = next(x for x in r.json()["returns"] if x["id"] == item["id"])
    # $34.00 less the 15% restocking fee ($5.10) and $5.95 return shipping, per the policy text.
    assert row["state"] == "decide" and row["card"]["text"].startswith("Refund $22.95 for the returned bamboo desk")
    assert "Mastercard ending 5154" in row["card"]["text"]
    assert _received(app, item, "unopened").status_code == 409             # marked received only once

    r = _decide(app, item, "approve")
    assert r.status_code == 200
    row = next(x for x in r.json()["returns"] if x["id"] == item["id"])
    assert row["state"] == "refunded" and row["done"] == ("Refunded $22.95 for the returned bamboo desk organizer "
                                                          "to Mastercard ending 5154")
    acts = _overview(app)["today"]["actions"]
    assert acts["refunds"] == refunds_before["refunds"] + 1
    assert acts["refund_total"] == pytest.approx(refunds_before["refund_total"] + 22.95)
    assert _decide(app, item, "approve").status_code == 409               # never twice
    assert _overview(app)["today"]["actions"]["refunds"] == acts["refunds"]


def test_unopened_return_gets_the_full_item_price(app):
    item = _returns(app)["Knitted throw blanket"]
    r = _received(app, item, "unopened")
    row = next(x for x in r.json()["returns"] if x["id"] == item["id"])
    assert row["card"]["text"].startswith("Refund $54.00 for the returned knitted throw blanket")
    assert "full item price" in row["card"]["text"]


def test_dismissed_return_gets_no_refund(app):
    item = _returns(app)["Knitted throw blanket"]
    _received(app, item, "unopened")
    r = _decide(app, item, "dismiss")
    assert r.status_code == 200
    row = next(x for x in r.json()["returns"] if x["id"] == item["id"])
    assert row["state"] == "no_refund" and row["card"] is None
    assert _overview(app)["today"]["actions"]["refunds"] == 0
    assert _decide(app, item, "approve").status_code == 409


def test_bad_return_requests_are_refused(app):
    item = _returns(app)["Knitted throw blanket"]
    assert _received(app, item, "broken").status_code == 400
    assert _received(app, {"id": 99999}, "opened").status_code == 409     # no such return label
    assert _decide(app, item, "approve").status_code == 409               # not received yet
    assert _decide(app, item, "maybe").status_code == 400


def test_a_return_label_approved_in_the_inbox_appears_and_refunds(app, fake):
    _admin(fake, script=[{"tool_calls": [{"name": "suggest_return_label", "arguments": {"order_number": "CLTD58213"}}]},
                         {"content": "Hi Daniel,\n\nThe Cartly team will review your request." + SIGNED},
                         {"content": "Hi Daniel,\n\nYour return label is on its way." + SIGNED}])
    email, _ = _draft(app, "sealed")
    r = app.post(f"/api/emails/{email['id']}/actions/s1", json={"decision": "approve", "draft": ""})
    assert r.status_code == 200, r.text
    rows = _overview(app)["returns"]
    assert rows[0]["customer"] == "Daniel Okafor" and rows[0]["state"] == "on_the_way"     # newest first
    r = _received(app, rows[0], "unopened")
    row = next(x for x in r.json()["returns"] if x["id"] == rows[0]["id"])
    assert "full item price" in row["card"]["text"]
    assert _decide(app, rows[0], "approve").status_code == 200
    assert _overview(app)["today"]["actions"]["return_labels"] == 1

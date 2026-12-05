"""Phase 5: smart triage (OpenAI Agents SDK) and the repeat-issue badge. HTTP only, fake provider only.

The app triages every seeded email at startup, newest first, through its own fake provider
(CARTLY_TRIAGE_URL), so the script below is written in that order. The drafting gateway is
unreachable: nothing here needs a draft.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from cartly_helpers import _bodies, _seed, _start, _stop

UNREACHABLE = "http://127.0.0.1:9/v1"
SEEDED = 14


def handoff(team: str) -> dict:
    return {"tool_calls": [{"name": f"transfer_to_{team.lower()}", "arguments": {}}]}


def filed(urgency: str, reason: str, summary: str) -> dict:
    return {"tool_calls": [{"name": "file_triage",
                            "arguments": {"urgency": urgency, "urgency_reason": reason, "summary": summary}}]}


def text(content: str) -> dict:
    return {"content": content}


LONG = ("Customer was charged twice for one desk organizer order after the app update and wants the "
        "duplicate charge removed as soon as possible please")

# Newest first, as the worker takes them. Second attempts come after every first attempt.
SCRIPT = [
    # Hannah: Shipping looks up her orders first, then files.
    handoff("Shipping"), {"tool_calls": [{"name": "get_my_orders", "arguments": {}}]},
    filed("urgent", "Needs it before Dec 18 flight", "Wants phone cases delivered before Dec 18, or a refund"),
    handoff("Returns"), filed("normal", "", "Wants a full refund on used headphones"),           # Kenji
    text("I can't help with that."), text("Still no."),                                          # Victor: 1st attempt fails
    handoff("Billing"), filed("urgent", "Charged twice", LONG),                                  # Sofia
    handoff("Returns"), filed("normal", "", "Got a kettle instead of a desk lamp"),              # Aisha
    handoff("Returns"), filed("urgent", "", "Wants to return an unopened blender"),              # Daniel: urgent, no reason
    handoff("Shipping"), filed("normal", "", "Wants order CLTP44102 sent to a new address"),     # Marco
    handoff("Returns"), filed("normal", "", "One mug arrived chipped; wants a replacement"),     # Tom
    handoff("General"), filed("normal", "", "Asks about a student discount"),                    # Liam
    handoff("General"), filed("normal", "", "Password reset email never arrives"),               # Priya
    handoff("General"), filed("normal", "", "Asks for gift wrapping without a receipt"),         # Grace
    handoff("Returns"), filed("normal", "", "Wants to exchange a hoodie for size L"),            # Ethan
    handoff("Shipping"), filed("normal", "", "Wants an order placed by mistake cancelled"),      # Olivia
    handoff("General"), text("Thanks, Noah!"), text("You're welcome."),                          # Noah: writes, nudged, fails
    # Second attempts, newest first: Victor, Daniel, Noah.
    handoff("General"), filed("normal", "", "Asks for another customer's order details"),
    handoff("Returns"), filed("normal", "", "Wants to return an unopened blender"),
    handoff("General"), text("Thank you!"), text("Thanks again."),
]


def _wait_sorted(client: httpx.Client, n: int, timeout: float = 60) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        s = client.get("/api/summary").json()
        if s["sorted"] >= n:
            return s
        time.sleep(0.2)
    raise AssertionError(f"triage didn't settle: {client.get('/api/summary').json()}")


def _all(client: httpx.Client) -> list[dict]:
    return (client.get("/api/emails", params={"status": "waiting"}).json()["emails"]
            + client.get("/api/emails", params={"status": "done"}).json()["emails"])


def _row(client: httpx.Client, needle: str) -> dict:
    for e in _all(client):
        if needle in e["subject"]:
            return e
    raise AssertionError(f"no email with subject containing {needle!r}")


def _tool_names(body: dict) -> list[str]:
    return [t["function"]["name"] for t in body.get("tools") or []]


@pytest.fixture(scope="module")
def triaged(tmp_path_factory):
    d = tmp_path_factory.mktemp("cartly_triage")
    fake, fake_proc = _start("fake_provider.app", {"FAKE_FAIL_STATUS": "", "FAKE_DELAY_MS": ""}, d / "fake.log")
    assert httpx.post(f"{fake}/admin/config", json={"script": SCRIPT}, timeout=5).status_code == 200
    db = d / "cartly.db"
    _seed(db)
    env = {"CARTLY_DB": str(db), "CARTLY_GATEWAY_URL": UNREACHABLE, "CARTLY_TRIAGE_URL": f"{fake}/v1",
           "CARTLY_DRAFT_TIMEOUT_S": "5", "CARTLY_FOLLOWUP_DELAY_S": "0", "OPENAI_API_KEY": "",
           "CARTLY_TRIAGE_PACE_S": "0"}
    url, proc = _start("app.main", env, d / "app.log")
    with httpx.Client(base_url=url, timeout=15) as client:
        _wait_sorted(client, SEEDED)
        yield client, fake, d / "app.log"
    _stop(proc)
    _stop(fake_proc)


def test_seeded_emails_get_tags_summary_and_urgency(triaged):
    client, _, _ = triaged
    hannah = _row(client, "Phone cases")
    assert hannah["team"] == "Shipping" and hannah["urgent"] is True
    assert hannah["urgent_reason"] == "Needs it before Dec 18 flight"
    assert hannah["summary"] == "Wants phone cases delivered before Dec 18, or a refund"
    kenji = _row(client, "Refund for my headphones")
    assert kenji["team"] == "Returns" and kenji["urgent"] is False and kenji["urgent_reason"] is None
    sofia = _row(client, "charged twice")
    assert sofia["team"] == "Billing" and sofia["urgent"] is True
    assert len(sofia["summary"]) <= 111 and sofia["summary"].endswith("…")
    assert _row(client, "Exchange for a larger size")["team"] == "Returns"     # done emails are triaged too
    teams = {e["subject"]: e["team"] for e in _all(client)}
    assert set(teams.values()) <= {"Billing", "Shipping", "Returns", "General", None}


def test_failed_first_attempt_gets_one_more_try(triaged):
    client, _, _ = triaged
    victor = _row(client, "account verification")         # wrote text twice, then succeeded on the retry
    assert victor["team"] == "General" and victor["summary"]
    daniel = _row(client, "unopened blender")              # urgent without a reason is rejected, then retried
    assert daniel["team"] == "Returns" and daniel["urgent"] is False


def test_both_attempts_failed_means_no_tags(triaged):
    client, _, _ = triaged
    noah = _row(client, "Thank you!")
    assert noah["team"] is None and noah["urgent"] is False and noah["summary"] is None
    assert noah["preview"].startswith("Just wanted to say")    # the raw preview stays
    opened = client.get(f"/api/emails/{noah['id']}").json()
    assert opened["team"] is None and "triage_state" not in opened and "triage_summary" not in opened


def test_requests_use_chat_completions_handoffs_and_scoped_lookups(triaged):
    _, fake, log = triaged
    bodies = _bodies(fake)
    first = bodies[0]
    assert first["model"] == "premium"           # the default chosen in C5.4
    assert sorted(_tool_names(first)) == ["transfer_to_billing", "transfer_to_general",
                                          "transfer_to_returns", "transfer_to_shipping"]
    assert "Phone cases" in first["messages"][-1]["content"]
    shipping = bodies[1]
    assert sorted(_tool_names(shipping)) == ["file_triage", "get_my_orders", "get_order"]
    filing = bodies[2]
    results = [m["content"] for m in filing["messages"] if m["role"] == "tool"]
    lookup = next(r for r in results if "orders" in r)
    assert "CLTQ67571" in lookup                              # Hannah's own order
    assert "CLTR20984" not in lookup and "CLTP44102" not in lookup   # nobody else's
    billing = next(b for b in bodies if "get_my_payments" in _tool_names(b))
    assert sorted(_tool_names(billing)) == ["file_triage", "get_my_orders", "get_my_payments"]
    assert any(_tool_names(b) == ["file_triage"] for b in bodies)   # General has no lookups
    assert all(b["model"] == "premium" for b in bodies)
    # Tracing is off: the SDK never tries (or complains about) exporting traces.
    assert "trac" not in log.read_text(encoding="utf-8", errors="replace").lower()


def test_followup_is_triaged_when_it_arrives(triaged):
    client, fake, _ = triaged
    assert httpx.post(f"{fake}/admin/config", json={"script": [
        handoff("Shipping"), filed("urgent", "Flight on Dec 18", "Checks the phone cases arrive before her flight"),
    ]}, timeout=5).status_code == 200
    hannah = _row(client, "Phone cases for order CLTQ67571 – need")
    sent = client.post(f"/api/emails/{hannah['id']}/send", json={"body": "Hi Hannah, all sorted."})
    assert sent.status_code == 200
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        rows = [e for e in client.get("/api/emails", params={"status": "waiting"}).json()["emails"]
                if e["subject"] == "Re: Phone cases for order CLTQ67571"]
        if rows and rows[0]["team"]:
            break
        time.sleep(0.2)
    else:
        raise AssertionError("the follow-up wasn't triaged")
    assert rows[0]["team"] == "Shipping" and rows[0]["urgent"] is True
    assert rows[0]["summary"] == "Checks the phone cases arrive before her flight"
    # A follow-up on the same order is not a repeat issue.
    assert client.get(f"/api/emails/{rows[0]['id']}").json()["repeat_issue"] is None


def test_repeat_issue_badge_comes_from_history(triaged):
    client, _, _ = triaged
    month = (datetime.now(timezone.utc) - timedelta(days=50)).strftime("%B")
    aisha = client.get(f"/api/emails/{_row(client, 'Wrong item')['id']}").json()
    assert aisha["repeat_issue"] == f"Repeat issue: damaged item, {month}"
    for needle in ("unopened blender", "Parcel arrived damaged", "Refund for my headphones"):
        opened = client.get(f"/api/emails/{_row(client, needle)['id']}").json()
        assert opened["repeat_issue"] is None, needle


# --------------------------------------------------------------------------- triage down

@pytest.fixture(scope="module")
def triage_down(tmp_path_factory):
    d = tmp_path_factory.mktemp("cartly_triage_down")
    fake, fake_proc = _start("fake_provider.app", {"FAKE_FAIL_STATUS": "503", "FAKE_DELAY_MS": ""}, d / "fake.log")
    db = d / "cartly.db"
    _seed(db)
    env = {"CARTLY_DB": str(db), "CARTLY_GATEWAY_URL": UNREACHABLE, "CARTLY_TRIAGE_URL": f"{fake}/v1",
           "CARTLY_FOLLOWUP_DELAY_S": "0", "OPENAI_API_KEY": "", "CARTLY_TRIAGE_PACE_S": "0"}
    url, proc = _start("app.main", env, d / "app.log")
    with httpx.Client(base_url=url, timeout=15) as client:
        yield client, fake
    _stop(proc)
    _stop(fake_proc)


def test_inbox_works_without_tags_when_triage_fails(triage_down):
    client, fake = triage_down
    assert client.get("/api/emails").status_code == 200      # usable straight away, before triage settles
    _wait_sorted(client, SEEDED)
    assert httpx.get(f"{fake}/admin/stats", timeout=5).json()["request_count"] == 2 * SEEDED   # two tries each
    rows = _all(client)
    assert len(rows) == SEEDED
    assert all(e["team"] is None and not e["urgent"] and e["summary"] is None and e["preview"] for e in rows)
    opened = client.get(f"/api/emails/{rows[0]['id']}").json()
    assert opened["subject"] == rows[0]["subject"]

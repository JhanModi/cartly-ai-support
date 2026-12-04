"""Cartly Support app, driven over HTTP only (no imports from app/ or gateway/).

The AI behind the app is the fake provider (it speaks the same OpenAI-compatible API
as the gateway). Each test starts from a freshly seeded inbox.
"""

from __future__ import annotations

import atexit
import json
import os
import socket
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

import httpx
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DRAFT_FAILED = "Couldn't draft a reply right now, please try again."
_procs: list[subprocess.Popen] = []


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _stop(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)


@atexit.register
def _stop_all() -> None:
    for p in _procs:
        _stop(p)


def _start(module: str, env: dict[str, str], log: Path) -> tuple[str, subprocess.Popen]:
    port = _free_port()
    fh = log.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", f"{module}:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=REPO_ROOT, env={**os.environ, **env}, stdout=fh, stderr=subprocess.STDOUT,
    )
    _procs.append(proc)
    url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"{module} exited:\n{log.read_text(encoding='utf-8', errors='replace')}")
        try:
            if httpx.get(f"{url}/health", timeout=1).status_code == 200:
                return url, proc
        except httpx.HTTPError:
            pass
        time.sleep(0.1)
    _stop(proc)
    raise RuntimeError(f"{module} did not start:\n{log.read_text(encoding='utf-8', errors='replace')}")


def _seed(db: Path) -> None:
    subprocess.run([sys.executable, "-m", "app.seed"], cwd=REPO_ROOT, env={**os.environ, "CARTLY_DB": str(db)},
                   check=True, capture_output=True, timeout=60)


@pytest.fixture(scope="module")
def fake(tmp_path_factory):
    d = tmp_path_factory.mktemp("cartly_fake")
    url, proc = _start("fake_provider.app", {"FAKE_FAIL_STATUS": "", "FAKE_DELAY_MS": ""}, d / "fake.log")
    yield url
    _stop(proc)


@pytest.fixture(scope="module")
def app_env(tmp_path_factory, fake):
    d = tmp_path_factory.mktemp("cartly_app")
    db = d / "cartly.db"
    env = {"CARTLY_DB": str(db), "CARTLY_GATEWAY_URL": f"{fake}/v1", "CARTLY_DRAFT_TIMEOUT_S": "5"}
    url, proc = _start("app.main", env, d / "app.log")
    yield url, db
    _stop(proc)


@pytest.fixture
def app(app_env, fake):
    url, db = app_env
    _seed(db)
    httpx.post(f"{fake}/admin/reset", timeout=5)
    with httpx.Client(base_url=url, timeout=15) as c:
        yield c


def _admin(fake: str, **cfg) -> None:
    assert httpx.post(f"{fake}/admin/config", json=cfg, timeout=5).status_code == 200


def _waiting(app) -> list[dict]:
    return app.get("/api/emails", params={"status": "waiting"}).json()["emails"]


def _find(app, needle: str) -> dict:
    for e in _waiting(app):
        full = app.get(f"/api/emails/{e['id']}").json()
        if needle in full["subject"] or needle in full["body"]:
            return full
    raise AssertionError(f"no waiting email mentions {needle!r}")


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
    assert data["summary"] == {"waiting": 10, "done": 3}
    assert app.get("/api/summary").json() == {"waiting": 10, "done": 3}
    times = [e["received_at"] for e in data["emails"]]
    assert times == sorted(times, reverse=True)  # newest first
    assert {"id", "sender_name", "subject", "preview", "received_at", "is_read"} <= set(data["emails"][0])
    assert any(not e["is_read"] for e in data["emails"])

    bodies = " ".join(app.get(f"/api/emails/{e['id']}").json()["body"] for e in data["emails"])
    for needle in ("CLTQ67571", "December 18", "20 days ago", "sealed", "two identical charges",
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
    assert app.get("/api/summary").json() == {"waiting": 10, "done": 3}


# ---------------------------------------------------------------- customer card

def test_customer_card_shows_friendly_order_facts(app):
    hannah = _find(app, "CLTQ67571")["customer"]
    dec20 = date(date.today().year, 12, 20)
    assert hannah["known"] is True and hannah["name"] == "Hannah Brooks"
    assert hannah["customer_since"]
    [order] = hannah["orders"]
    assert order["number"] == "CLTQ67571" and "phone case" in order["items"].lower()
    assert order["status"] == "Being prepared"
    assert order["date"] == f"Expected {dec20:%a}, {dec20:%b} {dec20.day}"
    # Friendly words only: no address, card, email or internal ids on the card.
    text = json.dumps(hannah)
    for hidden in ("Harbor View", "1188", "hannah.brooks@", "back-ordered", '"id"'):
        assert hidden not in text, hidden

    aisha = _find(app, "CLTR20984")["customer"]
    assert aisha["orders"][0]["status"] == "Delivered" and aisha["orders"][0]["date"].startswith("Delivered ")
    assert "lamp" in aisha["orders"][0]["items"].lower()

    assert _find(app, "gift wrapped")["customer"] == {"known": False, "orders": []}  # Grace: no account
    liam = _find(app, "student discount")["customer"]
    assert liam["known"] is True and liam["orders"] == []


# ---------------------------------------------------------------- drafts: the agent

def _requests(fake: str) -> list[dict]:
    return httpx.get(f"{fake}/admin/requests", timeout=5).json()["requests"]


def _bodies(fake: str) -> list[dict]:
    return [r["body"] if "body" in r else r for r in _requests(fake)]


def _tool_results(body: dict) -> list[str]:
    return [m["content"] for m in body["messages"] if m["role"] == "tool"]


def test_agent_looks_up_records_then_writes_the_draft(app, fake):
    final = "Hi Hannah,\n\nYour order is expected on Dec 20.\n\nBest wishes,\nCartly Support"
    _admin(fake, script=[
        {"tool_calls": [{"name": "get_order", "arguments": {"order_number": "CLTQ67571"}},
                        {"name": "lookup_policy", "arguments": {"topic": "cancellations"}}]},
        {"content": final},
    ])
    email = _find(app, "CLTQ67571")
    r = app.post(f"/api/emails/{email['id']}/draft")
    assert r.status_code == 200
    assert r.json() == {"draft": final, "based_on": ["order CLTQ67571", "the cancellation policy"]}

    first, second = _bodies(fake)
    assert first["model"] == "premium"
    assert {t["function"]["name"] for t in first["tools"]} == {"get_my_orders", "get_order", "get_payments",
                                                              "lookup_policy"}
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
    _admin(fake, thought_signatures=True, script=[
        {"tool_calls": [{"name": "get_order", "arguments": {"order_number": "CLTQ67571"}},
                        {"name": "lookup_policy", "arguments": {"topic": "cancellations"}}]},
        {"tool_calls": [{"name": "get_my_orders", "arguments": {}}]},
        {"content": "Hi Hannah,\n\nIt's expected on Dec 20.\n\nBest wishes,\nCartly Support"},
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
    url, proc = _start("app.main", {"CARTLY_DB": str(db), "CARTLY_GATEWAY_URL": f"http://127.0.0.1:{_free_port()}/v1"},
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
    assert data["summary"] == {"waiting": 9, "done": 4}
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
    assert app.get("/api/summary").json() == {"waiting": 10, "done": 3}


def test_draft_spacing_is_normalized(app, fake):
    odd = f"Hi,\n\nyour order{chr(0x202F)}CLTQ67571 and Dec{chr(0x00A0)}18, non{chr(0x2011)}stop.  \n\nBest wishes,  \nCartly Support"
    _admin(fake, reply=odd)
    r = app.post(f"/api/emails/{_waiting(app)[0]['id']}/draft")
    assert r.json() == {"draft": "Hi,\n\nyour order CLTQ67571 and Dec 18, non-stop.\n\nBest wishes,\nCartly Support",
                        "based_on": []}

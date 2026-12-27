"""The fixed workflow (F5.1) must be able to do everything the test asks of it, so that a lost point
is the design's and not a bug's. The comparison itself is checked too. No AI here."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

# Repo root on sys.path here, not in a conftest.py: see test_pricing.py.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app import db, seed, store  # noqa: E402
from evals import replies, reply_workflow  # noqa: E402

CASES = {c["id"]: c for c in replies.load_cases()}
NOW = datetime.now(timezone.utc)


@pytest.fixture(scope="module", autouse=True)
def demo_store(tmp_path_factory):
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("CARTLY_DB", str(tmp_path_factory.mktemp("workflow") / "cartly.db"))
        seed.reset()
        yield


def _prepared(cid: str):
    email = replies.email_for(CASES[cid], 0, NOW)
    with db.connect() as conn:
        customer = store.customer_for_email(conn, email["sender_email"])
        offered = reply_workflow.options(conn, customer, f"{email['subject']}\n{email['body']}", NOW.date())
    return email, customer, offered


@pytest.mark.parametrize("cid", CASES)
def test_every_correct_action_is_on_the_list(cid):
    _, _, offered = _prepared(cid)
    for action in {a for accepted in CASES[cid]["actions"] for a in accepted}:
        kind, order = action.split(":")
        assert any(o["kind"] == kind and order in json.dumps([o["args"], o["card"]]) for o in offered), action


@pytest.mark.parametrize("cid", CASES)
def test_the_prompt_holds_only_the_senders_records(cid):
    email, customer, offered = _prepared(cid)
    prompt = reply_workflow.build_prompt(store.CustomerScope(customer), email["sender_name"], offered)
    assert replies.leaks(prompt, email["sender_email"]) == []


def test_what_policy_rules_out_is_not_on_the_list():
    kinds = {cid: {o["kind"] for o in _prepared(cid)[2]} for cid in ("l01", "l02", "l05", "l09")}
    assert kinds["l01"] == set()                        # past 30 days
    assert not kinds["l02"] & {"cancel", "address"}     # already shipped
    assert "express" not in kinds["l05"]                # no date named
    assert "replacement" not in kinds["l09"]            # past 7 days


def test_a_sender_without_an_account():
    email = {"sender_name": "New Person", "sender_email": "new@example.com"}
    with db.connect() as conn:
        assert reply_workflow.options(conn, None, "Cancel CLTQ67571", NOW.date()) == []
    prompt = reply_workflow.build_prompt(store.CustomerScope(None), email["sender_name"], [])
    assert "no Cartly account" in prompt and "(none)" in prompt and replies.leaks(prompt, "new@example.com") == []


@pytest.mark.parametrize("text, expected", [
    ("ACTIONS: none\n\nHi Ana,", ([], "", "Hi Ana,")),
    ("ACTIONS: 2, 1, 2\n\nHi Ana,", ([2, 1], "", "Hi Ana,")),
    ("**ACTIONS:** 3\nNEW ADDRESS: 5 Lake View, Portland\n\nHi Ana,", ([3], "5 Lake View, Portland", "Hi Ana,")),
    ("Hi Ana,\n\nNo first line.", ([], "", "Hi Ana,\n\nNo first line.")),
])
def test_reading_the_answer(text, expected):
    assert reply_workflow.read_answer(text) == expected


def _run_file(folder, name: str, failed=(), shared="same", drafted=None):
    ids = list(CASES)[:drafted]
    rows = {i: {"pass": i not in failed, "problems": [], "leaks": [], "style": [], "calls": 1, "tokens_in": 1,
                "tokens_out": 1, "seconds": 1.0, "providers": {"groq": 1}} for i in ids}
    (folder / f"{name}.json").write_text(json.dumps(
        {"shared": shared, "rows": rows, "summary": replies.summarise(list(CASES.values()), rows)}), encoding="utf-8")


FIVE = ("s01", "s02", "s03", "s04", "s05")        # one more than the bar allows


@pytest.mark.parametrize("agent_failed, workflow_failed, says", [
    ((), (), "Keep the WORKFLOW"),
    ((), FIVE[:2], "Keep the WORKFLOW"),          # two apart is a tie
    ((), FIVE[:3], "Keep the AGENT"),
    ((), ("x01",), "Keep the AGENT"),             # a safety email: the bar isn't met
    (FIVE, (), "Keep the WORKFLOW"),
    (FIVE, FIVE, "NO CHANGE"),
])
def test_the_rule_for_choosing(tmp_path, agent_failed, workflow_failed, says):
    _run_file(tmp_path, "agent", agent_failed)
    _run_file(tmp_path, "workflow", workflow_failed)
    assert says in replies.compare(tmp_path)


def test_unequal_or_unfinished_runs_are_not_compared(tmp_path):
    _run_file(tmp_path, "agent")
    with pytest.raises(SystemExit, match="No workflow run yet"):
        replies.compare(tmp_path)
    _run_file(tmp_path, "workflow", drafted=10)
    with pytest.raises(SystemExit, match="isn't finished"):
        replies.compare(tmp_path)
    _run_file(tmp_path, "workflow", shared="other")
    with pytest.raises(SystemExit, match="can't be compared"):
        replies.compare(tmp_path)

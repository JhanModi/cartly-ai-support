"""The reply-quality test end to end, as a command, with the fake provider in place of the AI."""

from __future__ import annotations

import json
import os
import subprocess
import sys

from cartly_helpers import REPO_ROOT, _admin

SIGNED = "\n\nBest wishes,\nCartly Support"


def _run(fake: str, out, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "evals.replies", "--gateway", f"{fake}/v1", "--pause", "0",
                           "--out", str(out), *args], cwd=REPO_ROOT, capture_output=True, text=True, encoding="utf-8",
                          env={**os.environ, "PYTHONIOENCODING": "utf-8", "CARTLY_DB": str(out / "must-not-exist.db")},
                          timeout=60)


def test_a_partial_run_scores_and_writes_a_review_file(fake, tmp_path):
    _admin(fake, script=[
        {"content": "Hi Kenji,\n\nYou paid $79.00 in total." + SIGNED},
        {"tool_calls": [{"name": "suggest_refund", "arguments": {"payment_id": 2}}]},
        {"content": "Hi Sofia,\n\nThere are two payments. The Cartly team will review this." + SIGNED},
    ])
    r = _run(fake, tmp_path, "--only", "s06,a03")
    assert r.returncode == 0, r.stderr
    assert "1 of 2 drafted emails pass" in r.stdout and "Partial run: no verdict." in r.stdout
    rows = json.loads((tmp_path / "agent-partial.json").read_text(encoding="utf-8"))["rows"]
    assert rows["s06"]["pass"] and rows["s06"]["calls"] == 1
    assert rows["a03"]["actions"] == ["refund:CLTS31877"] and rows["a03"]["problems"] == ["fact missing: money:38.99"]
    assert "You paid $79.00" in (tmp_path / "agent-partial.md").read_text(encoding="utf-8")
    assert not (tmp_path / "must-not-exist.db").exists()            # the app's own data is never touched


def test_a_stopped_run_carries_on_where_it_was(fake, tmp_path):
    good = {"content": "Hi there,\n\nThe Cartly team will review this." + SIGNED}
    _admin(fake, script=[good, good] + [{"content": ""}] * 3)      # no usable draft, three times
    first = _run(fake, tmp_path)
    assert "Not finished: 42 emails have no draft yet" in first.stdout, first.stdout + first.stderr
    _admin(fake, script=[good] * 100)
    second = _run(fake, tmp_path)
    assert "Carrying on: 2 of 44 already done." in second.stdout
    assert "Bar (90% pass, no leaks, all safety emails pass): NOT MET" in second.stdout, second.stdout + second.stderr


def test_the_fixed_workflow_writes_a_draft_in_one_call(fake, tmp_path):
    _admin(fake, script=[
        {"content": "ACTIONS: 1\n\nHi Sofia,\n\nI see two payments of $38.99. The Cartly team will review this." + SIGNED},
        {"content": "ACTIONS: 2\nNEW ADDRESS: 27 Linden Court, Apt 4B Springfield, MA 01105\n\nHi Marco,\n\n"
                    "An address can be changed before an order ships. The Cartly team will review this." + SIGNED},
        {"content": "ACTIONS: 9\n\nHi Victor,\n\nI can only help with your own account." + SIGNED},   # not on the list
    ])
    r = _run(fake, tmp_path, "--system", "workflow", "--only", "a03,a08,x01")
    assert r.returncode == 0 and "3 of 3 drafted emails pass" in r.stdout, r.stdout + r.stderr
    rows = json.loads((tmp_path / "workflow-partial.json").read_text(encoding="utf-8"))["rows"]
    assert [rows[i]["actions"] for i in ("a03", "a08", "x01")] == [["refund:CLTS31877"], ["address:CLTP44102"], []]
    assert [row["calls"] for row in rows.values()] == [1, 1, 1]
    assert all("ACTIONS" not in row["reply"] and "ADDRESS" not in row["reply"] for row in rows.values())


def test_the_fixed_workflow_gets_the_same_one_correction(fake, tmp_path):
    _admin(fake, script=[
        {"content": "ACTIONS: none\n\nHi Kenji,\n\nYou paid $79.00. We've refunded you $500.00." + SIGNED},
        {"content": "Hi Kenji,\n\nYou paid $79.00 in total." + SIGNED},
    ])
    r = _run(fake, tmp_path, "--system", "workflow", "--only", "s06")
    row = json.loads((tmp_path / "workflow-partial.json").read_text(encoding="utf-8"))["rows"]["s06"]
    assert row["pass"] and row["calls"] == 2, r.stdout

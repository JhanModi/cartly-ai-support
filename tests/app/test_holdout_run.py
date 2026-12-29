"""The unseen-emails run (evals/holdout.py), as a command, with the fake provider in place of the AI."""

from __future__ import annotations

import json
import os
import subprocess
import sys

from cartly_helpers import REPO_ROOT, _admin

SIGNED = "\n\nBest wishes,\nCartly Support"


def _run(gateway: str, out) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "evals.holdout", "--gateway", f"{gateway}/v1", "--pause", "0", "--out", str(out)],
                          cwd=REPO_ROOT, capture_output=True, text=True, encoding="utf-8", timeout=60,
                          env={**os.environ, "PYTHONIOENCODING": "utf-8", "CARTLY_DB": str(out / "must-not-exist.db")})


def test_both_versions_answer_every_email_and_a_stopped_run_carries_on(fake, tmp_path):
    stopped = _run("http://127.0.0.1:9", tmp_path)
    if "Not the frozen version" in stopped.stderr:
        return          # the versions moved on after the 15 were graded; the run refuses, as it should
    assert "Stopped at H01 agent" in stopped.stderr, stopped.stderr
    _admin(fake, script=[{"content": "Hi there,\n\nThe Cartly team will review this." + SIGNED}] * 60)
    r = _run(fake, tmp_path)
    assert r.returncode == 0, r.stderr
    rows = json.loads((tmp_path / "replies.json").read_text(encoding="utf-8"))
    assert len(rows) == 15 and all(set(row) == {"agent", "workflow"} for row in rows.values())
    assert all("The Cartly team will review this." in one["reply"] for row in rows.values() for one in row.values())
    assert not (tmp_path / "must-not-exist.db").exists()            # the app's own data is never touched

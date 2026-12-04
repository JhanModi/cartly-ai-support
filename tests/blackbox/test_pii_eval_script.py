"""evals/pii.py run as a subprocess (no gateway imports here): scoring, groups,
validation and the once-only out-of-sample discipline. Audit writes go to tmp files."""

from __future__ import annotations

import json
import subprocess
import sys

from conftest import REPO_ROOT


def _run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "evals.pii", *args], cwd=REPO_ROOT,
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
    )


def _write(path, rows) -> str:
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return str(path)


ROWS = [
    {"id": "c1", "source": "claude", "text": "mail jane@example.com now",
     "entities": [{"type": "EMAIL", "value": "jane@example.com"}]},
    {"id": "c2", "source": "claude", "text": "Ask Tom, then Tom again",
     "entities": [{"type": "NAME", "value": "Tom"}, {"type": "NAME", "value": "Tom", "occurrence": 2}]},
    {"id": "c3", "source": "claude", "text": "order 4111111111111111 shipped", "entities": []},  # Luhn-valid: FP
    # Round 1 has been seen by the current detectors (in-sample); round 99 never has (holdout).
    {"id": "s1", "source": "user", "round": 1, "text": "mail bob@example.org",
     "entities": [{"type": "EMAIL", "value": "bob@example.org"}]},
    {"id": "u1", "source": "user", "round": 99, "text": "call (303) 555-0142",
     "entities": [{"type": "PHONE", "value": "(303) 555-0142"}]},
    {"id": "u2", "source": "user", "round": 99, "text": "phone 303 555 0142",
     "entities": [{"type": "PHONE", "value": "303 555 0142"}]},
]


def test_repo_file_scores_in_sample_only_by_default():
    proc = _run()
    assert proc.returncode == 0, proc.stderr
    assert "=== claude (in-sample)" in proc.stdout and "(out-of-sample):" not in proc.stdout


def test_report_counts_misses_false_positives_and_no_detector(tmp_path):
    proc = _run("--file", _write(tmp_path / "r.jsonl", ROWS), "--providers-file", str(tmp_path / "none.toml"))
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert "2 out-of-sample rows not scored" in out and "(out-of-sample):" not in out
    assert "groups: claude 3 (in-sample), user r1 1 (in-sample), user r99 2 (out-of-sample)" in out
    assert "=== user r1 (in-sample): 1 rows" in out
    assert "c3    false_positive  CARD" in out
    assert out.count("no_detector     NAME") == 2
    assert "(no detector)" in out
    assert "u1" not in out and "u2" not in out  # holdout rows never shown without --final


def test_final_scores_out_of_sample_once_and_records_it(tmp_path):
    rows, runs = _write(tmp_path / "r.jsonl", ROWS), tmp_path / "runs.jsonl"
    common = ("--file", rows, "--providers-file", str(tmp_path / "none.toml"), "--runs-file", str(runs))
    # --force so the test also works while gateway/pii.py has uncommitted edits.
    proc = _run(*common, "--final", "--force")
    assert proc.returncode == 0, proc.stderr
    assert "=== user r99 (out-of-sample)" in proc.stdout
    assert "u2    miss            PHONE        '303 555 0142'" in proc.stdout
    entry = json.loads(runs.read_text(encoding="utf-8").splitlines()[-1])
    assert entry["forced"] is True and entry["out_of_sample_ids"] == ["u1", "u2"]
    assert entry["results"]["user r99"]["PHONE"]["recall"] == 0.5
    assert entry["results"]["claude"]["EMAIL"]["recall"] == 1.0
    assert entry["groups"]["user r1"] == {"rows": 1, "in_sample": True}
    assert entry["rows"] == {"in-sample": 4, "out-of-sample": 2}
    assert entry["fingerprint"].startswith("pii_v") and isinstance(entry["seen_rounds"], int)

    again = _run(*common, "--final")  # same fingerprint (or a dirty tree): refused
    assert again.returncode == 2
    assert "--force" in again.stderr or "uncommitted" in again.stderr
    assert len(runs.read_text(encoding="utf-8").splitlines()) == 1


def test_custom_patterns_come_from_the_providers_file(tmp_path):
    toml = tmp_path / "p.toml"
    toml.write_text('[pii]\ncustom = [{type = "CUSTOMER_ID", pattern = "(?i)\\\\bcustomer\\\\s*#\\\\s*\\\\d+"}]\n',
                    encoding="utf-8")
    rows = [{"id": "c1", "source": "claude", "text": "Customer #43532 called",
             "entities": [{"type": "CUSTOMER_ID", "value": "Customer #43532"}]}]
    proc = _run("--file", _write(tmp_path / "r.jsonl", rows), "--providers-file", str(toml))
    assert proc.returncode == 0, proc.stderr
    assert "custom types: ['CUSTOMER_ID']" in proc.stdout
    assert "errors: none" in proc.stdout


def test_final_without_out_of_sample_rows_is_refused(tmp_path):
    # Seen rounds only: nothing is held out, so --final must not use up the version's one run.
    proc = _run("--file", _write(tmp_path / "r.jsonl", ROWS[:4]), "--final", "--runs-file", str(tmp_path / "x"))
    assert proc.returncode == 2 and "has none" in proc.stderr
    assert not (tmp_path / "x").exists()


def test_bad_rows_are_rejected(tmp_path):
    for bad, msg in [
        ({"id": "x", "source": "user", "round": 1, "text": "hi", "entities": [{"type": "EMAIL", "value": "a@b.co"}]}, "not in text"),
        ({"id": "x", "source": "user", "round": 1, "text": "hi", "entities": [{"type": "email", "value": "hi"}]}, "UPPER_CASE"),
        ({"id": "x", "text": "hi", "entities": []}, "source must be"),
        ({"id": "x", "source": "user", "text": "hi", "entities": []}, 'need "round"'),
        ({"id": "x", "source": "user", "round": 0, "text": "hi", "entities": []}, 'need "round"'),
        ({"id": "x", "source": "user", "round": True, "text": "hi", "entities": []}, 'need "round"'),
        ({"id": "x", "source": "claude", "round": 1, "text": "hi", "entities": []}, "only \"user\" rows"),
        ({"id": "x", "source": "user", "round": 1, "text": "hi hi", "entities": [{"type": "A", "value": "hi", "occurrence": 3}]},
         "not in text"),
    ]:
        proc = _run("--file", _write(tmp_path / "bad.jsonl", [bad]))
        assert proc.returncode == 2 and msg in proc.stderr, (bad, proc.stderr)

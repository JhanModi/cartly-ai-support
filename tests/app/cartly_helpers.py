"""Shared helpers for the Cartly app tests (imported by conftest.py and the test modules): start the
fake provider and the app as real processes, seed the database, drive the fake's admin API.
HTTP only, no imports from app/.
"""

from __future__ import annotations

import atexit
import os
import socket
import subprocess
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DRAFT_FAILED = "Couldn't draft a reply right now, please try again."
_procs: list[subprocess.Popen] = []
# Triage (Phase 5) runs in the background on every seeded email. Tests that aren't about triage
# point it at an unreachable address, so it never uses up their fake's scripts; it fails quietly,
# which also shows the inbox works without tags.
NO_TRIAGE = {"CARTLY_TRIAGE_URL": "http://127.0.0.1:9/v1"}


def free_port() -> int:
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
    port = free_port()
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
    env = {"CARTLY_DB": str(db), "CARTLY_GATEWAY_URL": f"{fake}/v1", "CARTLY_DRAFT_TIMEOUT_S": "5",
           "CARTLY_FOLLOWUP_DELAY_S": "0", **NO_TRIAGE}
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


def hannah_dates() -> dict[str, date]:
    """Hannah's order after a reset today: ships on the first Friday at least 5 days away, Express takes
    3 business days (Wednesday), she flies the Friday after, Standard comes that Sunday."""
    ships = datetime.now(timezone.utc).date() + timedelta(days=5)
    while ships.weekday() != 4:
        ships += timedelta(days=1)
    return {"express": ships + timedelta(days=5), "flight": ships + timedelta(days=7),
            "standard": ships + timedelta(days=9)}


def hannah_express() -> dict:
    """The Express suggestion's arguments, naming the date in Hannah's email."""
    fly = hannah_dates()["flight"]
    return {"order_number": "CLTQ67571", "needed_by": f"{fly:%B} {fly.day}"}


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



def _requests(fake: str) -> list[dict]:
    return httpx.get(f"{fake}/admin/requests", timeout=5).json()["requests"]


def _bodies(fake: str) -> list[dict]:
    return [r["body"] if "body" in r else r for r in _requests(fake)]


def _tool_results(body: dict) -> list[str]:
    return [m["content"] for m in body["messages"] if m["role"] == "tool"]


def _counts(summary: dict) -> dict:
    """Waiting/done counts from /api/summary (ignores the triage progress counter)."""
    return {k: summary[k] for k in ("waiting", "done")}

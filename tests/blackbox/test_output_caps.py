"""Step 4a: per-provider output caps (P4.5) and background warm-up (P4.1)."""

from __future__ import annotations

import time

import httpx
import pytest

from conftest import (
    BASE_GATEWAY_ENV, DEFAULT_OUTPUT_RESERVE, TIERS, _stop, free_port, provider_a, provider_b, start_gateway,
)
from helpers import chat_body

A_DEFAULT_OUT = 300


@pytest.fixture(scope="module")
def capped_gateway(fake_a_service, fake_b_service, tmp_path_factory):
    """a has default_max_output_tokens = 300; b has none (fallback reserve 512)."""
    svc = start_gateway(
        tmp_path_factory.mktemp("capped_gateway"),
        [
            provider_a(fake_a_service.url, default_max_output_tokens=A_DEFAULT_OUT),
            provider_b(fake_b_service.url),
        ],
        {**BASE_GATEWAY_ENV, "GATEWAY_BREAKER_THRESHOLD": "1000"},
        TIERS,
    )
    yield svc
    _stop(svc.process)


@pytest.fixture
def capped(capped_gateway, fake_a, fake_b):
    with httpx.Client(base_url=capped_gateway.url, timeout=15) as c:
        yield c


def test_provider_default_cap_is_sent_when_client_sends_none(capped, fake_a, capped_gateway):
    resp = capped.post("/v1/chat/completions", json=chat_body())
    assert resp.status_code == 200
    assert fake_a.last_request()["body"]["max_tokens"] == A_DEFAULT_OUT
    assert "x-gateway-output-capped" not in resp.headers
    log = capped_gateway.request_log(resp.headers["x-request-id"])
    assert log["output_cap"] == A_DEFAULT_OUT
    assert "output_capped" not in log


def test_client_max_tokens_wins_over_provider_default(capped, fake_a):
    capped.post("/v1/chat/completions", json=chat_body(max_tokens=40))
    assert fake_a.last_request()["body"]["max_tokens"] == 40


def test_each_provider_gets_its_own_cap(capped, fake_a, fake_b):
    fake_a.configure(fail_status=503)
    resp = capped.post("/v1/chat/completions", json=chat_body())
    assert resp.headers["x-gateway-attempts"] == "a:503,b:200"
    assert fake_a.last_request()["body"]["max_tokens"] == A_DEFAULT_OUT
    assert fake_b.last_request()["body"]["max_completion_tokens"] == DEFAULT_OUTPUT_RESERVE


def test_hitting_the_gateway_cap_is_flagged_not_failed_over(capped, fake_a, fake_b, capped_gateway):
    fake_a.configure(truncate_at=A_DEFAULT_OUT)  # finish=length at exactly the cap we sent
    resp = capped.post("/v1/chat/completions", json=chat_body())
    assert resp.status_code == 200
    assert resp.headers["x-gateway-attempts"] == "a:200"
    assert resp.headers["x-gateway-output-capped"] == "default_max_output_tokens"
    assert "x-gateway-truncated" not in resp.headers
    assert fake_b.request_count() == 0
    log = capped_gateway.request_log(resp.headers["x-request-id"])
    assert log["output_capped"] is True and log["output_cap"] == A_DEFAULT_OUT


def test_hitting_the_clients_own_limit_is_not_flagged(capped, fake_a):
    fake_a.configure(truncate_at=40)
    resp = capped.post("/v1/chat/completions", json=chat_body(max_tokens=40))
    assert resp.headers["x-gateway-attempts"] == "a:200"
    assert "x-gateway-output-capped" not in resp.headers


def test_context_guard_uses_the_provider_cap(capped):
    # a's window is 1000. A ~600-token prompt fits with a's cap (600 + 300) but not with 512.
    content = "word " * 470  # 2350 ASCII chars ~ 590 tokens
    resp = capped.post("/v1/chat/completions", json=chat_body(content))
    assert resp.headers["x-gateway-attempts"] == "a:200"
    resp = capped.post("/v1/chat/completions", json=chat_body(content, max_tokens=512))
    assert resp.headers["x-gateway-attempts"] == "a:too_long,b:200"


# ---------------------------------------------------------------------------
# P4.1 warm-up
# ---------------------------------------------------------------------------

WARMUP_DELAY_MS = 2500


def _warmup_lines(svc) -> list[dict]:
    return [l for l in svc.log_lines() if l.get("event") == "provider_warmup"]


def test_warmup_runs_in_background_and_logs_outcome(fake_a_service, fake_b_service, fake_a, tmp_path):
    fake_a.configure(delay_ms=WARMUP_DELAY_MS)
    gw = start_gateway(
        tmp_path,
        [provider_a(fake_a_service.url, warmup=True, timeout_s=10), provider_b(fake_b_service.url)],
        {**BASE_GATEWAY_ENV, "GATEWAY_BREAKER_THRESHOLD": "1000"},
        TIERS,
    )
    try:
        # Startup finished and /health answers while the slow warm-up is still in flight.
        t0 = time.monotonic()
        assert httpx.get(f"{gw.url}/health", timeout=5).status_code == 200
        assert time.monotonic() - t0 < 1.0
        assert _warmup_lines(gw) == []

        line = gw.wait_for_log(lambda l: l.get("event") == "provider_warmup", timeout=15)
        assert line["provider"] == "a" and line["outcome"] == "ok" and line["level"] == "info"
        assert line["latency_ms"] >= WARMUP_DELAY_MS
        warm = fake_a.requests()[0]
        assert warm["max_tokens"] == 1
        assert [l["provider"] for l in _warmup_lines(gw)] == ["a"]  # b has no warmup flag
    finally:
        _stop(gw.process)


@pytest.mark.parametrize("kind", ["dead", "timeout"])
def test_failed_warmup_never_hurts_the_gateway(fake_a_service, fake_b_service, fake_a, tmp_path, kind):
    if kind == "dead":
        # Windows takes ~2s to refuse a connection: give it room so the outcome is "error".
        a = provider_a(f"http://127.0.0.1:{free_port()}", warmup=True, timeout_s=10)
        expected = "error"
    else:
        fake_a.configure(delay_ms=3000)
        a = provider_a(fake_a_service.url, warmup=True, timeout_s=1)
        expected = "timeout"
    gw = start_gateway(
        tmp_path, [a, provider_b(fake_b_service.url)],
        {**BASE_GATEWAY_ENV, "GATEWAY_BREAKER_THRESHOLD": "1"}, TIERS,
    )
    try:
        line = gw.wait_for_log(lambda l: l.get("event") == "provider_warmup", timeout=15)
        assert line["outcome"] == expected and line["level"] == "warning"
        assert gw.process.poll() is None
        assert httpx.get(f"{gw.url}/health", timeout=5).status_code == 200
        # A failed warm-up never opens the breaker (threshold 1 here).
        rows = httpx.get(f"{gw.url}/health/providers", timeout=5).json()["providers"]
        assert {r["name"]: r["state"] for r in rows}["a"] == "closed"
    finally:
        _stop(gw.process)

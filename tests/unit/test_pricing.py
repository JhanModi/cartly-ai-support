"""Shadow prices with effective dates (Phase 7, C7.1). `app.pricing` is pure (no I/O), so it is
tested directly; the app's HTTP tests cover today's costs end to end."""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pytest

# Unit tests cover pure functions only, so the repo root goes on sys.path here, in this file.
# (Not in a tests/unit/conftest.py: a second module named `conftest` would hide the one
# tests/blackbox imports helpers from.) tests/blackbox and tests/app stay HTTP-only.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app import pricing  # noqa: E402

M = 1_000_000


def test_gemini_price_changes_on_jan_1_2027():
    assert pricing.cost_usd("gemini", date(2026, 12, 31), M, M) == pytest.approx(0.75 + 3.75)
    assert pricing.cost_usd("gemini", date(2027, 1, 1), M, M) == pytest.approx(1.50 + 7.50)
    assert pricing.cost_usd("gemini", date(2027, 6, 1), M, 0) == pytest.approx(1.50)


def test_a_new_price_never_rewrites_past_requests(monkeypatch):
    before = pricing.cost_usd("groq", date(2026, 12, 5), M, M)
    monkeypatch.setitem(pricing.PRICES, "groq", pricing.PRICES["groq"] + [(date(2027, 3, 1), 9.0, 9.0)])
    assert pricing.cost_usd("groq", date(2026, 12, 5), M, M) == pytest.approx(before) == pytest.approx(1.04)
    assert pricing.cost_usd("groq", date(2027, 3, 1), M, M) == pytest.approx(18.0)


def test_providers_without_a_change_keep_their_price():
    for day in (date(2026, 12, 5), date(2027, 1, 1), date(2030, 1, 1)):
        assert pricing.cost_usd("groq-20b", day, M, M) == pytest.approx(0.17 + 0.36)
        assert pricing.cost_usd("ollama", day, M, M) == 0


def test_unknown_providers_and_days_before_any_price_cost_nothing():
    assert pricing.cost_usd(None, date(2026, 12, 5), M, M) == 0
    assert pricing.cost_usd("somewhere-new", date(2026, 12, 5), M, M) == 0
    assert pricing.cost_usd("groq", date(2025, 6, 1), M, M) == 0


def test_missing_token_counts_count_as_zero():
    assert pricing.cost_usd("groq", date(2026, 12, 5), None, None) == 0

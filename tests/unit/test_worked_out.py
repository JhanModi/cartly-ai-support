"""What code works out for the AI from the records: deadlines, Express arrival, a duplicate charge."""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pytest

# Repo root on sys.path here, not in a conftest.py: see test_pricing.py.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app import dates, db, seed, store  # noqa: E402


@pytest.fixture(scope="module", autouse=True)
def demo_store(tmp_path_factory):
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("CARTLY_DB", str(tmp_path_factory.mktemp("worked-out") / "cartly.db"))
        seed.reset()
        yield


def _order(email: str, number: str) -> dict:
    with db.connect() as conn:
        return store.CustomerScope(store.customer_for_email(conn, email)).get_order(number).data


def test_deadlines_say_whether_they_have_passed():
    old = _order("kenji.watanabe@example.com", "CLTK31559")             # delivered long ago
    assert old["return_deadline"].endswith("(passed)")
    late = _order("victor.hale@example.com", "CLTV70551")               # 8 days ago
    assert late["damage_report_deadline"].endswith("(passed)") and late["return_deadline"].endswith("(not passed)")


def test_a_duplicate_charge_is_pointed_out_on_the_order():
    assert _order("sofia.martinez@example.com", "CLTS31877")["payment_problem"] == "Charged twice: $38.99 + $38.99"
    assert "payment_problem" not in _order("sofia.martinez@example.com", "CLTS20456")


def test_express_arrival_only_while_it_can_still_help():
    assert "delivery_if_upgraded_to_express" in _order("hannah.brooks@example.com", "CLTQ67571")
    assert "delivery_if_upgraded_to_express" not in _order("priya.nair@example.com", "CLTN90412")      # shipped


def test_a_weekday_in_front_of_a_date_is_not_a_second_date():
    start = date(2026, 12, 28)
    for text in ("Friday, January 8", "Fri Jan 8", "Friday 8 January", "Friday the 8th", "Friday 1/8"):
        assert dates.upcoming(text, start) == {date(2027, 1, 8)}, text
    assert dates.upcoming("by Friday", start) == {date(2027, 1, 1)}

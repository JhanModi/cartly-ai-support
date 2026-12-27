"""Hannah's story in the demo data must work whatever day the demo is reset (F1.1). `hannah_dates` and
`fill_dates` are pure, so every day is checked directly; the app's HTTP tests cover today."""

from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

# Repo root on sys.path here, not in a conftest.py: see test_pricing.py.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app import seed  # noqa: E402
from app.actions import EXPRESS_BUSINESS_DAYS, add_business_days  # noqa: E402


def test_the_original_demo_day_keeps_its_dates():
    assert seed.hannah_dates(date(2026, 12, 4)) == {
        "restock": date(2026, 12, 10), "dispatch": date(2026, 12, 11),
        "flight": date(2026, 12, 18), "standard": date(2026, 12, 20)}


def test_express_beats_the_flight_and_standard_misses_it_every_day_of_two_years():
    for i in range(731):
        today = date(2027, 1, 1) + timedelta(days=i)
        d = seed.hannah_dates(today)
        for later in range(5):      # still true when the demo was reset a few days ago
            express = add_business_days(max(d["dispatch"], today + timedelta(days=later)), EXPRESS_BUSINESS_DAYS)
            assert today < d["restock"] < d["dispatch"] < express < d["flight"] < d["standard"], today


@pytest.mark.parametrize("today, short, day", [
    (date(2026, 12, 4), "Dec 18", "18th"), (date(2026, 12, 27), "Jan 8", "8th"),
    (date(2026, 12, 17), "Jan 1", "1st"), (date(2027, 1, 8), "Jan 22", "22nd"),
    (date(2027, 3, 29), "Apr 16", "16th"), (date(2027, 6, 25), "Jul 9", "9th"),
])
def test_emails_name_the_flight_date(today, short, day):
    assert seed.fill_dates("{flight_short}, the {flight_day}", today) == f"{short}, the {day}"
    for f in seed.followups(today):
        assert not any("{" in field for field in f)

"""The reply check (F2.2) on many wordings. `claims.problems` and `dates.upcoming` are pure, so they are
tested directly; tests/app covers the same check end to end over HTTP."""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pytest

# Repo root on sys.path here, not in a conftest.py: see test_pricing.py.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app import claims, dates  # noqa: E402

TODAY = date(2026, 12, 4)      # a Friday


def _records(**kw) -> claims.Records:
    return claims.Records(TODAY, orders={"CLTA00001", "CLTA00002"}, money={"38.99", "4.99", "12.99"}, days={(12, 4), (12, 18), (12, 20), (1, 8)},
                          deliveries={date(2026, 12, 20)}, **kw)


@pytest.mark.parametrize("text", [
    "We've refunded the duplicate charge.",
    "We\u2019ve already refunded you.",
    "I have just cancelled your order.",
    "Your order has been cancelled.",
    "Your refund has been processed.",
    "Your refund is on its way.",
    "We've sent you a replacement lamp.",
    "Your replacement mug is on its way.",
    "We have updated your delivery address.",
    "Your order has been upgraded to Express.",
    "We've emailed you a prepaid return label.",
    "After checking your order, we've refunded you.",
    "We'll send a replacement straight away.",
    "We will refund you in full.",
    "You'll receive a full refund.",
    "You will be refunded within 5 days.",
    "We're upgrading your order to Express.",
    "The charge was $500.00.",
    "Your order was placed on December 9.",
    "It will arrive tomorrow.",
    "Your order will be delivered by Friday, December 18.",
    "It should arrive on Wednesday.",
    "It arrives on Monday, December 20.",              # December 20 is a Sunday
])
def test_unbacked_claims_are_caught(text):
    assert claims.problems(f"Hi Sam,\n\n{text}\n\nBest wishes,\nCartly Support", _records())


@pytest.mark.parametrize("text", [
    "The Cartly team will review your request and get back to you.",
    "The Cartly team will review your refund request.",
    "We've received your refund request.",
    "Our policy offers a full refund for unopened items within 30 days.",
    "Our policy offers a replacement for damaged items.",
    "We haven't refunded this charge yet.",
    "Your order has not been cancelled.",
    "Once the return arrives, we'll refund the item price.",
    "When your refund has been processed, it takes 5-10 business days.",
    "I'm sorry we sent the wrong item; the team will review a replacement.",
    "We'll email you about your request.",
    "We can see two payments of $38.99.",
    "Your order is expected to arrive on Sunday, December 20.",
    "It is due on Dec 20, two days after your December 18 flight.",
    "I understand you need it delivered by December 18.",
    "It won't arrive before December 18.",
    "Express is $12.99 and takes 2-3 business days.",
    "Our team is here 24/7.",
    "Please confirm your delivery address by replying to this email.",
    "I'm sorry we made a mistake with your refund.",
])
def test_ordinary_sentences_are_left_alone(text):
    assert claims.problems(f"Hi Sam,\n\n{text}\n\nBest wishes,\nCartly Support", _records()) == []


def test_true_claims_are_left_alone():
    r = _records(done={"refund": {"CLTA00001"}, "cancel": {"CLTA00002"}}, refunded={"38.99"})
    assert claims.problems("We've refunded $38.99 for order CLTA00001. We've cancelled order CLTA00002.", r) == []
    assert claims.problems("We've cancelled order CLTA00001.", r)       # a different order
    assert claims.problems("We've refunded $12.99.", r)                 # a different amount


@pytest.mark.parametrize("text, expected", [
    ("by December 18", {date(2026, 12, 18)}), ("on 18 Dec", {date(2026, 12, 18)}), ("12/18", {date(2026, 12, 18)}),
    ("2026-12-18", {date(2026, 12, 18)}), ("my flight on the 18th", {date(2026, 12, 18)}),
    ("January 8", {date(2027, 1, 8)}), ("the 2nd", {date(2027, 1, 2)}), ("by Wednesday", {date(2026, 12, 9)}),
    ("tomorrow", {date(2026, 12, 5)}), ("next Friday", {date(2026, 12, 11), date(2026, 12, 18)}),
    ("before Christmas Eve", {date(2026, 12, 24)}), ("for Christmas", {date(2026, 12, 25)}),
    ("as soon as possible", set()), ("open 24/7", set()), ("February 30", set()),
])
def test_dates_a_customer_might_write(text, expected):
    assert dates.upcoming(text, TODAY) == expected


@pytest.mark.parametrize("text, wrong", [
    ("It qualifies for a full refund under our policy.", True),
    ("Your unopened blender is eligible for a refund.", True),
    ("You qualify for a free replacement.", True),
    ("The team will check whether it qualifies for a refund.", False),
    ("Unfortunately it doesn't qualify for a refund.", False),
    ("Unopened items returned within 30 days are eligible for a full refund.", False),       # the policy
])
def test_telling_the_customer_they_qualify(text, wrong):
    assert any("qualify" in p for p in claims.problems(text, _records())) is wrong


def test_an_order_number_from_another_account():
    assert claims.problems("I couldn't find order CLTZ99999.", _records()) == [
        "It mentions order CLTZ99999, which isn't on this customer's account."]

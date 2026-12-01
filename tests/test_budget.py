"""Airtime budget (token bucket over seconds of transmission), rate limit and deduplication."""

import math

import pytest

from meshcore_home_gateway.core.budget import (
    AirtimeBudget,
    Deduplicator,
    KeyedRateLimit,
    RateLimit,
)


def test_budget_starts_full_and_consumes() -> None:
    budget = AirtimeBudget(per_hour_s=36.0, burst_s=10.0, now=0.0)
    assert budget.wait_s(4.0, now=0.0) == 0.0
    budget.consume(4.0, now=0.0)
    assert budget.available_s(now=0.0) == pytest.approx(6.0)


def test_budget_refills_at_the_hourly_rate() -> None:
    budget = AirtimeBudget(per_hour_s=36.0, burst_s=10.0, now=0.0)  # 0.01 s per second
    budget.consume(10.0, now=0.0)
    assert budget.available_s(now=100.0) == pytest.approx(1.0)
    assert budget.available_s(now=10_000.0) == pytest.approx(10.0)  # capped at the burst


def test_resize_keeps_the_tokens_and_adds_none() -> None:
    """#181, ADR 0036: the derived burst at a connect; growing gives nothing, so a reconnect
    gains nothing, and shrinking keeps at most the new capacity."""
    budget = AirtimeBudget(per_hour_s=36.0, burst_s=10.0, now=0.0)
    budget.consume(4.0, now=0.0)
    budget.resize(13.0, now=100.0)  # refilled to 7 s first
    assert budget.capacity_s == 13.0
    assert budget.available_s(now=100.0) == pytest.approx(7.0)
    assert budget.available_s(now=1_000.0) == 13.0  # refills to the new capacity
    budget.resize(5.0, now=1_000.0)
    assert budget.available_s(now=1_000.0) == 5.0
    with pytest.raises(ValueError, match="positive"):
        budget.resize(0.0, now=1_000.0)


def test_wait_time_until_enough_airtime_is_available() -> None:
    budget = AirtimeBudget(per_hour_s=36.0, burst_s=10.0, now=0.0)
    budget.consume(10.0, now=0.0)
    assert budget.wait_s(2.0, now=0.0) == pytest.approx(200.0)
    assert budget.wait_s(2.0, now=150.0) == pytest.approx(50.0)


def test_message_larger_than_the_burst_can_never_be_sent() -> None:
    budget = AirtimeBudget(per_hour_s=36.0, burst_s=10.0, now=0.0)
    assert math.isinf(budget.wait_s(10.5, now=0.0))


def test_consuming_more_than_available_is_a_programming_error() -> None:
    budget = AirtimeBudget(per_hour_s=36.0, burst_s=10.0, now=0.0)
    with pytest.raises(ValueError, match="available"):
        budget.consume(11.0, now=0.0)


def test_sustained_use_cannot_exceed_the_hourly_budget() -> None:
    """Independent check: greedy sending for 10 hours stays within burst + rate * time."""
    budget = AirtimeBudget(per_hour_s=36.0, burst_s=10.0, now=0.0)
    sent, t = 0.0, 0.0
    while t < 36_000.0:
        wait = budget.wait_s(0.8, now=t)
        t += wait
        budget.consume(0.8, now=t)
        sent += 0.8
    assert sent <= 10.0 + 36.0 * t / 3600.0 + 1e-6
    assert sent >= 36.0 * 10 - 1.0


def test_used_in_the_last_hour_is_a_sliding_window() -> None:
    budget = AirtimeBudget(per_hour_s=3600.0, burst_s=100.0, now=0.0)
    budget.consume(5.0, now=0.0)
    budget.consume(3.0, now=1800.0)
    assert budget.used_s(now=1800.0) == pytest.approx(8.0)
    assert budget.used_s(now=3600.5) == pytest.approx(3.0)
    assert budget.used_s(now=5401.0) == pytest.approx(0.0)


@pytest.mark.parametrize(
    ("per_hour", "burst"), [(0.0, 1.0), (-1.0, 1.0), (1.0, 0.0), (3601.0, 1.0)]
)
def test_budget_rejects_impossible_settings(per_hour: float, burst: float) -> None:
    with pytest.raises(ValueError, match="budget"):
        AirtimeBudget(per_hour_s=per_hour, burst_s=burst, now=0.0)


def test_rate_limit_allows_a_burst_then_the_rate() -> None:
    limit = RateLimit(per_s=20.0, burst=100.0, now=0.0)
    assert sum(limit.allow(now=0.0) for _ in range(150)) == 100
    assert sum(limit.allow(now=1.0) for _ in range(50)) == 20  # refilled at 20 per second
    assert sum(limit.allow(now=100.0) for _ in range(150)) == 100  # capped at the burst
    assert not limit.allow(now=50.0)  # a clock that goes back refills nothing


@pytest.mark.parametrize(("per_s", "burst"), [(0.0, 10.0), (1.0, 0.5)])
def test_rate_limit_rejects_impossible_settings(per_s: float, burst: float) -> None:
    with pytest.raises(ValueError, match="rate limit"):
        RateLimit(per_s=per_s, burst=burst, now=0.0)


def test_duplicate_within_window_is_detected_without_extending_it() -> None:
    dedup = Deduplicator(window_s=300.0)
    key = ("alerts", "Gate open")
    assert not dedup.is_duplicate(key, now=0.0)
    assert dedup.is_duplicate(key, now=100.0)
    assert dedup.is_duplicate(key, now=299.0)
    assert not dedup.is_duplicate(key, now=300.0)  # a reminder per window, not suppression forever
    assert dedup.is_duplicate(key, now=301.0)


def test_different_targets_or_texts_are_not_duplicates() -> None:
    dedup = Deduplicator(window_s=300.0)
    assert not dedup.is_duplicate(("alerts", "a"), now=0.0)
    assert not dedup.is_duplicate(("alerts", "b"), now=1.0)
    assert not dedup.is_duplicate(("ops", "a"), now=2.0)


def test_zero_window_disables_deduplication() -> None:
    dedup = Deduplicator(window_s=0.0)
    assert not dedup.is_duplicate(("t", "x"), now=0.0)
    assert not dedup.is_duplicate(("t", "x"), now=0.0)


def test_old_entries_are_pruned() -> None:
    dedup = Deduplicator(window_s=10.0)
    for i in range(1000):
        dedup.is_duplicate(("t", str(i)), now=float(i))
    assert len(dedup) <= 11


def test_forgotten_key_is_no_longer_a_duplicate() -> None:
    """A request rejected after the check (queue full) must not block its own retry."""
    dedup = Deduplicator(300.0)
    assert not dedup.is_duplicate(("alerts", "Smoke"), now=0.0)
    dedup.forget(("alerts", "Smoke"))
    assert not dedup.is_duplicate(("alerts", "Smoke"), now=1.0)
    dedup.forget(("never", "seen"))  # no error


def test_forgetting_an_acceptance_leaves_a_later_one_of_the_same_key() -> None:
    """A message that ends failed undoes its own acceptance only: once the window passed, the
    same text may have been accepted again for another message."""
    dedup = Deduplicator(300.0)
    key = ("alerts", "Smoke")
    assert not dedup.is_duplicate(key, now=0.0)
    assert not dedup.is_duplicate(key, now=400.0)  # accepted again after the window
    dedup.forget(key, accepted_at=0.0)  # the first message ends
    assert dedup.is_duplicate(key, now=401.0)
    dedup.forget(key, accepted_at=400.0)
    assert not dedup.is_duplicate(key, now=402.0)


def test_the_hourly_budget_reads_back_as_configured() -> None:
    assert AirtimeBudget(per_hour_s=7.1, burst_s=10.0, now=0.0).per_hour_s == 7.1


def test_an_accepted_key_can_be_replaced_by_the_one_it_turned_out_to_be() -> None:
    dedup = Deduplicator(window_s=10)
    assert not dedup.is_duplicate("provisional", now=0)
    dedup.rekey("provisional", "final", now=5)
    assert not dedup.is_duplicate("provisional", now=6)
    assert dedup.is_duplicate("final", now=14)
    assert not dedup.is_duplicate("final", now=15.5)  # the window counts from the replacement


def test_a_rate_limit_can_be_asked_without_taking_a_token() -> None:
    limit = RateLimit(1.0, 1.0, now=0.0)
    assert limit.ready(0.0)
    assert limit.ready(0.0)  # still there
    assert limit.allow(0.0)
    assert not limit.ready(0.5)
    assert limit.ready(1.0)


def test_a_rate_limit_says_how_long_until_its_next_token() -> None:
    limit = RateLimit(per_s=0.5, burst=2.0, now=0.0)
    assert limit.wait_s(0.0) == 0.0
    assert limit.allow(0.0)
    assert limit.allow(0.0)
    assert limit.wait_s(0.0) == pytest.approx(2.0)
    assert limit.wait_s(1.5) == pytest.approx(0.5)
    assert limit.wait_s(2.0) == 0.0


def test_a_rate_limit_can_start_with_fewer_tokens_than_its_burst() -> None:
    limit = RateLimit(per_s=1.0, burst=10.0, now=0.0, tokens=2.0)
    assert limit.allow(0.0)
    assert limit.allow(0.0)
    assert not limit.allow(0.0)
    assert RateLimit(per_s=1.0, burst=3.0, now=0.0, tokens=9.0).wait_s(0.0) == 0.0


def test_a_token_refilled_to_its_rounding_counts() -> None:
    """Waiting exactly the time wait_s() names gives the token, also when the sum rounds just
    below 1 (here to 0.9999999999999987): a timer set for that wait must not find it missing
    again, with a wait too short to move the clock."""
    start = 2102.857904154225
    limit = RateLimit(per_s=1 / 60, burst=10.0, now=start, tokens=0.2586578335426704)
    now = start + limit.wait_s(start)
    assert limit.wait_s(now) == 0.0
    assert limit.allow(now)
    assert limit.wait_s(now) > 1.0


def test_a_budget_can_start_empty_and_charge_beyond_its_level() -> None:
    """Telemetry's lanes (ADR 0018): empty at the start, charged with what was spent, also a
    debt that the refill pays back before anything else fits."""
    budget = AirtimeBudget(36.0, 2.0, now=0.0, tokens=0.0)
    assert budget.available_s(0.0) == 0.0
    assert budget.wait_s(1.0, 0.0) == pytest.approx(100.0)
    budget.charge(1.0, 100.0)
    assert budget.available_s(100.0) == pytest.approx(0.0)
    budget.charge(1.5, 100.0)  # more than the level: debt
    assert budget.available_s(100.0) == pytest.approx(-1.5)
    assert budget.wait_s(1.0, 100.0) == pytest.approx(250.0)
    assert budget.used_s(100.0) == pytest.approx(2.5)
    assert AirtimeBudget(36.0, 2.0, now=0.0, tokens=9.0).available_s(0.0) == 2.0


def test_airtime_given_back_returns_to_the_level_and_leaves_the_hours_count() -> None:
    """An advert the radio did not build (ADR 0033): what was taken comes back, never above a
    full burst, and the last hour no longer counts it."""
    budget = AirtimeBudget(36.0, 10.0, now=0.0)
    budget.consume(4.0, 0.0)
    budget.consume(1.0, 0.0)
    budget.refund(1.0, 0.0)
    assert budget.available_s(0.0) == pytest.approx(6.0)
    assert budget.used_s(0.0) == pytest.approx(4.0)
    budget.refund(4.0, 100.0)  # refilled by 1 s meanwhile: back to the burst, not above
    assert budget.available_s(100.0) == pytest.approx(10.0)
    assert budget.used_s(100.0) == pytest.approx(0.0)


def test_airtime_given_back_leaves_the_hour_with_what_was_taken() -> None:
    """The radio answers a moment after the claim: the hour's count never reads below what was
    spent beside it, also while the hour ends between the claim and the answer."""
    budget = AirtimeBudget(36.0, 10.0, now=0.0)
    budget.consume(2.0, -10.0)  # a message before the advert
    budget.consume(1.0, 0.0)
    budget.refund(1.0, 0.05)
    assert budget.used_s(3589.99) == pytest.approx(2.0)
    assert budget.used_s(3590.0) == pytest.approx(0.0)
    assert budget.used_s(3600.02) == pytest.approx(0.0)
    alone = AirtimeBudget(36.0, 10.0, now=0.0)
    alone.consume(1.0, 0.0)
    alone.refund(1.0, 0.05)
    assert alone.used_s(3600.02) == pytest.approx(0.0)
    twice = AirtimeBudget(36.0, 10.0, now=0.0)  # the same airtime spent before: it stays
    twice.consume(1.0, -5.0)
    twice.consume(1.0, 0.0)
    twice.refund(1.0, 0.05)
    assert twice.used_s(3594.99) == pytest.approx(1.0)
    assert twice.used_s(3595.0) == pytest.approx(0.0)


def test_each_key_has_its_own_bucket() -> None:
    """A flooding sender spends only its own tokens (SEC-012, SEC-013)."""
    limit = KeyedRateLimit(per_s=0.5, burst=3.0)
    assert [limit.allow("bob", 0.0) for _ in range(4)] == [True, True, True, False]
    assert limit.allow("alice", 0.0)
    assert not limit.allow("bob", 1.0)  # half a token back
    assert limit.allow("bob", 2.0)
    assert len(limit) == 2


def test_the_least_recently_used_key_goes_first() -> None:
    """Memory stays bounded; a key that comes back starts with a full burst."""
    limit = KeyedRateLimit(per_s=0.001, burst=1.0, max_keys=2)
    assert limit.allow("a", 0.0)
    assert limit.allow("b", 0.0)
    assert not limit.allow("a", 0.0)  # "a" is now the most recent
    assert limit.allow("c", 0.0)  # "b" goes
    assert len(limit) == 2
    assert limit.allow("b", 0.0)  # again with a full bucket; "a" goes
    assert limit.allow("a", 0.0)


@pytest.mark.parametrize(("per_s", "burst"), [(0.0, 1.0), (1.0, 0.5)])
def test_a_keyed_limit_checks_like_a_single_one(per_s: float, burst: float) -> None:
    with pytest.raises(ValueError, match="rate limit needs"):
        KeyedRateLimit(per_s, burst)

from dataclasses import replace
from datetime import datetime

import pytest

from backend.trading.cycles import Book, Cycle, Quote
from backend.trading.risk import DAY, HOUR, START, Limits, capacity, deadline, trigger
from backend.trading.risk_demo import START_MS as T, scenario

USD = 10**10


def step(book, elapsed, signal=None, review=None, exit_policy="scheduled_24s", **prices):
    now = T + elapsed
    quotes = {s: Quote(now, now, p, p, 10**6, 10**6, 0, 0) if type(p) is int else p
              for s, p in prices.items()}
    book.advance(Cycle(str(now), now, quotes, signal, review), exit_policy=exit_policy)


def opened():
    book = Book()
    step(book, 0, "AAPL", AAPL=10000)
    step(book, 250, AAPL=10000)
    return book


def test_sizing():
    def size(cash=START, gross=0, count=0, depth=10**7, fee=0, slip=0):
        return capacity(START, cash, gross, count, 10000, 10000, depth, fee, slip)

    assert size() == 10**6
    assert size(cash=25 * USD) == 250000
    assert size(gross=250 * USD, count=2) == 500000
    assert size(gross=300 * USD) == size(count=3) == size(fee=500) == 0
    assert size(depth=123) == 123
    assert size(fee=50) == 900000
    qty = size(fee=5, slip=10)
    assert qty * (1001000 - 899100) <= 990 * 10**8 < (qty + 1) * (1001000 - 899100)
    assert size(depth=True) == size(slip=10000) == 0


def test_thresholds_and_session():
    due = T + 4 * HOUR
    assert all(deadline(p, T) == due for p in "ABC")
    with pytest.raises(ValueError):
        deadline("D", T)
    assert trigger(due - 1, due, 100, 90) == "stop"
    assert trigger(due - 1, due, 100, 91) is None
    assert trigger(due - 1, due, 100, 124) is None
    assert trigger(due - 1, due, 100, 125) == "profit"
    assert trigger(due, due, 100, None) == "time"
    close = int(datetime.fromisoformat("2026-11-27T18:00:00+00:00").timestamp() * 1000)
    assert deadline("A", close - HOUR) == close - 5000
    assert deadline("A", T + 5 * HOUR) == T + 6 * HOUR - 5000


def test_limits():
    limits = Limits()
    for net in (-1, -1, 0, -1, -1):
        limits.closed(T, net)
    assert not limits.block(T)
    limits.closed(T, -1)
    assert limits.block(T + HOUR - 1) == "loss streak"
    assert not limits.block(T + HOUR)
    limits.observe(T + HOUR, 950 * USD + 1)
    assert not limits.daily_stop
    limits.observe(T + HOUR, 950 * USD)
    limits.observe(T + HOUR, START)
    assert limits.daily_stop
    midnight = (T // DAY + 1) * DAY
    limits.observe(midnight, 1200 * USD)
    assert not limits.daily_stop and limits.day_start == START
    limits.observe(midnight, 1020 * USD + 1)
    assert not limits.locked
    limits.observe(midnight, 1020 * USD)
    limits.observe(midnight + DAY, 1200 * USD)
    assert limits.locked
    limits.observe(midnight + DAY, None)
    limits.observe(midnight + 2 * DAY, START)
    assert limits.block(midnight + 2 * DAY) == "valuation unavailable"


def test_delayed_reprice_gap_and_retry():
    book = Book()
    for cycle in scenario():
        book.advance(cycle)
    assert book.balance["realized"] == -15 * USD
    assert not book.entries
    book = Book()
    step(book, 0, "AAPL", AAPL=10000)
    step(book, 250, AAPL=20000)
    assert book.balance["positions"]["AAPL"] == [500000, 100 * USD]
    with pytest.raises(ValueError):
        step(book, 250, AAPL=20000)


@pytest.mark.parametrize("bad", [dict(halted=True), dict(bid_micros=999999),
                                  dict(event_ms=T+250), dict(received_ms=T+6001),
                                  dict(event_ms=T+999), dict(bid_cents=True)])
def test_unavailable_marks_block_entries(bad):
    book = opened()
    q = Quote(T+6000, T+6000, 10000, 10000, 10**6, 10**6, 0, 0)
    step(book, 6000, "AMD", AAPL=replace(q, **bad), AMD=10000)
    assert book.limits.equity is None and not book.pending
    assert book.events[0][0] == "VERIFY"


def test_sell_during_unknown_valuation_and_pause():
    book = opened()
    step(book, 500, "AMD", AAPL=10000, AMD=10000)
    step(book, 750, AAPL=10000, AMD=10000)
    step(book, 1000, AAPL=5000, AMD=10000)
    assert book.limits.daily_stop
    step(book, 1250, "META", AAPL=4000, META=10000)
    assert list(book.entries) == ["AMD"] and book.limits.equity is None
    assert not book.pending and book.balance["realized"] == -60 * USD
    step(book, 1500, "META", AMD=10000, META=10000)
    assert not book.pending and book.events[-1][1] == "daily loss"


def test_expired_exit_retry_no_backdating_and_manual_review():
    book = opened()
    step(book, 500, AAPL=40000)
    step(book, 31000, exit_policy="legacy", AAPL=10000)
    assert book.limits.locked and book.exits["AAPL"] == ["profit", T + 31000]
    step(book, 31250, "AMD", AAPL=10000, AMD=10000)
    assert not book.entries and not book.pending
    step(book, 32000, review="reviewed gap")
    assert not book.limits.locked and book.limits.peak == START
    with pytest.raises(ValueError):
        step(book, 33000, review="unlocked")


def test_time_exit_halt_and_resume():
    book = opened()
    due = 250 + 4 * HOUR
    step(book, due)
    assert book.exits["AAPL"][0] == "time"
    step(book, due + 250, AAPL=10000)
    assert not book.entries


def test_three_positions_and_late_buy():
    book = opened()
    step(book, 500, "AMD", AAPL=10000, AMD=10000)
    step(book, 750, "META", AAPL=10000, AMD=10000, META=10000)
    step(book, 1000, "MSFT", AAPL=10000, AMD=10000, META=10000, MSFT=10000)
    assert len(book.entries) == 3 and not book.pending
    for delay in (249, 30001):
        book = Book()
        step(book, 0, "AAPL", AAPL=10000)
        step(book, delay, AAPL=10000)
        assert not book.entries


@pytest.mark.parametrize("bad", [dict(halted=True), dict(bid_cents=0), dict(bid_micros=-1)])
def test_late_quote_cannot_reverse_halt_or_invalid_book(bad):
    book = opened()
    step(book, 500, AAPL=9000)
    q = Quote(T+1000, T+1000, 8500, 8500, 10**6, 10**6, 0, 0)
    step(book, 1000, AAPL=replace(q, **bad))
    step(book, 1100, AAPL=replace(q, event_ms=T+800, received_ms=T+1100))
    assert book.seen["AAPL"] == T+1000 and book.limits.equity is None
    assert "AAPL" in book.exits and not book.balance["realized"]
    step(book, 1200, AAPL=q)
    assert book.limits.equity is None
    step(book, 1300, AAPL=8400)
    assert not book.entries and book.balance["realized"] == -16 * USD

    flat = Book()
    step(flat, 1000, AAPL=replace(q, **bad))
    step(flat, 1100, "AAPL", AAPL=replace(q, event_ms=T+800, received_ms=T+1100))
    assert not flat.pending and flat.events[-1][0] == "VERIFY"
    step(flat, 1200, "AAPL", AAPL=8500)
    step(flat, 1450, AAPL=8500)
    assert "AAPL" in flat.entries


@pytest.mark.parametrize("delay", [30000, 30001, 31000, 50250])
def test_scheduled_exit_retry_with_receipt_lag(delay):
    book = opened()
    step(book, 1000, AAPL=9000)
    now = T + 1000 + delay
    step(book, 1000 + delay, AAPL=Quote(now - 500, now, 8500, 8500, 10**6, 10**6, 0, 0))
    assert book.events[0][0] == "SELL" and not book.entries
    assert book.balance["realized"] == -15 * USD

from dataclasses import asdict
import json

import pytest

from backend.database.paper import _account
from backend.tests.test_risk import Book, Cycle, Quote, T, USD, opened, step


def _c(elapsed, signal=None, **prices):
    now = T + elapsed
    return Cycle(str(now), now, {s: Quote(now, now, p, p, 10**6, 10**6, 0, 0) if type(p) is int else p for s, p in prices.items()}, signal=signal)


class FakeDB:
    def __init__(self, balance=None, rows=()):
        self.balance, self.rows = json.dumps(asdict(Book())) if balance is None else balance, list(rows)

    def execute(self, sql, args):
        if sql.startswith("SELECT balance"):
            return type("R", (), {"fetchone": lambda _: (self.balance,)})()
        if sql.startswith("SELECT seq"):
            return list(self.rows)
        if sql.startswith("INSERT"):
            self.rows.append(args[-4:])
        elif sql.startswith("UPDATE"):
            self.balance = args[0]


@pytest.mark.parametrize(("delay", "slot"), [(29249, 0), (29250, 24000), (53250, 48000)])
def test_scheduled_24s_guard_and_retry_slots(delay, slot):
    book = opened()
    step(book, 1000, AAPL=9000)
    assert book.exits["AAPL"] == ["stop", T + 1000]
    now = T + 1000 + delay
    step(book, 1000 + delay, AAPL=Quote(now - 5000, now, 8500, 8500, 10**6, 10**6, 0, 0))
    assert book.events[0][:2] == ["SELL", "stop"] and book.events[0][2]["decision_ms"] == T + 1000 + slot
    assert not book.entries and not book.exits and book.balance["realized"] == -15 * USD


def test_delayed_halt_stale_depth_blocks_amd_and_recovers_next_day():
    book = opened()
    step(book, 1000, "AMD", AAPL=9000, AMD=10000)
    assert book.exits["AAPL"] == ["stop", T + 1000] and not book.pending
    assert book.events == [["VERIFY", "exit pending", "AAPL", "stop"], ["REJECT", "position or session limit", "AMD"]]
    step(book, 31000, "AMD", AAPL=Quote(T + 31000, T + 31000, 8500, 8500, 10**6, 10**6, 0, 0, halted=True), AMD=10000)
    assert book.events[1] == ["VERIFY", "exit pending", "AAPL", "stop"] and not book.pending
    for elapsed, q in [(31001, Quote(T + 31001, T + 31001, 8500, 8500, 10**6, 10**6, 0, 0, halted=True)),
                       (40000, Quote(T + 34999, T + 40000, 8500, 8500, 10**6, 10**6, 0, 0)),
                       (45000, Quote(T + 45000, T + 45000, 8500, 8500, 999999, 10**6, 0, 0))]:
        step(book, elapsed, "AMD", AAPL=q, AMD=10000)
        assert book.exits["AAPL"] == ["stop", T + 1000] and not book.pending
        assert book.events[:2] == [["VERIFY", "valuation unavailable", "AAPL"], ["VERIFY", "exit overdue", "AAPL", "stop"]]
        assert book.events[2][0] == "VERIFY" and book.events[2][2] == "AMD"
    step(book, 86400000, AAPL=8500)
    assert book.events[0][:2] == ["SELL", "stop"] and book.events[0][2]["decision_ms"] == T + 1000 + 3599 * 24000
    assert book.events[0][2]["match_ms"] == T + 86400000 and not book.entries and not book.exits and book.balance["realized"] == -15 * USD


def test_mixed_journal_replay_idempotence_and_unknown_marker():
    assert _account(FakeDB(), "step4:x", "A") == asdict(Book())
    book, rows = Book(), []
    legacy = [_c(0, "AAPL", AAPL=10000), _c(250, AAPL=10000), _c(1000, AAPL=9000), _c(31001, AAPL=8500)]
    for seq, c in enumerate(legacy, 1):
        book.advance(c, exit_policy="legacy")
        rows.append((seq, c.order_id, json.dumps(asdict(c)), json.dumps(asdict(book))))
    db = FakeDB(json.dumps(asdict(book)), rows)
    assert _account(db, "step4:x", "A")["exits"]["AAPL"] == ["stop", T + 31001]
    c5 = _c(61002, AAPL=8500)
    acc = _account(db, "step4:x", "A", c5)
    assert acc["events"][0][:2] == ["SELL", "stop"] and acc["events"][0][2]["decision_ms"] == T + 55001
    assert not acc["entries"] and acc["balance"]["realized"] == -15 * USD and json.loads(db.rows[-1][2])["exit_policy"] == "scheduled_24s"
    assert _account(db, "step4:x", "A") == acc and _account(db, "step4:x", "A", c5) == acc and _account(db, "step4:x", "A", legacy[-1]) == acc and len(db.rows) == 5
    seq, oid, _, snap = db.rows[-1]
    for bad in ("unknown", "legacy", 1):
        with pytest.raises(ValueError):
            _account(FakeDB(db.balance, [*db.rows[:-1], (seq, oid, json.dumps({**asdict(c5), "exit_policy": bad}), snap)]), "step4:x", "A")

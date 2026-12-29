"""Opt-in integration smoke. Run only against the disposable PostgreSQL service."""

from dataclasses import replace
from uuid import uuid4

import psycopg

from backend import config
from backend.database.paper import initialize, record, record_cycle, restore
from backend.trading.risk_demo import scenario
from backend.trading.equities import Fixture, opening

BUY = Fixture("one", "AAPL", "BUY", 500000, 5, 10, 1782914400000,
              1782914400250, 1782914400300, 1782914400350,
              9999, 10000, 500000, 500000, False)


def smoke():
    if psycopg.conninfo.conninfo_to_dict(config.URL).get("dbname") != "sentinel_step3b_test":
        raise RuntimeError("Requires isolated sentinel_step3b_test")
    trial = uuid4().hex
    with psycopg.connect(config.URL) as db:
        initial = initialize(db, trial)
        assert initial == dict.fromkeys("ABCD", opening())
        a = record(db, trial, "A", BUY)
        d = record(db, trial, "D", replace(BUY, symbol="SPY"))
    with psycopg.connect(config.URL) as db:
        expected = dict(initial, A=a, D=d)
        assert initialize(db, trial) == expected
        assert record(db, trial, "A", BUY) == a
        for bad in (replace(BUY, fee_cents=7), replace(BUY, order_id="two")):
            try:
                record(db, trial, "A", bad)
            except ValueError:
                pass
            else:
                raise AssertionError("duplicate quote or conflicting ID accepted")
        assert db.execute("SELECT count(*) FROM paper_journal WHERE trial=%s", (trial,)).fetchone()[0] == 2
        db.execute("UPDATE paper_accounts SET balance='{}' WHERE trial=%s", (trial,))
        try:
            restore(db, trial)
        except ValueError:
            db.rollback()
        else:
            raise AssertionError("corruption undetected")
        assert restore(db, trial) == expected
    trial = "step4:" + trial
    cycles = list(scenario())
    with psycopg.connect(config.URL) as db:
        initialize(db, trial)
        for cycle in cycles[:-1]:
            state = record_cycle(db, trial, cycle)
        assert state["limits"]["equity"] is None and state["exits"]
    with psycopg.connect(config.URL) as db:
        assert restore(db, trial)["A"] == state
        assert record_cycle(db, trial, cycles[0]) == state
        for operation in (lambda: record(db, trial, "A", BUY),
                          lambda: record_cycle(db, trial, replace(cycles[0], signal=None))):
            try:
                operation()
            except ValueError:
                pass
            else:
                raise AssertionError("risk bypass or conflicting cycle")
        flat = record_cycle(db, trial, cycles[-1])
        assert flat["balance"]["realized"] == -15 * 10**10
    with psycopg.connect(config.URL) as db:
        assert restore(db, trial)["A"] == flat
        assert record_cycle(db, trial, cycles[-1]) == flat
    print("PG replay, deduplication, isolation and reconciliation passed")


if __name__ == "__main__":
    smoke()

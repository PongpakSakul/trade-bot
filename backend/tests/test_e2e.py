from dataclasses import replace

import pytest

from backend import config
from backend.database import dashboard, paper
from backend.tests.test_failure_recovery import DB
from backend.trading import e2e
from backend.trading.equities import CENT


def test_synthetic_end_to_end_restart_and_reconciliation(tmp_path, monkeypatch):
    path = tmp_path / "e2e.sqlite"
    db = DB(path)
    states, accounts, report = e2e.run(db)
    assert states[2]["pending"] and states[3]["entries"]
    assert states[4]["limits"]["equity"] is None and not states[4]["pending"]
    assert states[5]["exits"] and states[6]["events"][0][:2] == ["SELL", "stop"]
    buy = next(e[1] for e in states[3]["events"] if e[0] == "BUY")
    sell = states[6]["events"][0][2]
    qty = buy["micros"]
    buy_ticks = (buy["ask_cents"] * (10000 + buy["slip_bps"]) + 99) // 100
    sell_ticks = sell["bid_cents"] * (10000 - sell["slip_bps"]) // 100
    pnl = qty * (sell_ticks - buy_ticks) - (buy["fee_cents"] + sell["fee_cents"]) * CENT
    assert accounts["A"]["balance"]["cash"] == 1000 * 10**10 + pnl
    assert accounts["A"]["balance"]["realized"] == pnl
    assert accounts["A"]["balance"]["fees"] == 10 * CENT
    d = e2e.baseline(e2e.samples())
    ticks = (d.ask_cents * (10000 + d.slip_bps) + 99) // 100
    assert accounts["D"]["cash"] == 1000 * 10**10 - d.micros * ticks - d.fee_cents * CENT < ticks
    assert accounts["D"]["positions"]["SPY"] == [d.micros, d.micros * ticks + d.fee_cents * CENT]
    assert accounts["B"]["cash"] == accounts["C"]["cash"] == 1000 * 10**10
    db.commit()
    db.close()
    db = DB(path)
    assert paper.restore(db, e2e.TRIAL) == accounts
    assert paper.record_cycle(db, e2e.TRIAL, e2e.cycles(e2e.samples())[-1]) == accounts["A"]
    assert paper.record(db, e2e.TRIAL, "D", d) == accounts["D"]
    with pytest.raises(ValueError, match="conflicting"):
        paper.record(db, e2e.TRIAL, "D", replace(d, fee_cents=6))
    db.close()
    monkeypatch.setattr(config, "URL", "synthetic")
    monkeypatch.setattr(dashboard, "database", lambda: DB(path))
    projection = dashboard.dashboard(e2e.TRIAL)["portfolios"]
    assert projection["A"]["equity"] == accounts["A"]["balance"]["cash"]
    assert projection["D"]["equity"] is None  # No current liquidation quote in the journal.
    assert projection["D"]["positions"] == accounts["D"]["positions"]


def test_causal_prefix_and_future_mutation():
    rows = e2e.samples()
    expected = e2e.cycles(rows)
    for n in range(1, len(rows) + 1):
        assert e2e.cycles(rows[:n]) == expected[:n]
    mutated = rows[:4] + [(1000, {"AAPL": e2e.quote(1000, 20000)})] + rows[5:]
    assert e2e.cycles(mutated)[:4] == expected[:4]


@pytest.mark.parametrize("changes", [dict(event_ms=e2e.START_MS + 501),
    dict(received_ms=e2e.START_MS + 501), dict(bid_cents=0), dict(bid_micros=0),
    dict(ask_micros=0), dict(halted=True)])
def test_bad_signal_quote_cannot_trigger(changes):
    rows = e2e.samples()[:3]
    rows[-1][1]["AAPL"] = replace(rows[-1][1]["AAPL"], **changes)
    assert e2e.cycles(rows)[-1].signal is None


def test_stale_quote_cannot_trigger():
    rows = e2e.samples()[:2] + [(6000, {"AAPL": e2e.quote(500, 10100)})]
    assert e2e.cycles(rows)[-1].signal is None


def test_comparison_and_unknown_quote(tmp_path):
    db = DB(tmp_path / "compare.sqlite")
    _, accounts, report = e2e.run(db)
    result = report
    qty = accounts["D"]["positions"]["SPY"][0]
    liquidation = qty * (50100 * 9990 // 100) - 5 * CENT
    expected_nav = accounts["D"]["cash"] + liquidation
    assert result["d_nav"] == expected_nav
    assert result["a_nav"] == accounts["A"]["balance"]["cash"]
    assert result["a_invested_fraction"] == 0
    assert result["d_invested_fraction"] == liquidation / expected_nav
    assert result["fraction_difference"] == -liquidation / expected_nav
    db.close()


def test_prefix_resume_history_and_divergence(tmp_path):
    path = tmp_path / "resume.sqlite"
    rows = e2e.samples()
    db = DB(path)
    prefix, before, _ = e2e.run(db, rows[:4])
    db.commit()
    db.close()
    db = DB(path)
    states, accounts, report = e2e.run(db, rows)
    assert states[:4] == prefix
    assert states[4]["events"][-1][:2] == ["VERIFY", "valuation unavailable"]
    assert e2e.cycles(rows)[4].signal == "AMD"
    db.commit()
    assert e2e.run(db, rows) == (states, accounts, report)
    with pytest.raises(ValueError, match="shorter"):
        e2e.run(db, rows[:4])
    changed = e2e.samples()
    changed[1][1]["AAPL"] = e2e.quote(250, 9999)
    with pytest.raises(ValueError, match="divergent"):
        e2e.run(db, changed)
    db.close()


def test_baseline_missing_invalid_and_insufficient_depth(tmp_path):
    rows = e2e.samples()
    without = [(t, {s: q for s, q in quotes.items() if s != "SPY"}) for t, quotes in rows]
    db = DB(tmp_path / "none.sqlite")
    _, accounts, report = e2e.run(db, without)
    assert accounts["D"]["positions"] == {} and accounts["D"]["cash"] == 1000 * 10**10
    assert report["d_nav"] == 1000 * 10**10
    assert e2e.baseline(without) is None
    invalid = [(0, {"SPY": e2e.quote(0, 50000)}),
               (250, {"SPY": replace(e2e.quote(250, 50000), halted=True)}),
               (500, {"SPY": e2e.quote(500, 50000, depth=1)})]
    assert e2e.baseline(invalid) is None
    future = [(0, {"SPY": replace(e2e.quote(0, 50000), received_ms=e2e.START_MS + 1)}),
              (250, {"SPY": e2e.quote(250, 50000)})]
    assert e2e.baseline(future) is None
    db.close()


def test_baseline_restart_rejects_changed_spy_history(tmp_path):
    rows = e2e.samples()
    db = DB(tmp_path / "baseline.sqlite")
    e2e.run(db, rows)
    db.commit()
    changed = e2e.samples()
    changed[3][1]["SPY"] = e2e.quote(750, 51000)
    with pytest.raises(ValueError, match="divergent"):
        e2e.run(db, changed)
    db.close()


def test_spy_halt_supersedes_older_quote_and_recovers():
    rows = [(0, {"SPY": e2e.quote(0, 50000)}),
            (500, {"SPY": replace(e2e.quote(500, 50000), halted=True)}),
            (750, {"SPY": replace(e2e.quote(300, 50000), received_ms=e2e.START_MS + 750)})]
    assert e2e.baseline(rows) is None
    rows.append((1000, {"SPY": e2e.quote(1000, 50100)}))
    fill = e2e.baseline(rows)
    assert fill.decision_ms == e2e.START_MS and fill.match_ms == e2e.START_MS + 1000


def test_iterator_and_superseded_valuation(tmp_path):
    rows = e2e.samples()
    db1 = DB(tmp_path / "list.sqlite")
    db2 = DB(tmp_path / "iterator.sqlite")
    assert e2e.run(db1, rows) == e2e.run(db2, iter(rows))
    db1.close()
    db2.close()
    rows[-1][1]["SPY"] = replace(e2e.quote(1500, 50100), halted=True)
    db = DB(tmp_path / "halt.sqlite")
    _, accounts, report = e2e.run(db, rows)
    assert accounts["D"]["positions"] and report["d_nav"] is None
    db.close()
    # A previous quote repeated after the halt is also superseded.
    rows.append((1750, {"SPY": replace(e2e.quote(750, 50000), received_ms=e2e.START_MS + 1750)}))
    db = DB(tmp_path / "old.sqlite")
    _, _, report = e2e.run(db, rows)
    assert report["d_nav"] is None
    db.close()


def test_baseline_rejects_out_of_order_rows():
    with pytest.raises(ValueError, match="out-of-order"):
        e2e.baseline(list(reversed(e2e.samples())))

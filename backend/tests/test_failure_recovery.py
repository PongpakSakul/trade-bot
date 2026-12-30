"""Offline recovery checks against real SQLite transactions, not PostgreSQL locking."""
import sqlite3
import json
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from backend import config
from backend.api import paper as paper_api
from backend.database import dashboard as dashboard_module, paper
from backend.main import app
from backend.tests.pg_smoke import BUY
from backend.tests.test_risk import T
from backend.trading.cycles import Cycle, Quote


class DB:
    def __init__(self, path):
        self.conn = sqlite3.connect(path)
        self.autocommit = False
        self.fail_update = False

    def execute(self, sql, args=()):
        if sql.startswith("SET TRANSACTION"):
            return self.conn.execute("SELECT 1")
        if self.fail_update and sql.startswith("UPDATE paper_accounts"):
            raise sqlite3.OperationalError("injected update failure")
        return self.conn.execute(sql.replace("%s", "?").replace(" FOR UPDATE", ""), args)

    def commit(self):
        self.conn.commit()

    def rollback(self):
        self.conn.rollback()

    def close(self):
        self.conn.close()


@pytest.fixture
def path(tmp_path):
    return tmp_path / "paper.sqlite"


def test_atomic_retry_and_account_isolation(path):
    db = DB(path)
    initial = paper.initialize(db)
    db.commit()
    db.fail_update = True
    with pytest.raises(sqlite3.OperationalError):
        paper.record(db, paper.TRIAL, "A", BUY)
    db.rollback()
    db.close()
    db = DB(path)
    assert paper.restore(db) == initial
    assert db.execute("SELECT count(*) FROM paper_journal").fetchone()[0] == 0
    a = paper.record(db, paper.TRIAL, "A", BUY)
    d = paper.record(db, paper.TRIAL, "D", replace(BUY, symbol="SPY"))
    db.commit()  # Simulate a lost acknowledgement after this commit.
    db.close()
    db = DB(path)
    expected = dict(initial, A=a, D=d)
    assert paper.restore(db) == expected
    assert paper.record(db, paper.TRIAL, "A", BUY) == a
    with pytest.raises(ValueError, match="conflicting"):
        paper.record(db, paper.TRIAL, "A", replace(BUY, fee_cents=7))
    assert db.execute("SELECT count(*) FROM paper_journal").fetchone()[0] == 2
    db.close()


@pytest.mark.parametrize("table, column, value", [
    ("paper_accounts", "balance", "{}"),
    ("paper_journal", "balance", "{}"),
    ("paper_journal", "seq", 2),
])
def test_corruption_fails_closed_then_rollback_recovers(path, table, column, value):
    db = DB(path)
    paper.initialize(db)
    expected = paper.record(db, paper.TRIAL, "A", BUY)
    db.commit()
    db.execute(f"UPDATE {table} SET {column}=%s WHERE portfolio=%s", (value, "A"))
    with pytest.raises(ValueError):
        paper.restore(db)
    db.rollback()
    assert paper.restore(db)["A"] == expected
    db.close()


def cycle(offset, signal=None, quote=None, review=None):
    now = T + offset
    return Cycle(str(now), now, {} if quote is None else {"AAPL": quote}, signal, review)


def quote(offset, price, **changes):
    now = T + offset
    return replace(Quote(now, now, price, price, 10**6, 10**6, 5, 10), **changes)


def test_restart_pending_stop_gap_and_delayed_exit(path):
    trial = "step4:recovery"
    db = DB(path)
    initial = paper.initialize(db, trial)
    pending = paper.record_cycle(db, trial, cycle(0, "AAPL", quote(0, 10000)))
    assert pending["pending"]
    db.commit()
    db.close()
    db = DB(path)
    assert paper.restore(db, trial)["A"] == pending
    opened = paper.record_cycle(db, trial, cycle(250, quote=quote(250, 10000)))
    assert opened["entries"] and not opened["pending"]
    missing = Cycle(str(T + 500), T + 500, {"AMD": quote(500, 10000)}, "AMD")
    blocked = paper.record_cycle(db, trial, missing)
    assert blocked["limits"]["equity"] is None and not blocked["pending"]
    assert blocked["events"][-1][:2] == ["VERIFY", "valuation unavailable"]
    stop = paper.record_cycle(db, trial, cycle(1000, quote=quote(1000, 8900)))
    assert stop["exits"]
    for offset, q in [(31001, quote(31001, 8500, halted=True)),
                      (32000, quote(32000, 8500, bid_micros=1)),
                      (40000, quote(40000, 8500, event_ms=T+34999)),
                      (41000, None)]:
        quotes = {"AMD": quote(offset, 10000)}
        if q is not None:
            quotes["AAPL"] = q
        state = paper.record_cycle(db, trial, Cycle(str(T + offset), T + offset, quotes, "AMD"))
        assert state["exits"] and state["limits"]["equity"] is None and not state["pending"]
    db.commit()
    db.close()
    db = DB(path)
    assert paper.restore(db, trial)["A"] == state
    final_cycle = cycle(50000, quote=quote(50000, 8500))
    flat = paper.record_cycle(db, trial, final_cycle)
    assert not flat["entries"] and not flat["exits"]
    assert flat["events"][0][0:2] == ["SELL", "stop"]
    qty = opened["balance"]["positions"]["AAPL"][0]
    assert flat["balance"]["realized"] == qty * (849150 - 1001000) - 10 * 10**8
    assert flat["balance"]["fees"] == 10 * 10**8
    db.commit()
    db.close()
    db = DB(path)
    assert paper.record_cycle(db, trial, final_cycle) == flat
    assert all(paper.restore(db, trial)[k] == initial[k] for k in "BCD")
    db.close()


def test_portfolio_outage_corruption_and_recovery(path, monkeypatch):
    db = DB(path)
    paper.initialize(db)
    paper.record(db, paper.TRIAL, "A", BUY)
    db.commit()
    db.close()
    monkeypatch.setattr(config, "URL", "synthetic")
    monkeypatch.setattr(dashboard_module, "database", lambda: DB(path))
    monkeypatch.setattr(paper, "database", lambda: DB(path))
    client = TestClient(app)
    good = client.get("/api/portfolio")
    assert good.status_code == 200
    unavailable = lambda: (_ for _ in ()).throw(OSError("private failure detail"))
    monkeypatch.setattr(dashboard_module, "database", unavailable)
    monkeypatch.setattr(paper, "database", unavailable)
    for route in ("/api/portfolio", "/api/paper"):
        response = client.get(route)
        assert response.status_code == 503 and "private failure detail" not in response.text
    monkeypatch.setattr("backend.api.scanner.recent", lambda: [])
    assert client.get("/api/scans").status_code == 200
    monkeypatch.setattr(dashboard_module, "database", lambda: DB(path))
    monkeypatch.setattr(paper, "database", lambda: DB(path))
    db = DB(path)
    db.execute("UPDATE paper_accounts SET balance=%s WHERE portfolio=%s", ("{}", "A"))
    db.commit()
    db.close()
    for route in ("/api/portfolio", "/api/paper"):
        assert client.get(route).status_code == 503
    assert client.get("/api/scans").status_code == 200
    db = DB(path)
    db.execute("UPDATE paper_accounts SET balance=(SELECT balance FROM paper_journal WHERE portfolio=%s) WHERE portfolio=%s", ("A", "A"))
    db.commit()
    db.close()
    assert client.get("/api/portfolio").json() == good.json()
    assert client.get("/api/paper").status_code == 200


@pytest.mark.parametrize("table,column", [("paper_accounts", "balance"),
                                         ("paper_journal", "balance")])
@pytest.mark.parametrize("corruption", ["float", "duplicate"])
def test_type_and_duplicate_key_corruption(path, table, column, corruption):
    db = DB(path)
    paper.initialize(db)
    expected = paper.record(db, paper.TRIAL, "A", BUY)
    db.commit()
    raw = db.execute(f"SELECT {column} FROM {table} WHERE portfolio=%s", ("A",)).fetchone()[0]
    if corruption == "float":
        obj = json.loads(raw)
        obj["cash"] = float(obj["cash"])
        bad = json.dumps(obj)
    else:
        bad = raw[:-1] + ', "cash": ' + str(json.loads(raw)["cash"]) + '}'
    db.execute(f"UPDATE {table} SET {column}=%s WHERE portfolio=%s", (bad, "A"))
    with pytest.raises(ValueError):
        paper.restore(db)
    db.rollback()
    assert paper.restore(db)["A"] == expected
    db.close()


def test_duplicate_fixture_and_boolean_type(path):
    db = DB(path)
    trial = "step4:recovery"
    paper.initialize(db, trial)
    expected = paper.record_cycle(db, trial, cycle(0, "AAPL", quote(0, 10000)))
    db.commit()
    raw = db.execute("SELECT fixture FROM paper_journal").fetchone()[0]
    db.execute("UPDATE paper_journal SET fixture=%s", (raw[:-1] + ', "now": ' + str(T) + '}',))
    with pytest.raises(ValueError, match="duplicate"):
        paper.restore(db, trial)
    db.rollback()
    raw = db.execute("SELECT balance FROM paper_accounts WHERE portfolio=%s", ("A",)).fetchone()[0]
    obj = json.loads(raw)
    obj["limits"]["locked"] = 0
    db.execute("UPDATE paper_accounts SET balance=%s WHERE portfolio=%s", (json.dumps(obj), "A"))
    with pytest.raises(ValueError):
        paper.restore(db, trial)
    db.rollback()
    assert paper.restore(db, trial)["A"] == expected
    db.close()


def test_public_sources_outage_cache_and_recovery(monkeypatch):
    import asyncio
    import httpx
    from backend.providers import stocks
    from backend.services.market_scanner import collect
    from backend.tests.test_scanner import pair

    state = {"down": True, "calls": 0}
    stamp = BUY.match_ms

    async def stock_get(self, url, **kwargs):
        state["calls"] += 1
        request = httpx.Request("GET", url)
        if state["down"]:
            raise httpx.ReadTimeout("offline", request=request)
        symbol = url.split("/")[-1]
        meta = dict(symbol=symbol, currency="USD", regularMarketTime=stamp // 1000,
                    instrumentType="ETF" if symbol == "SPY" else "EQUITY", regularMarketPrice=100)
        return httpx.Response(200, request=request, json={"chart": {"result": [{"meta": meta}]}})

    monkeypatch.setattr(stocks, "now", lambda: stamp)
    monkeypatch.setattr(httpx.AsyncClient, "get", stock_get)
    prices = stocks.Prices()
    monkeypatch.setattr(paper_api, "prices", prices)
    client = TestClient(app)
    unavailable = client.get("/api/stocks").json()
    assert unavailable["executable"] is False
    assert all(row["status"] == "unavailable" for row in unavailable["rows"])
    calls = state["calls"]
    state["down"] = False
    assert client.get("/api/stocks").json() == unavailable and state["calls"] == calls
    prices.expires = 0
    recovered = client.get("/api/stocks").json()
    assert all(row["status"] == "indicative" for row in recovered["rows"])
    assert recovered["executable"] is False

    # Restore get for MockTransport, keeping every request offline.
    monkeypatch.undo()
    def handler(request):
        if state["down"]:
            return httpx.Response(503, request=request)
        if request.url.path == "/pools/info/list":
            return httpx.Response(200, json={"data": {"data": [{"id": "one"}]}})
        if request.url.path == "/token-profiles/latest/v1":
            return httpx.Response(200, json=[])
        return httpx.Response(200, json={"pairs": [pair]})

    async def scan():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as session:
            return await collect(session)
    state["down"] = True
    failed = asyncio.run(scan())
    assert failed["errors"] and failed["rows"] == []
    state["down"] = False
    recovered_scan = asyncio.run(scan())
    assert not recovered_scan["errors"]
    assert [row["pair"] for row in recovered_scan["rows"]] == ["one"]


def test_equivalent_json_format_and_order(path):
    db = DB(path)
    paper.initialize(db)
    expected = paper.record(db, paper.TRIAL, "A", BUY)
    for table, column in [("paper_accounts", "balance"), ("paper_journal", "balance"),
                          ("paper_journal", "fixture")]:
        raw = db.execute(f"SELECT {column} FROM {table} WHERE portfolio=%s", ("A",)).fetchone()[0]
        db.execute(f"UPDATE {table} SET {column}=%s WHERE portfolio=%s",
                   (json.dumps(json.loads(raw), sort_keys=True, indent=2), "A"))
    db.commit()
    db.close()
    db = DB(path)
    assert paper.restore(db)["A"] == expected
    db.close()


def test_cooldown_and_daily_reset_survive_restart(path):
    from backend.trading.risk import DAY, HOUR
    trial = "step4:limits"
    db = DB(path)
    paper.initialize(db, trial)
    for start in (0, 2000, 4000):
        for c in (cycle(start, "AAPL", quote(start, 10000)),
                  cycle(start + 250, quote=quote(start + 250, 10000)),
                  cycle(start + 500, quote=quote(start + 500, 8900)),
                  cycle(start + 750, quote=quote(start + 750, 8900))):
            state = paper.record_cycle(db, trial, c)
    until = T + 4750 + HOUR
    assert state["limits"]["resume_ms"] == until
    db.commit()
    db.close()
    db = DB(path)
    assert paper.restore(db, trial)["A"] == state
    before = paper.record_cycle(db, trial, cycle(until - T - 1, "AAPL", quote(until - T - 1, 10000)))
    assert not before["pending"] and before["events"][-1][1] == "loss streak"
    after = paper.record_cycle(db, trial, cycle(until - T, "AAPL", quote(until - T, 10000)))
    assert after["pending"]
    # Complete this pending entry, then a gap produces the daily stop and an exit.
    fill = paper.record_cycle(db, trial, cycle(until - T + 250, quote=quote(until - T + 250, 10000)))
    assert fill["entries"]
    gap = paper.record_cycle(db, trial, cycle(until - T + 500, quote=quote(until - T + 500, 4000)))
    assert gap["limits"]["daily_stop"] and gap["exits"]
    out = paper.record_cycle(db, trial, cycle(until - T + 750, quote=quote(until - T + 750, 4000)))
    assert not out["entries"] and out["limits"]["daily_stop"]
    db.commit()
    db.close()
    db = DB(path)
    assert paper.restore(db, trial)["A"] == out
    blocked = paper.record_cycle(db, trial, cycle(until - T + 1000, "AAPL", quote(until - T + 1000, 10000)))
    assert not blocked["pending"] and blocked["events"][-1][1] == "daily loss"
    midnight = (T // DAY + 1) * DAY
    reset = paper.record_cycle(db, trial, Cycle(str(midnight), midnight, {}))
    assert not reset["limits"]["daily_stop"]
    db.close()


def test_drawdown_review_persists(path):
    trial = "step4:drawdown"
    db = DB(path)
    paper.initialize(db, trial)
    for c in (cycle(0, "AAPL", quote(0, 10000)), cycle(250, quote=quote(250, 10000)),
              cycle(500, quote=quote(500, 40000)), cycle(31000, quote=quote(31000, 10000))):
        state = paper.record_cycle(db, trial, c)
    assert state["limits"]["locked"]
    db.commit()
    db.close()
    db = DB(path)
    assert paper.restore(db, trial)["A"]["limits"]["locked"]
    blocked = paper.record_cycle(db, trial, cycle(31500, "AAPL", quote(31500, 10000)))
    assert not blocked["pending"] and blocked["events"][-1][1] == "drawdown"
    reviewed = paper.record_cycle(db, trial, cycle(32000, review="reviewed gap"))
    assert not reviewed["limits"]["locked"]
    db.commit()
    db.close()
    db = DB(path)
    assert paper.restore(db, trial)["A"] == reviewed
    db.close()


def test_duplicate_nonrisk_fixture_rejected(path):
    db = DB(path)
    paper.initialize(db)
    expected = paper.record(db, paper.TRIAL, "A", BUY)
    db.commit()
    raw = db.execute("SELECT fixture FROM paper_journal").fetchone()[0]
    db.execute("UPDATE paper_journal SET fixture=%s", (raw[:-1] + ', "order_id": "one"}',))
    with pytest.raises(ValueError, match="duplicate"):
        paper.restore(db)
    db.rollback()
    assert paper.restore(db)["A"] == expected
    db.close()


def test_interrupted_sell_cycle_retry_and_lost_ack(path):
    trial, other = "step4:sell", "step4:other"
    db = DB(path)
    paper.initialize(db, trial)
    other_initial = paper.initialize(db, other)
    for c in (cycle(0, "AAPL", quote(0, 10000)),
              cycle(250, quote=quote(250, 10000)),
              cycle(500, quote=quote(500, 8900))):
        prior = paper.record_cycle(db, trial, c)
    db.commit()
    sell = cycle(750, quote=quote(750, 8500))
    db.fail_update = True
    with pytest.raises(sqlite3.OperationalError):
        paper.record_cycle(db, trial, sell)
    db.rollback()
    db.close()
    db = DB(path)
    assert paper.restore(db, trial)["A"] == prior
    assert db.execute("SELECT count(*) FROM paper_journal WHERE trial=%s", (trial,)).fetchone()[0] == 3
    sold = paper.record_cycle(db, trial, sell)
    assert sold["events"][0][:2] == ["SELL", "stop"] and not sold["entries"]
    db.commit()  # Response lost after commit.
    db.close()
    db = DB(path)
    assert paper.record_cycle(db, trial, sell) == sold
    with pytest.raises(ValueError, match="conflicting"):
        paper.record_cycle(db, trial, replace(sell, signal="AAPL"))
    assert db.execute("SELECT count(*) FROM paper_journal WHERE trial=%s", (trial,)).fetchone()[0] == 4
    assert paper.restore(db, other) == other_initial
    db.close()


@pytest.mark.parametrize("crash_after_commit", [False, True])
def test_process_crash_before_update_or_after_commit(path, crash_after_commit):
    import subprocess
    import sys

    trial = "step4:crash"
    db = DB(path)
    paper.initialize(db, trial)
    for event in (cycle(0, "AAPL", quote(0, 10000)),
                  cycle(250, quote=quote(250, 10000)),
                  cycle(500, quote=quote(500, 8900))):
        previous = paper.record_cycle(db, trial, event)
    db.commit()
    db.close()
    program = '''
import os, sys
from backend.database import paper
from backend.tests.test_failure_recovery import DB, cycle, quote
class CrashDB(DB):
    def execute(self, sql, args=()):
        if sys.argv[2] == "before" and sql.startswith("UPDATE paper_accounts"):
            os._exit(77)
        return super().execute(sql, args)
db = CrashDB(sys.argv[1])
paper.record_cycle(db, "step4:crash", cycle(750, quote=quote(750, 8500)))
db.commit()
os._exit(78)
'''
    result = subprocess.run([sys.executable, "-c", program, str(path),
                             "after" if crash_after_commit else "before"], check=False)
    assert result.returncode == (78 if crash_after_commit else 77)
    db = DB(path)
    restored = paper.restore(db, trial)["A"]
    assert db.execute("SELECT count(*) FROM paper_journal WHERE trial=%s", (trial,)).fetchone()[0] == (4 if crash_after_commit else 3)
    if crash_after_commit:
        assert not restored["entries"]
    else:
        assert restored == previous and restored["exits"]
    sell = cycle(750, quote=quote(750, 8500))
    final = paper.record_cycle(db, trial, sell)
    assert not final["entries"] and final["events"][0][0] == "SELL"
    db.commit()
    db.close()
    db = DB(path)
    assert paper.record_cycle(db, trial, sell) == final
    assert db.execute("SELECT count(*) FROM paper_journal WHERE trial=%s", (trial,)).fetchone()[0] == 4
    db.close()

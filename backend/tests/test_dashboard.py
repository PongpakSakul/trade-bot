import json
from dataclasses import asdict, replace

from fastapi.testclient import TestClient

from backend import config
from backend.database import dashboard
from backend.main import app
from backend.providers.stocks import daily
from backend.trading.cycles import Book
from backend.trading.equities import opening, apply_fixture
from backend.trading.risk_demo import scenario
from .pg_smoke import BUY


class Snapshot:
    """Only allow the reader's transaction and SELECTs, with no live database."""

    def __init__(self):
        self.rows = []
        self.book = Book()
        self.started = False
        self.closed = False

    def append(self, cycle):
        self.book.advance(cycle)
        self.rows.append((len(self.rows)+1, cycle.order_id, json.dumps(asdict(cycle)),
                          json.dumps(asdict(self.book))))

    def execute(self, sql, args=()):
        if sql.startswith("SET TRANSACTION"):
            assert "READ ONLY" in sql and "REPEATABLE READ" in sql
            self.started = True
            return
        assert self.started and sql.startswith("SELECT") and "FOR UPDATE" not in sql
        if "DISTINCT" in sql:
            assert args == ("v2", "step3b", "step4:%")
            return [("step3b",), ("step4:demo",)]
        version, trial, key = args
        assert version == "v2" and key in "ABCD"
        rows, value = [], opening()
        if key == "A" and trial == "step4:demo":
            rows, value = self.rows, asdict(self.book)
        if key == "A" and trial == "step3b":
            value = apply_fixture(value, key, BUY)
            rows = [(1, BUY.order_id, json.dumps(asdict(BUY)), json.dumps(value))]
        if "paper_journal" in sql:
            return rows
        self.value = value
        return self

    def fetchone(self):
        return (json.dumps(self.value),)

    def close(self):
        self.closed = True


def test_dashboard(monkeypatch):
    client = TestClient(app)
    monkeypatch.setattr(config, "URL", None)
    assert client.get("/api/portfolio").status_code == 503
    assert client.post("/api/portfolio").status_code == 405
    db = Snapshot()
    monkeypatch.setattr(dashboard, "database", lambda: db)
    monkeypatch.setattr(config, "URL", "mock")
    report = client.get("/api/portfolio").json()
    assert report["trial"] == "step3b" and report["automatic"] is False
    assert report["trials"] == ["step3b", "step4:demo"] and db.closed
    portfolios = report["portfolios"]
    assert portfolios["A"]["equity"] is None
    assert portfolios["A"]["points"] == [[BUY.match_ms, None]]
    assert portfolios["A"]["history"][0]["micros"] == BUY.micros
    for key in "BCD":
        assert portfolios[key]["equity"] == 1000 * report["units_per_usd"]
        assert portfolios[key]["points"] == []
    assert client.get("/api/portfolio?trial=unknown").status_code == 404
    path = "/api/portfolio?trial=step4:demo"
    cycles = list(scenario())
    for cycle in cycles[:-1]:
        db.append(cycle)
    a = client.get(path).json()["portfolios"]["A"]
    assert a["equity"] is None and a["risk"]["block"] == "valuation unavailable"
    assert a["risk"]["exits"]["AAPL"][0] == "stop"
    assert a["history"][0]["kind"] == "VERIFY"
    db.append(cycles[-1])
    a = client.get(path).json()["portfolios"]["A"]
    assert a["points"][-2][1] is None and a["equity"] == 985 * 10**10
    assert a["history"][0]["reason"] == "stop"
    db.rows.append(db.rows[-1])
    assert client.get(path).status_code == 503


def test_rejected_signal(monkeypatch):
    db = Snapshot()
    cycle = next(scenario())
    q = replace(cycle.quotes["AAPL"], bid_cents=8000)
    db.append(replace(cycle, quotes={"AAPL": q}))
    monkeypatch.setattr(dashboard, "database", lambda: db)
    monkeypatch.setattr(config, "URL", "mock")
    result = dashboard.dashboard("step4:demo")["portfolios"]["A"]
    assert result["history"][0]["reason"] == "already at stop"
    assert result["history"][0]["kind"] == "REJECT"


def test_daily_closes():
    event = BUY.event_ms // 1000
    first = event - 2 * 86400

    def parse(stamps, closes):
        return daily(dict(timestamp=stamps, indicators={"quote": [{"close": closes}]}), event)

    assert parse([first, event-86400, event], [99, None, 100]) == [
        [first*1000, 99], [(event-86400)*1000, None], [event*1000, 100]]
    for bad in ([first, first], [first, first+1], [event, first], [first, event+1], [first]):
        assert parse(bad, [99, 100]) == []
    assert parse([event], [float("nan")]) == [[event*1000, None]]
    assert daily({}, event) == []

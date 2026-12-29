from dataclasses import replace
from datetime import datetime, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from backend import config
from backend.api import paper
from backend.main import app
from backend.providers import stocks
from backend.trading.equities import CENT, apply_fixture, opening, regular
from .pg_smoke import BUY


def test_sessions():
    def at(stamp):
        return regular(int(datetime.fromisoformat(stamp).replace(tzinfo=timezone.utc).timestamp() * 1000))

    assert not at("2026-03-06 14:29")
    assert at("2026-03-06 14:30")
    assert not at("2026-03-08 14:30")
    assert at("2026-03-09 13:30")
    assert not at("2026-03-09 20:00")
    assert not at("2026-07-03 15:30")
    assert at("2026-11-27 17:59")
    assert not at("2026-11-27 18:00")
    assert not at("2028-01-04 16:00")


def test_fractional_round_trip():
    half = apply_fixture(opening(), "A", BUY)
    assert half["cash"] == 94990 * CENT
    assert half["positions"]["AAPL"] == [500000, 5010 * CENT]
    sale = replace(BUY, side="SELL", micros=250000, bid_cents=10000)
    quarter = apply_fixture(half, "A", sale)
    assert quarter["positions"]["AAPL"] == [250000, 2505 * CENT]
    flat = apply_fixture(quarter, "A", sale)
    assert flat["cash"] == 99975 * CENT
    assert flat["realized"] == -25 * CENT
    assert flat["fees"] == 15 * CENT
    assert not flat["positions"]
    tiny = apply_fixture(opening(), "D", replace(BUY, symbol="SPY", micros=1, fee_cents=0))
    assert tiny["positions"]["SPY"] == [1, 1001000]


@pytest.mark.parametrize("bad", [
    dict(ask_micros=499999), dict(bid_cents=10001), dict(halted=True), dict(halted=None),
    dict(micros=True), dict(micros=0), dict(symbol="SPY"), dict(slip_bps=10000),
    dict(match_ms=BUY.event_ms+5001), dict(received_ms=BUY.match_ms+1),
    dict(decision_ms=BUY.event_ms), dict(side="SELL"), dict(fee_cents=100000),
])
def test_rejections(bad):
    with pytest.raises(ValueError):
        apply_fixture(opening(), "A", replace(BUY, **bad))


def test_public_prices(monkeypatch):
    stamp = BUY.event_ms // 1000
    calls = []

    async def fake_get(self, url, **kwargs):
        symbol = url.split("/")[-1]
        calls.append(symbol)
        if symbol == "META":
            raise httpx.ReadTimeout("offline")
        meta = dict(symbol=symbol, currency="USD", regularMarketTime=stamp - (1000 if symbol == "SPY" else 0),
                    instrumentType="ETF" if symbol == "SPY" else "EQUITY",
                    regularMarketPrice=0 if symbol == "AMD" else 123.45)
        return httpx.Response(200, request=httpx.Request("GET", url),
                              json=dict(chart=dict(result=[dict(meta=meta)])))

    prices = stocks.Prices()
    monkeypatch.setattr(stocks, "now", lambda: BUY.match_ms)
    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)
    monkeypatch.setattr(paper, "prices", prices)
    monkeypatch.setattr(config, "URL", None)
    client = TestClient(app)
    data = client.get("/api/stocks").json()
    assert data["executable"] is False
    rows = {r["symbol"]: r for r in data["rows"]}
    assert len(rows) == 9 and rows["SPY"]["portfolio"] == "D"
    assert rows["SPY"]["status"] == "stale"
    assert rows["META"]["status"] == rows["AMD"]["status"] == "unavailable"
    assert rows["AAPL"]["status"] == "indicative"
    assert client.get("/api/stocks").json() == data and len(calls) == 9
    stamp -= 1
    prices.expires = 0
    assert client.get("/api/stocks").json()["rows"][0]["status"] == "out_of_order"
    assert client.get("/api/paper").status_code == 503
    assert client.post("/api/paper").status_code == 405

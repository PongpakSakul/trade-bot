"""Indicative public prices only. Never construct executable quotes here."""

import asyncio
import math
import time
from datetime import datetime

import httpx

from backend.trading.equities import NY, SYMBOLS, regular


def now():
    return time.time_ns() // 1_000_000


def daily(result, event):
    """Optional Yahoo daily closes. Preserve gaps and reject ambiguous order."""
    try:
        stamps = result["timestamp"]
        closes = result["indicators"]["quote"][0]["close"]
        if not isinstance(stamps, list) or not isinstance(closes, list) or len(stamps) != len(closes):
            return []
        points, previous = [], None
        for stamp, close in zip(stamps, closes):
            if type(stamp) is not int or not 0 < stamp <= event:
                return []
            day = datetime.fromtimestamp(stamp, NY).date()
            if previous and day <= previous:
                return []
            previous = day
            if type(close) not in (float, int) or not math.isfinite(close) or close <= 0:
                close = None
            points.append([stamp * 1000, close])
        return points
    except (KeyError, IndexError, TypeError, ValueError, OverflowError):
        return []


async def fetch(client, symbol):
    try:
        response = await client.get(
            f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}",
            params={"interval": "1d", "range": "3mo"},
            headers={"User-Agent": "Mozilla/5.0"},
        )
        received = now()
        response.raise_for_status()
        chart = response.json()["chart"]
        meta = chart["result"][0]["meta"]
        price, ts = meta["regularMarketPrice"], meta["regularMarketTime"]
        if (chart.get("error") or meta["symbol"] != symbol or meta["currency"] != "USD"
                or meta["instrumentType"] != ("ETF" if symbol == "SPY" else "EQUITY")
                or type(price) not in (int, float) or not math.isfinite(price) or price <= 0
                or type(ts) is not int or not 0 < ts * 1000 <= received):
            raise ValueError("invalid market data")
        return dict(symbol=symbol, price=price, event_ms=ts * 1000, received_ms=received,
                    daily=daily(chart["result"][0], ts))
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError, OverflowError):
        return dict(symbol=symbol, status="unavailable", received_ms=now())


class Prices:
    def __init__(self):
        self.lock = None
        self.latest = {}
        self.batch = []
        self.expires = 0

    async def read(self):
        if self.lock is None:
            self.lock = asyncio.Lock()
        async with self.lock:
            if time.monotonic() >= self.expires:
                async with httpx.AsyncClient(timeout=6) as client:
                    batch = await asyncio.gather(*(
                        fetch(client, s) for symbols in SYMBOLS.values() for s in sorted(symbols)
                    ))
                for row in batch:
                    if "price" not in row:
                        continue
                    symbol = row["symbol"]
                    old = self.latest.get(symbol)
                    if old and row["event_ms"] <= old["event_ms"]:
                        if row["event_ms"] == old["event_ms"] and row["price"] == old["price"]:
                            row.update(old)
                        else:
                            row.pop("price")
                            row.pop("daily")
                            row["status"] = "out_of_order"
                    else:
                        self.latest[symbol] = row.copy()
                self.batch = batch
                self.expires = time.monotonic() + 60
            stamp = now()
            rows = []
            for row in self.batch:
                if "price" in row:
                    age = stamp - row["event_ms"]
                    row = dict(row, status="indicative" if 0 <= age <= 900000 else "stale")
                rows.append(dict(row, portfolio="D" if row["symbol"] == "SPY" else "A"))
            return dict(source="Yahoo Finance chart", currency="USD", may_be_delayed=True,
                        executable=False, regular_session=regular(stamp), as_of_ms=stamp, rows=rows)

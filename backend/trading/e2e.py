"""Offline synthetic integration scenario; this is not a market strategy or order router."""
import hashlib
import json
from dataclasses import asdict

from backend.database import paper
from backend.trading.cycles import Cycle, Quote
from backend.trading.equities import CENT, Fixture, opening
from backend.trading.risk_demo import START_MS

TRIAL = "step4:e2e"


def quote(offset, price, depth=20_000_000):
    t = START_MS + offset
    return Quote(t, t, price, price, depth, depth, 5, 10)


def samples():
    """(time, quotes): entirely fictional prices, in cents."""
    return [(0, {"AAPL": quote(0, 9900), "AMD": quote(0, 9800)}),
            (250, {"AAPL": quote(250, 10000), "AMD": quote(250, 9900)}),
            (500, {"AAPL": quote(500, 10100), "SPY": quote(500, 50000)}),
            (750, {"AAPL": quote(750, 10100), "SPY": quote(750, 50000)}),
            (1000, {"AMD": quote(1000, 10000)}),
            (1250, {"AAPL": quote(1250, 8900)}),
            (1500, {"AAPL": quote(1500, 8500), "SPY": quote(1500, 50100)})]


def cycles(rows):
    """Causal two-observation breakout, with received/market times and book validity checked."""
    history, seen, previous_now = {}, {}, 0
    result = []
    for offset, quotes in rows:
        now = START_MS + offset
        if type(offset) is not int or now <= previous_now:
            raise ValueError("out-of-order sample")
        previous_now = now
        candidates = []
        for symbol in sorted(quotes):
            if symbol == "SPY":
                continue
            q = quotes[symbol]
            if q.observed(now, seen.get(symbol, 0)):
                seen[symbol] = q.event_ms
                if q.executable(now) and q.bid_micros > 0 and q.ask_micros > 0:
                    prior = history.setdefault(symbol, [])
                    if len(prior) >= 2 and q.bid_cents > max(prior[-2:]):
                        candidates.append(symbol)
                    prior.append(q.bid_cents)
        digest = hashlib.sha256(json.dumps(
            {s: asdict(q) for s, q in quotes.items()}, sort_keys=True,
            separators=(",", ":")).encode()).hexdigest()
        result.append(Cycle(f"e2e:{offset}:{digest}", now,
                            {s: v for s, v in quotes.items() if s != "SPY"},
                            candidates[0] if candidates else None))
    return result


def baseline(rows):
    """One delayed SPY buy, full affordable fractional shares, then hold."""
    rows = list(rows)
    cycles(rows)  # Validate ordering even when an early match is found.
    # A newly observed halt or invalid book supersedes all older quotes.
    seen = 0
    decisions = []
    for offset, quotes in rows:
        now = START_MS + offset
        q = quotes.get("SPY")
        if not q or not q.observed(now, seen):
            continue
        seen = q.event_ms
        decisions = [start for start in decisions if now <= start + 30000]
        if not q.executable(now) or q.bid_micros <= 0 or q.ask_micros <= 0:
            continue
        ticks = (q.ask_cents * (10000 + q.slip_bps) + 99) // 100
        qty = (opening()["cash"] - q.fee_cents * CENT) // ticks
        if qty > 0 and q.ask_micros >= qty:
            for start in decisions:
                if q.event_ms >= start + 250:
                    return Fixture("e2e:spy", "SPY", "BUY", qty, decision_ms=start,
                                   match_ms=now, **asdict(q))
        decisions.append(now)
    return None


def run(db, rows=None, trial=TRIAL):
    """Caller owns commit/rollback; DB must be a transactional test database."""
    rows = list(samples() if rows is None else rows)
    paper.initialize(db, trial)
    planned = cycles(rows)
    existing = list(db.execute("SELECT fixture FROM paper_journal WHERE version=%s AND trial=%s AND portfolio=%s ORDER BY seq",
                               (paper.VERSION, trial, "A")))
    if len(existing) > len(planned):
        raise ValueError("shorter replay")
    for (raw,), cycle in zip(existing, planned):
        old, _ = paper._decode_cycle(raw)
        if old != cycle:
            raise ValueError("divergent replay")
    fixture = baseline(rows)
    old_d = list(db.execute("SELECT fixture FROM paper_journal WHERE version=%s AND trial=%s AND portfolio=%s ORDER BY seq",
                            (paper.VERSION, trial, "D")))
    if old_d and (fixture is None or len(old_d) != 1 or json.loads(old_d[0][0]) != asdict(fixture)):
        raise ValueError("divergent baseline")
    for cycle in planned[len(existing):]:
        paper.record_cycle(db, trial, cycle)
    if fixture is not None:
        paper.record(db, trial, "D", fixture)
    states = [json.loads(row[0]) for row in db.execute(
        "SELECT balance FROM paper_journal WHERE version=%s AND trial=%s AND portfolio=%s ORDER BY seq",
        (paper.VERSION, trial, "A"))]
    accounts = paper.restore(db, trial)
    return states, accounts, _comparison(accounts, rows)



def _comparison(accounts, rows):
    """Liquidation NAV and invested fraction; unavailable prices remain unknown."""
    now = START_MS + rows[-1][0] if rows else 0
    seen, spy_quote = 0, None
    for offset, quotes in rows:
        q = quotes.get("SPY")
        timestamp = START_MS + offset
        valid_observation = q is not None and q.observed(timestamp, seen)
        if valid_observation:
            seen = q.event_ms
        spy_quote = q if valid_observation and timestamp == now else None
    a = accounts["A"]
    a_nav = a["limits"]["equity"] if now == a["last_ms"] else None
    a_balance = a["balance"]
    a_exposure = None if a_nav is None else a_nav - a_balance["cash"]
    d = accounts["D"]
    qty = d["positions"].get("SPY", [0, 0])[0]
    current = now == a["last_ms"]
    d_exposure = 0 if current and qty == 0 else None
    if (current and qty and spy_quote and spy_quote.observed(now, 0) and spy_quote.executable(now)
            and spy_quote.bid_micros >= qty):
        d_exposure = qty * spy_quote.ticks - spy_quote.fee_cents * CENT
    d_nav = None if d_exposure is None else d["cash"] + d_exposure
    a_fraction = None if a_nav is None or a_nav <= 0 else a_exposure / a_nav
    d_fraction = None if d_nav is None or d_nav <= 0 else d_exposure / d_nav
    return {"a_nav": a_nav, "d_nav": d_nav, "a_invested_fraction": a_fraction,
            "d_invested_fraction": d_fraction,
            "fraction_difference": None if a_fraction is None or d_fraction is None else a_fraction - d_fraction}

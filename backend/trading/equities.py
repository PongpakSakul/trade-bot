"""Offline fixtures only. Dollar units are 10^-10 (microshares × $0.0001)."""

from dataclasses import dataclass, asdict
from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo

from .ledger import START_CENTS, WATCHLIST

NY = ZoneInfo("America/New_York")
# https://www.nyse.com/markets/hours-calendars including Carter memorial closure.
CLOSED = set("""
20250101 20250109 20250120 20250217 20250418 20250526 20250619 20250704 20250901 20251127 20251225
20260101 20260119 20260216 20260403 20260525 20260619 20260703 20260907 20261126 20261225
20270101 20270118 20270215 20270326 20270531 20270618 20270705 20270906 20271125 20271224
""".split())
EARLY = set("20250703 20251128 20251224 20261127 20261224 20271126".split())
CENT = 10**8
SYMBOLS = {"A": WATCHLIST, "D": frozenset({"SPY"})}


def regular(ms):
    local = datetime.fromtimestamp(ms // 1000, timezone.utc).astimezone(NY)
    day = local.strftime("%Y%m%d")
    return (2025 <= local.year <= 2027 and local.weekday() < 5 and day not in CLOSED
            and time(9, 30) <= local.time() < time(13 if day in EARLY else 16))


@dataclass(frozen=True)
class Fixture:
    order_id: str
    symbol: str
    side: str
    micros: int
    fee_cents: int
    slip_bps: int
    decision_ms: int
    event_ms: int
    received_ms: int
    match_ms: int
    bid_cents: int
    ask_cents: int
    bid_micros: int
    ask_micros: int
    halted: bool


def opening():
    return dict(cash=START_CENTS * CENT, realized=0, fees=0, positions={})


def apply_fixture(account, portfolio, f):
    """Return a new balance. A quote may be consumed only once per symbol."""
    if (not isinstance(f.order_id, str) or not f.order_id.strip()
            or f.symbol not in SYMBOLS.get(portfolio, ()) or f.side not in ("BUY", "SELL")
            or f.halted is not False):
        raise ValueError("invalid or halted fixture")
    for name, value in asdict(f).items():
        if name not in ("order_id", "symbol", "side", "halted"):
            if type(value) is not int or not 0 <= value <= 10**14:
                raise ValueError("invalid amount or timestamp")
    if (not 0 < f.bid_cents <= f.ask_cents or f.slip_bps >= 10000
            or not 0 < f.micros <= (f.ask_micros if f.side == "BUY" else f.bid_micros)):
        raise ValueError("invalid price or insufficient depth")
    if not (f.decision_ms + 250 <= f.event_ms <= f.received_ms <= f.match_ms
            and f.match_ms - f.event_ms <= 5000
            and f.match_ms - f.decision_ms <= 30000
            and regular(f.decision_ms) and regular(f.match_ms)):
        raise ValueError("closed session or invalid quote time")

    positions = account["positions"].copy()
    qty, cost = positions.get(f.symbol, (0, 0))
    cash, realized = account["cash"], account["realized"]
    fee = f.fee_cents * CENT
    # Round against the trade to the next 0.0001 dollar.
    if f.side == "BUY":
        ticks = (f.ask_cents * (10000 + f.slip_bps) + 99) // 100
        paid = ticks * f.micros + fee
        positions[f.symbol] = [qty + f.micros, cost + paid]
        cash -= paid
    else:
        if f.micros > qty:
            raise ValueError("shorting disabled")
        ticks = f.bid_cents * (10000 - f.slip_bps) // 100
        if not ticks:
            raise ValueError("zero execution price")
        proceeds = ticks * f.micros - fee
        basis = cost * f.micros // qty
        if qty == f.micros:
            del positions[f.symbol]
        else:
            positions[f.symbol] = [qty - f.micros, cost - basis]
        cash += proceeds
        realized += proceeds - basis
    if cash < 0:
        raise ValueError("insufficient cash")
    return dict(cash=cash, realized=realized, fees=account["fees"] + fee, positions=positions)


def session_close(ms):
    """Exclusive end of the entry session, in UTC milliseconds."""
    if not regular(ms):
        raise ValueError("outside regular hours")
    local = datetime.fromtimestamp(ms // 1000, timezone.utc).astimezone(NY)
    hour = 13 if local.strftime("%Y%m%d") in EARLY else 16
    return int(local.replace(hour=hour, minute=0, second=0).timestamp()) * 1000

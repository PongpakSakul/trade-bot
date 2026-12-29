"""Paper v2.0. Integer USD ledger units, milliseconds UTC. No external policy inputs."""

from __future__ import annotations

from dataclasses import dataclass

from .equities import CENT, opening, session_close

VERSION = "v2.0"
HOUR = 3_600_000
DAY = 24 * HOUR
START = opening()["cash"]


@dataclass
class Limits:
    peak: int = START
    day_start: int | None = START
    day: int = -1
    equity: int | None = START
    daily_stop: bool = False
    locked: bool = False
    losses: int = 0
    resume_ms: int = 0

    def observe(self, now, equity):
        # Carry the last observation across UTC midnight. Unknown stays unknown.
        if self.day != now // DAY:
            self.day, self.day_start = now // DAY, self.equity
            self.daily_stop = False
        self.equity = equity
        if equity is not None:
            self.peak = max(self.peak, equity)
            self.daily_stop |= self.day_start is None or equity * 100 <= self.day_start * 95
            self.locked |= equity * 100 <= self.peak * 85

    def closed(self, now, net):
        self.losses = self.losses + 1 if net < 0 else 0
        if self.losses >= 3:
            self.resume_ms = now + HOUR
            self.losses = 0

    def block(self, now):
        if self.equity is None or self.day_start is None:
            return "valuation unavailable"
        if self.locked:
            return "drawdown"
        if self.daily_stop:
            return "daily loss"
        if now < self.resume_ms:
            return "loss streak"
        return None


def deadline(portfolio, entered):
    if portfolio == "A":
        # Reserve one quote age window for the delayed exit before the close.
        return min(entered + 4 * HOUR, session_close(entered) - 5000)
    if portfolio in ("B", "C"):
        return entered + 4 * HOUR
    raise ValueError("benchmark has no active policy")


def trigger(now, due, entry_ticks, bid_ticks):
    if now >= due:
        return "time"
    if bid_ticks is not None:
        if bid_ticks * 100 <= entry_ticks * 90:
            return "stop"
        if bid_ticks * 100 >= entry_ticks * 125:
            return "profit"
    return None


def capacity(equity, cash, exposure, count, ask, bid, depth, fee_cents, slip_bps):
    """Maximum microshares. Charge symmetric costs and spread even at the stop."""
    values = equity, cash, exposure, count, ask, bid, depth, fee_cents, slip_bps
    if (any(type(x) is not int or x < 0 for x in values)
            or not 0 < bid <= ask or slip_bps >= 10000 or count >= 3):
        return 0
    fee = fee_cents * CENT
    entry = (ask * (10000 + slip_bps) + 99) // 100
    stop = bid * 90 * (10000 - slip_bps) // 10000
    if not stop:
        return 0
    # Post-fill equity = equity - both fees - quantity * roundtrip spread.
    spread = entry - bid * (10000 - slip_bps) // 100
    net = equity - 2 * fee
    return max(0, min(depth, (cash - fee) // entry,
                      (net - 10 * fee) // (10 * entry + spread),
                      (3 * net - 10 * (exposure + fee)) // (10 * entry + 3 * spread),
                      (equity // 100 - 2 * fee) // (entry - stop)))

"""Deterministic A paper cycles. Replay from an empty Book inside the journal lock."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

from .equities import CENT, Fixture, apply_fixture, opening, regular
from .ledger import WATCHLIST
from .risk import VERSION, Limits, capacity, deadline, trigger

EXIT_RETRY_MS = 24000
EXIT_RETRY_POLICY = "scheduled_24s"
LEGACY_EXIT_POLICY = "legacy"


@dataclass(frozen=True)
class Quote:
    event_ms: int
    received_ms: int
    bid_cents: int
    ask_cents: int
    bid_micros: int
    ask_micros: int
    fee_cents: int
    slip_bps: int
    halted: bool = False

    def observed(self, now, last):
        return (type(self.event_ms) is int and type(self.received_ms) is int
                and last < self.event_ms <= self.received_ms <= now)

    def executable(self, now):
        return (all(type(x) is int and 0 <= x <= 10**14
                    for k, x in asdict(self).items() if k != "halted")
                and now <= self.event_ms + 5000
                and regular(self.event_ms) and regular(now)
                and 0 < self.bid_cents <= self.ask_cents and self.slip_bps < 10000
                and self.halted is False and self.ticks > 0)

    @property
    def ticks(self):
        return self.bid_cents * (10000 - self.slip_bps) // 100


@dataclass(frozen=True)
class Cycle:
    order_id: str
    now: int
    quotes: dict[str, Quote]
    signal: str | None = None
    review: str | None = None

    @classmethod
    def decode(cls, raw):
        return cls(**dict(raw, quotes={k: Quote(**q) for k, q in raw["quotes"].items()}))


@dataclass
class Book:
    version: str = VERSION
    balance: dict = field(default_factory=opening)
    limits: Limits = field(default_factory=Limits)
    last_ms: int = 0
    seen: dict = field(default_factory=dict)
    entries: dict = field(default_factory=dict)
    exits: dict = field(default_factory=dict)
    pending: list | None = None
    events: list = field(default_factory=list)

    def _mark(self, now, quotes):
        exposure = 0
        for symbol, (qty, _) in self.balance["positions"].items():
            q = quotes.get(symbol)
            if not q or q.bid_micros < qty:
                self.limits.observe(now, None)
                self.events.append(["VERIFY", "valuation unavailable", symbol])
                return None
            exposure += q.ticks * qty
        fees = sum(quotes[s].fee_cents * CENT for s in self.entries)
        self.limits.observe(now, self.balance["cash"] + exposure - fees)
        return exposure

    def _sell(self, cycle, quotes, *, exit_policy=EXIT_RETRY_POLICY):
        now = cycle.now
        legacy = exit_policy == LEGACY_EXIT_POLICY
        for symbol, (entry, due) in list(self.entries.items()):
            q = quotes.get(symbol)
            reason = trigger(now, due, entry, q.bid_cents * 100 if q else None)
            if reason and symbol not in self.exits:
                self.exits[symbol] = [reason, now]
            if symbol not in self.exits:
                continue
            reason, start = self.exits[symbol]
            if legacy:
                if now > start + 30000 or not regular(start):
                    self.exits[symbol][1] = start = now
                attempt = start
            else:
                attempt = start + max(0, (now - 5250 - start) // EXIT_RETRY_MS) * EXIT_RETRY_MS
            qty = self.balance["positions"][symbol][0]
            if (not regular(attempt) or now > attempt + 30000
                    or not q or q.bid_micros < qty or q.event_ms < attempt + 250
                    or self.balance["cash"] + q.ticks * qty < q.fee_cents * CENT):
                status = "exit overdue" if not legacy and now > start + 30000 else "exit pending"
                self.events.append(["VERIFY", status, symbol, reason])
                continue
            fill = Fixture(f"{cycle.order_id}:sell:{symbol}", symbol, "SELL", qty,
                           decision_ms=attempt, match_ms=now, **asdict(q))
            old = self.balance["realized"]
            self.balance = apply_fixture(self.balance, "A", fill)
            self.limits.closed(now, self.balance["realized"] - old)
            del self.entries[symbol], self.exits[symbol]
            self.events.append(["SELL", reason, asdict(fill)])

    def _size(self, symbol, now, quotes, exposure):
        q = quotes.get(symbol)
        block = self.limits.block(now)
        if not q or exposure is None or self.limits.day_start is None:
            self.events.append(["VERIFY", block or "missing quote", symbol])
            return 0
        if block or self.exits or symbol in self.entries or now >= deadline("A", now):
            self.events.append(["REJECT", block or "position or session limit", symbol])
            return 0
        entry = (q.ask_cents * (10000 + q.slip_bps) + 99) // 100
        if trigger(now, deadline("A", now), entry, q.bid_cents * 100):
            self.events.append(["REJECT", "already at stop", symbol])
            return 0
        qty = capacity(self.limits.equity, self.balance["cash"], exposure, len(self.entries),
                       q.ask_cents, q.bid_cents, min(q.ask_micros, q.bid_micros),
                       q.fee_cents, q.slip_bps)
        if not qty:
            self.events.append(["REJECT", "capacity", symbol])
        return qty

    def advance(self, cycle, *, exit_policy=EXIT_RETRY_POLICY):
        now = cycle.now
        if (type(exit_policy) is not str
                or exit_policy not in (EXIT_RETRY_POLICY, LEGACY_EXIT_POLICY)
                or type(now) is not int or not self.last_ms < now <= 10**14
                or not isinstance(cycle.order_id, str) or not cycle.order_id.strip()
                or not cycle.quotes.keys() <= WATCHLIST
                or cycle.signal is not None and cycle.signal not in WATCHLIST):
            raise ValueError("invalid cycle")
        self.last_ms, self.events = now, []
        quotes = {}
        for symbol, quote in cycle.quotes.items():
            if quote.observed(now, self.seen.get(symbol, 0)):
                # Even a halt or invalid book supersedes earlier market data.
                self.seen[symbol] = quote.event_ms
                if quote.executable(now):
                    quotes[symbol] = quote
        exposure = self._mark(now, quotes)
        self._sell(cycle, quotes, exit_policy=exit_policy)
        if any(e[0] == "SELL" for e in self.events):
            exposure = self._mark(now, quotes)
        if cycle.review is not None:
            if (not isinstance(cycle.review, str) or not cycle.review.strip()
                    or not self.limits.locked or self.limits.equity is None
                    or cycle.signal or self.pending):
                raise ValueError("expected separate documented review of a valued locked account")
            self.limits.locked = False
            self.limits.peak = self.limits.equity
            self.events.append(["REVIEW", cycle.review])
            return
        if self.pending:
            symbol, start, cap = self.pending
            self.pending = None
            q = quotes.get(symbol)
            if not q or q.event_ms < start + 250 or now > start + 30000:
                self.events.append(["VERIFY", "no delayed quote", symbol])
            elif qty := min(cap, self._size(symbol, now, quotes, exposure)):
                fill = Fixture(f"{cycle.order_id}:buy:{symbol}", symbol, "BUY", qty, decision_ms=start,
                               match_ms=now, **asdict(q))
                self.balance = apply_fixture(self.balance, "A", fill)
                cost = self.balance["positions"][symbol][1]
                self.entries[symbol] = [(cost - q.fee_cents * CENT) // qty, deadline("A", now)]
                self.events.append(["BUY", asdict(fill)])
                exposure = self._mark(now, quotes)
        if cycle.signal:
            qty = self._size(cycle.signal, now, quotes, exposure)
            if qty:
                self.pending = [cycle.signal, now, qty]
                self.events.append(["PASS", *self.pending])

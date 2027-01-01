"""Deterministic, offline B spot replay. Amounts are 10^-10 USD; quantities are microcoins."""
from dataclasses import dataclass
from .risk import Limits, deadline, trigger

USD = 10**10
LOT = 1  # one microcoin
MIN_NOTIONAL = 5 * USD
MAX_AGE = 5000


def up(n, d):
    return (n + d - 1) // d


@dataclass(frozen=True)
class Quote:
    symbol: str
    currency: str
    event_ms: int
    received_ms: int
    bid_cents: int
    ask_cents: int
    bid_qty: int
    ask_qty: int
    fx_ppm: int  # USD per quote currency, explicit even for USD
    fx_event_ms: int
    fx_received_ms: int
    halted: bool = False

    def validate(self, now):
        if self.symbol not in ('BTC', 'ETH', 'SOL') or self.currency not in ('USD', 'USDT'):
            raise ValueError('unsupported market')
        nums = (now, self.event_ms, self.received_ms, self.bid_cents, self.ask_cents,
                self.bid_qty, self.ask_qty, self.fx_ppm, self.fx_event_ms, self.fx_received_ms)
        if any(type(x) is not int or x < 0 for x in nums) or type(self.halted) is not bool:
            raise ValueError('invalid quote')
        if not (0 < self.bid_cents <= self.ask_cents and self.fx_ppm > 0):
            raise ValueError('invalid price')
        if self.currency == 'USD' and self.fx_ppm != 1_000_000:
            raise ValueError('invalid USD conversion')
        if not (self.event_ms <= self.received_ms <= now and self.fx_event_ms <= self.fx_received_ms <= now
                and now - self.event_ms <= MAX_AGE and now - self.fx_event_ms <= MAX_AGE):
            raise ValueError('stale or future quote')

    def value(self, qty, buy, slip):
        # cents * microcoins converted to 10^-10 USD, round adversely once.
        price = self.ask_cents if buy else self.bid_cents
        num = price * qty * 100 * self.fx_ppm * (10000 + slip if buy else 10000 - slip)
        den = 1_000_000 * 10000
        return up(num, den) if buy else num // den


class Replay:
    """Caller supplies ordered quote snapshots and clock; no network or persistence."""
    def __init__(self, fee_bps=10, slip_bps=10):
        if any(type(x) is not int or not 0 <= x < 10000 for x in (fee_bps, slip_bps)):
            raise ValueError('invalid costs')
        self.fee_bps, self.slip_bps = fee_bps, slip_bps
        self.cash, self.fees, self.realized = 1000 * USD, 0, 0
        self.positions, self.quotes, self.pending, self.ids = {}, {}, {}, {}
        self.fills, self.exits, self.pairs, self.fx, self.last = {}, {}, {}, {}, {}
        self.limits = Limits()
        self.now = -1

    def advance(self, now):
        if type(now) is not int or now < 0 or now < self.now:
            raise ValueError('out of order clock')
        self.now = now
        for oid, (_, _, sent) in list(self.pending.items()):
            if now > sent + 30000:
                del self.pending[oid]
        self.limits.observe(now, self.nav())
        self._monitor()

    def quote(self, q, now):
        self.advance(now)
        if not isinstance(q, Quote):
            self.quotes.clear()
            self.limits.observe(now, self.nav())
            raise ValueError('invalid quote')
        if type(q.symbol) is not str or type(q.currency) is not str:
            self.quotes.clear()
            self.limits.observe(now, self.nav())
            raise ValueError('invalid market')
        old = self.last.get(q.symbol)
        try:
            q.validate(now)
            if old and (q.event_ms <= old.event_ms or q.received_ms < old.received_ms):
                raise ValueError('duplicate or out of order quote')
            if q.symbol in self.pairs and self.pairs[q.symbol] != q.currency:
                raise ValueError('currency conflict')
            fx = self.fx.get(q.currency)
            if fx and (q.fx_event_ms < fx[0] or q.fx_received_ms < fx[1] or
                       (q.fx_event_ms == fx[0] and q.fx_ppm != fx[2])):
                raise ValueError('FX conflict')
        except (ValueError, TypeError):
            if (type(q.event_ms) is int and type(q.received_ms) is int and
                    0 <= q.event_ms <= q.received_ms <= now and
                    (old is None or (q.event_ms > old.event_ms and q.received_ms >= old.received_ms))):
                self.last[q.symbol] = q
            self.quotes.pop(q.symbol, None)
            for symbol, cached in list(self.quotes.items()):
                if cached.currency == q.currency:
                    del self.quotes[symbol]
            self.limits.observe(now, self.nav())
            raise
        if fx and q.fx_ppm != fx[2]:
            for symbol, cached in list(self.quotes.items()):
                if cached.currency == q.currency:
                    del self.quotes[symbol]
        self.pairs[q.symbol] = q.currency
        self.fx[q.currency] = (q.fx_event_ms, q.fx_received_ms, q.fx_ppm)
        self.quotes[q.symbol] = q
        self.last[q.symbol] = q
        self.limits.observe(now, self.nav())
        self._monitor()

    def fee(self, amount):
        return up(amount * self.fee_bps, 10000)

    def liquidation(self, q, qty):
        gross = q.value(qty, False, self.slip_bps)
        return gross - self.fee(gross)

    def nav(self):
        total = self.cash
        for symbol, p in self.positions.items():
            q = self.quotes.get(symbol)
            try:
                if q is None or q.halted or q.bid_qty < p['qty'] or q.value(p['qty'], False, 0) < MIN_NOTIONAL:
                    return None
                q.validate(self.now)
            except ValueError:
                return None
            total += self.liquidation(q, p['qty'])
        return total

    def submit(self, order_id, symbol, qty, now):
        if type(order_id) is not str or not order_id.strip() or type(symbol) is not str or type(qty) is not int or type(now) is not int:
            raise ValueError('invalid order')
        data = (symbol, qty, now)
        if order_id in self.exits:
            raise ValueError('order conflict')
        if order_id in self.ids:
            if self.ids[order_id] != data:
                raise ValueError('order conflict')
            return
        self.advance(now)
        if not isinstance(order_id, str) or not order_id.strip() or symbol not in ('BTC', 'ETH', 'SOL'):
            raise ValueError('invalid order')
        if type(qty) is not int or qty < LOT or qty % LOT:
            raise ValueError('invalid lot')
        if self.limits.block(now) or symbol in self.positions or self.pending or any(p['exit_at'] is not None for p in self.positions.values()):
            raise ValueError('entry blocked')
        q = self.quotes.get(symbol)
        if q is None:
            raise ValueError('missing quote')
        q.validate(now)
        if q.halted or qty > q.ask_qty or qty > q.bid_qty or q.value(qty, True, 0) < MIN_NOTIONAL or q.value(qty, False, 0) < MIN_NOTIONAL:
            raise ValueError('unavailable market')
        self._check_entry(q, qty)
        self.ids[order_id] = data
        self.pending[order_id] = (symbol, qty, now)

    def _check_entry(self, q, qty):
        if trigger(self.now, self.now + 1, q.ask_cents * (10000 + self.slip_bps) * q.fx_ppm,
                   q.bid_cents * 10000 * q.fx_ppm):
            raise ValueError('already at stop')
        if q.value(qty, False, 0) * 90 // 100 < MIN_NOTIONAL:
            raise ValueError('stop below minimum notional')
        nav = self.nav()
        if nav is None or self.limits.block(self.now) or any(p['exit_at'] is not None for p in self.positions.values()):
            raise ValueError('valuation unavailable or paused')
        gross = q.value(qty, True, self.slip_bps)
        cost = gross + self.fee(gross)
        liquidation = self.liquidation(q, qty)
        # Stop based on entry execution price, with conservative spread and exit costs.
        stop = q.value(qty, False, self.slip_bps) * 90 // 100
        stop -= self.fee(stop)
        post = nav - cost + liquidation
        exposure = sum(self.liquidation(self.quotes[s], p['qty']) for s, p in self.positions.items())
        if (cost > self.cash or len(self.positions) >= 3 or post <= 0 or
                cost - stop > nav // 100 or cost * 10 > post or
                (exposure + cost) * 10 > post * 3):
            raise ValueError('risk limit')

    def fill(self, order_id, q, now):
        if type(order_id) is not str or not order_id or type(q) is not Quote or type(now) is not int or type(q.event_ms) is not int:
            raise ValueError('invalid fill')
        if order_id in self.fills:
            q.validate(now)
            if self.fills[order_id] != (q, now):
                raise ValueError('fill conflict')
            return
        self.advance(now)
        if order_id not in self.pending:
            raise ValueError('unknown or expired order')
        symbol, qty, submitted = self.pending[order_id]
        if not submitted + 250 <= now <= submitted + 30000 or q.symbol != symbol or q.event_ms < submitted + 250:
            if q.symbol == symbol:
                self.quote(q, now)
            raise ValueError('invalid fill timing')
        self.quote(q, now)
        if q.halted or qty > q.ask_qty or qty > q.bid_qty or q.value(qty, True, 0) < MIN_NOTIONAL or q.value(qty, False, 0) < MIN_NOTIONAL:
            raise ValueError('unavailable market')
        self._check_entry(q, qty)
        gross = q.value(qty, True, self.slip_bps)
        fee = self.fee(gross)
        cost = gross + fee
        self.cash -= cost
        self.fees += fee
        self.positions[symbol] = dict(qty=qty, basis=cost, entry=q.ask_cents * (10000 + self.slip_bps) * q.fx_ppm,
                                      due=deadline('B', now), exit_at=None)
        del self.pending[order_id]
        self.fills[order_id] = (q, now)
        self.limits.observe(now, self.nav())

    def monitor(self, now):
        self.advance(now)

    def _monitor(self):
        now = self.now
        for symbol, p in self.positions.items():
            q = self.quotes.get(symbol)
            bid = None
            try:
                if q is not None and not q.halted:
                    q.validate(now)
                    bid = q.bid_cents * 10000 * q.fx_ppm
            except ValueError:
                pass
            if p['exit_at'] is None and trigger(now, p['due'], p['entry'], bid):
                p['exit_at'] = now
            elif p['exit_at'] is not None and now > p['exit_at'] + 30000:
                p['exit_at'] = now

    def exit(self, order_id, symbol, q, now):
        if type(order_id) is not str or not order_id.strip() or type(symbol) is not str or type(q) is not Quote or type(now) is not int or type(q.event_ms) is not int:
            raise ValueError('invalid exit')
        if order_id in self.ids:
            raise ValueError('order conflict')
        if order_id in self.exits:
            q.validate(now)
            if self.exits[order_id] != (symbol, q, now):
                raise ValueError('exit conflict')
            return
        self.monitor(now)
        p = self.positions.get(symbol)
        if p is None or p['exit_at'] is None:
            raise ValueError('no exit due')
        if now < p['exit_at'] + 250 or q.symbol != symbol or q.event_ms < p['exit_at'] + 250:
            raise ValueError('invalid exit timing')
        self.quote(q, now)
        if q.halted or q.bid_qty < p['qty'] or q.value(p['qty'], False, 0) < MIN_NOTIONAL:
            raise ValueError('exit unavailable')
        gross = q.value(p['qty'], False, self.slip_bps)
        fee = self.fee(gross)
        net = gross - fee
        pnl = net - p['basis']
        self.cash += net
        self.fees += fee
        self.realized += pnl
        del self.positions[symbol]
        self.exits[order_id] = (symbol, q, now)
        self.limits.closed(now, pnl)
        self.limits.observe(now, self.nav())

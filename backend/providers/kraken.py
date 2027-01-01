"""Public Kraken market data and conservative, read-only order preflight.

No orders are placed. Amounts and prices are Decimal; quantities are microcoins.
"""
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, localcontext
from email.utils import parsedate_to_datetime
import time
import json
import asyncio
from functools import wraps
import re

import httpx

URL = 'https://api.kraken.com/0/public/'
PAIRS = {f'{base}/{quote}': f'{"XBT" if base == "BTC" else base}{quote}'
         for base in ('BTC', 'ETH', 'SOL') for quote in ('USD', 'USDT')}
PAIRS['USDT/USD'] = 'USDTUSD'
MAX_AGE = 5000


class MarketDataError(ValueError):
    """Unusable market data or unavailable exchange."""


def number(value):
    if not isinstance(value, str) or len(value) > 40 or not re.fullmatch(r'[0-9]{1,20}(?:\.[0-9]{1,18})?', value):
        raise MarketDataError('invalid decimal')
    try:
        x = Decimal(value)
    except InvalidOperation as exc:
        raise MarketDataError('invalid decimal') from exc
    if not x.is_finite() or x <= 0 or x.adjusted() > 30 or x.adjusted() < -30:
        raise MarketDataError('invalid decimal')
    return x


def fresh(event, received, now):
    if any(type(x) is not int or x < 0 for x in (event, received, now)) or not (
        event <= received <= now and now - event <= MAX_AGE and now - received <= MAX_AGE
    ):
        raise MarketDataError('stale or future data')


@dataclass(frozen=True)
class Rules:
    pair: str
    tick: Decimal
    lot_decimals: int
    ordermin: Decimal
    costmin: Decimal
    received_ms: int


@dataclass(frozen=True)
class Book:
    pair: str
    bids: tuple
    asks: tuple
    event_ms: int
    received_ms: int

    @property
    def spread(self):
        return self.asks[0][0] - self.bids[0][0]


def walk(levels, qty):
    remaining, total = qty, Decimal(0)
    timestamps = []
    for price, size, _ in levels:
        take = min(remaining, size)
        total += take * price
        timestamps.append(_ * 1000)
        remaining -= take
        if not remaining:
            return total, total / qty, min(timestamps)
    raise MarketDataError('insufficient depth')


def serialized(fn):
    @wraps(fn)
    async def guarded(self, *args, **kwargs):
        async with self._lock:
            return await fn(self, *args, **kwargs)
    return guarded


class Kraken:
    def __init__(self, client, clock_ms=None):
        self.client = client
        self._lock = asyncio.Lock()
        self.clock_ms = clock_ms or (lambda: time.time_ns() // 1_000_000)
        self.cooldown_until = 0
        self.last = {}
        self.watermarks = {}
        self.signatures = {}
        self.current_rules = {}
        self.current_books = {}
        self.last_clock = -1

    def now(self):
        now = self.clock_ms()
        if type(now) is not int or now < self.last_clock or now < 0:
            raise MarketDataError('clock regression')
        self.last_clock = now
        return now

    async def _get(self, endpoint, params):
        now = self.now()
        if now < self.cooldown_until:
            raise MarketDataError('rate limit cooldown')
        try:
            response = await self.client.get(URL + endpoint, params=params, follow_redirects=False, timeout=10.0)
            received = self.now()
            if response.status_code == 429:
                retry = response.headers.get('Retry-After', '60')
                try:
                    seconds = int(retry)
                    if seconds < 0:
                        raise ValueError
                except ValueError:
                    try:
                        seconds = max(0, int(parsedate_to_datetime(retry).timestamp() - received / 1000) + 1)
                    except (ValueError, TypeError, OverflowError):
                        seconds = 60
                self.cooldown_until = received + max(1, min(seconds, 86400)) * 1000
                raise MarketDataError('rate limited')
            response.raise_for_status()
            def unique(pairs):
                result = {}
                for key, value in pairs:
                    if key in result:
                        raise MarketDataError('duplicate JSON key')
                    result[key] = value
                return result
            payload = json.loads(response.text, object_pairs_hook=unique)
            if not isinstance(payload, dict) or not isinstance(payload.get('error'), list) or payload['error'] or not isinstance(payload.get('result'), dict):
                if isinstance(payload, dict) and any(('rate limit' in str(e).lower() or 'throttled' in str(e).lower()) for e in payload.get('error', []) if isinstance(e, str)):
                    self.cooldown_until = received + 60000
                raise MarketDataError('Kraken error or malformed response')
            return payload['result'], received
        except (httpx.HTTPError, ValueError, TypeError) as exc:
            self.current_rules.clear()
            self.current_books.clear()
            if isinstance(exc, MarketDataError):
                raise
            raise MarketDataError('market data unavailable') from exc

    @serialized
    async def rules(self, pair):
        if pair not in PAIRS:
            raise MarketDataError('unsupported pair')
        self.current_rules.pop(pair, None)
        result, received = await self._get('AssetPairs', {'pair': PAIRS[pair], 'assetVersion': '1'})
        if set(result) != {pair} or not isinstance(result[pair], dict):
            raise MarketDataError('unexpected pair')
        data = result[pair]
        decimals = data.get('lot_decimals')
        if (data.get('base') != pair.split('/')[0] or data.get('quote') != pair.split('/')[1]
                or data.get('status') != 'online' or type(decimals) is not int or not 0 <= decimals <= 18
                or type(data.get('lot_multiplier')) is not int or data['lot_multiplier'] != 1):
            raise MarketDataError('invalid or offline rules')
        result = Rules(pair, number(data.get('tick_size')), decimals,
                       number(data.get('ordermin')), number(data.get('costmin')), received)
        self.current_rules[pair] = result
        return result

    @serialized
    async def book(self, pair, count=10):
        if pair not in PAIRS or type(count) is not int or not 1 <= count <= 500:
            raise MarketDataError('invalid pair or depth')
        self.current_books.pop(pair, None)
        result, received = await self._get('Depth', {'pair': PAIRS[pair], 'count': count, 'assetVersion': '1'})
        if set(result) != {pair} or not isinstance(result[pair], dict):
            raise MarketDataError('unexpected pair')
        raw = result[pair]
        sides = []
        for name in ('bids', 'asks'):
            rows = raw.get(name)
            if not isinstance(rows, list) or not rows or len(rows) > count:
                raise MarketDataError('invalid depth')
            side = []
            for row in rows:
                if not isinstance(row, list) or len(row) != 3 or type(row[2]) is not int or row[2] < 0:
                    raise MarketDataError('invalid level')
                side.append((number(row[0]), number(row[1]), row[2]))
            prices = [x[0] for x in side]
            if len(set(prices)) != len(prices) or prices != sorted(prices, reverse=name == 'bids'):
                raise MarketDataError('unsorted or duplicate levels')
            sides.append(tuple(side))
        bids, asks = sides
        if bids[0][0] >= asks[0][0]:
            raise MarketDataError('crossed book')
        event = min(bids[0][2], asks[0][2]) * 1000
        # Check every timestamp for future levels, not just the oldest.
        if any(level[2] * 1000 > received for side in sides for level in side):
            raise MarketDataError('future level')
        fresh(event, received, received)
        previous = self.last.get(pair)
        signature = (bids, asks)
        tops = (bids[0][2], asks[0][2])
        if previous and (event < previous[0] or received < previous[1] or signature == previous[2]
                         or any(a < b for a, b in zip(tops, previous[3]))):
            raise MarketDataError('duplicate or regressing book')
        watermark = {key: stamp for key, stamp in self.watermarks.get(pair, {}).items()
                     if received - stamp * 1000 <= MAX_AGE}
        for name, levels in (('bid', bids), ('ask', asks)):
            for price, _, timestamp in levels:
                if timestamp < watermark.get((name, price), 0):
                    raise MarketDataError('regressing level')
        history = [(stamp, sig) for stamp, sig in self.signatures.get(pair, [])
                   if received - stamp <= MAX_AGE]
        if any(sig == signature for _, sig in history):
            raise MarketDataError('replayed book')
        updated = dict(watermark)
        for name, levels in (('bid', bids), ('ask', asks)):
            for price, _, timestamp in levels:
                if received - timestamp * 1000 <= MAX_AGE:
                    updated[(name, price)] = timestamp
        self.watermarks[pair] = updated
        self.signatures[pair] = history + [(received, signature)]
        self.last[pair] = (event, received, signature, tops)
        result = Book(pair, bids, asks, event, received)
        self.current_books[pair] = result
        return result

    def preflight(self, rules, book, qty_microcoins, side, *, fx=None, max_spread=None, max_usd=None, depeg_threshold=Decimal('0.01')):
        now = self.now()
        if not isinstance(rules, Rules) or not isinstance(book, Book) or rules.pair != book.pair or book.pair == 'USDT/USD':
            raise MarketDataError('invalid inputs')
        if self.current_rules.get(book.pair) is not rules or self.current_books.get(book.pair) is not book:
            raise MarketDataError('superseded or invalidated data')
        if now < self.cooldown_until:
            raise MarketDataError('rate limit cooldown')
        if book.pair.endswith('/USD') and fx is not None:
            raise MarketDataError('unexpected FX')
        fresh(book.event_ms, book.received_ms, now)
        if not (0 <= rules.received_ms <= now and now - rules.received_ms <= MAX_AGE):
            raise MarketDataError('stale rules')
        if type(qty_microcoins) is not int or qty_microcoins <= 0 or qty_microcoins > 10**18 or side not in ('buy', 'sell'):
            raise MarketDataError('invalid order')
        with localcontext() as ctx:
            ctx.prec = 100
            qty = Decimal(qty_microcoins) / 1_000_000
            if qty < rules.ordermin or qty % (Decimal(10) ** -rules.lot_decimals):
                raise MarketDataError('invalid quantity')
            if any(price % rules.tick for levels in (book.bids, book.asks) for price, _, _ in levels):
                raise MarketDataError('price off tick')
            if max_spread is not None and (not isinstance(max_spread, Decimal) or not max_spread.is_finite() or max_spread < 0 or book.spread > max_spread):
                raise MarketDataError('spread limit')
            total, vwap, used_event = walk(book.asks if side == 'buy' else book.bids, qty)
            fresh(used_event, book.received_ms, now)
            if total < rules.costmin:
                raise MarketDataError('below minimum cost')
            usd, alert, rate = total, False, None
            if book.pair.endswith('/USDT'):
                if not isinstance(fx, Book) or fx.pair != 'USDT/USD':
                    raise MarketDataError('missing FX')
                if self.current_books.get('USDT/USD') is not fx:
                    raise MarketDataError('superseded or invalidated FX')
                fresh(fx.event_ms, fx.received_ms, now)
                if not isinstance(depeg_threshold, Decimal) or not depeg_threshold.is_finite() or depeg_threshold < 0:
                    raise MarketDataError('invalid depeg threshold')
                # Buying USDT costs the ask; selling USDT receives the bid.
                usd, rate, fx_used_event = walk(fx.asks if side == 'buy' else fx.bids, total)
                fresh(fx_used_event, fx.received_ms, now)
                alert = abs(rate - 1) > depeg_threshold
            if max_usd is not None and (not isinstance(max_usd, Decimal) or not max_usd.is_finite() or max_usd <= 0 or usd > max_usd):
                raise MarketDataError('USD limit')
            return {'pair': book.pair, 'side': side, 'rules_received_ms': rules.received_ms,
                    'fx_rate': rate, 'quantity': qty, 'quote_total': total, 'vwap': vwap, 'spread': book.spread,
                    'usd_total': usd, 'depeg_alert': alert, 'event_ms': min(book.event_ms, used_event),
                    'received_ms': book.received_ms, 'fx_event_ms': min(fx.event_ms, fx_used_event) if fx else None,
                    'fx_received_ms': fx.received_ms if fx else None}

"""Explicit, transactional, public-market-only spot replay integration."""
import json
from dataclasses import asdict
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, localcontext

from backend.database import spot
from backend.providers.kraken import MarketDataError
from backend.trading.spot import Quote


def _event(kind, **args):
    return {'kind': kind, 'args': args}




async def cycle(db, market, trial, cycle_id, pair, action, *, qty=None, order_id=None):
    """Run one manual cycle. Caller owns transaction, commit and rollback.

    A unique cycle ID makes retries return the recorded outcome without network access.
    No exchange order is ever placed.
    """
    spot._transaction(db)
    spot._trial(trial)
    if (type(cycle_id) is not str or not cycle_id.strip() or pair not in
            {f'{s}/{c}' for s in ('BTC', 'ETH', 'SOL') for c in ('USD', 'USDT')} or
            action not in ('quote', 'submit', 'fill', 'exit', 'monitor')):
        raise ValueError('invalid cycle')
    if ((action in ('fill', 'exit', 'monitor') and qty is not None) or
            (action in ('quote', 'monitor') and order_id is not None)):
        raise ValueError('unexpected arguments')
    if action in ('submit', 'fill', 'exit') and (type(order_id) is not str or not order_id.strip()):
        raise ValueError('invalid order ID')
    if action in ('quote', 'submit') and (type(qty) is not int or qty <= 0):
        raise ValueError('invalid quantity')
    request = json.dumps([pair, action, qty, order_id], separators=(',', ':'))
    db.execute('''CREATE TABLE IF NOT EXISTS spot_cycles (trial TEXT NOT NULL, cycle_id TEXT NOT NULL, request TEXT NOT NULL, result TEXT NOT NULL, PRIMARY KEY(trial, cycle_id))''')
    db.execute('''CREATE TABLE IF NOT EXISTS spot_pairs (trial TEXT NOT NULL, symbol TEXT NOT NULL, pair TEXT NOT NULL, PRIMARY KEY(trial, symbol))''')
    spot.initialize(db, trial)
    spot._verify_metadata(db, trial)
    old = db.execute('SELECT request, result FROM spot_cycles WHERE trial=%s AND cycle_id=%s', (trial, cycle_id)).fetchone()
    if old:
        if old[0] != request:
            raise ValueError('cycle conflict')
        return spot._load(old[1])
    symbol = pair.split('/')[0]
    bound = db.execute('SELECT pair FROM spot_pairs WHERE trial=%s AND symbol=%s', (trial, symbol)).fetchone()
    if bound and bound[0] != pair:
        raise ValueError('pair conflict')
    state = spot.restore(db, trial)
    if action == 'quote' and symbol in state['positions'] and qty != state['positions'][symbol]['qty']:
        raise ValueError('position quantity mismatch')
    if action == 'fill':
        pending = state['pending'].get(order_id)
        if not pending or pending[0] != symbol:
            raise ValueError('unknown pending order')
        qty = pending[1]
    if action == 'exit':
        position = state['positions'].get(symbol)
        if not position:
            raise ValueError('unknown position')
        qty = position['qty']
    db.execute('INSERT INTO spot_pairs VALUES (%s,%s,%s) ON CONFLICT DO NOTHING', (trial, symbol, pair))
    outcomes, event_ids = [], []
    prefix = spot._prefix(trial, cycle_id, request)
    def record(suffix, event):
        nonlocal state
        event_id = prefix + suffix
        state, outcome = spot.record(db, trial, event_id, event)
        event_ids.append(event_id)
        outcomes.append(outcome)
        return outcome
    if action == 'monitor':
        record('monitor', _event('monitor', now=market.now()))
    elif action == 'submit' and symbol in state['positions']:
        record('submit', _event('submit', order_id=order_id, symbol=symbol, qty=qty, now=market.now()))
    else:
        try:
            rules = await market.rules(pair)
            book = await market.book(pair)
            other_usdt = []
            for held in state['positions']:
                held_pair = db.execute('SELECT pair FROM spot_pairs WHERE trial=%s AND symbol=%s', (trial, held)).fetchone()[0]
                if held != symbol and held_pair.endswith('/USDT'):
                    other_usdt.append((held, held_pair, state['positions'][held]['qty']))
            held_books = []
            if pair.endswith('/USDT') and action in ('submit', 'fill'):
                for held, held_pair, held_qty in other_usdt:
                    held_rules = await market.rules(held_pair)
                    held_book = await market.book(held_pair)
                    held_books.append((held, held_qty, held_rules, held_book))
            fx = await market.book('USDT/USD') if pair.endswith('/USDT') else None
            sell = market.preflight(rules, book, qty, 'sell', fx=fx)
            buy = None
            try:
                if symbol in state['positions']:
                    raise MarketDataError('held position uses sell only')
                buy = market.preflight(rules, book, qty, 'buy', fx=fx)
            except MarketDataError:
                if action in ('submit', 'fill'):
                    raise
            held_sales = [(held, held_qty, market.preflight(held_rules, held_book, held_qty, 'sell', fx=fx))
                          for held, held_qty, held_rules, held_book in held_books]
            now = market.now()
            def make_quote(base, amount, sale, purchase):
                def cents(result, rounding):
                    with localcontext() as ctx:
                        ctx.prec = 100
                        return int((result['usd_total'] * Decimal(100000000) / Decimal(amount)).to_integral_value(rounding=rounding))
                bid = cents(sale, ROUND_FLOOR)
                ask = cents(purchase, ROUND_CEILING) if purchase else bid
                used = [sale] + ([purchase] if purchase else [])
                event_ms = min([x['event_ms'] for x in used] + ([x['fx_event_ms'] for x in used] if fx else []))
                received_ms = max([x['received_ms'] for x in used] + ([x['fx_received_ms'] for x in used] if fx else []))
                # FX is folded into USD prices and the conservative event time.
                return asdict(Quote(base, 'USD', event_ms, received_ms, bid, ask, amount,
                                    amount if purchase else 0, 1000000, now, now))
            q = make_quote(symbol, qty, sell, buy)
            for held, held_qty, held_sale in held_sales:
                held_quote = make_quote(held, held_qty, held_sale, None)
                if not record('refresh-' + held, _event('quote', q=held_quote, now=now))['accepted']:
                    raise MarketDataError('held quote rejected')
            if fx is not None and other_usdt and action not in ('submit', 'fill'):
                held = other_usdt[0][0]
                invalid = asdict(Quote(held, 'USD', -1, now, 0, 0, 0, 0, 1000000, now, now))
                record('fx-invalidate', _event('quote', q=invalid, now=now))
            # Replay fill/exit consume the new quote themselves.
            if action in ('quote', 'submit'):
                outcome = record('quote', _event('quote', q=q, now=now))
                if outcome['accepted'] and action == 'submit':
                    record('submit', _event('submit', order_id=order_id, symbol=symbol, qty=qty, now=now))
            elif action == 'fill':
                record('fill', _event('fill', order_id=order_id, q=q, now=now))
            else:
                due = state['positions'][symbol]['exit_at']
                if due is None or now < due + 250 or q['event_ms'] < due + 250 or now > due + 30000:
                    record('quote', _event('quote', q=q, now=now))
                else:
                    record('exit', _event('exit', order_id=order_id, symbol=symbol, q=q, now=now))
        except MarketDataError:
            # The invalid event time clears marks without advancing market watermarks.
            now = market.now()
            invalid = asdict(Quote(symbol, 'USD', -1, now, 0, 0, 0, 0, 1000000, now, now))
            record('outage', _event('quote', q=invalid, now=now))
    result = {'trial': trial, 'cycle_id': cycle_id, 'outcomes': outcomes, 'state': state, 'event_ids': event_ids}
    db.execute('INSERT INTO spot_cycles VALUES (%s,%s,%s,%s)', (trial, cycle_id, request, json.dumps(result, sort_keys=True, separators=(',', ':'))))
    return result

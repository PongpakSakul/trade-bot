from dataclasses import replace
from datetime import datetime, timezone
import pytest
from backend.trading.spot import Replay, Quote, USD
from backend.trading.risk import HOUR


def quote(t, **kw):
    return replace(Quote('BTC', 'USDT', t, t, 9999, 10000, 5_000_000, 5_000_000,
                         990_000, t, t), **kw)


def opened():
    r = Replay()
    r.quote(quote(1000), 1000)
    r.submit('one', 'BTC', 500_000, 1000)
    r.fill('one', quote(1250), 1250)
    return r


def test_reconcile_and_retry():
    r = opened()
    r.fill('one', quote(1250), 1250)
    assert len(r.positions) == 1
    r.monitor(1250 + 4 * HOUR)
    r.exit('exit', 'BTC', quote(1500 + 4 * HOUR), 1500 + 4 * HOUR)
    assert r.cash == 1000 * USD + r.realized
    assert r.nav() == r.cash and r.fees > 0
    s = opened()
    s.monitor(1250 + 4 * HOUR)
    s.exit('exit', 'BTC', quote(1500 + 4 * HOUR), 1500 + 4 * HOUR)
    assert (s.cash, s.realized, s.fees) == (r.cash, r.realized, r.fees)


def test_quote_and_order_validation():
    r = Replay()
    with pytest.raises(ValueError): r.quote(quote(999, fx_event_ms=1000), 999)
    r.quote(quote(1000), 1000)
    with pytest.raises(ValueError): r.quote(quote(1000), 1000)
    r.quote(quote(1001), 1001)
    with pytest.raises(ValueError): r.submit('bad', 'BTC', 0, 1001)
    with pytest.raises(ValueError): r.submit('large', 'BTC', 2_000_000, 1001)
    r.submit('one', 'BTC', 500_000, 1001)
    r.submit('one', 'BTC', 500_000, 1001)
    with pytest.raises(ValueError): r.submit('one', 'BTC', 501_000, 1001)
    with pytest.raises(ValueError): r.fill('one', quote(1249), 1249)


def test_outage_during_exit_and_recovery():
    r = opened()
    due = 1250 + 4 * HOUR
    r.monitor(due)
    assert r.nav() is None
    with pytest.raises(ValueError): r.submit('two', 'ETH', 500_000, due)
    with pytest.raises(ValueError): r.exit('exit', 'BTC', quote(due + 250, halted=True), due + 250)
    assert 'BTC' in r.positions
    r.exit('exit', 'BTC', quote(due + 500), due + 500)
    assert not r.positions


def test_weekend_and_midnight():
    r = Replay()
    t = 1_735_689_599_000  # UTC day boundary, no exchange-hours restriction
    r.quote(quote(t), t)
    r.submit('one', 'BTC', 500_000, t)
    r.fill('one', quote(t + 250), t + 250)
    r.monitor(t + 1000)
    assert r.limits.day == (t + 1000) // (24 * HOUR)

@pytest.mark.parametrize('symbol,price,qty', [('BTC', 10_000_000, 500), ('ETH', 300_000, 15_000), ('SOL', 15_000, 300_000)])
def test_realistic_prices_on_weekend(symbol, price, qty):
    t = 1_735_948_800_000  # Saturday 2025-01-04 UTC
    assert datetime.fromtimestamp(t / 1000, timezone.utc).weekday() == 5
    r = Replay()
    q = quote(t, symbol=symbol, currency='USD', fx_ppm=1_000_000,
              bid_cents=price - 1, ask_cents=price)
    r.quote(q, t)
    r.submit(symbol, symbol, qty, t)
    r.fill(symbol, replace(q, event_ms=t+250, received_ms=t+250,
                           fx_event_ms=t+250, fx_received_ms=t+250), t+250)
    assert r.positions[symbol]['qty'] == qty


def test_depeg_accounting_and_idempotent_conflicts():
    r = Replay(fee_bps=100, slip_bps=0)
    t = 1000
    q = quote(t, bid_cents=10000, ask_cents=10000, fx_ppm=900_000)
    r.quote(q, t)
    r.submit('buy', 'BTC', 500_000, t)
    fill = replace(q, event_ms=1250, received_ms=1250, fx_event_ms=1250, fx_received_ms=1250)
    r.fill('buy', fill, 1250)
    assert r.positions['BTC']['basis'] == 4545 * USD // 100
    assert r.cash == 95455 * USD // 100
    with pytest.raises(ValueError): r.fill('buy', replace(fill, fx_ppm=910_000), 1250)
    due = 1250 + 4 * HOUR
    r.monitor(due)
    sale = quote(due+250, bid_cents=10000, ask_cents=10000, fx_ppm=800_000)
    r.exit('sell', 'BTC', sale, due+250)
    r.exit('sell', 'BTC', sale, due+250)
    assert r.cash == 99415 * USD // 100
    assert r.realized == -585 * USD // 100
    assert r.fees == 85 * USD // 100
    with pytest.raises(ValueError): r.exit('sell', 'BTC', sale, due+251)


def test_expiry_invalid_types_and_fx_currency_conflicts():
    r = Replay()
    r.quote(quote(1000), 1000)
    for oid, qty in [(None, 500_000), ('b', True), ('b', 1.0)]:
        with pytest.raises(ValueError): r.submit(oid, 'BTC', qty, 1000)
    r.submit('old', 'BTC', 500_000, 1000)
    r.advance(31001)
    assert not r.pending
    with pytest.raises(ValueError): r.fill('old', quote(31001), 31001)
    r.quote(quote(31002), 31002)
    with pytest.raises(ValueError): r.quote(quote(31003, currency='USD', fx_ppm=1_000_000), 31003)
    assert 'BTC' not in r.quotes
    with pytest.raises(ValueError): r.quote(quote(31004, fx_event_ms=31002, fx_received_ms=31004, fx_ppm=800_000), 31004)


def test_stop_monitor_exit_gap_and_recovery():
    r = opened()
    r.quote(quote(1500, bid_cents=8000), 1500)
    assert r.positions['BTC']['exit_at'] == 1500
    with pytest.raises(ValueError): r.submit('x', 'ETH', 500_000, 1500)
    with pytest.raises(ValueError): r.exit('sell', 'BTC', quote(31501), 31501)
    assert r.positions['BTC']['exit_at'] == 31501
    r.exit('sell', 'BTC', quote(31751), 31751)
    assert not r.positions


def test_minimum_depth_and_mark_unavailable():
    r = opened()
    r.quote(quote(1500, bid_qty=0), 1500)
    assert r.nav() is None
    with pytest.raises(ValueError): r.submit('x', 'ETH', 500_000, 1500)
    r.quote(quote(1750, bid_cents=1, ask_cents=10000), 1750)
    assert r.nav() is None
    r.monitor(1750)
    with pytest.raises(ValueError): r.exit('sell', 'BTC', quote(2000, bid_cents=1), 2000)


def test_planned_loss_and_already_stopped():
    r = Replay(fee_bps=0, slip_bps=0)
    r.quote(quote(1000, bid_cents=8900, ask_cents=10000), 1000)
    with pytest.raises(ValueError): r.submit('x', 'BTC', 500_000, 1000)
    r.quote(quote(1001, bid_cents=9999, ask_cents=10000), 1001)
    with pytest.raises(ValueError): r.submit('x', 'BTC', 2_000_000, 1001)


def test_risk_pause_still_exits():
    r = opened()
    now = 1500
    r.limits.closed(now, -1)
    r.limits.closed(now, -1)
    r.limits.closed(now, -1)
    assert r.limits.block(now) == 'loss streak'
    r.quote(quote(now, bid_cents=8000), now)
    with pytest.raises(ValueError): r.submit('other', 'ETH', 500_000, now)
    r.exit('sell', 'BTC', quote(now+250, bid_cents=8000), now+250)
    assert not r.positions


def test_reprice_at_fill_and_slippage_validation():
    for fee, slip in [(-1, 0), (10000, 0), (0, 10000), (True, 0)]:
        with pytest.raises(ValueError): Replay(fee, slip)
    r = Replay()
    r.quote(quote(1000), 1000)
    r.submit('one', 'BTC', 500_000, 1000)
    with pytest.raises(ValueError):
        r.fill('one', quote(1250, bid_cents=19999, ask_cents=20000), 1250)
    assert not r.positions


def test_profit_trigger_and_pending_fill_blocked():
    r = opened()
    q = quote(1300, symbol='ETH')
    r.quote(q, 1300)
    r.submit('eth', 'ETH', 500_000, 1300)
    r.quote(quote(1400, bid_cents=13000, ask_cents=13001), 1400)
    assert r.positions['BTC']['exit_at'] == 1400
    with pytest.raises(ValueError): r.fill('eth', quote(1550, symbol='ETH'), 1550)
    assert 'ETH' not in r.positions


def test_invalid_price_watermark_and_shared_fx_invalidation():
    r = opened()
    with pytest.raises(ValueError): r.quote(quote(1500, bid_cents=0), 1500)
    with pytest.raises(ValueError): r.quote(quote(1400), 1500)
    r.quote(quote(1600), 1600)
    r.quote(quote(1700, symbol='ETH', fx_ppm=800_000), 1700)
    assert r.nav() is None and 'BTC' not in r.quotes


def test_daily_drawdown_limits_do_not_disable_exit():
    for kind in ('daily', 'drawdown'):
        r = opened()
        if kind == 'daily':
            r.limits.observe(1300, 950 * USD)
            assert r.limits.daily_stop
        else:
            r.limits.observe(1300, 800 * USD)
            assert r.limits.locked
        r.monitor(1250 + 4 * HOUR)
        r.exit('sell', 'BTC', quote(1500 + 4 * HOUR), 1500 + 4 * HOUR)
        assert not r.positions


def test_minimum_exact_and_cost_budget():
    r = Replay(fee_bps=0, slip_bps=0)
    q = quote(1000, bid_cents=10000, ask_cents=10000, fx_ppm=1_000_000)
    r.quote(q, 1000)
    with pytest.raises(ValueError): r.submit('small', 'BTC', 49_999, 1000)
    with pytest.raises(ValueError): r.submit('at-five', 'BTC', 50_000, 1000)
    with pytest.raises(ValueError): r.submit('below-stop-min', 'BTC', 55_555, 1000)
    r.submit('minimum', 'BTC', 55_556, 1000)
    r.fill('minimum', quote(1250, bid_cents=10000, ask_cents=10000, fx_ppm=1_000_000), 1250)
    assert r.positions['BTC']['basis'] == 55_556_000_000
    r = Replay(fee_bps=200, slip_bps=0)
    r.quote(q, 1000)
    with pytest.raises(ValueError): r.submit('costly', 'BTC', 900_000, 1000)


def test_three_assets_and_typed_retry():
    r = Replay(fee_bps=0, slip_bps=0)
    for i, symbol in enumerate(('BTC', 'ETH', 'SOL')):
        t = 1000 + i * 500
        q = quote(t, symbol=symbol, currency='USD', fx_ppm=1_000_000,
                  bid_cents=10000, ask_cents=10000)
        r.quote(q, t)
        r.submit(symbol, symbol, 500_000, t)
        q2 = replace(q, event_ms=t+250, received_ms=t+250, fx_event_ms=t+250, fx_received_ms=t+250)
        r.fill(symbol, q2, t+250)
        with pytest.raises(ValueError): r.fill(symbol, replace(q2, bid_cents=float(q2.bid_cents)), t+250)
    assert len(r.positions) == 3


def test_future_and_malformed_watermark_recovery():
    r = Replay()
    r.quote(quote(1000), 1000)
    with pytest.raises(ValueError): r.quote(quote(2000), 1100)
    r.quote(quote(1200), 1200)
    with pytest.raises(ValueError): r.quote(quote(1300, received_ms='bad'), 1300)
    r.quote(quote(1400), 1400)
    with pytest.raises(ValueError): r.quote(replace(quote(1500), symbol=[]), 1500)
    with pytest.raises(ValueError): Replay().advance(-1)


def test_early_halt_invalidates_prior_quote():
    r = Replay()
    r.quote(quote(1000), 1000)
    r.submit('one', 'BTC', 500_000, 1000)
    with pytest.raises(ValueError): r.fill('one', quote(1100, halted=True), 1100)
    r.advance(31001)
    with pytest.raises(ValueError): r.submit('two', 'BTC', 500_000, 31001)


@pytest.mark.parametrize('delay,valid', [(249, False), (250, True), (30000, True), (30001, False)])
def test_fill_latency_boundaries(delay, valid):
    r = Replay()
    r.quote(quote(1000), 1000)
    r.submit('one', 'BTC', 500_000, 1000)
    if valid:
        r.fill('one', quote(1000 + delay), 1000 + delay)
        assert r.positions
    else:
        with pytest.raises(ValueError): r.fill('one', quote(1000 + delay), 1000 + delay)


def test_total_exposure_blocks_appreciated_holdings():
    r = Replay(fee_bps=0, slip_bps=0)
    for i, symbol in enumerate(('BTC', 'ETH')):
        t = 1000 + i * 500
        q = quote(t, symbol=symbol, currency='USD', fx_ppm=1_000_000, bid_cents=10000, ask_cents=10000)
        r.quote(q, t)
        r.submit(symbol, symbol, 999_000, t)
        r.fill(symbol, replace(q, event_ms=t+250, received_ms=t+250, fx_event_ms=t+250, fx_received_ms=t+250), t+250)
    for i, symbol in enumerate(('BTC', 'ETH')):
        t = 2100 + i
        r.quote(quote(t, symbol=symbol, currency='USD', fx_ppm=1_000_000, bid_cents=12000, ask_cents=12000), t)
    q = quote(2200, symbol='SOL', currency='USD', fx_ppm=1_000_000, bid_cents=10000, ask_cents=10000)
    r.quote(q, 2200)
    with pytest.raises(ValueError, match='risk limit'): r.submit('SOL', 'SOL', 999_000, 2200)


def test_fill_stop_minimum_and_gap_recovery():
    r = Replay(fee_bps=0, slip_bps=0)
    r.quote(quote(1000, bid_cents=10000, ask_cents=10000, fx_ppm=1_000_000), 1000)
    r.submit('one', 'BTC', 55_556, 1000)
    with pytest.raises(ValueError, match='stop below minimum'):
        r.fill('one', quote(1250, bid_cents=9500, ask_cents=9500, fx_ppm=1_000_000), 1250)
    r.fill('one', quote(1500, bid_cents=10000, ask_cents=10000, fx_ppm=1_000_000), 1500)
    r.quote(quote(1750, bid_cents=8000, ask_cents=8000, fx_ppm=1_000_000), 1750)
    assert r.nav() is None
    with pytest.raises(ValueError):
        r.exit('sell', 'BTC', quote(2000, bid_cents=8000, ask_cents=8000, fx_ppm=1_000_000), 2000)
    r.exit('sell', 'BTC', quote(2250, bid_cents=10000, ask_cents=10000, fx_ppm=1_000_000), 2250)
    assert not r.positions


def test_noninteger_event_time_fails_cleanly():
    r = Replay()
    r.quote(quote(1000), 1000)
    r.submit('one', 'BTC', 500_000, 1000)
    with pytest.raises(ValueError): r.fill('one', replace(quote(1250), event_ms='bad'), 1250)
    r.fill('one', quote(1250), 1250)
    r.monitor(1250 + 4 * HOUR)
    with pytest.raises(ValueError): r.exit('sell', 'BTC', replace(quote(1500 + 4 * HOUR), event_ms='bad'), 1500 + 4 * HOUR)

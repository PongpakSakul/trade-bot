"""Offline SQLite transaction tests; PostgreSQL row locking is not simulated."""
from dataclasses import asdict, replace
import sqlite3
import pytest
from backend.database import spot
from backend.tests.test_failure_recovery import DB
from backend.trading.spot import Quote


def event(kind, **args):
    return {'kind': kind, 'args': args}


def quote(t, **kw):
    return asdict(replace(Quote('BTC', 'USD', t, t, 10000, 10001, 10**9, 10**9, 1000000, t, t), **kw))


def test_restarts_rejections_and_idempotency(tmp_path):
    path = tmp_path / 'journal.sqlite'
    db = DB(path)
    initial = spot.initialize(db, 'one')
    db.commit()
    events = [event('quote', q=quote(1000), now=1000),
              event('submit', order_id='buy', symbol='BTC', qty=100000, now=1000),
              event('fill', order_id='buy', q=quote(1250), now=1250),
              event('advance', now=2000),
              event('quote', q=quote(2001, bid_cents=8000, ask_cents=8001), now=2001),
              event('exit', order_id='sell', symbol='BTC', q=quote(2251, bid_cents=8000, ask_cents=8001), now=2251),
              event('submit', order_id='bad', symbol='ETH', qty=100000, now=2300)]
    assert initial['cash'] > 0
    for i, item in enumerate(events):
        state, outcome = spot.record(db, 'one', str(i), item)
        db.commit()
        db.close()
        db = DB(path)
        assert spot.restore(db, 'one') == state
        assert spot.record(db, 'one', str(i), item) == (state, outcome)
    assert not outcome['accepted'] and outcome['reason'] == 'missing quote'
    assert state['now'] == 2300
    assert state['realized'] < 0 and state['fees'] > 0 and not state['positions']
    with pytest.raises(ValueError, match='conflicting'):
        spot.record(db, 'one', '0', events[1])
    assert db.execute('SELECT count(*) FROM spot_journal').fetchone()[0] == len(events)
    db.close()


def test_atomic_rollback_and_isolation(tmp_path):
    class Broken(DB):
        def execute(self, sql, args=()):
            if sql.startswith('UPDATE spot_accounts'):
                raise sqlite3.OperationalError('crash')
            return super().execute(sql, args)
    path = tmp_path / 'journal.sqlite'
    db = DB(path)
    one = spot.initialize(db, 'one')
    spot.initialize(db, 'two', fee_bps=20)
    db.commit()
    db.close()
    db = Broken(path)
    with pytest.raises(sqlite3.OperationalError):
        spot.record(db, 'one', 'x', event('advance', now=1))
    db.rollback()
    assert spot.restore(db, 'one') == one
    assert db.execute('SELECT count(*) FROM spot_journal').fetchone()[0] == 0
    with pytest.raises(ValueError, match='configuration'):
        spot.initialize(db, 'two')
    db.close()


@pytest.mark.parametrize('sql,args', [
    ('UPDATE spot_accounts SET state=%s', ('{}',)),
    ('UPDATE spot_accounts SET head=%s', ('bad',)),
    ('UPDATE spot_journal SET seq=%s', (2,)),
    ('UPDATE spot_journal SET event_id=%s', ('changed',)),
    ('UPDATE spot_journal SET event=%s', ('{"kind":"advance","kind":"advance","args":{"now":1}}',)),
    ('UPDATE spot_journal SET outcome=%s', ('{"accepted":1,"reason":null}',)),
])
def test_corruption(tmp_path, sql, args):
    db = DB(tmp_path / 'journal.sqlite')
    spot.initialize(db, 'one')
    spot.record(db, 'one', 'x', event('advance', now=1))
    db.commit()
    db.execute(sql, args)
    with pytest.raises(ValueError):
        spot.restore(db, 'one')
    db.rollback()
    assert spot.restore(db, 'one')['now'] == 1
    db.close()


def test_schema_and_side_effect_on_rejection(tmp_path):
    db = DB(tmp_path / 'journal.sqlite')
    spot.initialize(db, 'one')
    spot.record(db, 'one', 'q', event('quote', q=quote(1000), now=1000))
    bad = event('quote', q=quote(2000, bid_cents=0), now=2000)
    state, result = spot.record(db, 'one', 'bad', bad)
    assert not result['accepted'] and not state['quotes'] and state['now'] == 2000
    assert spot.restore(db, 'one') == state
    with pytest.raises(ValueError):
        spot.record(db, 'one', 'badtype', event('advance', now=True))
    with pytest.raises(ValueError):
        spot.record(db, 'one', 'method', event('__init__'))
    db.close()


def test_process_crash_and_lost_ack(tmp_path):
    import subprocess
    import sys
    path = tmp_path / 'crash.sqlite'
    db = DB(path)
    initial = spot.initialize(db, 'one')
    db.commit()
    db.close()
    script = '''
import os, sys
from backend.database import spot
from backend.tests.test_failure_recovery import DB
class Crash(DB):
    def execute(self, sql, args=()):
        if sql.startswith('UPDATE spot_accounts') and sys.argv[2] == 'insert':
            os._exit(31)
        return super().execute(sql, args)
db = Crash(sys.argv[1])
spot.record(db, 'one', 'id', {'kind':'advance', 'args':{'now':1}})
db.commit()
os._exit(32)
'''
    for phase, code in [('insert', 31), ('commit', 32)]:
        assert subprocess.run([sys.executable, '-c', script, str(path), phase], check=False).returncode == code
        db = DB(path)
        state = spot.restore(db, 'one')
        if phase == 'insert':
            assert state == initial
            assert db.execute('SELECT count(*) FROM spot_journal').fetchone()[0] == 0
        else:
            assert state['now'] == 1
            assert spot.record(db, 'one', 'id', event('advance', now=1))[0] == state
            assert db.execute('SELECT count(*) FROM spot_journal').fetchone()[0] == 1
        db.close()


def test_pending_expiry_old_retry_and_invalid_trials(tmp_path):
    db = DB(tmp_path / 'pending.sqlite')
    spot.initialize(db, '1')
    q = event('quote', q=quote(1000), now=1000)
    spot.record(db, '1', 'q', q)
    spot.record(db, '1', 's', event('submit', order_id='b', symbol='BTC', qty=100000, now=1000))
    state, outcome = spot.record(db, '1', 'f', event('fill', order_id='b', q=quote(31001), now=31001))
    assert not outcome['accepted'] and outcome['reason'] == 'unknown or expired order'
    assert not state['pending']
    later, original = spot.record(db, '1', 'q', q)
    assert later == state and original['accepted']
    for bad in (1, '', ' '):
        with pytest.raises(ValueError): spot.restore(db, bad)
        with pytest.raises(ValueError): spot.record(db, bad, 'x', event('advance', now=1))
    db.autocommit = True
    for fn in (lambda: spot.initialize(db, 'x'), lambda: spot.restore(db, '1'), lambda: spot.record(db, '1', 'x', q)):
        with pytest.raises(ValueError): fn()
    db.close()


def test_usdt_depeg_exact_accounting(tmp_path):
    db = DB(tmp_path / 'depeg.sqlite')
    spot.initialize(db, 'one', fee_bps=10, slip_bps=10)
    def usdt(t, fx, **kw):
        return quote(t, currency='USDT', fx_ppm=fx, **kw)
    spot.record(db, 'one', 'q', event('quote', q=usdt(1000, 1000000), now=1000))
    spot.record(db, 'one', 's', event('submit', order_id='b', symbol='BTC', qty=100000, now=1000))
    state, out = spot.record(db, 'one', 'f', event('fill', order_id='b', q=usdt(1250, 1000000), now=1250))
    assert out['accepted']
    from backend.trading.spot import USD
    # Independent integer arithmetic: adverse rounding at each execution and fee.
    ceil = lambda n, d: (n + d - 1) // d
    gross = ceil(10001 * 100000 * 100 * 1000000 * 10010, 1000000 * 10000)
    buy_fee = ceil(gross * 10, 10000)
    basis = gross + buy_fee
    assert state['cash'] == 1000 * USD - basis and state['positions']['BTC']['basis'] == basis
    state, out = spot.record(db, 'one', 'd', event('quote', q=usdt(2000, 800000), now=2000))
    assert out['accepted'] and state['positions']['BTC']['exit_at'] == 2000
    gross_sell = 10000 * 100000 * 100 * 800000 * 9990 // (1000000 * 10000)
    sell_fee = ceil(gross_sell * 10, 10000)
    assert state['limits']['equity'] == state['cash'] + gross_sell - sell_fee
    state, out = spot.record(db, 'one', 'e', event('exit', order_id='x', symbol='BTC', q=usdt(2250, 800000), now=2250))
    assert out['accepted']
    assert state['cash'] == 1000 * USD - basis + gross_sell - sell_fee
    assert state['fees'] == buy_fee + sell_fee and state['realized'] == gross_sell - sell_fee - basis
    assert spot.restore(db, 'one') == state
    db.close()


def test_four_hour_halted_exit_recovery(tmp_path):
    db = DB(tmp_path / 'exit.sqlite')
    spot.initialize(db, 'one')
    spot.record(db, 'one', 'q', event('quote', q=quote(1000), now=1000))
    spot.record(db, 'one', 's', event('submit', order_id='b', symbol='BTC', qty=100000, now=1000))
    spot.record(db, 'one', 'f', event('fill', order_id='b', q=quote(1250), now=1250))
    due = 1250 + 4 * 3600000
    state, _ = spot.record(db, 'one', 'm', event('monitor', now=due))
    assert state['positions']['BTC']['exit_at'] == due
    state, outcome = spot.record(db, 'one', 'halt', event('exit', order_id='x', symbol='BTC', q=quote(due+250, halted=True), now=due+250))
    assert not outcome['accepted'] and state['positions']['BTC']['exit_at'] == due
    assert spot.restore(db, 'one') == state
    state, outcome = spot.record(db, 'one', 'recover', event('exit', order_id='y', symbol='BTC', q=quote(due+500), now=due+500))
    assert outcome['accepted'] and not state['positions']
    db.close()


def test_loss_cooldown_and_daily_stop_survive_restart(tmp_path):
    db = DB(tmp_path / 'risk.sqlite')
    spot.initialize(db, 'one')
    t = 1000
    state = None
    for i in range(50):
        def put(suffix, item):
            return spot.record(db, 'one', f'{i}-{suffix}', item)
        put('q', event('quote', q=quote(t), now=t))
        _, result = put('s', event('submit', order_id=f'b{i}', symbol='BTC', qty=100000, now=t))
        assert result['accepted'], result
        _, result = put('f', event('fill', order_id=f'b{i}', q=quote(t+250), now=t+250))
        assert result['accepted'], result
        put('drop', event('quote', q=quote(t+500, bid_cents=8000, ask_cents=8001), now=t+500))
        state, result = put('exit', event('exit', order_id=f'x{i}', symbol='BTC', q=quote(t+750, bid_cents=8000, ask_cents=8001), now=t+750))
        assert result['accepted'], result
        db.commit()
        assert spot.restore(db, 'one') == state
        if i == 2:
            assert state['limits']['resume_ms'] == t+750+3600000
            _, blocked = put('blocked', event('submit', order_id='blocked', symbol='BTC', qty=100000, now=t+751))
            assert not blocked['accepted'] and blocked['reason'] == 'entry blocked'
        if state['limits']['daily_stop']:
            break
        t = max(t+1000, state['limits']['resume_ms'])
    assert state['limits']['daily_stop'] and state['limits']['day'] == 0
    _, result = spot.record(db, 'one', 'daily', event('submit', order_id='daily', symbol='BTC', qty=100000, now=t+751))
    assert not result['accepted'] and result['reason'] == 'entry blocked'
    assert spot.restore(db, 'one')['limits']['daily_stop']
    db.close()


def test_corruption_rejected_on_read_and_write_and_old_paper_untouched(tmp_path):
    from backend.database import paper
    db = DB(tmp_path / 'both.sqlite')
    old = paper.initialize(db)
    spot.initialize(db, 'one')
    spot.record(db, 'one', 'a', event('advance', now=1))
    spot.record(db, 'one', 'b', event('advance', now=2))
    db.commit()
    mutations = [
        ("UPDATE spot_accounts SET config=%s", ('{"version":"1","version":"1"}',)),
        ("UPDATE spot_accounts SET config=%s", ('{}',)),
        ("UPDATE spot_journal SET state=%s WHERE seq=1", ('{"now":true}',)),
        ("DELETE FROM spot_journal WHERE seq=1", ()),
    ]
    for sql, args in mutations:
        db.execute(sql, args)
        for operation in (lambda: spot.restore(db, 'one'), lambda: spot.record(db, 'one', 'c', event('advance', now=3))):
            with pytest.raises(ValueError): operation()
        db.rollback()
    assert paper.restore(db) == old
    db.close()


def test_drawdown_lock_and_utc_reset_after_restart(tmp_path):
    path = tmp_path / 'drawdown.sqlite'
    db = DB(path)
    spot.initialize(db, 'one')
    spot.record(db, 'one', 'q', event('quote', q=quote(1000), now=1000))
    _, result = spot.record(db, 'one', 's', event('submit', order_id='b', symbol='BTC', qty=800000, now=1000))
    assert result['accepted']
    _, result = spot.record(db, 'one', 'f', event('fill', order_id='b', q=quote(1250), now=1250))
    assert result['accepted']
    state, _ = spot.record(db, 'one', 'high', event('quote', q=quote(1500, bid_cents=40000, ask_cents=40001), now=1500))
    assert state['positions']['BTC']['exit_at'] == 1500
    peak = state['limits']['peak']
    state, result = spot.record(db, 'one', 'exit', event('exit', order_id='x', symbol='BTC', q=quote(1750, bid_cents=2000, ask_cents=2001), now=1750))
    assert result['accepted'] and state['limits']['locked'] and state['limits']['daily_stop']
    assert state['limits']['peak'] == peak
    db.commit()
    db.close()
    db = DB(path)
    assert spot.restore(db, 'one') == state
    state, _ = spot.record(db, 'one', 'next', event('advance', now=86400000))
    assert state['limits']['locked'] and not state['limits']['daily_stop']
    db.commit()
    db.close()
    db = DB(path)
    assert spot.restore(db, 'one') == state
    _, result = spot.record(db, 'one', 'blocked', event('submit', order_id='new', symbol='BTC', qty=100000, now=86400000))
    assert not result['accepted'] and result['reason'] == 'entry blocked'
    db.close()


def test_nested_numeric_and_trial_tampering(tmp_path):
    import json
    db = DB(tmp_path / 'types.sqlite')
    spot.initialize(db, 'one')
    spot.record(db, 'one', 'a', event('advance', now=1))
    db.commit()
    raw = db.execute('SELECT state FROM spot_journal WHERE seq=1').fetchone()[0]
    state = json.loads(raw)
    state['limits']['peak'] = float(state['limits']['peak'])
    config = json.loads(db.execute('SELECT config FROM spot_accounts').fetchone()[0])
    config['trial'] = 'other'
    for sql, value in [('UPDATE spot_journal SET state=%s WHERE seq=1', json.dumps(state)),
                       ('UPDATE spot_accounts SET config=%s', json.dumps(config))]:
        db.execute(sql, (value,))
        for operation in (lambda: spot.restore(db, 'one'), lambda: spot.record(db, 'one', 'b', event('advance', now=2))):
            with pytest.raises(ValueError): operation()
        db.rollback()
    db.close()

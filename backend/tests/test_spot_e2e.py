"""Offline end-to-end tests: Kraken -> risk -> journal -> HTTP snapshot."""
import asyncio
import subprocess
import sys
from datetime import datetime, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.api import paper as api
from backend.database import spot
from backend.main import app
from backend.providers.kraken import Kraken
from backend.services.spot_market import cycle
from backend.tests.test_failure_recovery import DB

# Saturday 2023-11-18, 00:00 UTC.
START = 1_700_265_600_000
QTY = 100_000
TRIAL = 'spot-9d'


class Exchange:
    def __init__(self):
        self.now = START
        self.gap = False
        self.sale = False
        self.mode = 'ok'
        self.calls = 0

    def __call__(self, request):
        self.calls += 1
        assert request.method == 'GET' and request.url.host == 'api.kraken.com'
        if self.mode == 'timeout':
            raise httpx.ReadTimeout('offline', request=request)
        if self.mode in ('429', '503'):
            return httpx.Response(int(self.mode), headers={'Retry-After': '1'})
        raw = request.url.params['pair']
        pair = {'XBTUSD': 'BTC/USD', 'XBTUSDT': 'BTC/USDT',
                'ETHUSD': 'ETH/USD', 'USDTUSD': 'USDT/USD'}[raw]
        base, quote = pair.split('/')
        if request.url.path.endswith('AssetPairs'):
            result = {'status': 'online', 'tick_size': '0.01', 'lot_decimals': 6,
                      'base': base, 'quote': quote, 'lot_multiplier': 1,
                      'ordermin': '0.000001', 'costmin': '1'}
        else:
            timestamp = self.now // 1000 + ({'stale': -10, 'future': 10}.get(self.mode, 0))
            if raw == 'USDTUSD':
                bids, asks = [['0.99', '1000'], ['0.98', '1000']], [['1.01', '1000'], ['1.02', '1000']]
            else:
                bids, asks = ([['80', '0.05'], ['79', '0.05']], [['81', '0.05'], ['82', '0.05']]) if self.gap else ([['99', '0.05'], ['98', '0.05']], [['100', '0.05'], ['101', '0.05']])
                if self.sale:
                    bids, asks = [['75', '0.05'], ['74', '0.05']], [['76', '0.05'], ['77', '0.05']]
                if self.mode == 'depth':
                    bids, asks = bids[:1], asks[:1]
            result = {'bids': [row + [timestamp] for row in bids],
                      'asks': [row + [timestamp] for row in asks]}
        return httpx.Response(200, json={'error': [], 'result': {pair: result}})


def run(coro):
    return asyncio.run(coro)


def client_for(path, monkeypatch, exchange):
    monkeypatch.setattr(api.config, 'URL', 'mock')
    monkeypatch.setattr(api, 'database', lambda: DB(path))
    monkeypatch.setattr(api.time, 'time_ns', lambda: exchange.now * 1_000_000)
    return TestClient(app)


@pytest.mark.parametrize('pair,ask,bid,exit_bid', [
    ('BTC/USD', 10050, 9850, 7450),
    ('BTC/USDT', 10151, 9751, 7375),
])
def test_weekend_reconcile_reopen_retry_and_api(tmp_path, monkeypatch, pair, ask, bid, exit_bid):
    assert datetime.fromtimestamp(START / 1000, timezone.utc).weekday() == 5
    path = tmp_path / 'e2e.sqlite'
    exchange = Exchange()
    async def scenario():
        db = DB(path)
        async with httpx.AsyncClient(transport=httpx.MockTransport(exchange)) as http:
            market = Kraken(http, lambda: exchange.now)
            submit = await cycle(db, market, TRIAL, 'submit', pair, 'submit', qty=QTY, order_id='buy')
            assert submit['outcomes'][-1]['accepted']
            db.commit()
            db.close()
            db = DB(path)
            market = Kraken(http, lambda: exchange.now)
            exchange.now += 1000
            fill = await cycle(db, market, TRIAL, 'fill', pair, 'fill', order_id='buy')
            assert fill['outcomes'][-1]['accepted']
            state = fill['state']
            # Independent integer arithmetic: cents * microcoins * 100 units,
            # adverse 10 bps slippage, then 10 bps fee rounded upwards.
            gross = (ask * QTY * 100 * 10010 + 9999) // 10000
            fee = (gross + 999) // 1000
            liquid = bid * QTY * 100 * 9990 // 10000
            liquid -= (liquid + 999) // 1000
            assert state['positions']['BTC']['basis'] == gross + fee
            assert state['cash'] == 1000 * 10**10 - gross - fee
            assert state['fees'] == fee
            assert spot.snapshot(db, TRIAL, exchange.now)['equity'] == state['cash'] + liquid
            db.commit()
            db.close()
            db = DB(path)
            assert spot.restore(db, TRIAL) == state
            exchange.gap = True
            exchange.now += 1000
            stop = await cycle(db, market, TRIAL, 'stop', pair, 'exit', order_id='sell')
            assert stop['state']['positions']['BTC']['exit_at'] == exchange.now
            db.commit()
            db.close()
            db = DB(path)
            market = Kraken(http, lambda: exchange.now)
            exchange.sale = True
            exchange.now += 1000
            sale = await cycle(db, market, TRIAL, 'sale', pair, 'exit', order_id='sell')
            assert sale['outcomes'][-1]['accepted'] and not sale['state']['positions']
            proceeds = exit_bid * QTY * 100 * 9990 // 10000
            sell_fee = (proceeds + 999) // 1000
            assert sale['state']['cash'] == 1000 * 10**10 - gross - fee + proceeds - sell_fee
            assert sale['state']['fees'] == fee + sell_fee
            assert sale['state']['realized'] == proceeds - sell_fee - gross - fee
            db.commit()
            db.close()
            db = DB(path)
            exchange.now += 1000
            later = await cycle(db, market, TRIAL, 'later', 'ETH/USD', 'quote', qty=QTY)
            assert later['outcomes'][-1]['accepted']
            before = exchange.calls
            assert await cycle(db, market, TRIAL, 'fill', pair, 'fill', order_id='buy') == fill
            assert await cycle(db, market, TRIAL, 'sale', pair, 'exit', order_id='sell') == sale
            assert exchange.calls == before
            with pytest.raises(ValueError, match='conflict'):
                await cycle(db, market, TRIAL, 'fill', pair, 'fill', order_id='other')
            db.commit()
            db.close()
    run(scenario())
    data = client_for(path, monkeypatch, exchange).get('/api/spot')
    assert data.status_code == 200
    assert data.json()['positions'] == {}
    gross = (ask * QTY * 100 * 10010 + 9999) // 10000
    fee = (gross + 999) // 1000
    proceeds = exit_bid * QTY * 100 * 9990 // 10000
    sell_fee = (proceeds + 999) // 1000
    assert data.json()['cash'] == data.json()['equity'] == 1000 * 10**10 - gross - fee + proceeds - sell_fee
    assert data.json()['fees'] == fee + sell_fee
    assert data.json()['realized'] == proceeds - sell_fee - gross - fee


@pytest.mark.parametrize('mode', ['stale', 'future', 'timeout', '429', '503', 'depth'])
def test_failure_blocks_second_entry_and_recovers_exit(tmp_path, mode):
    exchange = Exchange()
    async def scenario():
        db = DB(tmp_path / 'failure.sqlite')
        async with httpx.AsyncClient(transport=httpx.MockTransport(exchange)) as http:
            market = Kraken(http, lambda: exchange.now)
            await cycle(db, market, TRIAL, 's', 'BTC/USD', 'submit', qty=QTY, order_id='buy')
            exchange.now += 1000
            filled = await cycle(db, market, TRIAL, 'f', 'BTC/USD', 'fill', order_id='buy')
            assert filled['state']['positions']
            exchange.now += 1000
            exchange.mode = mode
            failed = await cycle(db, market, TRIAL, 'bad', 'BTC/USD', 'quote', qty=QTY)
            assert not failed['outcomes'][-1]['accepted'] and not failed['state']['quotes']
            exchange.mode = 'ok'
            exchange.now += 2000
            blocked = await cycle(db, market, TRIAL, 'other', 'ETH/USD', 'submit', qty=QTY, order_id='other')
            assert blocked['outcomes'][0]['accepted']
            assert not blocked['outcomes'][-1]['accepted'] and not blocked['state']['pending']
            assert blocked['state']['limits']['equity'] is None
            assert blocked['state']['cash'] == filled['state']['cash']
            assert blocked['state']['positions'] == filled['state']['positions']
            assert set(blocked['state']['positions']) == {'BTC'}
            exchange.gap = True
            exchange.now += 1000
            observed = await cycle(db, market, TRIAL, 'stop', 'BTC/USD', 'exit', order_id='sell')
            assert observed['state']['positions']['BTC']['exit_at'] == exchange.now
            exchange.now += 1000
            sold = await cycle(db, market, TRIAL, 'sale', 'BTC/USD', 'exit', order_id='sell')
            assert sold['outcomes'][-1]['accepted'] and not sold['state']['positions']
        db.close()
    run(scenario())


@pytest.mark.parametrize('after_commit', [False, True])
def test_process_crash_during_fill_and_lost_ack(tmp_path, after_commit):
    path = tmp_path / 'crash.sqlite'
    exchange = Exchange()
    async def setup():
        db = DB(path)
        async with httpx.AsyncClient(transport=httpx.MockTransport(exchange)) as http:
            result = await cycle(db, Kraken(http, lambda: exchange.now), TRIAL, 's', 'BTC/USD', 'submit', qty=QTY, order_id='buy')
            assert result['outcomes'][-1]['accepted']
            db.commit()
        db.close()
    run(setup())
    program = '''
import asyncio, os, sys, httpx
from backend.tests.test_spot_e2e import Exchange, START, TRIAL
from backend.tests.test_failure_recovery import DB
from backend.providers.kraken import Kraken
from backend.services.spot_market import cycle
class CrashDB(DB):
    def execute(self, sql, args=()):
        if sys.argv[2] == 'before' and sql.startswith('INSERT INTO spot_cycles'):
            os._exit(77)
        return super().execute(sql, args)
async def main():
    db = CrashDB(sys.argv[1]); exchange = Exchange(); exchange.now = START + 1000
    async with httpx.AsyncClient(transport=httpx.MockTransport(exchange)) as http:
        result = await cycle(db, Kraken(http, lambda: exchange.now), TRIAL, 'f', 'BTC/USD', 'fill', order_id='buy')
        assert result['outcomes'][-1]['accepted'] and result['state']['positions']
        db.commit()
        os._exit(78)
asyncio.run(main())
'''
    result = subprocess.run([sys.executable, '-B', '-c', program, str(path), 'after' if after_commit else 'before'], check=False)
    assert result.returncode == (78 if after_commit else 77)
    async def verify():
        db = DB(path)
        state = spot.restore(db, TRIAL)
        assert bool(state['positions']) == after_commit
        assert bool(state['pending']) != after_commit
        exchange.now += 1000
        exchange.calls = 0
        async with httpx.AsyncClient(transport=httpx.MockTransport(exchange)) as http:
            market = Kraken(http, lambda: exchange.now)
            result = await cycle(db, market, TRIAL, 'f', 'BTC/USD', 'fill', order_id='buy')
            assert result['outcomes'][-1]['accepted'] and result['state']['positions']
            assert bool(exchange.calls) != after_commit
            db.commit()
            count = db.execute('SELECT count(*) FROM spot_journal WHERE trial=%s', (TRIAL,)).fetchone()[0]
            assert await cycle(db, market, TRIAL, 'f', 'BTC/USD', 'fill', order_id='buy') == result
            assert db.execute('SELECT count(*) FROM spot_journal WHERE trial=%s', (TRIAL,)).fetchone()[0] == count
        db.close()
    run(verify())


@pytest.mark.parametrize('table,sql', [
    ('journal', "UPDATE spot_journal SET outcome='{}' WHERE seq=1"),
    ('cycle', "UPDATE spot_cycles SET result='{}' WHERE cycle_id='s'"),
    ('pair', "DELETE FROM spot_pairs"),
])
def test_tampering_fails_closed_in_cycle_and_api(tmp_path, monkeypatch, table, sql):
    path = tmp_path / 'tamper.sqlite'
    exchange = Exchange()
    async def scenario():
        db = DB(path)
        async with httpx.AsyncClient(transport=httpx.MockTransport(exchange)) as http:
            market = Kraken(http, lambda: exchange.now)
            await cycle(db, market, TRIAL, 's', 'BTC/USD', 'submit', qty=QTY, order_id='buy')
            db.commit()
            db.execute(sql)
            with pytest.raises(ValueError):
                await cycle(db, market, TRIAL, 's', 'BTC/USD', 'submit', qty=QTY, order_id='buy')
            db.rollback()
            assert client_for(path, monkeypatch, exchange).get('/api/spot').status_code == 200
            db.execute(sql)
            db.commit()
        db.close()
    run(scenario())
    assert client_for(path, monkeypatch, exchange).get('/api/spot').status_code == 503


def test_minimum_failure_and_independent_trials(tmp_path):
    exchange = Exchange()
    async def scenario():
        db = DB(tmp_path / 'trials.sqlite')
        async with httpx.AsyncClient(transport=httpx.MockTransport(exchange)) as http:
            market = Kraken(http, lambda: exchange.now)
            bad = await cycle(db, market, 'small', 's', 'BTC/USD', 'submit', qty=1000, order_id='buy')
            assert not bad['outcomes'][-1]['accepted'] and not bad['state']['pending']
            exchange.now += 1000
            good = await cycle(db, market, 'other', 's', 'BTC/USD', 'submit', qty=QTY, order_id='buy')
            assert good['outcomes'][-1]['accepted'] and good['state']['pending']
            assert spot.restore(db, 'small') == bad['state']
        db.close()
    run(scenario())


def test_utc_cooldown_and_exit_through_outage(tmp_path):
    exchange = Exchange()
    exchange.now = START + 86_400_000 - 20_000
    async def scenario():
        db = DB(tmp_path / 'risk.sqlite')
        async with httpx.AsyncClient(transport=httpx.MockTransport(exchange)) as http:
            market = Kraken(http, lambda: exchange.now)
            for i in range(3):
                exchange.gap = False
                submitted = await cycle(db, market, TRIAL, f's{i}', 'BTC/USD', 'submit', qty=QTY, order_id=f'buy{i}')
                assert submitted['outcomes'][-1]['accepted']
                exchange.now += 1000
                bought = await cycle(db, market, TRIAL, f'f{i}', 'BTC/USD', 'fill', order_id=f'buy{i}')
                assert bought['state']['positions']
                exchange.now += 1000
                exchange.gap = True
                stop = await cycle(db, market, TRIAL, f't{i}', 'BTC/USD', 'exit', order_id=f'sell{i}')
                assert stop['state']['positions']['BTC']['exit_at'] == exchange.now
                if i == 2:
                    exchange.now += 1000
                    exchange.mode = 'stale'
                    unavailable = await cycle(db, market, TRIAL, 'stale-exit', 'BTC/USD', 'exit', order_id='sell2')
                    assert not unavailable['outcomes'][-1]['accepted'] and unavailable['state']['positions']
                    exchange.mode = 'ok'
                exchange.now += 1000
                sold = await cycle(db, market, TRIAL, f'x{i}', 'BTC/USD', 'exit', order_id=f'sell{i}')
                assert sold['outcomes'][-1]['accepted'] and not sold['state']['positions']
                exchange.now += 1000
            resume = sold['state']['limits']['resume_ms']
            assert resume == exchange.now - 1000 + 3_600_000
            exchange.now = START + 86_400_000
            exchange.gap = False
            blocked = await cycle(db, market, TRIAL, 'midnight', 'BTC/USD', 'submit', qty=QTY, order_id='blocked')
            assert blocked['outcomes'][-1]['reason'] == 'entry blocked'
            assert blocked['state']['limits']['day'] == exchange.now // 86_400_000
            assert blocked['state']['limits']['resume_ms'] == resume
            exchange.now = resume
            resumed = await cycle(db, market, TRIAL, 'resume', 'BTC/USD', 'submit', qty=QTY, order_id='resumed')
            assert resumed['outcomes'][-1]['accepted']
        db.close()
    run(scenario())


def test_legacy_9c_event_id_prefix_remains_compatible(tmp_path):
    path = tmp_path / 'legacy.sqlite'
    db = DB(path)
    spot.initialize(db, 'legacy')
    expected, outcome = spot.record(db, 'legacy', '9d:manual',
                                    {'kind': 'monitor', 'args': {'now': START}})
    assert outcome['accepted']
    db.commit()
    db.close()
    db = DB(path)
    assert spot.restore(db, 'legacy') == expected
    assert spot.snapshot(db, 'legacy', START)['cash'] == expected['cash']
    db.close()

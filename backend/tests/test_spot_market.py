import asyncio
from dataclasses import asdict

import httpx
import pytest
from fastapi import HTTPException

from backend.api import paper as api
from backend.database import spot
from backend.providers.kraken import Kraken
from backend.services.spot_market import cycle
from backend.tests.test_failure_recovery import DB
from backend.tests.test_kraken import NOW, handler


def test_cycle_fx_idempotency_and_outage(tmp_path):
    async def run():
        db = DB(tmp_path / 'spot.sqlite')
        calls = []
        failed = [False]
        def respond(req):
            calls.append(req)
            return httpx.Response(503) if failed[0] else handler(req)
        clock = [NOW]
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            market = Kraken(client, lambda: clock[0])
            result = await cycle(db, market, 'test', 'c1', 'BTC/USDT', 'quote', qty=100000)
            assert result['outcomes'][0]['accepted']
            q = result['state']['quotes']['BTC']
            assert q['bid_cents'] == 9801 and q['ask_cents'] == 10100
            count = len(calls)
            assert await cycle(db, market, 'test', 'c1', 'BTC/USDT', 'quote', qty=100000) == result
            assert len(calls) == count
            with pytest.raises(ValueError, match='cycle conflict'):
                await cycle(db, market, 'test', 'c1', 'BTC/USDT', 'quote', qty=200000)
            with pytest.raises(ValueError, match='pair conflict'):
                await cycle(db, market, 'test', 'other', 'BTC/USD', 'quote', qty=100000)
            failed[0] = True
            clock[0] += 1000
            bad = await cycle(db, market, 'test', 'c2', 'BTC/USDT', 'quote', qty=100000)
            assert not bad['outcomes'][0]['accepted'] and bad['state']['quotes'] == {}
            blocked = await cycle(db, market, 'test', 'c3', 'BTC/USDT', 'submit', qty=100000, order_id='blocked')
            assert not blocked['outcomes'][0]['accepted'] and not blocked['state']['pending']
            db.commit()
            assert spot.restore(db, 'test') == blocked['state']
        db.close()
    asyncio.run(run())


def test_snapshot_read_only_and_stale(tmp_path):
    class ReadOnly(DB):
        def execute(self, sql, args=()):
            assert 'FOR UPDATE' not in sql and not sql.startswith(('INSERT', 'UPDATE', 'CREATE'))
            return super().execute(sql, args)
    path = tmp_path / 'spot.sqlite'
    db = DB(path)
    spot.initialize(db, 'test')
    from backend.tests.test_spot_journal import event, quote
    spot.record(db, 'test', 'q', event('quote', q=quote(1000), now=1000))
    spot.record(db, 'test', 's', event('submit', order_id='s', symbol='BTC', qty=100000, now=1000))
    spot.record(db, 'test', 'f', event('fill', order_id='s', q=quote(1250), now=1250))
    db.commit()
    db.close()
    reader = ReadOnly(path)
    fresh = spot.snapshot(reader, 'test', 1250)
    assert fresh['equity'] is not None and fresh['quotes']
    stale = spot.snapshot(reader, 'test', 6251)
    assert stale['equity'] is None and not stale['quotes'] and stale['risk']['block'] == 'valuation unavailable'
    assert spot.snapshot(reader, 'test', 1250) == fresh
    reader.close()


def test_api_missing_configuration_fails_closed(monkeypatch):
    monkeypatch.setattr(api.config, 'URL', None)
    with pytest.raises(HTTPException) as exc:
        api.spot_snapshot()
    assert exc.value.status_code == 503


def test_delayed_fill_and_exit_during_stale_pause(tmp_path):
    async def run():
        db = DB(tmp_path / 'spot.sqlite')
        clock = [NOW]
        def respond(req):
            response = handler(req)
            payload = response.json()
            if req.url.path.endswith('Depth'):
                for book in payload['result'].values():
                    for side in ('bids', 'asks'):
                        for row in book[side]:
                            row[2] = clock[0] // 1000
            return httpx.Response(200, json=payload)
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            market = Kraken(client, lambda: clock[0])
            submitted = await cycle(db, market, 'test', 's', 'BTC/USDT', 'submit', qty=100000, order_id='entry')
            assert all(x['accepted'] for x in submitted['outcomes'])
            clock[0] += 1000
            filled = await cycle(db, market, 'test', 'f', 'BTC/USDT', 'fill', order_id='entry')
            assert filled['outcomes'][0]['accepted'] and filled['state']['positions']
            clock[0] += 4 * 3600000
            due = await cycle(db, market, 'test', 'm', 'BTC/USDT', 'monitor')
            assert due['state']['positions']['BTC']['exit_at'] == clock[0]
            assert due['state']['limits']['equity'] is None
            clock[0] += 1000
            closed = await cycle(db, market, 'test', 'x', 'BTC/USDT', 'exit', order_id='exit')
            assert closed['outcomes'][0]['accepted'] and not closed['state']['positions']
            assert closed['state']['fees'] > 0
        db.close()
    asyncio.run(run())


def test_metadata_tamper_fails_closed(tmp_path):
    async def run():
        db = DB(tmp_path / 'spot.sqlite')
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            market = Kraken(client, lambda: NOW)
            await cycle(db, market, 'test', 'one', 'BTC/USDT', 'quote', qty=100000)
            db.commit()
            db.execute('DELETE FROM spot_pairs WHERE trial=%s', ('test',))
            with pytest.raises(ValueError, match='metadata'):
                await cycle(db, market, 'test', 'one', 'BTC/USDT', 'quote', qty=100000)
            db.rollback()
            db.execute('DELETE FROM spot_cycles WHERE trial=%s', ('test',))
            with pytest.raises(ValueError, match='metadata'):
                await cycle(db, market, 'test', 'one', 'BTC/USDT', 'quote', qty=100000)
        db.close()
    asyncio.run(run())


def test_http_get_verified_snapshot(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from backend.main import app
    path = tmp_path / 'spot.sqlite'
    db = DB(path)
    spot.initialize(db, 'spot-9d')
    db.commit()
    db.close()
    monkeypatch.setattr(api.config, 'URL', 'mock')
    monkeypatch.setattr(api, 'database', lambda: DB(path))
    monkeypatch.setattr(api.time, 'time_ns', lambda: NOW * 1_000_000)
    client = TestClient(app)  # Do not start the application lifespan or network loop.
    response = client.get('/api/spot')
    assert response.status_code == 200
    assert response.json()['cash'] == 1000 * 10**10
    assert response.json()['equity'] == 1000 * 10**10


def test_rate_limit_and_rollback_retry(tmp_path):
    async def run():
        db = DB(tmp_path / 'spot.sqlite')
        now = [NOW]
        fail = [True]
        def respond(req):
            return httpx.Response(429, headers={'Retry-After': '1'}) if fail[0] else handler(req)
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            market = Kraken(client, lambda: now[0])
            result = await cycle(db, market, 'test', 'rate', 'BTC/USDT', 'quote', qty=100000)
            assert not result['outcomes'][0]['accepted'] and result['state']['quotes'] == {}
            db.rollback()
            fail[0] = False
            now[0] += 1000
            result = await cycle(db, market, 'test', 'rate', 'BTC/USDT', 'quote', qty=100000)
            assert result['outcomes'][0]['accepted']
        db.close()
    asyncio.run(run())


def test_risk_limit_and_fx_after_decision(tmp_path):
    async def run():
        db = DB(tmp_path / 'spot.sqlite')
        clock = [NOW]
        def respond(req):
            data = handler(req).json()
            if req.url.path.endswith('Depth'):
                for book in data['result'].values():
                    for side in ('bids', 'asks'):
                        for row in book[side]:
                            if req.url.params['pair'] != 'USDTUSD':
                                row[2] = clock[0] // 1000
                            # Change the FX book without advancing its event time.
                            if req.url.params['pair'] == 'USDTUSD' and clock[0] > NOW:
                                row[1] = '999'
            return httpx.Response(200, json=data)
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            market = Kraken(client, lambda: clock[0])
            result = await cycle(db, market, 'test', 'too-large', 'BTC/USDT', 'submit', qty=2000000, order_id='large')
            assert not result['outcomes'][-1]['accepted']
            assert result['outcomes'][-1]['reason'] == 'risk limit'
            market = Kraken(client, lambda: clock[0])
            submitted = await cycle(db, market, 'other', 'submit', 'BTC/USDT', 'submit', qty=100000, order_id='buy')
            assert submitted['outcomes'][-1]['accepted']
            clock[0] += 1000
            filled = await cycle(db, market, 'other', 'fill', 'BTC/USDT', 'fill', order_id='buy')
            assert not filled['outcomes'][-1]['accepted'] and not filled['state']['positions']
        db.close()
    asyncio.run(run())


def test_full_reopen_api_expiry_and_tampering(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from backend.main import app
    path = tmp_path / 'spot.sqlite'
    clock = [NOW]
    def respond(req):
        payload = handler(req).json()
        if req.url.path.endswith('Depth'):
            for book in payload['result'].values():
                for side in ('bids', 'asks'):
                    for row in book[side]:
                        row[2] = clock[0] // 1000
        return httpx.Response(200, json=payload)
    async def populate():
        db = DB(path)
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            market = Kraken(client, lambda: clock[0])
            result = await cycle(db, market, 'spot-9d', 'submit', 'BTC/USDT', 'submit', qty=100000, order_id='buy')
            assert result['outcomes'][-1]['accepted']
            clock[0] += 1000
            result = await cycle(db, market, 'spot-9d', 'fill', 'BTC/USDT', 'fill', order_id='buy')
            assert result['outcomes'][-1]['accepted']
            db.commit()
        db.close()
    asyncio.run(populate())
    monkeypatch.setattr(api.config, 'URL', 'mock')
    monkeypatch.setattr(api, 'database', lambda: DB(path))
    monkeypatch.setattr(api.time, 'time_ns', lambda: clock[0] * 1_000_000)
    client = TestClient(app)
    response = client.get('/api/spot')
    assert response.status_code == 200
    data = response.json()
    assert data['positions']['BTC']['qty'] == 100000
    assert data['cash'] < 1000 * 10**10 and data['fees'] > 0
    assert data['quotes']['BTC']['bid_cents'] == 9801
    assert data['quotes']['BTC']['ask_cents'] == 10100
    assert data['equity'] is not None and data['history'][0]['kind'] == 'fill'
    clock[0] += 5001
    data = client.get('/api/spot').json()
    assert data['equity'] is None and data['quotes'] == {}
    db = DB(path)
    db.execute('UPDATE spot_journal SET outcome=%s WHERE seq=%s', ('{}', 1))
    db.commit()
    db.close()
    assert client.get('/api/spot').status_code == 503


def test_open_position_outage_blocks_other_symbol(tmp_path):
    async def run():
        db = DB(tmp_path / 'spot.sqlite')
        clock = [NOW]
        fail = [False]
        def respond(req):
            if fail[0]:
                return httpx.Response(503)
            if req.url.params['pair'] == 'ETHUSD':
                pair = 'ETH/USD'
                if req.url.path.endswith('AssetPairs'):
                    result = {pair: {'status': 'online', 'tick_size': '0.01', 'lot_decimals': 6,
                                     'base': 'ETH', 'quote': 'USD', 'lot_multiplier': 1,
                                     'ordermin': '0.000001', 'costmin': '1'}}
                else:
                    result = {pair: {'bids': [['99.00', '10', clock[0] // 1000]],
                                     'asks': [['100.00', '10', clock[0] // 1000]]}}
                return httpx.Response(200, json={'error': [], 'result': result})
            payload = handler(req).json()
            if req.url.path.endswith('Depth'):
                for book in payload['result'].values():
                    for side in ('bids', 'asks'):
                        for row in book[side]:
                            row[2] = clock[0] // 1000
            return httpx.Response(200, json=payload)
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            market = Kraken(client, lambda: clock[0])
            await cycle(db, market, 'test', 's', 'BTC/USDT', 'submit', qty=100000, order_id='buy')
            clock[0] += 1000
            filled = await cycle(db, market, 'test', 'f', 'BTC/USDT', 'fill', order_id='buy')
            assert filled['state']['positions']
            fail[0] = True
            clock[0] += 1000
            outage = await cycle(db, market, 'test', 'o', 'BTC/USDT', 'quote', qty=100000)
            assert not outage['state']['quotes']
            fail[0] = False
            clock[0] += 1000
            blocked = await cycle(db, market, 'test', 'e', 'ETH/USD', 'submit', qty=100000, order_id='eth')
            assert not blocked['outcomes'][-1]['accepted']
            assert not blocked['state']['pending'] and 'BTC' in blocked['state']['positions']
        db.close()
    asyncio.run(run())


def test_new_exit_signal_and_held_submit_preserve_quote(tmp_path):
    async def run():
        db = DB(tmp_path / 'spot.sqlite')
        clock = [NOW]
        calls = []
        def respond(req):
            calls.append(req)
            payload = handler(req).json()
            if req.url.path.endswith('Depth'):
                for book in payload['result'].values():
                    for side in ('bids', 'asks'):
                        for row in book[side]:
                            row[2] = clock[0] // 1000
                            if req.url.params['pair'] == 'XBTUSDT' and clock[0] >= NOW + 2000:
                                row[0] = '80.00' if side == 'bids' else '81.00'
                        # One level avoids duplicate prices.
                        book[side] = book[side][:1]
            return httpx.Response(200, json=payload)
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            market = Kraken(client, lambda: clock[0])
            await cycle(db, market, 'test', 's', 'BTC/USDT', 'submit', qty=100000, order_id='buy')
            clock[0] += 1000
            filled = await cycle(db, market, 'test', 'f', 'BTC/USDT', 'fill', order_id='buy')
            count = len(calls)
            blocked = await cycle(db, market, 'test', 'again', 'BTC/USDT', 'submit', qty=100000, order_id='again')
            assert len(calls) == count and not blocked['outcomes'][0]['accepted']
            assert blocked['state']['quotes'] == filled['state']['quotes']
            clock[0] += 1000
            observed = await cycle(db, market, 'test', 'stop', 'BTC/USDT', 'exit', order_id='sell')
            assert observed['outcomes'][0]['accepted']
            assert observed['state']['positions']['BTC']['exit_at'] == clock[0]
            assert observed['state']['quotes']['BTC']['bid_cents'] == 7920
            assert spot.snapshot(db, 'test', clock[0])['equity'] is not None
            clock[0] += 1000
            sold = await cycle(db, market, 'test', 'sell', 'BTC/USDT', 'exit', order_id='sell')
            assert sold['outcomes'][0]['accepted'] and not sold['state']['positions']
        db.close()
    asyncio.run(run())


@pytest.mark.parametrize('mode', ['stable', 'depeg', 'unavailable'])
def test_other_usdt_fx_refresh(tmp_path, mode):
    async def run():
        db = DB(tmp_path / 'spot.sqlite')
        clock = [NOW]
        def respond(req):
            name = req.url.params['pair']
            if mode == 'unavailable' and name == 'XBTUSDT' and clock[0] >= NOW + 2000:
                return httpx.Response(503)
            if name == 'ETHUSDT':
                pair = 'ETH/USDT'
                if req.url.path.endswith('AssetPairs'):
                    result = {pair: {'status': 'online', 'tick_size': '0.01', 'lot_decimals': 6,
                                     'base': 'ETH', 'quote': 'USDT', 'lot_multiplier': 1,
                                     'ordermin': '0.000001', 'costmin': '1'}}
                else:
                    result = {pair: {'bids': [['99.00', '10', clock[0] // 1000]],
                                     'asks': [['100.00', '10', clock[0] // 1000]]}}
                return httpx.Response(200, json={'error': [], 'result': result})
            payload = handler(req).json()
            if req.url.path.endswith('Depth'):
                for book in payload['result'].values():
                    for side in ('bids', 'asks'):
                        for row in book[side]:
                            row[2] = clock[0] // 1000
                            if mode == 'depeg' and name == 'USDTUSD' and clock[0] >= NOW + 2000:
                                row[0] = '0.80' if side == 'bids' else '0.81'
            return httpx.Response(200, json=payload)
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            market = Kraken(client, lambda: clock[0])
            await cycle(db, market, 'test', 's', 'BTC/USDT', 'submit', qty=100000, order_id='buy')
            clock[0] += 1000
            bought = await cycle(db, market, 'test', 'f', 'BTC/USDT', 'fill', order_id='buy')
            assert bought['state']['positions'] and bought['state']['quotes']['BTC']
            clock[0] += 1000
            other = await cycle(db, market, 'test', 'eth', 'ETH/USDT', 'submit', qty=100000, order_id='eth')
            if mode == 'stable':
                assert other['outcomes'][-1]['accepted']
                assert other['state']['quotes']['BTC']['bid_qty'] == 100000
                clock[0] += 1000
                filled = await cycle(db, market, 'test', 'eth-fill', 'ETH/USDT', 'fill', order_id='eth')
                assert filled['outcomes'][-1]['accepted']
                assert set(filled['state']['positions']) == {'BTC', 'ETH'}
            elif mode == 'depeg':
                assert other['state']['positions']['BTC']['exit_at'] == clock[0]
                assert not other['outcomes'][-1]['accepted'] and not other['state']['pending']
            else:
                assert 'BTC' not in other['state']['quotes']
                assert not other['outcomes'][-1]['accepted'] and not other['state']['pending']
        db.close()
    asyncio.run(run())


def test_outage_recovery_does_not_advance_market_watermark(tmp_path):
    async def run():
        db = DB(tmp_path / 'spot.sqlite')
        clock, fail = [NOW], [False]
        def respond(req):
            if fail[0]:
                return httpx.Response(503)
            payload = handler(req).json()
            if req.url.path.endswith('Depth'):
                for book in payload['result'].values():
                    for side in ('bids', 'asks'):
                        for row in book[side]:
                            row[2] = clock[0] // 1000
            return httpx.Response(200, json=payload)
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            market = Kraken(client, lambda: clock[0])
            await cycle(db, market, 'test', 'q', 'BTC/USDT', 'quote', qty=100000)
            clock[0] += 1100
            fail[0] = True
            bad = await cycle(db, market, 'test', 'outage', 'BTC/USDT', 'quote', qty=100000)
            assert not bad['state']['quotes']
            assert bad['state']['last']['BTC']['event_ms'] == NOW
            fail[0] = False
            clock[0] += 100
            recovered = await cycle(db, market, 'test', 'recover', 'BTC/USDT', 'quote', qty=100000)
            assert recovered['outcomes'][-1]['accepted']
            assert recovered['state']['quotes']['BTC']['event_ms'] == NOW + 1000
        db.close()
    asyncio.run(run())


def test_fx_invalidation_same_second_recovery(tmp_path):
    async def run():
        db = DB(tmp_path / 'spot.sqlite')
        clock, serial = [NOW], [0]
        def respond(req):
            name = req.url.params['pair']
            if name == 'ETHUSDT':
                pair = 'ETH/USDT'
                if req.url.path.endswith('AssetPairs'):
                    result = {pair: {'status': 'online', 'tick_size': '0.01', 'lot_decimals': 6,
                                     'base': 'ETH', 'quote': 'USDT', 'lot_multiplier': 1,
                                     'ordermin': '0.000001', 'costmin': '1'}}
                else:
                    result = {pair: {'bids': [['99.00', '10', clock[0] // 1000]],
                                     'asks': [['100.00', '10', clock[0] // 1000]]}}
                return httpx.Response(200, json={'error': [], 'result': result})
            payload = handler(req).json()
            if req.url.path.endswith('Depth'):
                serial[0] += 1
                for book in payload['result'].values():
                    for side in ('bids', 'asks'):
                        for row in book[side]:
                            row[2] = clock[0] // 1000
                            if name == 'USDTUSD':
                                row[1] = str(1000 + serial[0])
            return httpx.Response(200, json=payload)
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            market = Kraken(client, lambda: clock[0])
            await cycle(db, market, 'test', 'submit', 'BTC/USDT', 'submit', qty=100000, order_id='buy')
            clock[0] += 1000
            await cycle(db, market, 'test', 'fill', 'BTC/USDT', 'fill', order_id='buy')
            clock[0] += 1100
            invalidated = await cycle(db, market, 'test', 'eth', 'ETH/USDT', 'quote', qty=100000)
            assert 'BTC' not in invalidated['state']['quotes']
            assert invalidated['state']['last']['BTC']['event_ms'] == NOW + 1000
            clock[0] += 100
            recovered = await cycle(db, market, 'test', 'btc', 'BTC/USDT', 'quote', qty=100000)
            assert recovered['outcomes'][-1]['accepted']
            assert recovered['state']['quotes']['BTC']['event_ms'] == NOW + 2000
        db.close()
    asyncio.run(run())


def test_invalid_precondition_does_not_bind_pair(tmp_path):
    async def run():
        db = DB(tmp_path / 'spot.sqlite')
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            market = Kraken(client, lambda: NOW)
            with pytest.raises(ValueError, match='unknown pending'):
                await cycle(db, market, 'test', 'bad', 'BTC/USDT', 'fill', order_id='missing')
            assert db.execute('SELECT count(*) FROM spot_pairs').fetchone()[0] == 0
        db.close()
    asyncio.run(run())

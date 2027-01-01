import asyncio
from functools import wraps
from decimal import Decimal as D
import httpx
import pytest
from backend.providers.kraken import Kraken, MarketDataError

NOW = 1_700_000_000_000


def run_async(fn):
    @wraps(fn)
    def run(*args, **kwargs):
        return asyncio.run(fn(*args, **kwargs))
    return run


def handler(request):
    assert request.method == 'GET'
    assert request.url.host == 'api.kraken.com' and request.url.scheme == 'https'
    pair = request.url.params['pair']
    assert request.url.params['assetVersion'] == '1'
    display = {'XBTUSDT': 'BTC/USDT', 'USDTUSD': 'USDT/USD'}[pair]
    if request.url.path.endswith('AssetPairs'):
        result = {display: {'status': 'online', 'tick_size': '0.01', 'lot_decimals': 6,
                            'base': display.split('/')[0], 'quote': display.split('/')[1],
                            'lot_multiplier': 1, 'ordermin': '0.000001', 'costmin': '1'}}
    else:
        result = {display: {'bids': [['99.00', '1', NOW // 1000], ['98.00', '2', NOW // 1000]],
                            'asks': [['100.00', '1', NOW // 1000], ['101.00', '2', NOW // 1000]]}}
        if pair == 'USDTUSD':
            result[display] = {'bids': [['0.99', '1000', NOW // 1000]], 'asks': [['1.01', '1000', NOW // 1000]]}
    return httpx.Response(200, json={'error': [], 'result': result})


@run_async
async def test_preflight_depth_fx_and_freshness():
    now = [NOW]
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        k = Kraken(client, lambda: now[0])
        rules = await k.rules('BTC/USDT')
        book = await k.book('BTC/USDT')
        fx = await k.book('USDT/USD')
        buy = k.preflight(rules, book, 1_500_000, 'buy', fx=fx, depeg_threshold=D('0.005'))
        assert buy['quote_total'] == D('150.5')
        assert buy['usd_total'] == D('152.005')
        assert buy['depeg_alert']
        assert k.preflight(rules, book, 1_500_000, 'sell', fx=fx)['usd_total'] == D('146.52')
        with pytest.raises(MarketDataError, match='insufficient depth'):
            k.preflight(rules, book, 4_000_000, 'buy', fx=fx)
        now[0] += 5001
        with pytest.raises(MarketDataError, match='stale'):
            k.preflight(rules, book, 1_000_000, 'buy', fx=fx)


@run_async
async def test_cooldown_and_recovery():
    now = [NOW]
    calls = []
    def respond(request):
        calls.append(1)
        return httpx.Response(429, headers={'Retry-After': '2'}) if len(calls) == 1 else handler(request)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        k = Kraken(client, lambda: now[0])
        with pytest.raises(MarketDataError, match='rate limited'):
            await k.rules('BTC/USDT')
        with pytest.raises(MarketDataError, match='cooldown'):
            await k.rules('BTC/USDT')
        assert len(calls) == 1
        now[0] += 2000
        assert (await k.rules('BTC/USDT')).tick == D('0.01')


@run_async
async def test_malformed_and_precision():
    def bad(request):
        response = handler(request)
        data = response.json()
        data['result']['BTC/USDT']['tick_size'] = 'NaN'
        return httpx.Response(200, json=data)
    async with httpx.AsyncClient(transport=httpx.MockTransport(bad)) as client:
        with pytest.raises(MarketDataError):
            await Kraken(client, lambda: NOW).rules('BTC/USDT')


def response_for(pair, kind='rules'):
    base, quote = pair.split('/')
    if kind == 'rules':
        return {'error': [], 'result': {pair: {'base': base, 'quote': quote, 'status': 'online',
                'tick_size': '0.01', 'lot_decimals': 6, 'lot_multiplier': 1,
                'ordermin': '0.000001', 'costmin': '1'}}}
    return {'error': [], 'result': {pair: {'bids': [['99.00', '1', NOW // 1000], ['98.00', '2', NOW // 1000]],
              'asks': [['100.00', '1', NOW // 1000], ['101.00', '2', NOW // 1000]]}}}


@pytest.mark.parametrize('pair', [f'{b}/{q}' for b in ('BTC', 'ETH', 'SOL') for q in ('USD', 'USDT')])
@run_async
async def test_supported_pairs(pair):
    def respond(req):
        assert req.url.params['pair'] == pair.replace('/', '').replace('BTC', 'XBT')
        return httpx.Response(200, json=response_for(pair, 'rules' if req.url.path.endswith('AssetPairs') else 'book'))
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        k = Kraken(client, lambda: NOW)
        assert (await k.rules(pair)).pair == pair
        assert (await k.book(pair)).pair == pair


@pytest.mark.parametrize('field,value', [('base','XBT'), ('quote','EUR'), ('status','cancel_only'),
 ('tick_size','0'), ('tick_size','1e-3'), ('tick_size','1_000'), ('lot_decimals',True),
 ('lot_multiplier',2), ('ordermin','NaN'), ('costmin','-1')])
@run_async
async def test_bad_rules(field, value):
    data = response_for('BTC/USD')
    data['result']['BTC/USD'][field] = value
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=data))) as client:
        with pytest.raises(MarketDataError):
            await Kraken(client, lambda: NOW).rules('BTC/USD')


@pytest.mark.parametrize('bids,asks', [
 ([], [['100','1',NOW//1000]]),
 ([['100','1',NOW//1000]], [['100','1',NOW//1000]]),
 ([['98','1',NOW//1000],['99','1',NOW//1000]], [['100','1',NOW//1000]]),
 ([['99','1',NOW//1000],['99','2',NOW//1000]], [['100','1',NOW//1000]]),
 ([['99','0',NOW//1000]], [['100','1',NOW//1000]]),
 ([['99','1',NOW//1000+1]], [['100','1',NOW//1000]]),
 ([['99','1',NOW//1000-6]], [['100','1',NOW//1000]]),
])
@run_async
async def test_bad_books(bids, asks):
    data = {'error': [], 'result': {'BTC/USD': {'bids': bids, 'asks': asks}}}
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=data))) as client:
        with pytest.raises(MarketDataError):
            await Kraken(client, lambda: NOW).book('BTC/USD')


@run_async
async def test_preflight_limits_staleness_and_supersession():
    data = response_for('BTC/USD', 'book')
    data['result']['BTC/USD']['asks'][1][2] -= 6
    def respond(req):
        return httpx.Response(200, json=response_for('BTC/USD') if req.url.path.endswith('AssetPairs') else data)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        k = Kraken(client, lambda: NOW)
        rules, book = await k.rules('BTC/USD'), await k.book('BTC/USD')
        assert k.preflight(rules, book, 1_000_000, 'buy')['event_ms'] == NOW
        for qty, kwargs in [(1, {}), (10**18+1, {}), (1_000_000, {'max_spread': D('0.1')}),
                            (1_000_000, {'max_usd': D('99')}), (1_000_000, {'fx': book}),
                            (1_500_000, {})]:
            with pytest.raises(MarketDataError):
                k.preflight(rules, book, qty, 'buy', **kwargs)
        with pytest.raises(MarketDataError, match='duplicate'):
            await k.book('BTC/USD')
        with pytest.raises(MarketDataError, match='invalidated'):
            k.preflight(rules, book, 1_000_000, 'buy')


@pytest.mark.parametrize('content,status', [(b'{',200), (b'{"error":[],"error":[],"result":{}}',200),
 (b'{"error":["EService:Throttled"],"result":{}}',200), (b'error',500)])
@run_async
async def test_bad_response_invalidates(content, status):
    calls = [0]
    def respond(req):
        calls[0] += 1
        if calls[0] <= 2:
            return httpx.Response(200, json=response_for('BTC/USD', 'rules' if calls[0] == 1 else 'book'))
        return httpx.Response(status, content=content)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        k = Kraken(client, lambda: NOW)
        rules, book = await k.rules('BTC/USD'), await k.book('BTC/USD')
        with pytest.raises(MarketDataError):
            await k.rules('BTC/USD')
        with pytest.raises(MarketDataError):
            k.preflight(rules, book, 1_000_000, 'buy')


@run_async
async def test_fx_depth_threshold_and_missing():
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        k = Kraken(client, lambda: NOW)
        rules, book, fx = await k.rules('BTC/USDT'), await k.book('BTC/USDT'), await k.book('USDT/USD')
        with pytest.raises(MarketDataError, match='missing FX'):
            k.preflight(rules, book, 1_000_000, 'buy')
        assert not k.preflight(rules, book, 1_000_000, 'buy', fx=fx)['depeg_alert']
        assert k.preflight(rules, book, 1_000_000, 'buy', fx=fx, depeg_threshold=D('0.009'))['depeg_alert']


@pytest.mark.parametrize('field,value,qty,expected', [
 ('tick_size','0.03',1_000_000,'tick'),
 ('lot_decimals',5,1001,'quantity'),
 ('ordermin','2',1_000_000,'quantity'),
 ('costmin','100.01',1_000_000,'minimum cost'),
 ('costmin','100',1_000_000,None),
])
@run_async
async def test_preflight_rules_boundaries(field, value, qty, expected):
    def respond(req):
        is_rules = req.url.path.endswith('AssetPairs')
        data = response_for('BTC/USD', 'rules' if is_rules else 'book')
        if is_rules:
            data['result']['BTC/USD'][field] = value
        return httpx.Response(200, json=data)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        k = Kraken(client, lambda: NOW)
        rules, book = await k.rules('BTC/USD'), await k.book('BTC/USD')
        if expected:
            with pytest.raises(MarketDataError, match=expected):
                k.preflight(rules, book, qty, 'buy')
        else:
            result = k.preflight(rules, book, qty, 'buy')
            assert result['quote_total'] == D('100') and result['fx_rate'] is None
            assert result['pair'] == 'BTC/USD' and result['side'] == 'buy' and result['rules_received_ms'] == NOW


@pytest.mark.parametrize('mode', ['insufficient', 'stale'])
@run_async
async def test_fx_consumed_depth_failure(mode):
    def respond(req):
        pair = 'USDT/USD' if req.url.params['pair'] == 'USDTUSD' else 'BTC/USDT'
        if req.url.path.endswith('AssetPairs'):
            return httpx.Response(200, json=response_for(pair))
        data = response_for(pair, 'book')
        if pair == 'USDT/USD':
            data['result'][pair] = {'bids': [['0.99','1000',NOW//1000]],
                'asks': [['1.01','50',NOW//1000], ['1.02', '10' if mode == 'insufficient' else '100', NOW//1000-6]]}
        return httpx.Response(200, json=data)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        k = Kraken(client, lambda: NOW)
        rules, book, fx = await k.rules('BTC/USDT'), await k.book('BTC/USDT'), await k.book('USDT/USD')
        with pytest.raises(MarketDataError, match='insufficient' if mode == 'insufficient' else 'stale'):
            k.preflight(rules, book, 1_000_000, 'buy', fx=fx)


@run_async
async def test_timeout_and_body_cooldown_recovery():
    now, calls = [NOW], [0]
    def respond(req):
        calls[0] += 1
        if calls[0] == 1:
            raise httpx.ReadTimeout('timeout', request=req)
        if calls[0] == 2:
            return httpx.Response(200, json={'error':['EService:Throttled'], 'result':{}})
        return httpx.Response(200, json=response_for('BTC/USD'))
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        k = Kraken(client, lambda: now[0])
        with pytest.raises(MarketDataError, match='unavailable'):
            await k.rules('BTC/USD')
        with pytest.raises(MarketDataError):
            await k.rules('BTC/USD')
        with pytest.raises(MarketDataError, match='cooldown'):
            await k.rules('BTC/USD')
        now[0] += 60000
        assert (await k.rules('BTC/USD')).pair == 'BTC/USD'


@run_async
async def test_per_side_regression():
    now = [NOW + 3000]
    data = response_for('BTC/USD', 'book')
    data['result']['BTC/USD']['bids'][0][2] += 2
    data['result']['BTC/USD']['asks'][0][2] += 1
    def respond(req):
        return httpx.Response(200, json=data)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        k = Kraken(client, lambda: now[0])
        await k.book('BTC/USD')
        data['result']['BTC/USD']['bids'][0][2] -= 1
        data['result']['BTC/USD']['asks'][0][2] += 1
        with pytest.raises(MarketDataError, match='regressing'):
            await k.book('BTC/USD')


@run_async
async def test_overlapping_refresh_serialized_and_latest_wins():
    entered, release = asyncio.Event(), asyncio.Event()
    calls = [0]
    async def respond(req):
        calls[0] += 1
        current = calls[0]
        if current == 1:
            entered.set()
            await release.wait()
        data = response_for('BTC/USD')
        data['result']['BTC/USD']['tick_size'] = '0.01' if current == 1 else '0.02'
        return httpx.Response(200, json=data)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        k = Kraken(client, lambda: NOW)
        first = asyncio.create_task(k.rules('BTC/USD'))
        await entered.wait()
        second = asyncio.create_task(k.rules('BTC/USD'))
        await asyncio.sleep(0)
        assert calls[0] == 1
        release.set()
        old, new = await asyncio.gather(first, second)
        assert old.tick == D('0.01') and new.tick == D('0.02')
        assert k.current_rules['BTC/USD'] is new


@pytest.mark.parametrize('pair', ['BTC/USD', 'USDT/USD'])
@run_async
async def test_deep_level_regression_removal_reappearance_and_recovery(pair):
    now = [NOW + 4000]
    data = response_for(pair, 'book')
    for side in ('bids', 'asks'):
        for row in data['result'][pair][side]:
            row[2] += 2
    def respond(req):
        return httpx.Response(200, json=data)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        k = Kraken(client, lambda: now[0])
        await k.book(pair)
        levels = data['result'][pair]['bids']
        removed = levels.pop()
        levels[0][1] = '1.1'
        await k.book(pair)
        removed[2] -= 1
        levels.append(removed)
        levels[0][1] = '1.2'
        with pytest.raises(MarketDataError, match='regressing level'):
            await k.book(pair)
        removed[2] += 1
        assert (await k.book(pair)).bids[1][2] == NOW // 1000 + 2


@pytest.mark.parametrize('pair', ['BTC/USD', 'USDT/USD'])
@run_async
async def test_nonconsecutive_replay_and_recovery(pair):
    data = response_for(pair, 'book')
    def respond(req):
        return httpx.Response(200, json=data)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        k = Kraken(client, lambda: NOW)
        await k.book(pair)
        level = data['result'][pair]['bids'][0]
        level[1] = '2'
        await k.book(pair)
        level[1] = '1'
        with pytest.raises(MarketDataError, match='replayed'):
            await k.book(pair)
        level[1] = '3'
        assert (await k.book(pair)).bids[0][1] == D('3')


@run_async
async def test_level_watermark_pruned_after_freshness_window():
    now = [NOW]
    data = response_for('BTC/USD', 'book')
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=data))) as client:
        k = Kraken(client, lambda: now[0])
        await k.book('BTC/USD')
        assert ('bid', D('98')) in k.watermarks['BTC/USD']
        now[0] += 6000
        data['result']['BTC/USD'] = {'bids': [['97','1',now[0]//1000]],
                                    'asks': [['101','1',now[0]//1000]]}
        await k.book('BTC/USD')
        assert ('bid', D('98')) not in k.watermarks['BTC/USD']
        assert ('bid', D('97')) in k.watermarks['BTC/USD']

import asyncio
import copy
import json

import pytest

from backend import config
from backend.database import repositories as repo
from backend.history import digest
from backend.replay import replay_cycles, replay_scans, main
from backend.services import market_scanner as scanner
from backend.strategies.screen import select
from backend.tests.test_scanner import pair


class Response:
    def __init__(self, data):
        self.data = data
    def raise_for_status(self):
        pass
    def json(self):
        return self.data


class Client:
    async def get(self, url, params=None):
        if 'pools' in url:
            return Response({'data': []})
        if 'token-profiles' in url:
            return Response([{'chainId': 'solana', 'tokenAddress': 'mint'}])
        return Response([pair, dict(pair, private='secret'), 'malformed'])


def captured(monkeypatch):
    async def pools(fetch):
        return []
    async def profiles(fetch):
        return [{'chainId': 'solana', 'tokenAddress': 'mint'}]
    async def tokens(fetch, mints):
        return await fetch('Tokens', 'fixture')
    monkeypatch.setattr(scanner.raydium, 'pools', pools)
    monkeypatch.setattr(scanner.dex, 'profiles', profiles)
    monkeypatch.setattr(scanner.dex, 'tokens', tokens)
    monkeypatch.setattr(scanner.time, 'time', lambda: 1800000000)
    return asyncio.run(scanner._collect(Client()))


def test_capture_replay_and_tampering(monkeypatch):
    snapshot, record = captured(monkeypatch)
    assert len(record['inputs']) == 3
    assert 'secret' not in json.dumps(record)
    assert snapshot == asyncio.run(scanner.collect(Client()))
    assert replay_scans([record]) == replay_scans([copy.deepcopy(record)])
    assert replay_scans([record])[0]['status'] == 'match'
    for mutate in ('digest', 'future', 'missing', 'version', 'expected'):
        bad = copy.deepcopy(record)
        if mutate == 'digest': bad['inputs'][0]['pair']['marketCap'] = 0
        if mutate == 'future': bad['inputs'][0]['received_ms'] += 1
        if mutate == 'missing': del bad['inputs']
        if mutate == 'version': bad['version'] = 2
        if mutate == 'expected': bad['expected']['rows'] = []
        if mutate != 'digest': bad['digest'] = digest(bad)
        with pytest.raises(ValueError): replay_scans([bad])
    with pytest.raises(ValueError): replay_scans([record, record])


def test_persistence_atomic_gap_and_bound(monkeypatch, tmp_path):
    monkeypatch.setattr(config, 'URL', None)
    monkeypatch.setattr(config, 'SQLITE_PATH', tmp_path / 'history.db')
    repo.init()
    snapshot, record = captured(monkeypatch)
    repo.save({'ts': 1, 'rows': [], 'errors': ['failed']})
    repo.save(snapshot, record)
    records = repo.export_history(0, snapshot['ts'], 10)
    assert [r['status'] for r in replay_scans(records)] == ['gap', 'match']
    assert len(repo.export_history(0, snapshot['ts'], 1)) == 1
    with pytest.raises(ValueError): repo.save({'ts': 2}, record)
    assert [r['ts'] for r in repo.recent()] == [snapshot['ts'], 1]


def test_cycles_duplicate_future_and_cli(tmp_path):
    raw = {'order_id': 'one', 'now': 1800000000000, 'quotes': {}}
    assert replay_cycles([raw]) == replay_cycles([copy.deepcopy(raw)])
    with pytest.raises(ValueError): replay_cycles([raw, raw])
    future = dict(raw, quotes={'AAPL': dict(event_ms=raw['now'] + 1, received_ms=raw['now'] + 1,
                 bid_cents=100, ask_cents=101, bid_micros=100, ask_micros=100,
                 fee_cents=0, slip_bps=0)})
    with pytest.raises(ValueError): replay_cycles([future])
    path = tmp_path / 'cycles.jsonl'
    path.write_text(json.dumps(raw) + '\n')
    assert main(['cycles', str(path)]) == 0


def test_gap_bypass_source_and_asof(monkeypatch):
    _, one = captured(monkeypatch)
    two = copy.deepcopy(one)
    two['decision_ms'] += 1000
    two['expected']['ts'] += 1000
    two['expected']['rows'] = select([(i['received_ms'], i['pair']) for i in two['inputs']], two['decision_ms'])
    two['digest'] = digest(two)
    baseline = replay_scans([one, two])
    assert replay_scans([one]) == baseline[:1]
    changed = copy.deepcopy(two)
    changed['inputs'][0]['pair']['marketCap'] = 0
    assert replay_scans([one]) == baseline[:1]
    with pytest.raises(ValueError): replay_scans([one, changed])
    bad = copy.deepcopy(one)
    bad['gap'] = 'missing_input'
    with pytest.raises(ValueError): replay_scans([bad])
    bad = copy.deepcopy(one)
    bad['inputs'][0]['received_ms'] -= 1
    bad['digest'] = digest(bad)
    with pytest.raises(ValueError): replay_scans([bad])


def test_malformed_and_partial(monkeypatch):
    _, record = captured(monkeypatch)
    assert record['inputs'][-1]['pair'] == []
    record['errors'].append('Pools TimeoutException')
    record['expected']['errors'].insert(0, 'Pools TimeoutException')
    record['digest'] = digest(record)
    assert replay_scans([record])[0]['status'] == 'partial'
    with pytest.raises(ValueError): replay_cycles([{'order_id': 'x', 'now': 1, 'quotes': None}])


def test_valid_future_perturbation(monkeypatch):
    _, first = captured(monkeypatch)
    later = copy.deepcopy(first)
    later['decision_ms'] += 1000
    later['expected']['ts'] += 1000
    later['expected']['rows'] = select([(i['received_ms'], i['pair']) for i in later['inputs']], later['decision_ms'])
    later['digest'] = digest(later)
    altered = copy.deepcopy(later)
    for item in altered['inputs'][:2]:
        item['pair']['marketCap'] = 0
    altered['expected']['rows'] = select([(i['received_ms'], i['pair']) for i in altered['inputs']], altered['decision_ms'])
    altered['digest'] = digest(altered)
    a, b = replay_scans([first, later]), replay_scans([first, altered])
    assert a[:1] == b[:1] == replay_scans([first])
    assert a[1]['rows'] != b[1]['rows']


def test_cycle_scenario_and_execution_times():
    from dataclasses import asdict
    from backend.trading.risk_demo import scenario
    raw = [asdict(c) for c in scenario()]
    result = replay_cycles(raw)
    assert result == replay_cycles(copy.deepcopy(raw))
    buy = result[1]['events'][0]
    assert buy[0] == 'BUY'
    fill = buy[1]
    assert fill['decision_ms'] < fill['event_ms'] <= fill['received_ms'] <= fill['match_ms']
    assert result[1]['balance']['cash'] < result[0]['balance']['cash']
    assert result[3]['equity'] is None
    sell = next(event for event in result[4]['events'] if event[0] == 'SELL')
    assert sell[2]['decision_ms'] < sell[2]['event_ms'] <= sell[2]['received_ms'] <= sell[2]['match_ms']
    assert result[-1]['balance']['positions'] == {}
    altered = copy.deepcopy(raw)
    altered[-1]['quotes']['AAPL']['bid_cents'] = 8000
    altered[-1]['quotes']['AAPL']['ask_cents'] = 8000
    changed = replay_cycles(altered)
    assert changed[:-1] == result[:-1]
    assert changed[-1]['balance']['cash'] < result[-1]['balance']['cash']
    missing = copy.deepcopy(raw[:2])
    missing[1]['quotes'] = {}
    assert all(e[0] != 'BUY' for e in replay_cycles(missing)[1]['events'])
    stale = copy.deepcopy(raw[:2])
    stale[1]['quotes']['AAPL']['event_ms'] = raw[0]['now']
    assert all(e[0] != 'BUY' for e in replay_cycles(stale)[1]['events'])
    repeated = copy.deepcopy(raw[:2])
    repeated[1]['order_id'] = repeated[0]['order_id']
    with pytest.raises(ValueError): replay_cycles(repeated)


def test_real_fetch_projection_and_failure(monkeypatch):
    import httpx
    def handler(request):
        url = str(request.url)
        if 'token-profiles' in url:
            return httpx.Response(200, json=[{'chainId': 'solana', 'tokenAddress': 'mint'}])
        if 'tokens/v1' in url:
            return httpx.Response(200, json=[pair, dict(pair, liquidity=['bad']), None])
        return httpx.Response(503)
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await scanner._collect(client)
    monkeypatch.setattr(scanner.time, 'time', lambda: 1800000000)
    snapshot, record = asyncio.run(run())
    assert any('Raydium HTTPStatusError' == e for e in snapshot['errors'])
    assert replay_scans([record])[0]['status'] == 'partial'
    assert any('invalid_liquidity' in e for e in snapshot['errors'])
    assert any('invalid_item' in e for e in snapshot['errors'])


def test_sqlite_insert_failure_rolls_back(monkeypatch, tmp_path):
    import sqlite3
    monkeypatch.setattr(config, 'URL', None)
    monkeypatch.setattr(config, 'SQLITE_PATH', tmp_path / 'rollback.db')
    repo.init()
    snapshot, record = captured(monkeypatch)
    with sqlite3.connect(config.SQLITE_PATH) as db:
        db.execute('INSERT INTO scan_inputs VALUES (?, ?)', (snapshot['ts'], '{}'))
    with pytest.raises(sqlite3.IntegrityError): repo.save(snapshot, record)
    assert repo.recent() == []
    for bounds in ((-1, 2, 1), (2, 1, 1), (0, 1, 0), (0, 1, 10001), (False, 1, 1)):
        with pytest.raises(ValueError): repo.export_history(*bounds)


def test_postgres_sql_placeholders_and_commit(monkeypatch):
    class Fake:
        def __init__(self): self.calls, self.commits = [], 0
        def execute(self, sql, params=None):
            self.calls.append((sql, params))
            return self
        def commit(self): self.commits += 1
        def close(self): pass
        def fetchall(self): return []
    db = Fake()
    monkeypatch.setattr(config, 'URL', 'postgresql://fixture')
    monkeypatch.setattr(repo, 'database', lambda: db)
    repo.init()
    repo.save({'ts': 1}, {'decision_ms': 1})
    repo.export_history(0, 1)
    assert db.commits == 2
    assert all('%s' in sql for sql, params in db.calls if params)
    assert not any('?' in sql for sql, params in db.calls if params)


def test_empty_duplicate_json_and_observations(monkeypatch, tmp_path):
    _, record = captured(monkeypatch)
    for value in (True, record['decision_ms'] + 1):
        bad = copy.deepcopy(record)
        bad['expected']['observed']['Profiles'] = value
        bad['digest'] = digest(bad)
        with pytest.raises(ValueError): replay_scans([bad])
    for records, function in (([], replay_scans), ([], replay_cycles)):
        with pytest.raises(ValueError): function(records)
    file = tmp_path / 'bad.jsonl'
    file.write_text('{"order_id":"a","order_id":"b","now":1,"quotes":{}}\n')
    assert main(['cycles', str(file)]) == 1


def test_cycle_quote_types_and_cli(tmp_path):
    from dataclasses import asdict
    from backend.trading.risk_demo import scenario
    raw = asdict(next(scenario()))
    for key, value in [('bid_cents', 'broken'), ('ask_micros', True),
                       ('halted', 1), ('fee_cents', -1), ('event_ms', None)]:
        bad = copy.deepcopy(raw)
        bad['quotes']['AAPL'][key] = value
        with pytest.raises(ValueError): replay_cycles([bad])
        path = tmp_path / 'bad.jsonl'
        path.write_text(json.dumps(bad) + '\n')
        assert main(['cycles', str(path)]) == 1
    for key in ('now', 'order_id', 'quotes'):
        bad = copy.deepcopy(raw)
        del bad[key]
        with pytest.raises(ValueError): replay_cycles([bad])
    for key, value in [('now', True), ('order_id', None)]:
        bad = copy.deepcopy(raw)
        bad[key] = value
        with pytest.raises(ValueError): replay_cycles([bad])
    halted = copy.deepcopy(raw)
    halted['quotes']['AAPL']['halted'] = True
    assert all(event[0] != 'BUY' for event in replay_cycles([halted])[0]['events'])
    thin = copy.deepcopy(raw)
    thin['quotes']['AAPL']['ask_micros'] = 0
    assert all(event[0] != 'BUY' for event in replay_cycles([thin])[0]['events'])


def test_scanner_expected_strict_types_and_projection(monkeypatch):
    from backend.history import pair as project
    assert project('private arbitrary text') == []
    assert project({'liquidity': 'private arbitrary text'}) == {'liquidity': []}
    assert project({'liquidity': None}) == {'liquidity': None}
    _, record = captured(monkeypatch)
    for mutate in ('version', 'row'):
        bad = copy.deepcopy(record)
        if mutate == 'version': bad['expected']['version'] = True
        else: bad['expected']['rows'][0]['baseline'] = 1
        bad['digest'] = digest(bad)
        with pytest.raises(ValueError): replay_scans([bad])

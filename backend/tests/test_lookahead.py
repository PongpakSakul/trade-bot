import copy
import json
import subprocess
import sys
from dataclasses import asdict

import pytest

from backend.history import digest
from backend.lookahead import check
from backend.replay import replay_cycles
from backend.strategies.screen import select
from backend.trading.risk_demo import scenario


def cycles():
    return [asdict(x) for x in scenario()]


def scans():
    output = []
    for t in (10000000, 10001000, 10002000):
        pair = {'chainId': 'solana', 'dexId': 'raydium', 'pairAddress': 'Abc', 'priceUsd': '1',
                'baseToken': {'symbol': 'ABC', 'address': 'Def'}, 'liquidity': {'usd': 100000},
                'volume': {'m5': 1000}, 'txns': {'m5': {'buys': 20, 'sells': 10}},
                'priceChange': {'m5': 2}, 'pairCreatedAt': 1000000, 'marketCap': 1000000}
        inputs = [{'source': 'Pools', 'received_ms': t, 'event_ms': None, 'pair': pair}]
        errors = []
        rows = select([(t, pair)], t, errors)
        if not rows:
            errors.append('No Raydium pairs')
        r = {'version': 1, 'scanner_rule_version': 1, 'decision_ms': t, 'seed': 0, 'errors': [],
             'inputs': inputs, 'expected': {'ts': t, 'version': 1, 'observed': {'Pools': t}, 'rows': rows, 'errors': errors}}
        r['digest'] = digest(r)
        output.append(r)
    return output


def test_real_replays_and_no_mutation():
    for mode, data in [('cycles', cycles()), ('scans', scans())]:
        before = copy.deepcopy(data)
        report = check(mode, data)
        assert report['status'] == 'PASS'
        assert len(report['comparisons']) == (3 if mode == 'cycles' else 4) * (len(data) - 1)
        assert data == before


def test_future_reading_detected_even_if_last_equity_same():
    data = cycles()
    def runner(records):
        trace = replay_cycles(records)
        trace[0]['future'] = records[-1]['quotes'].get('AAPL', {}).get('bid_cents')
        return trace
    report = check('cycles', data, [data[0]['now']], runner)
    assert report['status'] == 'FAIL'
    assert {x['operation'] for x in report['discrepancies']} == {'truncate', 'perturb'}


def test_independent_failure_modes():
    data = cycles()
    def truncate_only(records):
        trace = replay_cycles(records)
        trace[0]['full'] = len(records) == len(data)
        return trace
    def perturb_only(records):
        trace = replay_cycles(records)
        if len(records) == len(data):
            trace[0]['future'] = records[-1]['quotes']['AAPL']['bid_cents']
        else:
            trace[0]['future'] = data[-1]['quotes']['AAPL']['bid_cents']
        return trace
    for runner, kind in [(truncate_only, 'truncate'), (perturb_only, 'perturb')]:
        report = check('cycles', data, [data[0]['now']], runner)
        assert [d['operation'] for d in report['discrepancies']] == [kind]


def test_nondeterminism_and_gap():
    calls = []
    def runner(records):
        calls.append(1)
        trace = replay_cycles(records)
        trace[0]['unstable'] = len(calls)
        return trace
    assert check('cycles', cycles(), runner=runner)['status'] == 'NONDETERMINISTIC'
    data = scans()
    data[1] = {'gap': 'missing_input', 'decision_ms': 10001000, 'snapshot': {'ts': 10001000}}
    assert check('scans', data)['status'] == 'INCOMPLETE'
    data = cycles()[:2]
    data[1]['quotes'] = {}
    assert check('cycles', data)['status'] == 'INCOMPLETE'


def test_validation_and_cli(tmp_path):
    data = cycles()
    data[1]['quotes']['AAPL']['received_ms'] = data[1]['now'] + 1
    with pytest.raises(ValueError):
        check('cycles', data)
    path = tmp_path / 'x.jsonl'
    path.write_text(''.join(json.dumps(r) + '\n' for r in cycles()))
    assert subprocess.run([sys.executable, '-m', 'backend.lookahead', 'cycles', str(path)]).returncode == 0
    path.write_text('{"now":1,"now":2}\n')
    assert subprocess.run([sys.executable, '-m', 'backend.lookahead', 'cycles', str(path)]).returncode == 2
    data = cycles()
    data[1]['order_id'] = data[0]['order_id']
    with pytest.raises(ValueError):
        check('cycles', data)


def test_volume_and_ask_future_leaks():
    from backend.replay import replay_scans
    s = scans()
    assert replay_scans(s)[0]['rows']
    def volume_runner(records):
        trace = replay_scans(records)
        if len(records) == len(s):
            trace[0]['sensitive'] = records[-1]['inputs'][0]['pair']['volume']['m5']
        else:
            trace[0]['sensitive'] = s[-1]['inputs'][0]['pair']['volume']['m5']
        return trace
    report = check('scans', s, [s[0]['decision_ms']], volume_runner)
    assert [d['probe'] for d in report['discrepancies']] == ['volume']
    c = cycles()
    def ask_runner(records):
        trace = replay_cycles(records)
        trace[0]['sensitive'] = (records[-1] if len(records) == len(c) else c[-1])['quotes']['AAPL']['ask_cents']
        return trace
    report = check('cycles', c, [c[0]['now']], ask_runner)
    assert [d['probe'] for d in report['discrepancies']] == ['ask']
    assert report['discrepancies'][0]['path'].endswith('.<field>')


def test_rejected_input_and_boundary_and_gap_fail():
    from backend.lookahead import _perturb
    s = scans()
    future = s[1]
    future['inputs'][0]['pair'] = []
    future['expected']['rows'] = []
    e = []
    select([(future['decision_ms'], [])], future['decision_ms'], e)
    e.append('No Raydium pairs')
    future['expected']['errors'] = e
    future['digest'] = digest(future)
    data = copy.deepcopy(s)
    assert _perturb('scans', data, s[0]['decision_ms'], 'price') == 1
    assert data[0] == s[0]
    s[2]['inputs'][0]['pair'] = []
    e = []
    select([(s[2]['decision_ms'], [])], s[2]['decision_ms'], e)
    s[2]['expected']['rows'] = []
    s[2]['expected']['errors'] = e + ['No Raydium pairs']
    s[2]['digest'] = digest(s[2])
    assert check('scans', s, [s[0]['decision_ms']])['status'] == 'INCOMPLETE'
    c = cycles()
    c[1]['quotes'] = {}
    def runner(records):
        trace = replay_cycles(records)
        trace[0]['future'] = len(records)
        return trace
    assert check('cycles', c, [c[0]['now'], c[-2]['now']], runner)['status'] == 'FAIL'


def test_alias_and_cutoff_cap_and_overflow(tmp_path):
    data = cycles()
    shared = []
    def runner(records):
        shared[:] = replay_cycles(records)
        shared[0]['counter'] = shared[0].get('counter', 0) + runner.n
        runner.n += 1
        return shared
    runner.n = 0
    assert check('cycles', data, runner=runner)['status'] == 'NONDETERMINISTIC'
    many = [{'order_id': str(i), 'now': i + 1, 'quotes': {}} for i in range(130)]
    with pytest.raises(ValueError, match='128'):
        check('cycles', many)
    assert check('cycles', many, [1])['status'] == 'INCOMPLETE'
    path = tmp_path / 'bad.jsonl'
    path.write_text('{"x":1e999}\n')
    assert subprocess.run([sys.executable, '-m', 'backend.lookahead', 'scans', str(path)]).returncode == 2


def test_cli_status_mapping_and_json(tmp_path, monkeypatch, capsys):
    import backend.lookahead as module
    path = tmp_path / 'x.jsonl'
    path.write_text('{}\n')
    for status, code in [('PASS', 0), ('FAIL', 1), ('INCOMPLETE', 3), ('NONDETERMINISTIC', 4)]:
        monkeypatch.setattr(module, 'check', lambda *args, s=status: {'status': s})
        assert module.main(['cycles', str(path)]) == code
        assert json.loads(capsys.readouterr().out)['status'] == status


def test_partial_fail_and_exact_availability_boundary(tmp_path):
    from backend.lookahead import _perturb
    from backend.replay import replay_scans
    data = scans()
    # A future decision can reuse a source observed exactly at the cutoff.
    data[1]['inputs'][0]['received_ms'] = data[0]['decision_ms']
    data[1]['expected']['observed']['Pools'] = data[0]['decision_ms']
    data[1]['digest'] = digest(data[1])
    changed = copy.deepcopy(data)
    _perturb('scans', changed, data[0]['decision_ms'], 'price')
    assert changed[1] == data[1]
    assert changed[2] != data[2]
    data[1]['errors'] = ['source unavailable']
    data[1]['expected']['errors'] = ['source unavailable']
    data[1]['digest'] = digest(data[1])
    def runner(records):
        trace = replay_scans(records)
        trace[0]['future'] = len(records)
        return trace
    report = check('scans', data, [data[0]['decision_ms']], runner)
    assert report['status'] == 'FAIL'
    assert any(x['reason'] == 'partial' for x in report['untested'])
    path = tmp_path / 'one.jsonl'
    path.write_text(json.dumps(cycles()[0]) + '\n')
    assert subprocess.run([sys.executable, '-m', 'backend.lookahead', 'cycles', str(path)]).returncode == 3


def test_missing_trace_evidence_and_invalid_rerun():
    data = cycles()
    assert check('cycles', data, runner=lambda records: [
        {'decision_ms': r['now']} for r in records])['status'] == 'INCOMPLETE'
    def broken(records):
        trace = replay_cycles(records)
        if len(records) < len(data):
            del trace[0]['balance']
        return trace
    report = check('cycles', data, [data[0]['now']], broken)
    assert report['status'] == 'INCOMPLETE'
    assert any(x['reason'] == 'invalid rerun' for x in report['untested'])
    from backend.replay import replay_scans
    def fake_gap(records):
        return [{'decision_ms': r['decision_ms'], 'status': 'gap'} for r in records]
    assert check('scans', scans(), runner=fake_gap)['status'] == 'INCOMPLETE'


def test_cutoff_order_tamper_and_equity_leak():
    data = cycles()
    with pytest.raises(ValueError):
        check('cycles', data, [data[1]['now'], data[0]['now']])
    with pytest.raises(ValueError):
        check('cycles', data, [data[0]['now'], data[0]['now']])
    bad = scans()
    bad[0]['digest'] = 'invalid'
    with pytest.raises(ValueError):
        check('scans', bad)
    def runner(records):
        trace = replay_cycles(records)
        future = records[-1] if len(records) == len(data) else data[-1]
        trace[0]['equity'] += future['quotes']['AAPL']['ask_cents']
        return trace
    report = check('cycles', data, [data[0]['now']], runner)
    assert report['status'] == 'FAIL'
    assert report['discrepancies'] == [{'cutoff': data[0]['now'], 'operation': 'perturb',
                                         'probe': 'ask', 'decision_ms': data[0]['now'],
                                         'path': '$.equity'}]


def test_baseline_missing_or_changed_evidence_is_incomplete():
    from backend.replay import replay_scans
    c = cycles()
    def no_cash(records):
        trace = replay_cycles(records)
        for x in trace:
            x['balance']['cash'] = None
        return trace
    assert check('cycles', c, runner=no_cash)['status'] == 'INCOMPLETE'
    s = scans()
    def no_rows(records):
        trace = replay_scans(records)
        for x in trace:
            x['rows'] = []
        return trace
    assert check('scans', s, runner=no_rows)['status'] == 'INCOMPLETE'
    def changed_and_leaks(records):
        trace = no_rows(records)
        if len(records) < len(s):
            trace[0]['rows'] = [{'changed': True}]
        return trace
    report = check('scans', s, [s[0]['decision_ms']], changed_and_leaks)
    assert report['status'] == 'FAIL'
    assert any(x['reason'] == 'baseline differs from Step 7A evidence' for x in report['untested'])


def test_price_and_each_transaction_probe_change_actual_numeric_value():
    from backend.replay import replay_scans
    data = scans()
    pair = data[-1]['inputs'][0]['pair']
    pair['priceUsd'] = '2.0'
    pair['txns']['m5'] = {'buys': 1, 'sells': 1}
    e = []
    rows = select([(data[-1]['decision_ms'], pair)], data[-1]['decision_ms'], e)
    if not rows:
        e.append('No Raydium pairs')
    data[-1]['expected']['rows'] = rows
    data[-1]['expected']['errors'] = e
    data[-1]['digest'] = digest(data[-1])
    for field in ('price', 'buys', 'sells'):
        def runner(records):
            trace = replay_scans(records)
            future = records[-1] if len(records) == len(data) else data[-1]
            p = future['inputs'][0]['pair']
            trace[0]['future'] = float(p['priceUsd']) if field == 'price' else p['txns']['m5'][field]
            return trace
        report = check('scans', data, [data[0]['decision_ms']], runner)
        assert report['status'] == 'FAIL'
        assert any(x.get('probe') == ('price' if field == 'price' else 'volume')
                   for x in report['discrepancies'])


def test_missing_nested_balance_retains_fail():
    data = cycles()
    def runner(records):
        trace = replay_cycles(records)
        for row in trace:
            del row['balance']['cash']
        if len(records) < len(data):
            trace[0]['balance']['fees'] += 1
        return trace
    report = check('cycles', data, [data[0]['now']], runner)
    assert report['status'] == 'FAIL'
    assert any(x['reason'] == 'baseline differs from Step 7A evidence' for x in report['untested'])

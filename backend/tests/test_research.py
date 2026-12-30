import hashlib
import json
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest
from backend.research import Journal, replay


def revision(i='r'):
    return dict(id=i, type='revision', family='f', hypothesis='h', reason='initial', falsifier='loss')


def trial(digest='0'*64, i='t', rev='r'):
    return dict(id=i, type='trial', revision=rev, strategy_version='scanner-1', dataset_version='d', dataset_sha256=digest, risk_version='2.0', seed=0, params={}, train_start='2020-01-01T00:00:00Z', train_end='2020-02-01T00:00:00Z', holdout_start='2020-02-01T00:00:00Z', holdout_end='2020-03-01T00:00:00Z')


def test_restart_integrity_and_asof(tmp_path):
    p = tmp_path/'test.research.db'
    j = Journal(p)
    first = j.append(revision())
    assert j.append(revision()) == first
    with pytest.raises(ValueError):
        j.append(dict(revision(), reason='changed'))
    j.append(trial())
    assert len(j.snapshot(first['recorded'])['events']) == 1
    j.close()
    j = Journal(p)
    assert len(j.snapshot()['events']) == 2
    j.close()
    with sqlite3.connect(p) as db:
        db.execute("UPDATE events SET payload='{}' WHERE seq=1")
    j = Journal(p)
    with pytest.raises(ValueError):
        j.append(revision('r2'))
    j.close()


def test_views_revisions_and_failures(tmp_path):
    j = Journal(tmp_path/'test.research.db')
    j.append(revision()); j.append(trial())
    j.append(dict(id='v', type='holdout_view', trial='t', start='2020-02-01T00:00:00Z', end='2020-03-01T00:00:00Z', reason='review'))
    j.append(dict(revision('r2'), previous='r')); j.append(trial(i='t2', rev='r2'))
    j.append(dict(id='v2', type='holdout_view', trial='t2', start='2020-02-15T00:00:00Z', end='2020-03-01T00:00:00Z', reason='review'))
    j.append(dict(id='failed', type='run', trial='t', status='failed', reason='error', exposure='training'))
    s = j.snapshot()
    assert s['holdout_overlaps'] == [['v', 'v2']]
    assert s['counts']['failed_runs'] == 1
    assert s['history_completeness'] == 'unknown'
    with pytest.raises(ValueError):
        j.append(dict(trial(i='bad'), train_end='2020-02-02T00:00:00Z'))
    j.close()


def test_replay_records_failure_before_access(tmp_path):
    data = b'{"gap":"missing_input","decision_ms":1580515200000,"snapshot":{"ts":1580515200000}}\n'
    f = tmp_path/'fixture.jsonl'; f.write_bytes(data)
    j = Journal(tmp_path/'test.research.db'); j.append(revision()); j.append(trial(hashlib.sha256(data).hexdigest()))
    spec = dict(id='a', trial='t', mode='scans', exposure='holdout')
    assert replay(j, spec, f)['status'] == 'failed'
    f.write_text('bad')
    assert replay(j, dict(spec, id='b'), f)['status'] == 'failed'
    s = j.snapshot()
    assert s['counts']['runs_attempted'] == 2 and s['counts']['holdout_views'] == 2
    assert s['holdout_overlaps'] == [['a:view', 'b:view']]
    j.close()


def test_concurrent_appends_and_unrelated_db(tmp_path):
    path = tmp_path/'x.research.db'; Journal(path).close()
    def append(i):
        j = Journal(path)
        try: j.append(revision(str(i)))
        finally: j.close()
    with ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(append, range(20)))
    j = Journal(path); assert len(j.snapshot()['events']) == 20; j.close()
    bad = tmp_path/'other.research.db'
    with sqlite3.connect(bad) as db: db.execute('CREATE TABLE other (x)')
    with pytest.raises(ValueError): Journal(bad)


def test_cli(tmp_path):
    event = tmp_path/'event.json'; event.write_text(json.dumps(revision()))
    base = [sys.executable, '-m', 'backend.research', '--db', str(tmp_path/'x.research.db')]
    assert subprocess.run(base + ['append', str(event)], capture_output=True).returncode == 0
    out = subprocess.run(base + ['validate'], capture_output=True, text=True)
    assert out.returncode == 0 and json.loads(out.stdout)['events'] == 1


@pytest.mark.parametrize('exposure,when', [('training', 1577836800000), ('holdout', 1580515200000)])
def test_successful_cycles_and_repeat(tmp_path, exposure, when):
    data = (json.dumps({'order_id': 'one', 'now': when, 'quotes': {}}) + '\n').encode()
    f = tmp_path/'cycles.jsonl'; f.write_bytes(data)
    j = Journal(tmp_path/'test.research.db'); j.append(revision())
    j.append(dict(trial(hashlib.sha256(data).hexdigest()), strategy_version='cycles-1', risk_version='v2.0'))
    spec = dict(id='one', trial='t', mode='cycles', exposure=exposure)
    first = replay(j, spec, f)
    assert first['status'] == 'completed'
    assert replay(j, spec, tmp_path/'missing') == first
    assert replay(j, dict(spec, id='two', repeat_of='one'), f)['status'] == 'completed'
    assert j.snapshot()['counts']['verified_repeats'] == 1
    j.close()


def test_public_reserved_events_and_bad_inputs(tmp_path):
    j = Journal(tmp_path/'test.research.db')
    for event in (None, [], {'id':'x:result', 'type':'revision'}, {'id':'x', 'type':'replay_result'}):
        with pytest.raises(ValueError): j.append(event)
    j.append(revision()); j.append(trial())
    with pytest.raises(ValueError): replay(j, dict(id='x:view', trial='t', mode='cycles', exposure='training'), 'unused')
    with pytest.raises(ValueError): j.snapshot('')
    for bad in ('2020-01-01Z', '2020-01-01T00:00Z', '2020-01-01T00:00:00+00:00', '2020-01-01T00:00:00.1234567Z'):
        with pytest.raises(ValueError): j.snapshot(bad)
    j.close()
    event = tmp_path/'bad.json'; event.write_text('null')
    cmd = [sys.executable, '-m', 'backend.research', '--db', str(tmp_path/'test.research.db'), 'append', str(event)]
    result = subprocess.run(cmd, capture_output=True, text=True)
    assert result.returncode == 1 and 'Traceback' not in result.stderr


def test_holdout_view_cannot_be_reused_and_outcomes(tmp_path):
    j = Journal(tmp_path/'test.research.db'); j.append(revision()); j.append(trial())
    view = dict(id='v', type='holdout_view', trial='t', start='2020-02-01T00:00:00Z', end='2020-03-01T00:00:00Z', reason='inspect')
    j.append(view)
    one = j.append(dict(id='run1', type='run', trial='t', status='completed', exposure='holdout', view='v', metrics={'sharpe':1.0}))
    with pytest.raises(ValueError): j.append(dict(id='run2', type='run', trial='t', status='completed', exposure='holdout', view='v', metrics={'sharpe':1.0}))
    with pytest.raises(ValueError): j.append(dict(id='reject', type='rejection', trial='t', reason='cost'))
    j.append(dict(id='reject', type='rejection', trial='t', reason='cost', reopen_criteria='lower fees'))
    j.append(dict(id='select', type='selection', trial='t', reason='comparison'))
    assert j.snapshot(one['recorded'])['counts']['scored_trials'] == 1
    assert len(j.snapshot(one['recorded'])['events']) == 4
    assert len(j.snapshot()['events']) == 6
    j.close()


def test_old_training_exposure_in_new_holdout(tmp_path):
    j = Journal(tmp_path/'test.research.db'); j.append(revision()); j.append(trial())
    j.append(dict(id='run', type='run', trial='t', status='completed', exposure='training', metrics={'pnl':1}))
    j.append(dict(revision('r2'), previous='r'))
    j.append(dict(trial(i='t2', rev='r2'), train_start='2019-11-01T00:00:00Z', train_end='2019-12-01T00:00:00Z', holdout_start='2020-01-01T00:00:00Z', holdout_end='2020-01-15T00:00:00Z'))
    assert j.snapshot()['prior_training_runs_at_trial']['t2'] == ['run']
    j.close()


@pytest.mark.parametrize('payload', ['null\n', '[]\n'])
def test_bad_replay_record_logs_failed(tmp_path, payload):
    data = payload.encode(); f = tmp_path/'data'; f.write_bytes(data)
    j = Journal(tmp_path/'test.research.db'); j.append(revision()); j.append(trial(hashlib.sha256(data).hexdigest()))
    assert replay(j, dict(id='a', trial='t', mode='scans', exposure='holdout'), f)['status'] == 'failed'
    assert j.snapshot()['counts']['holdout_views'] == 1
    j.close()


def test_scans_match_and_partial(tmp_path):
    from backend.history import digest
    def fixture(errors):
        now = 1580515200000
        record = {'version':1, 'scanner_rule_version':1, 'decision_ms':now, 'seed':0, 'errors':errors, 'inputs':[], 'expected':{'ts':now, 'version':1, 'observed':{}, 'rows':[], 'errors':errors + ['No Raydium pairs']}}
        record['digest'] = digest(record)
        return (json.dumps(record) + '\n').encode()
    j = Journal(tmp_path/'test.research.db'); j.append(revision())
    for i, errors in enumerate(([], ['failure'])):
        data = fixture(errors); f = tmp_path/str(i); f.write_bytes(data)
        j.append(trial(hashlib.sha256(data).hexdigest(), i='t'+str(i)))
        r = replay(j, dict(id='a'+str(i), trial='t'+str(i), mode='scans', exposure='holdout'), f)
        assert r['status'] == ('completed' if not errors else 'failed')
    j.close()


def test_failed_repeat_and_wrong_window(tmp_path):
    data = (json.dumps({'order_id':'x','now':1577836800000,'quotes':{}})+'\n').encode()
    f = tmp_path/'data'; f.write_bytes(data)
    j = Journal(tmp_path/'test.research.db'); j.append(revision()); j.append(dict(trial(hashlib.sha256(data).hexdigest()), strategy_version='cycles-1', risk_version='v2.0'))
    spec = dict(id='a', trial='t', mode='cycles', exposure='holdout')
    assert replay(j, spec, f)['status'] == 'failed'
    assert replay(j, dict(spec, id='b', repeat_of='a'), f)['status'] == 'failed'
    assert j.snapshot()['counts']['verified_repeats'] == 0
    j.close()


def test_concurrent_same_replay_reads_once(tmp_path, monkeypatch):
    from pathlib import Path
    from threading import Lock
    data = (json.dumps({'order_id':'x','now':1580515200000,'quotes':{}})+'\n').encode()
    f = tmp_path/'data'; f.write_bytes(data); db = tmp_path/'test.research.db'
    j = Journal(db); j.append(revision()); j.append(dict(trial(hashlib.sha256(data).hexdigest()), strategy_version='cycles-1', risk_version='v2.0')); j.close()
    old = Path.read_bytes; count = []; lock = Lock()
    def tracked(path):
        if path == f:
            with lock: count.append(1)
        return old(path)
    monkeypatch.setattr(Path, 'read_bytes', tracked)
    def attempt(_):
        j = Journal(db)
        try:
            try: return replay(j, dict(id='a', trial='t', mode='cycles', exposure='holdout'), f)
            except ValueError: return None
        finally: j.close()
    with ThreadPoolExecutor(max_workers=4) as pool: results = list(pool.map(attempt, range(4)))
    assert len(count) == 1 and any(x and x['status'] == 'completed' for x in results)
    j = Journal(db); assert j.snapshot()['counts']['holdout_views'] == 1; j.close()


def test_training_after_trial_before_view_and_asof(tmp_path):
    j = Journal(tmp_path/'test.research.db'); j.append(revision()); j.append(trial())
    j.append(dict(revision('r2'), previous='r'))
    j.append(dict(trial(i='t2', rev='r2'), train_start='2019-11-01T00:00:00Z', train_end='2019-12-01T00:00:00Z', holdout_start='2020-01-01T00:00:00Z', holdout_end='2020-01-15T00:00:00Z'))
    assert j.snapshot()['prior_training_runs_at_trial']['t2'] == []
    j.append(dict(id='early', type='run', trial='t', status='completed', exposure='training', metrics={'pnl':1}))
    view = j.append(dict(id='v2', type='holdout_view', trial='t2', start='2020-01-01T00:00:00Z', end='2020-01-15T00:00:00Z', reason='inspect'))
    j.append(dict(id='late', type='run', trial='t', status='completed', exposure='training', metrics={'pnl':2}))
    assert j.snapshot(view['recorded'])['prior_training_runs_at_view']['v2'] == ['early']
    assert j.snapshot()['prior_training_runs_at_view']['v2'] == ['early']
    j.close()


def test_deeply_nested_input_records_failure_and_cli_no_traceback(tmp_path):
    data = ('[' * 1500 + '0' + ']' * 1500 + '\n').encode()
    f = tmp_path/'data.jsonl'; f.write_bytes(data)
    db = tmp_path/'test.research.db'; j = Journal(db)
    j.append(revision()); j.append(trial(hashlib.sha256(data).hexdigest()))
    result = replay(j, dict(id='deep', trial='t', mode='scans', exposure='holdout'), f)
    assert result['status'] == 'failed' and j.snapshot()['counts']['holdout_views'] == 1
    j.close()
    event = tmp_path/'deep.json'; event.write_bytes(data)
    process = subprocess.run([sys.executable, '-m', 'backend.research', '--db', str(db), 'append', str(event)], capture_output=True, text=True)
    assert process.returncode == 1 and 'Traceback' not in process.stderr


@pytest.mark.parametrize('key', ['previous', 'repeat_of'])
@pytest.mark.parametrize('value', ['', None, 0])
def test_optional_references_must_be_nonblank(tmp_path, key, value):
    j = Journal(tmp_path/'test.research.db'); j.append(revision())
    event = dict(revision('r2'), **{key:value}) if key == 'previous' else dict(id='run', type='run', trial='t', status='completed', exposure='training', **{key:value})
    if key == 'repeat_of': j.append(trial())
    with pytest.raises(ValueError): j.append(event)
    j.close()

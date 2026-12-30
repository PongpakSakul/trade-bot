"""Offline sensitivity checks of Step 7A replay; never loads executable input."""
import argparse
import copy
import hashlib
import json
import math
import sys

from backend.history import digest
from backend.replay import _object, replay_cycles, replay_scans
from backend.strategies.screen import select

MAX_CUTOFFS = 128


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _perturb(mode, records, cutoff, probe):
    changed = 0
    for record in records:
        if mode == 'scans':
            if 'gap' in record:
                continue
            touched = False
            for item in record['inputs']:
                p = item['pair']
                if item['received_ms'] <= cutoff or not isinstance(p, dict):
                    continue
                if not select([(item['received_ms'], p)], record['decision_ms'], []):
                    continue
                if probe == 'price' and not isinstance(p.get('priceUsd'), str):
                    continue
                if probe == 'liquidity' and (not isinstance(p.get('liquidity'), dict) or type(p['liquidity'].get('usd')) not in (int, float)):
                    continue
                if probe == 'volume':
                    volume = p.get('volume')
                    txns = p.get('txns')
                    if not isinstance(volume, dict) or type(volume.get('m5')) not in (int, float):
                        continue
                    if not isinstance(txns, dict) or not isinstance(txns.get('m5'), dict):
                        continue
                    if any(type(txns['m5'].get(k)) is not int for k in ('buys', 'sells')):
                        continue
                if probe == 'price':
                    p['priceUsd'] = '2' if float(p['priceUsd']) != 2.0 else '3'
                elif probe == 'liquidity':
                    p['liquidity'] = {'usd': 1 if p.get('liquidity') != {'usd': 1} else 2}
                else:
                    p['volume'] = {'m5': 1 if p.get('volume') != {'m5': 1} else 2}
                    p['txns'] = {'m5': {k: 1 if p['txns']['m5'][k] != 1 else 2
                                        for k in ('buys', 'sells')}}
                touched = True
                changed += 1
            if touched:
                errors = record['errors'].copy()
                rows = select([(i['received_ms'], i['pair']) for i in record['inputs']], record['decision_ms'], errors)
                if not rows:
                    errors.append('No Raydium pairs')
                record['expected']['rows'], record['expected']['errors'] = rows, errors
                record['digest'] = digest(record)
        else:
            for q in record['quotes'].values():
                if q['received_ms'] > cutoff:
                    if not (0 < q['bid_cents'] <= q['ask_cents']):
                        continue
                    if probe == 'bid':
                        if q['bid_cents'] > 1:
                            q['bid_cents'] = 1
                        elif q['ask_cents'] > 1:
                            q['bid_cents'] = 2
                        else:
                            continue
                    else:
                        if q['ask_cents'] != q['bid_cents']:
                            q['ask_cents'] = q['bid_cents']
                        elif q['ask_cents'] < 10**14:
                            q['ask_cents'] += 1
                        else:
                            continue
                    changed += 1
    return changed


def _path(a, b, path='$'):
    """Report structural location without exposing arbitrary keys or values."""
    if type(a) is not type(b):
        return path
    if isinstance(a, dict):
        safe = {'decision_ms', 'status', 'rows', 'errors', 'order_id', 'risk_version',
                'exit_policy', 'equity', 'balance', 'cash', 'positions', 'events'}
        for key in sorted(set(a) | set(b)):
            p = path + ('.' + key if key in safe else '.<field>')
            if key not in a or key not in b:
                return p
            if canonical(a[key]) != canonical(b[key]):
                return _path(a[key], b[key], p)
    elif isinstance(a, list):
        for i, (x, y) in enumerate(zip(a, b)):
            if canonical(x) != canonical(y):
                return _path(x, y, path + '[%d]' % i)
        if len(a) != len(b):
            return path + '[length]'
    return path


def _trace(run, data, times, mode):
    trace = copy.deepcopy(run(copy.deepcopy(data)))
    if not isinstance(trace, list) or len(trace) != len(times):
        raise ValueError('invalid trace')
    for item, t, raw in zip(trace, times, data):
        if (not isinstance(item, dict) or type(item.get('decision_ms')) is not int
                or item['decision_ms'] != t):
            raise ValueError('invalid trace time')
        if mode == 'cycles':
            required = {'order_id', 'risk_version', 'exit_policy', 'equity', 'balance', 'events'}
            if (not required <= item.keys() or not isinstance(item['balance'], dict)
                    or not isinstance(item['events'], list)
                    or not isinstance(item['order_id'], str)
                    or item['order_id'] != raw['order_id']
                    or not isinstance(item['risk_version'], str)
                    or not isinstance(item['exit_policy'], str)
                    or (item['equity'] is not None and type(item['equity']) is not int)):
                raise ValueError('missing cycle evidence')
        else:
            status = item.get('status')
            expected_status = ('gap' if 'gap' in raw else
                               'partial' if raw['errors'] else 'match')
            if status != expected_status:
                raise ValueError('missing scan status')
            if status != 'gap' and (not isinstance(item.get('rows'), list)
                                    or not isinstance(item.get('errors'), list)):
                raise ValueError('missing scan evidence')
    canonical(trace)
    return trace


def check(mode, records, cutoffs=None, runner=None):
    """Compare whole decision prefixes; runner injection is for trusted in-process tests only."""
    if mode not in ('scans', 'cycles'):
        raise ValueError('invalid mode')
    run = runner or (replay_scans if mode == 'scans' else replay_cycles)
    validated = (replay_scans if mode == 'scans' else replay_cycles)(copy.deepcopy(records))
    times = [r['decision_ms'] for r in validated]
    if any(a >= b for a, b in zip(times, times[1:])):
        raise ValueError('decision times must be strictly increasing')
    requested = times[:-1] if cutoffs is None else cutoffs
    eligible = set(times[:-1])
    if len(requested) > MAX_CUTOFFS:
        raise ValueError('too many cutoffs; select at most 128 explicitly')
    if (len(set(requested)) != len(requested)
            or any(type(t) is not int or t not in eligible for t in requested)
            or any(a >= b for a, b in zip(requested, requested[1:]))):
        raise ValueError('cutoffs must be distinct nonterminal decision times')
    report = {'mode': mode, 'input_digest': hashlib.sha256(canonical(records).encode()).hexdigest(),
              'status': 'INCOMPLETE', 'comparisons': [], 'discrepancies': [], 'untested': [],
              'comparison_count': 0, 'discrepancy_count': 0, 'untested_count': 0}
    try:
        frozen = _trace(run, records, times, mode)
        repeat = _trace(run, records, times, mode)
    except (ValueError, TypeError, KeyError, IndexError, OverflowError, RecursionError):
        report['untested'].append({'reason': 'invalid baseline or repeat trace'})
        report['untested_count'] = 1
        return report
    if canonical(frozen) != canonical(repeat):
        report['status'] = 'NONDETERMINISTIC'
        first = next(i for i in range(len(times)) if canonical(frozen[i]) != canonical(repeat[i]))
        report['first_nondeterminism'] = {'decision_ms': times[first],
                                          'path': _path(frozen[first], repeat[first])}
        return report
    if canonical(frozen) != canonical(validated):
        report['untested'].append({'reason': 'baseline differs from Step 7A evidence'})
    for i, item in enumerate(validated):
        if item.get('status') in ('gap', 'partial'):
            report['untested'].append({'decision_ms': times[i], 'reason': item['status']})
    if not requested:
        report['untested'].append({'reason': 'no nonterminal cutoff'})
    positions = {t: i for i, t in enumerate(times)}
    probes = ('price', 'liquidity', 'volume') if mode == 'scans' else ('bid', 'ask')
    for cutoff in requested:
        count = positions[cutoff] + 1
        expected = frozen[:count]
        variants = [('truncate', None)] + [('perturb', p) for p in probes]
        for kind, probe in variants:
            try:
                if kind == 'truncate':
                    data = records[:count]
                    variant_times = times[:count]
                else:
                    data = copy.deepcopy(records)
                    changes = _perturb(mode, data, cutoff, probe)
                    variant_times = times
                    if not changes:
                        report['untested'].append({'cutoff': cutoff, 'operation': kind, 'probe': probe, 'reason': 'no eligible future market input'})
                        continue
                trace = _trace(run, data, variant_times, mode)
                prefix = trace[:count]
                equal = canonical(prefix) == canonical(expected)
                entry = {'cutoff': cutoff, 'operation': kind, 'equal': equal, 'decisions': count}
                if probe:
                    entry['probe'] = probe
                report['comparisons'].append(entry)
                if not equal:
                    first = next(i for i in range(count) if canonical(prefix[i]) != canonical(expected[i]))
                    diff = {'cutoff': cutoff, 'operation': kind, 'decision_ms': times[first],
                            'path': _path(expected[first], prefix[first])}
                    if probe:
                        diff['probe'] = probe
                    report['discrepancies'].append(diff)
            except (ValueError, TypeError, KeyError, IndexError, OverflowError, RecursionError):
                report['untested'].append({'cutoff': cutoff, 'operation': kind, 'probe': probe, 'reason': 'invalid rerun'})
    report['comparison_count'] = len(report['comparisons'])
    report['discrepancy_count'] = len(report['discrepancies'])
    report['untested_count'] = len(report['untested'])
    report['status'] = 'FAIL' if report['discrepancies'] else ('INCOMPLETE' if report['untested'] else 'PASS')
    return report


def _float(value):
    result = float(value)
    if not math.isfinite(result):
        raise ValueError('non-finite number')
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('scans', 'cycles'))
    parser.add_argument('file')
    parser.add_argument('--cutoff', action='append', type=int, help='explicit decision timestamp; repeatable, max 128')
    args = parser.parse_args(argv)
    try:
        with open(args.file, encoding='utf-8') as f:
            records = [json.loads(line, object_pairs_hook=_object, parse_float=_float, parse_constant=lambda _: (_ for _ in ()).throw(ValueError('non-finite'))) for line in f if line.strip()]
        report = check(args.mode, records, args.cutoff)
        print(canonical(report))
        return {'PASS': 0, 'FAIL': 1, 'INCOMPLETE': 3, 'NONDETERMINISTIC': 4}[report['status']]
    except (ValueError, TypeError, KeyError, OSError, OverflowError, RecursionError):
        print('invalid input or replay; choose at most 128 cutoffs', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())

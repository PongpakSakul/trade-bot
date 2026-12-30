"""Offline JSONL scanner or synthetic A-cycle replay; never connects to a provider."""
import argparse
import json
import sys
from dataclasses import asdict

from backend.history import VERSION, SCANNER_RULE_VERSION, digest, pair
from backend.strategies.screen import select
from backend.trading.cycles import Book, Cycle, Quote, EXIT_RETRY_POLICY


def _integer(value):
    return type(value) is int and 0 <= value <= 10**14


def replay_scans(records):
    if not records:
        raise ValueError("empty replay")
    previous = -1
    result = []
    for record in records:
        if not isinstance(record, dict):
            raise ValueError('invalid record')
        now = record.get('decision_ms')
        if not _integer(now) or now <= previous:
            raise ValueError('invalid or duplicate decision time')
        previous = now
        if 'gap' in record:
            if (set(record) != {'gap', 'decision_ms', 'snapshot'}
                    or record['gap'] != 'missing_input' or not isinstance(record['snapshot'], dict)
                    or type(record['snapshot'].get('ts')) is not int or record['snapshot'].get('ts') != now):
                raise ValueError('invalid gap')
            result.append({'decision_ms': now, 'status': 'gap'})
            continue
        if set(record) != {'version', 'scanner_rule_version', 'decision_ms', 'seed', 'errors', 'inputs', 'expected', 'digest'}:
            raise ValueError('missing or extra record fields')
        if type(record['version']) is not int or record['version'] != VERSION:
            raise ValueError('unsupported version')
        if type(record['scanner_rule_version']) is not int or record['scanner_rule_version'] != SCANNER_RULE_VERSION:
            raise ValueError('unsupported scanner rule version')
        if record['seed'] != 0 or type(record['seed']) is not int or record['digest'] != digest(record):
            raise ValueError('invalid seed or digest')
        errors, inputs, expected = record['errors'], record['inputs'], record['expected']
        if (not isinstance(errors, list) or any(not isinstance(x, str) for x in errors)
                or not isinstance(inputs, list) or not isinstance(expected, dict)):
            raise ValueError('invalid inputs')
        observed = expected.get('observed')
        if (not isinstance(observed, dict) or any(
                k not in ('Pools', 'Tokens', 'Profiles', 'Raydium') or not _integer(v) or v > now
                for k, v in observed.items())):
            raise ValueError('missing source observations')
        pairs = []
        for item in inputs:
            if (not isinstance(item, dict) or set(item) != {'source', 'received_ms', 'event_ms', 'pair'}
                    or item['source'] not in ('Pools', 'Tokens')
                    or observed.get(item['source']) != item['received_ms']
                    or not _integer(item['received_ms']) or item['received_ms'] > now
                    or item['event_ms'] is not None
                    or pair(item['pair']) != item['pair']):
                raise ValueError('invalid input or future data')
            pairs.append((item['received_ms'], item['pair']))
        actual_errors = errors.copy()
        rows = select(pairs, now, actual_errors)
        if not rows:
            actual_errors.append('No Raydium pairs')
        def same_json(a, b):
            return json.dumps(a, sort_keys=True, allow_nan=False) == json.dumps(b, sort_keys=True, allow_nan=False)
        if (type(expected.get('ts')) is not int or expected['ts'] != now
                or type(expected.get('version')) is not int or expected['version'] != 1
                or not same_json(expected.get('rows'), rows)
                or not same_json(expected.get('errors'), actual_errors)):
            raise ValueError('selection mismatch')
        result.append({'decision_ms': now, 'status': 'partial' if errors else 'match', 'rows': rows, 'errors': actual_errors})
    return result


def replay_cycles(records):
    if not records:
        raise ValueError('empty replay')
    book, seen, output = Book(), set(), []
    for raw in records:
        if not isinstance(raw, dict) or set(raw) - {'order_id', 'now', 'quotes', 'signal', 'review'}:
            raise ValueError('invalid cycle fields')
        if (not isinstance(raw.get('order_id'), str) or not raw['order_id'].strip()
                or not _integer(raw.get('now')) or not isinstance(raw.get('quotes'), dict)):
            raise ValueError('invalid cycle order, time or quotes')
        required = set(Quote.__dataclass_fields__) - {'halted'}
        for q in raw['quotes'].values():
            if (not isinstance(q, dict) or not required <= q.keys()
                    or q.keys() - (required | {'halted'})
                    or any(not _integer(q[k]) for k in required)
                    or type(q.get('halted', False)) is not bool):
                raise ValueError('invalid quote fields')
        cycle = Cycle.decode(raw)
        if cycle.order_id in seen:
            raise ValueError('duplicate order id')
        seen.add(cycle.order_id)
        for quote in cycle.quotes.values():
            if (not _integer(quote.event_ms) or not _integer(quote.received_ms)
                    or quote.event_ms > quote.received_ms or quote.received_ms > cycle.now):
                raise ValueError('future or invalid quote time')
        book.advance(cycle)
        output.append({'order_id': cycle.order_id, 'decision_ms': cycle.now,
                       'risk_version': book.version, 'exit_policy': EXIT_RETRY_POLICY,
                       'equity': book.limits.equity, 'balance': asdict(book)['balance'],
                       'events': list(book.events)})
    return output


def _object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError('duplicate JSON key')
        value[key] = item
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('scans', 'cycles'))
    parser.add_argument('file', help='local JSONL file')
    args = parser.parse_args(argv)
    try:
        with open(args.file, encoding='utf-8') as f:
            records = [json.loads(line, object_pairs_hook=_object,
                                  parse_constant=lambda _: (_ for _ in ()).throw(ValueError('non-finite number')))
                       for line in f if line.strip()]
        results = replay_scans(records) if args.mode == 'scans' else replay_cycles(records)
        for item in results:
            print(json.dumps(item, sort_keys=True, allow_nan=False))
    except (ValueError, TypeError, KeyError, OSError, OverflowError) as exc:
        print(f'replay failed: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

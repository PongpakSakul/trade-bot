"""Offline append-only research journal. This module has no trading authority."""
import argparse
import hashlib
import json
import os
import re
from pathlib import Path
import sqlite3
import sys
from datetime import datetime, timezone

from backend.replay import replay_scans, replay_cycles, _object


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False, ensure_ascii=False)


def sha(value):
    return hashlib.sha256(value).hexdigest()


def stamp(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z', value):
        raise ValueError('time must be UTC with Z')
    try:
        dt = datetime.fromisoformat(value[:-1] + '+00:00')
    except ValueError:
        raise ValueError('invalid UTC time')
    return dt


def required(obj, *keys):
    for key in keys:
        if not isinstance(obj.get(key), str) or not obj[key].strip():
            raise ValueError('missing ' + key)


def digest_ok(s):
    return isinstance(s, str) and len(s) == 64 and all(c in '0123456789abcdef' for c in s)


def read_json(s):
    return json.loads(s, object_pairs_hook=_object, parse_constant=lambda _: (_ for _ in ()).throw(ValueError('non-finite number')))


class Journal:
    def __init__(self, path, create=True):
        p = Path(path).absolute()
        if p.parent.resolve() != p.parent or 'backups' in p.resolve().parts:
            raise ValueError('symlinked parent or backups path')
        if not p.name.endswith('.research.db') or 'backups' in p.parts or p.is_symlink():
            raise ValueError('choose a local *.research.db outside backups')
        # Never open an unrelated existing file or create one through a symlink.
        flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
        if create:
            try:
                fd = os.open(str(p), flags, 0o600)
                os.close(fd)
                new = True
            except FileExistsError:
                new = False
        else:
            new = False
        if not new:
            if not p.is_file() or p.stat().st_nlink != 1:
                raise ValueError('invalid journal file')
            # SQLite application ID in the fixed database header; no journal recovery
            # or writes occur while checking an existing file.
            with open(p, 'rb') as f:
                header = f.read(72)
            if len(header) != 72 or header[:16] != b'SQLite format 3\x00' or int.from_bytes(header[68:72], 'big') != 0x53524a31:
                raise ValueError('not a research journal')
        target = str(p) if create else p.as_uri() + '?mode=rw'
        self.db = sqlite3.connect(target, timeout=10, isolation_level=None, uri=not create)
        if new:
            self.db.execute('PRAGMA application_id=1397901873')
            self.db.execute('CREATE TABLE events (seq INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, recorded TEXT NOT NULL, payload TEXT NOT NULL, prev TEXT NOT NULL, hash TEXT NOT NULL)')
        self.db.execute('PRAGMA busy_timeout=10000')

    def close(self):
        self.db.close()

    def _events(self):
        rows = self.db.execute('SELECT seq,id,recorded,payload,prev,hash FROM events ORDER BY seq').fetchall()
        prev = '0' * 64
        out = []
        for n, ident, recorded, payload, prior, hashed in rows:
            if n != len(out) + 1 or prior != prev or hashed != sha(canonical([n, ident, recorded, payload, prior]).encode()):
                raise ValueError('journal integrity broken')
            stamp(recorded)
            event = read_json(payload)
            if not isinstance(event, dict) or event.get('id') != ident or canonical(event) != payload:
                raise ValueError('journal integrity broken')
            validate(event, out)
            out.append({'seq': n, 'recorded': recorded, 'event': event})
            prev = hashed
        return out, prev

    def append(self, event):
        if (not isinstance(event, dict) or not isinstance(event.get('id'), str)
                or event['id'].endswith((':view', ':result'))
                or event.get('type') in ('replay_attempt', 'replay_result')):
            raise ValueError('invalid or reserved event')
        return self._append(event)

    def _append(self, event):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            rows, prev = self._events()
            payload = canonical(event)
            for row in rows:
                if row['event']['id'] == event.get('id'):
                    if canonical(row['event']) != payload:
                        raise ValueError('conflicting event id')
                    self.db.execute('COMMIT')
                    return row
            validate(event, rows)
            seq = len(rows) + 1
            now = datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')
            if rows and stamp(now) < stamp(rows[-1]['recorded']):
                raise ValueError('clock moved backwards')
            hashed = sha(canonical([seq, event['id'], now, payload, prev]).encode())
            self.db.execute('INSERT INTO events VALUES (?,?,?,?,?,?)', (seq, event['id'], now, payload, prev, hashed))
            self.db.execute('COMMIT')
            return {'seq': seq, 'recorded': now, 'event': event}
        except BaseException:
            if self.db.in_transaction:
                self.db.execute('ROLLBACK')
            raise

    def snapshot(self, asof=None):
        rows, _ = self._events()
        if asof is not None:
            cutoff = stamp(asof)
            rows = [r for r in rows if stamp(r['recorded']) <= cutoff]
        events = [r['event'] for r in rows]
        revisions = {e['id']: e for e in events if e['type'] == 'revision'}
        trials = {e['id']: e for e in events if e['type'] == 'trial'}
        views = [e for e in events if e['type'] == 'holdout_view']
        overlaps = []
        prior_exposure = {}
        seen_views = []
        seen_training = []
        prior_training = {}
        prior_training_at_view = {}
        for event in events:
            if event['type'] == 'holdout_view':
                seen_views.append(event)
                family = revisions[trials[event['trial']]['revision']]['family']
                prior_training_at_view[event['id']] = [run['id'] for run in seen_training if revisions[trials[run['trial']]['revision']]['family'] == family and stamp(event['start']) < stamp(trials[run['trial']]['train_end']) and stamp(trials[run['trial']]['train_start']) < stamp(event['end'])]
            elif event['type'] in ('run', 'replay_attempt') and event.get('exposure') == 'training':
                seen_training.append(event)
            elif event['type'] == 'trial':
                family = revisions[event['revision']]['family']
                prior_exposure[event['id']] = [v['id'] for v in seen_views if revisions[trials[v['trial']]['revision']]['family'] == family and stamp(event['holdout_start']) < stamp(v['end']) and stamp(v['start']) < stamp(event['holdout_end'])]
                prior_training[event['id']] = [run['id'] for run in seen_training if revisions[trials[run['trial']]['revision']]['family'] == family and stamp(event['holdout_start']) < stamp(trials[run['trial']]['train_end']) and stamp(trials[run['trial']]['train_start']) < stamp(event['holdout_end'])]
        for i, v in enumerate(views):
            for old in views[:i]:
                if revisions[trials[v['trial']]['revision']]['family'] == revisions[trials[old['trial']]['revision']]['family'] and stamp(v['start']) < stamp(old['end']) and stamp(old['start']) < stamp(v['end']):
                    overlaps.append([old['id'], v['id']])
        runs = [e for e in events if e['type'] in ('run', 'replay_attempt')]
        attempts = {e['id']: e for e in runs if e['type'] == 'replay_attempt'}
        results = [e for e in events if e['type'] == 'replay_result']
        counts = {
            'trials': len(trials),
            'runs_attempted': len(runs),
            'failed_runs': sum(e.get('status') == 'failed' for e in events
                               if e['type'] in ('run', 'replay_result')),
            'scored_trials': len({e['trial'] for e in runs if e.get('metrics')}),
            'verified_repeats': sum(bool(attempts[e['attempt']].get('repeat_of'))
                                    for e in results if e['status'] == 'completed'),
            'holdout_views': len(views),
        }
        return {
            'events': rows, 'counts': counts,
            'holdout_overlaps': overlaps,
            'prior_holdout_views_at_trial': prior_exposure,
            'prior_training_runs_at_trial': prior_training,
            'prior_training_runs_at_view': prior_training_at_view,
            'holdout_freshness': 'unknown' if not views else 'seen',
            'history_completeness': 'unknown',
            'notice': 'Observed counts are lower bounds; unrecorded activity cannot be detected.',
        }



def validate(e, rows):
    if not isinstance(e, dict):
        raise ValueError('event must be an object')
    required(e, 'id', 'type')
    schemas = {
        'revision': {'id','type','family','hypothesis','reason','falsifier','previous'},
        'trial': {'id','type','revision','strategy_version','dataset_version','dataset_sha256','risk_version','seed','params','train_start','train_end','holdout_start','holdout_end'},
        'holdout_view': {'id','type','trial','start','end','reason'},
        'run': {'id','type','trial','status','reason','metrics','repeat_of','exposure','view'},
        'replay_attempt': {'id','type','trial','mode','exposure','view','repeat_of'},
        'replay_result': {'id','type','attempt','status','reason','output_sha256'},
        'selection': {'id','type','trial','reason'},
        'rejection': {'id','type','trial','reason','reopen_criteria'},
    }
    if e['type'] not in schemas or set(e) - schemas[e['type']]:
        raise ValueError('unknown event type or fields')
    prior = {r['event']['id']: r['event'] for r in rows}
    if e['id'] in prior:
        raise ValueError('duplicate id')
    def ref(key, kind):
        required(e, key)
        obj = prior.get(e[key])
        if not obj or obj['type'] != kind:
            raise ValueError('invalid ' + key)
        return obj
    typ = e['type']
    for key in ('previous', 'repeat_of'):
        if key in e:
            required(e, key)
    if typ == 'revision':
        required(e, 'family', 'hypothesis', 'reason', 'falsifier')
        if e.get('previous'):
            old = ref('previous', 'revision')
            if old['family'] != e['family']:
                raise ValueError('family cannot change')
    elif typ == 'trial':
        ref('revision', 'revision')
        required(e, 'strategy_version', 'dataset_version', 'dataset_sha256', 'risk_version', 'train_start', 'train_end', 'holdout_start', 'holdout_end')
        if not digest_ok(e['dataset_sha256']) or type(e.get('seed')) is not int or not isinstance(e.get('params'), dict):
            raise ValueError('invalid dataset hash, seed or params')
        a, b, c, d = [stamp(e[k]) for k in ('train_start', 'train_end', 'holdout_start', 'holdout_end')]
        if not a < b <= c < d:
            raise ValueError('training and holdout must be ordered and nonoverlapping')
    elif typ == 'holdout_view':
        trial = ref('trial', 'trial')
        required(e, 'start', 'end', 'reason')
        if not stamp(trial['holdout_start']) <= stamp(e['start']) < stamp(e['end']) <= stamp(trial['holdout_end']):
            raise ValueError('view outside declared holdout')
    elif typ in ('run', 'replay_attempt'):
        trial = ref('trial', 'trial')
        if typ == 'run':
            if e.get('status') not in ('failed', 'completed') or e.get('exposure') not in ('training', 'holdout'):
                raise ValueError('invalid run status or exposure')
            if e['exposure'] == 'holdout':
                view = ref('view', 'holdout_view')
                if view['trial'] != e['trial']:
                    raise ValueError('view trial mismatch')
            if not isinstance(e.get('metrics', {}), dict) or any(not isinstance(k, str) or type(v) not in (int, float) for k, v in e.get('metrics', {}).items()):
                raise ValueError('metrics must be finite numeric values')
            if e['status'] == 'failed':
                required(e, 'reason')
                if e.get('metrics'):
                    raise ValueError('failed run cannot be scored')
        else:
            if e.get('mode') not in ('scans', 'cycles') or e.get('exposure') not in ('training', 'holdout'):
                raise ValueError('invalid replay mode or exposure')
            if e['exposure'] == 'holdout':
                view = ref('view', 'holdout_view')
                if view['trial'] != e['trial']:
                    raise ValueError('view trial mismatch')
        if e.get('exposure') == 'holdout' and any(x['type'] in ('run', 'replay_attempt') and x.get('view') == e.get('view') for x in prior.values()):
            raise ValueError('holdout view already used')
        if e.get('repeat_of'):
            old = prior.get(e['repeat_of'])
            if not old or old['type'] != typ or old['trial'] != e['trial']:
                raise ValueError('repeat must reference same predeclared trial and run type')
            if typ == 'run' and (old.get('status'), old.get('metrics', {}), old.get('exposure')) != (e.get('status'), e.get('metrics', {}), e.get('exposure')):
                raise ValueError('repeat differs from recorded result')
            if typ == 'replay_attempt' and (old['mode'], old['exposure']) != (e['mode'], e['exposure']):
                raise ValueError('repeat mode or exposure differs')
    elif typ == 'replay_result':
        attempt = ref('attempt', 'replay_attempt')
        if e['id'] != attempt['id'] + ':result':
            raise ValueError('replay result id mismatch')
        if any(x['type'] == 'replay_result' and x['attempt'] == e['attempt'] for x in prior.values()):
            raise ValueError('attempt already finished')
        if e.get('status') not in ('failed', 'completed'):
            raise ValueError('invalid replay status')
        if e['status'] == 'completed' and not digest_ok(e.get('output_sha256')):
            raise ValueError('missing output hash')
        if e['status'] == 'completed' and attempt.get('repeat_of'):
            original = prior.get(attempt['repeat_of'] + ':result')
            if not original or original['type'] != 'replay_result' or original['attempt'] != attempt['repeat_of'] or original['status'] != 'completed' or original.get('output_sha256') != e['output_sha256']:
                raise ValueError('repeat result mismatch')
    elif typ in ('selection', 'rejection'):
        ref('trial', 'trial')
        required(e, 'reason')
        if typ == 'rejection':
            required(e, 'reopen_criteria')
    else:
        raise ValueError('unknown event type')
    canonical(e)


def replay(journal, spec, filename):
    if not isinstance(spec, dict) or set(spec) - {'id','trial','mode','exposure','repeat_of'}:
        raise ValueError('invalid replay specification')
    required(spec, 'id', 'trial', 'mode', 'exposure')
    if 'repeat_of' in spec:
        required(spec, 'repeat_of')
    if spec['id'].endswith((':view', ':result')):
        raise ValueError('reserved replay id')
    if spec['mode'] not in ('scans', 'cycles') or spec['exposure'] not in ('training', 'holdout'):
        raise ValueError('invalid replay mode or exposure')
    rows, _ = journal._events()
    trials = {r['event']['id']: r['event'] for r in rows if r['event']['type'] == 'trial'}
    existing = {r['event']['id']: r['event'] for r in rows}
    if spec['id'] in existing:
        old = existing[spec['id']]
        expected = dict(spec, type='replay_attempt')
        if spec['exposure'] == 'holdout': expected['view'] = spec['id'] + ':view'
        if old != expected: raise ValueError('conflicting event id')
        result = existing.get(spec['id'] + ':result')
        if result: return result
        raise ValueError('attempt already recorded without result; use a new id')
    if spec['id'] + ':result' in existing or (spec['exposure'] == 'holdout' and spec['id'] + ':view' in existing):
        raise ValueError('reserved id already exists')
    trial = trials.get(spec['trial'])
    if trial is None:
        raise ValueError('unknown trial')
    attempt = dict(spec, type='replay_attempt')
    # Reserve the access and attempt together under a write lock before reading
    # the fixture. Only the writer that creates the attempt evaluates it.
    journal.db.execute('BEGIN IMMEDIATE')
    try:
        current, prev = journal._events()
        by_id = {r['event']['id']: r['event'] for r in current}
        attempt = dict(spec, type='replay_attempt')
        pending = []
        if spec['exposure'] == 'holdout':
            view = {'id': spec['id'] + ':view', 'type': 'holdout_view', 'trial': spec['trial'], 'start': trial['holdout_start'], 'end': trial['holdout_end'], 'reason': 'replay attempt'}
            attempt['view'] = view['id']
            pending.append(view)
        if spec['id'] in by_id:
            if by_id[spec['id']] != attempt:
                raise ValueError('conflicting event id')
            done = by_id.get(spec['id'] + ':result')
            journal.db.execute('COMMIT')
            if done:
                return done
            raise ValueError('attempt already in progress or interrupted')
        if spec['id'] + ':result' in by_id or any(x['id'] in by_id for x in pending):
            raise ValueError('reserved id already exists')
        pending.append(attempt)
        for item in pending:
            validate(item, current)
            n = len(current) + 1
            now = datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')
            if current and stamp(now) < stamp(current[-1]['recorded']):
                raise ValueError('clock moved backwards')
            payload = canonical(item)
            hashed = sha(canonical([n, item['id'], now, payload, prev]).encode())
            journal.db.execute('INSERT INTO events VALUES (?,?,?,?,?,?)', (n, item['id'], now, payload, prev, hashed))
            current.append({'seq': n, 'recorded': now, 'event': item})
            prev = hashed
        journal.db.execute('COMMIT')
    except BaseException:
        if journal.db.in_transaction:
            journal.db.execute('ROLLBACK')
        raise
    result = {'id': spec['id'] + ':result', 'type': 'replay_result', 'attempt': spec['id']}
    try:
        data = Path(filename).read_bytes()
        if sha(data) != trial['dataset_sha256']:
            raise ValueError('dataset hash mismatch')
        records = [read_json(line) for line in data.decode('utf-8').splitlines() if line.strip()]
        if not records:
            raise ValueError('empty replay')
        period = 'train' if spec['exposure'] == 'training' else 'holdout'
        start, end = [stamp(trial[period + '_' + k]).timestamp() * 1000 for k in ('start', 'end')]
        for record in records:
            if not isinstance(record, dict):
                raise ValueError('invalid replay record')
            ms = record.get('decision_ms' if spec['mode'] == 'scans' else 'now')
            if type(ms) is not int or not start <= ms < end:
                raise ValueError('replay time outside declared exposure')
            if spec['mode'] == 'scans' and ('gap' not in record and record.get('seed') != trial['seed']):
                raise ValueError('seed mismatch')
        if trial['strategy_version'] != ('scanner-1' if spec['mode'] == 'scans' else 'cycles-1'):
            raise ValueError('replay strategy version mismatch')
        if spec['mode'] == 'cycles' and trial['seed'] != 0:
            raise ValueError('cycles replay requires seed 0')
        output = replay_scans(records) if spec['mode'] == 'scans' else replay_cycles(records)
        if spec['mode'] == 'scans' and any(x['status'] != 'match' for x in output):
            raise ValueError('partial or gap replay')
        if spec['mode'] == 'cycles' and any(str(x['risk_version']) != trial['risk_version'] for x in output):
            raise ValueError('risk version mismatch')
        output_hash = sha(canonical(output).encode())
        if spec.get('repeat_of'):
            previous = [r['event'] for r in journal._events()[0] if r['event']['type'] == 'replay_result' and r['event']['attempt'] == spec['repeat_of']]
            if not previous or previous[0].get('status') != 'completed' or previous[0].get('output_sha256') != output_hash:
                raise ValueError('repeat output differs or prior result missing')
        result.update(status='completed', output_sha256=output_hash)
    except (ValueError, TypeError, KeyError, OSError, UnicodeError, OverflowError, RecursionError) as exc:
        result.update(status='failed', reason='replay validation failed')
    journal._append(result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', required=True, help='dedicated local *.research.db')
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('append'); p.add_argument('event', help='JSON file')
    sub.add_parser('validate')
    p = sub.add_parser('snapshot'); p.add_argument('--as-of')
    p = sub.add_parser('replay'); p.add_argument('spec', help='JSON attempt file'); p.add_argument('jsonl')
    args = parser.parse_args(argv)
    journal = None
    try:
        journal = Journal(args.db, create=args.command in ('append', 'replay'))
        if args.command == 'append':
            event = read_json(Path(args.event).read_text(encoding='utf-8'))
            if not isinstance(event, dict) or event.get('type') in ('replay_attempt', 'replay_result') or not isinstance(event.get('id'), str) or event['id'].endswith((':view', ':result')):
                raise ValueError('reserved event type')
            result = journal.append(event)
        elif args.command == 'replay':
            result = replay(journal, read_json(Path(args.spec).read_text(encoding='utf-8')), args.jsonl)
        else:
            result = journal.snapshot(getattr(args, 'as_of', None))
            if args.command == 'validate':
                result = {'valid': True, 'events': len(result['events'])}
        print(canonical(result))
        return 1 if result.get('status') == 'failed' else 0
    except (ValueError, TypeError, KeyError, OSError, sqlite3.Error, RecursionError) as exc:
        print('research journal: ' + str(exc), file=sys.stderr)
        return 1
    finally:
        if journal:
            journal.close()


if __name__ == '__main__':
    raise SystemExit(main())

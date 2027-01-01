"""Transactional, replay-verified journal for offline portfolio B only."""
import hashlib
import json
from dataclasses import asdict, fields, is_dataclass

from backend.trading.spot import Quote, Replay
from backend.trading.risk import VERSION as RISK_VERSION

VERSION = '1'
SOURCE = 'offline-spot-replay-9a'


def _load(raw):
    def unique(pairs):
        out = {}
        for k, v in pairs:
            if k in out:
                raise ValueError('duplicate JSON key')
            out[k] = v
        return out
    return json.loads(raw, object_pairs_hook=unique, parse_constant=lambda _: (_ for _ in ()).throw(ValueError('invalid JSON')))


def _dump(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _hash(value):
    return hashlib.sha256(_dump(value).encode()).hexdigest()


def _state(r):
    def convert(v):
        if is_dataclass(v):
            return convert(asdict(v))
        if isinstance(v, dict):
            return {k: convert(x) for k, x in v.items()}
        if isinstance(v, (tuple, list)):
            return [convert(x) for x in v]
        return v
    return convert(vars(r))


def _typed(event):
    if type(event) is not dict or set(event) != {'kind', 'args'} or type(event['kind']) is not str or type(event['args']) is not dict:
        raise ValueError('invalid event')
    kind, args = event['kind'], event['args']
    schemas = {'advance': {'now': int}, 'monitor': {'now': int},
               'quote': {'q': dict, 'now': int},
               'submit': {'order_id': str, 'symbol': str, 'qty': int, 'now': int},
               'fill': {'order_id': str, 'q': dict, 'now': int},
               'exit': {'order_id': str, 'symbol': str, 'q': dict, 'now': int}}
    schema = schemas.get(kind)
    if schema is None or set(args) != set(schema) or any(type(args[k]) is not t for k, t in schema.items()):
        raise ValueError('invalid event arguments')
    args = dict(args)
    if 'q' in args:
        q = args['q']
        types = {f.name: (str if f.name in ('symbol', 'currency') else bool if f.name == 'halted' else int) for f in fields(Quote)}
        if set(q) != set(types) or any(type(q[k]) is not t for k, t in types.items()):
            raise ValueError('invalid quote schema')
        args['q'] = Quote(**q)
    return kind, args


def _apply(r, event):
    kind, args = _typed(event)
    try:
        {'advance': r.advance, 'monitor': r.monitor, 'quote': r.quote,
         'submit': r.submit, 'fill': r.fill, 'exit': r.exit}[kind](**args)
    except ValueError as exc:
        return {'accepted': False, 'reason': str(exc)}
    return {'accepted': True, 'reason': None}


def _transaction(db):
    if db.autocommit:
        raise ValueError('transaction required')


def _trial(trial):
    if type(trial) is not str or not trial.strip():
        raise ValueError('invalid trial')


def initialize(db, trial, *, fee_bps=10, slip_bps=10):
    _transaction(db)
    _trial(trial)
    r = Replay(fee_bps, slip_bps)
    config = {'version': VERSION, 'source': SOURCE, 'trial': trial, 'risk_version': RISK_VERSION, 'fee_bps': fee_bps, 'slip_bps': slip_bps}
    db.execute('''CREATE TABLE IF NOT EXISTS spot_accounts (version TEXT, trial TEXT, config TEXT NOT NULL, state TEXT NOT NULL, head TEXT NOT NULL, PRIMARY KEY(version, trial))''')
    db.execute('''CREATE TABLE IF NOT EXISTS spot_journal (version TEXT, trial TEXT, seq BIGINT, event_id TEXT NOT NULL, event TEXT NOT NULL, outcome TEXT NOT NULL, state TEXT NOT NULL, digest TEXT NOT NULL, PRIMARY KEY(version, trial, seq), UNIQUE(version, trial, event_id), FOREIGN KEY(version, trial) REFERENCES spot_accounts(version, trial))''')
    initial = _state(r)
    db.execute('INSERT INTO spot_accounts VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING',
               (VERSION, trial, _dump(config), _dump(initial), _hash(config)))
    state, _, _, actual = _replay(db, trial)
    if _dump(actual) != _dump(config):
        raise ValueError('conflicting trial configuration')
    return state


def _replay(db, trial):
    row = db.execute('SELECT config, state, head FROM spot_accounts WHERE version=%s AND trial=%s FOR UPDATE', (VERSION, trial)).fetchone()
    if row is None:
        raise ValueError('missing spot account')
    config = _load(row[0])
    if type(config) is not dict or set(config) != {'version', 'source', 'trial', 'risk_version', 'fee_bps', 'slip_bps'} or config['version'] != VERSION or config['source'] != SOURCE or config['trial'] != trial or config['risk_version'] != RISK_VERSION:
        raise ValueError('invalid configuration')
    r = Replay(config['fee_bps'], config['slip_bps'])
    digest, seen = _hash(config), {}
    for seq, event_id, raw, outcome_raw, state_raw, stored_digest in db.execute('SELECT seq, event_id, event, outcome, state, digest FROM spot_journal WHERE version=%s AND trial=%s ORDER BY seq', (VERSION, trial)):
        if type(seq) is not int or seq != len(seen) + 1 or type(event_id) is not str or not event_id.strip() or event_id in seen:
            raise ValueError('invalid sequence or event ID')
        event, outcome, snapshot = _load(raw), _load(outcome_raw), _load(state_raw)
        result = _apply(r, event)
        if _dump(result) != _dump(outcome) or _dump(_state(r)) != _dump(snapshot):
            raise ValueError('journal mismatch')
        digest = _hash([digest, seq, event_id, event, outcome, snapshot])
        if digest != stored_digest:
            raise ValueError('journal checksum mismatch')
        seen[event_id] = (event, outcome)
    state = _state(r)
    if _dump(state) != _dump(_load(row[1])) or digest != row[2]:
        raise ValueError('spot account mismatch')
    return state, (r, seen, digest), row, config


def restore(db, trial):
    _transaction(db)
    _trial(trial)
    return _replay(db, trial)[0]


def record(db, trial, event_id, event):
    """Record accepted or rejected outcome; caller commits or rolls back both writes."""
    _transaction(db)
    _trial(trial)
    if type(event_id) is not str or not event_id.strip():
        raise ValueError('invalid event ID')
    _typed(event)
    state, (r, seen, digest), _, _ = _replay(db, trial)
    if event_id in seen:
        previous, outcome = seen[event_id]
        if _dump(previous) != _dump(event):
            raise ValueError('conflicting event ID')
        return state, outcome
    outcome = _apply(r, event)
    state = _state(r)
    seq = len(seen) + 1
    digest = _hash([digest, seq, event_id, event, outcome, state])
    db.execute('INSERT INTO spot_journal VALUES (%s,%s,%s,%s,%s,%s,%s,%s)',
               (VERSION, trial, seq, event_id, _dump(event), _dump(outcome), _dump(state), digest))
    db.execute('UPDATE spot_accounts SET state=%s, head=%s WHERE version=%s AND trial=%s',
               (_dump(state), digest, VERSION, trial))
    return state, outcome

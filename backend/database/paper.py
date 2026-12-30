"""Versioned append-only paper events and reconciled materialized balances."""

import json
from contextlib import closing
from dataclasses import asdict

from backend import config
from backend.trading.cycles import Book, Cycle, EXIT_RETRY_POLICY, LEGACY_EXIT_POLICY
from backend.trading.equities import Fixture, apply_fixture, opening
from backend.trading.ledger import MARKETS
from .connection import database

TRIAL = "step3b"
VERSION = "v2"
EXIT_POLICY_KEY = "exit_policy"


def _json(raw):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result
    return json.loads(raw, object_pairs_hook=unique)


def _same(a, b):
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    return a == b


def _decode_cycle(raw):
    payload = _json(raw)
    if not isinstance(payload, dict):
        raise ValueError("invalid journal cycle")
    if EXIT_POLICY_KEY in payload:
        policy = payload.pop(EXIT_POLICY_KEY)
        if type(policy) is not str or policy != EXIT_RETRY_POLICY:
            raise ValueError("unknown exit retry policy")
    else:
        policy = LEGACY_EXIT_POLICY
    return Cycle.decode(payload), policy


def _risk(trial, key):
    return trial.startswith("step4:") and key == "A"


def initialize(db, trial=TRIAL):
    db.execute("""CREATE TABLE IF NOT EXISTS paper_accounts (
        version TEXT, trial TEXT, portfolio TEXT, balance TEXT NOT NULL,
        PRIMARY KEY(version, trial, portfolio))""")
    db.execute("""CREATE TABLE IF NOT EXISTS paper_journal (
        version TEXT, trial TEXT, portfolio TEXT, seq BIGINT, order_id TEXT NOT NULL,
        fixture TEXT NOT NULL, balance TEXT NOT NULL,
        PRIMARY KEY(version, trial, portfolio, seq),
        UNIQUE(version, trial, portfolio, order_id),
        FOREIGN KEY(version, trial, portfolio)
            REFERENCES paper_accounts(version, trial, portfolio))""")
    for key in MARKETS:
        db.execute("""INSERT INTO paper_accounts VALUES (%s,%s,%s,%s)
                      ON CONFLICT DO NOTHING""", (VERSION, trial, key, json.dumps(asdict(Book()) if _risk(trial, key) else opening())))
    return restore(db, trial)


def _advance(account, key, f, seen, times):
    if f.event_ms <= times.get(f.symbol, 0) or f.match_ms < times.get("*", 0):
        raise ValueError("reused or out-of-order quote")
    balance = apply_fixture(account, key, f)
    times[f.symbol], times["*"] = f.event_ms, f.match_ms
    seen[f.order_id] = f
    return balance


def _account(db, trial, key, pending=None, *, observe=None):
    scope = VERSION, trial, key
    where = " WHERE version=%s AND trial=%s AND portfolio=%s"
    # Dashboard reads use a repeatable-read snapshot across all four accounts.
    lock = " FOR UPDATE" if observe is None else ""
    row = db.execute("SELECT balance FROM paper_accounts" + where + lock, scope).fetchone()
    if not row:
        raise ValueError("missing paper account")
    book = Book() if _risk(trial, key) else None
    account, seen, times = asdict(book) if book else opening(), {}, {}

    def advance(event, exit_policy=EXIT_RETRY_POLICY):
        if book:
            book.advance(event, exit_policy=exit_policy)
            seen[event.order_id] = event
            return asdict(book)
        return _advance(account, key, event, seen, times)

    for seq, order_id, raw, snapshot in db.execute(
        "SELECT seq, order_id, fixture, balance FROM paper_journal" + where + " ORDER BY seq", scope
    ):
        if book:
            f, policy = _decode_cycle(raw)
        else:
            f, policy = Fixture(**_json(raw)), None
        if seq != len(seen) + 1 or order_id != f.order_id or order_id in seen:
            raise ValueError("invalid journal sequence or ID")
        account = advance(f, policy)
        if not _same(account, _json(snapshot)):
            raise ValueError("journal mismatch")
        if observe is not None:
            observe(f, account)
    if not _same(account, _json(row[0])):
        raise ValueError("paper balance mismatch")
    if pending is not None:
        if pending.order_id in seen:
            if seen[pending.order_id] != pending or json.dumps(asdict(pending), sort_keys=True) != json.dumps(asdict(seen[pending.order_id]), sort_keys=True):
                raise ValueError("conflicting order ID")
            return account
        account = advance(pending)
        snapshot = json.dumps(account)
        encoded = {**asdict(pending), EXIT_POLICY_KEY: EXIT_RETRY_POLICY} if book else asdict(pending)
        db.execute("INSERT INTO paper_journal VALUES (%s,%s,%s,%s,%s,%s,%s)",
                   (*scope, len(seen), pending.order_id, json.dumps(encoded), snapshot))
        db.execute("UPDATE paper_accounts SET balance=%s" + where, (snapshot, *scope))
    return account


def restore(db, trial=TRIAL):
    return {key: _account(db, trial, key) for key in MARKETS}


def record(db, trial, key, fixture):
    """Internal fixture runner only. Caller owns transaction, including commit."""
    if db.autocommit or type(fixture) is not Fixture or _risk(trial, key):
        raise ValueError("expected a transaction and synthetic fixture")
    return _account(db, trial, key, fixture)


def record_cycle(db, trial, cycle):
    """Internal synthetic events only. Commit together with the balance."""
    if db.autocommit or not _risk(trial, "A") or type(cycle) is not Cycle:
        raise ValueError("expected transactional step4: trial and cycle")
    return _account(db, trial, "A", cycle)


def current(setup=False):
    if not config.URL:
        raise ValueError("PostgreSQL required")
    with closing(database()) as db:
        accounts = initialize(db) if setup else restore(db)
        db.commit()
        return accounts

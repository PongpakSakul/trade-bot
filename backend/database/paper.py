"""Versioned append-only paper events and reconciled materialized balances."""

import json
from contextlib import closing
from dataclasses import asdict

from backend import config
from backend.trading.cycles import Book, Cycle
from backend.trading.equities import Fixture, apply_fixture, opening
from backend.trading.ledger import MARKETS
from .connection import database

TRIAL = "step3b"
VERSION = "v2"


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

    def advance(event):
        if book:
            book.advance(event)
            seen[event.order_id] = event
            return asdict(book)
        return _advance(account, key, event, seen, times)

    for seq, order_id, raw, snapshot in db.execute(
        "SELECT seq, order_id, fixture, balance FROM paper_journal" + where + " ORDER BY seq", scope
    ):
        f = Cycle.decode(json.loads(raw)) if book else Fixture(**json.loads(raw))
        if seq != len(seen) + 1 or order_id != f.order_id or order_id in seen:
            raise ValueError("invalid journal sequence or ID")
        account = advance(f)
        if account != json.loads(snapshot):
            raise ValueError("journal mismatch")
        if observe is not None:
            observe(f, account)
    if account != json.loads(row[0]):
        raise ValueError("paper balance mismatch")
    if pending is not None:
        if pending.order_id in seen:
            if seen[pending.order_id] != pending or json.dumps(asdict(pending), sort_keys=True) != json.dumps(asdict(seen[pending.order_id]), sort_keys=True):
                raise ValueError("conflicting order ID")
            return account
        account = advance(pending)
        snapshot = json.dumps(account)
        db.execute("INSERT INTO paper_journal VALUES (%s,%s,%s,%s,%s,%s,%s)",
                   (*scope, len(seen), pending.order_id, json.dumps(asdict(pending)), snapshot))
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

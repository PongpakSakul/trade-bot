"""Read-only projections from the same replay used by the paper ledger."""

from contextlib import closing

from backend import config
from backend.trading.ledger import MARKETS
from backend.trading.risk import Limits
from .connection import database
from .paper import TRIAL, VERSION, _account, _risk

USD = 10**10


def _equity(state, risk):
    if risk:
        return state["limits"]["equity"]
    # A fill alone cannot establish a liquidation value for the portfolio.
    return None if state["positions"] else state["cash"]


def _portfolio(db, trial, key):
    risk = _risk(trial, key)
    points, history = [], []

    def observe(event, state):
        ts = event.now if risk else event.match_ms
        points.append([ts, _equity(state, risk)])
        events = state["events"] if risk else [[event.side, vars(event)]]
        for kind, *details in events:
            symbol, reason, micros = None, None, None
            if kind in ("BUY", "SELL"):
                symbol, micros = details[-1]["symbol"], details[-1]["micros"]
                if len(details) > 1:
                    reason = details[0]
            elif kind == "PASS":
                symbol, _, micros = details
            else:
                reason = details[0]
                if len(details) > 1:
                    symbol = details[1]
                if len(details) > 2:
                    reason += " · " + details[2]
            history.append(dict(ts=ts, order_id=event.order_id, kind=kind,
                                symbol=symbol, reason=reason, micros=micros))

    state = _account(db, trial, key, observe=observe)
    balance = state["balance"] if risk else state
    policy = None
    if risk:
        limits = Limits(**state["limits"])
        policy = dict(version=state["version"], limits=state["limits"],
                      block=limits.block(state["last_ms"]), exits=state["exits"],
                      pending=state["pending"])
    return dict(**balance, risk=policy, equity=_equity(state, risk),
                points=points, history=history[::-1])


def dashboard(trial=TRIAL):
    if not config.URL:
        raise ValueError("PostgreSQL required")
    with closing(database()) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        trials = [row[0] for row in db.execute(
            """SELECT DISTINCT trial FROM paper_accounts
               WHERE version=%s AND (trial=%s OR trial LIKE %s) ORDER BY trial""",
            (VERSION, TRIAL, "step4:%"))]
        if trial not in trials:
            return None
        portfolios = {key: _portfolio(db, trial, key) for key in MARKETS}
    return dict(mode="PAPER TRADING", automatic=False, version=VERSION,
                trial=trial, trials=trials, portfolios=portfolios,
                units_per_usd=USD, units_per_share=10**6)

"""Replay already-filled US stock fixtures, using integer shares and USD cents."""

from dataclasses import dataclass
from types import MappingProxyType
from typing import Iterable, Mapping

MARKETS = MappingProxyType(
    {"A": "US equities", "B": "Crypto spot", "C": "Solana memes", "D": "S&P 500 proxy"}
)
START_CENTS = 100_000
WATCHLIST = frozenset("AAPL MSFT NVDA AMZN GOOGL META AMD TSLA".split())


@dataclass(frozen=True)
class Fill:
    fill_id: str
    sequence: int
    symbol: str
    side: str
    shares: int
    price_cents: int
    fee_cents: int

    def __post_init__(self):
        if not isinstance(self.fill_id, str) or not self.fill_id.strip():
            raise ValueError("missing fill ID")
        if self.symbol not in WATCHLIST or self.side not in ("BUY", "SELL"):
            raise ValueError("unsupported symbol or side")
        for amount in (self.sequence, self.shares, self.price_cents, self.fee_cents):
            if type(amount) is not int or amount < 0:
                raise ValueError("expected nonnegative integer")
        if not self.sequence or not self.shares or not self.price_cents:
            raise ValueError("sequence, shares and price must be positive")


@dataclass(frozen=True)
class Position:
    shares: int
    cost_cents: int


@dataclass(frozen=True)
class Account:
    cash_cents: int
    realized_cents: int
    fees_cents: int
    positions: Mapping[str, Position]


def replay_us(fills: Iterable[Fill]) -> Mapping[str, Account]:
    """Compute a fresh v2 trial. Only A consumes fills. B–D stay in cash."""
    seen = {}
    positions = {}
    cash, realized, fees, last = START_CENTS, 0, 0, 0
    for fill in fills:
        if not isinstance(fill, Fill):
            raise ValueError("expected a synthetic Fill")
        if fill.fill_id in seen:
            if seen[fill.fill_id] != fill:
                raise ValueError("conflicting fill ID")
            continue
        if fill.sequence <= last:
            raise ValueError("out-of-order fill")
        last = fill.sequence
        seen[fill.fill_id] = fill
        pos = positions.get(fill.symbol, Position(0, 0))
        gross = fill.shares * fill.price_cents
        fees += fill.fee_cents
        if fill.side == "BUY":
            cost = gross + fill.fee_cents
            cash -= cost
            positions[fill.symbol] = Position(
                pos.shares + fill.shares, pos.cost_cents + cost
            )
        else:
            if fill.shares > pos.shares:
                raise ValueError("shorting is disabled")
            # Average cost. Retain fractional-cent remainder in the open lot.
            basis = pos.cost_cents * fill.shares // pos.shares
            proceeds = gross - fill.fee_cents
            cash += proceeds
            realized += proceeds - basis
            if fill.shares == pos.shares:
                del positions[fill.symbol]
            else:
                positions[fill.symbol] = Position(
                    pos.shares - fill.shares, pos.cost_cents - basis
                )
        if cash < 0:
            raise ValueError("insufficient cash")

    accounts = {
        key: Account(START_CENTS, 0, 0, MappingProxyType({})) for key in MARKETS
    }
    accounts["A"] = Account(cash, realized, fees, MappingProxyType(positions))
    return MappingProxyType(accounts)

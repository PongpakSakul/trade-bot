from dataclasses import replace

import pytest

from backend.trading.demo import EXAMPLE
from backend.trading.ledger import Fill, Position, replay_us

buy, sell = EXAMPLE


def test_four_independent_accounts():
    start = replay_us([])
    assert set(start) == set("ABCD")
    assert all(a.cash_cents == 100_000 and not a.positions for a in start.values())
    result = replay_us([buy, buy, sell, buy])
    assert result == replay_us(EXAMPLE)
    assert result["A"].cash_cents == 100_490
    assert result["A"].realized_cents == 490
    assert result["A"].fees_cents == 10
    assert not result["A"].positions
    for key in "BCD":
        assert result[key] == start[key]
    with pytest.raises(TypeError):
        result["B"].positions["AAPL"] = Position(1, 1)


def test_average_cost_and_loss():
    fills = [
        replace(buy, shares=2),
        Fill("add", 2, "AAPL", "BUY", 1, 9010, 1),
        Fill("reduce", 3, "AAPL", "SELL", 1, 8500, 2),
    ]
    account = replay_us(fills)["A"]
    assert account.positions["AAPL"] == Position(2, 18011)
    assert account.realized_cents == -507
    closed = replay_us(fills + [replace(sell, sequence=4, shares=2)])["A"]
    assert closed.cash_cents == 100_000 + closed.realized_cents == 100_477


@pytest.mark.parametrize(
    "changes",
    [
        {"shares": 0},
        {"shares": True},
        {"price_cents": 1.2},
        {"fee_cents": -1},
        {"fill_id": " "},
        {"symbol": "BTC"},
        {"side": "SHORT"},
        {"price_cents": 0},
    ],
)
def test_invalid_fill(changes):
    with pytest.raises(ValueError):
        replace(buy, **changes)


@pytest.mark.parametrize(
    "fills",
    [
        [sell],
        [buy, replace(sell, shares=2)],
        [replace(buy, price_cents=100_000)],
        [buy, replace(buy, fee_cents=7)],
        [buy, replace(sell, sequence=1)],
        [replace(buy, sequence=3), sell],
        [None],
    ],
)
def test_invalid_replay(fills):
    with pytest.raises(ValueError):
        replay_us(fills)

"""A synthetic round trip. Prices are fixtures, not market observations."""

from .ledger import MARKETS, Fill, replay_us

EXAMPLE = (
    Fill("buy-1", 1, "AAPL", "BUY", 1, 9_000, 5),
    Fill("sell-1", 2, "AAPL", "SELL", 1, 9_500, 5),
)

if __name__ == "__main__":
    print("PAPER v2 | synthetic fills | USD")
    for key, account in replay_us(EXAMPLE).items():
        print(
            f"{key} {MARKETS[key]} | cash {account.cash_cents/100:.2f} "
            f"| realized {account.realized_cents/100:+.2f} | fees {account.fees_cents/100:.2f}"
        )

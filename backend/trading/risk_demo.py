"""Run deterministic paper cycles in memory, with no external data or database."""

from .cycles import Book, Cycle, Quote

START_MS = 1782914400000


def scenario():
    for index, price in enumerate((10000, 10000, 9000, None, 8500)):
        now = START_MS + index * 1000
        quotes = {} if price is None else {
            "AAPL": Quote(now, now, price, price, 10**6, 10**6, 0, 0)
        }
        yield Cycle(str(index), now, quotes, signal="AAPL" if index == 0 else None)


if __name__ == "__main__":
    book = Book()
    print("PAPER TRADING", book.version)
    for cycle in scenario():
        book.advance(cycle)
        print(cycle.now, book.events, "equity", book.limits.equity)
    print("USD", book.balance["cash"] / 10**10)

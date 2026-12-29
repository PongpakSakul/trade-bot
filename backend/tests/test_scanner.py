from backend import config
from backend.strategies import screen as sc
from backend.database import repositories as repo
from backend.api.scanner import scans

now = 1800000000000
pair = dict(
    chainId="solana",
    dexId="raydium",
    pairAddress="one",
    baseToken=dict(symbol="TEST", address="mint"),
    pairCreatedAt=now - 900000,
    liquidity=dict(usd=30000),
    marketCap=100000,
    volume=dict(m5=10000),
    txns=dict(m5=dict(buys=30, sells=20)),
)


def test_thresholds():
    assert sc.classify(pair, now)["state"] == "MOMENTUM"
    assert sc.classify(dict(pair, volume=dict(m5=9999)), now)["state"] == "BASELINE"
    assert sc.classify(dict(pair, marketCap=5000001), now)["state"] == "FILTERED"


def test_missing():
    for changes in [
        dict(marketCap=None, fdv=200000),
        dict(pairCreatedAt=None),
        dict(txns=dict(m5=dict(buys=70, sells=0))),
    ]:
        assert sc.classify(dict(pair, **changes), now)["state"] == "VERIFY"


def test_selection():
    other = dict(pair, pairAddress="two", liquidity=dict(usd=40000))
    values = sc.select(
        [pair, other, dict(pair, dexId="x", liquidity=dict(usd=50000))], now
    )
    assert len(values) == 1 and values[0]["pair"] == "two"


def test_store(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SQLITE_PATH", tmp_path / "test.db")
    monkeypatch.setattr(config, "URL", None)
    repo.init()
    for ts in [1, 2]:
        repo.save(dict(ts=ts, rows=[sc.classify(pair, now)], errors=[]))
    repo.init()
    assert [r["ts"] for r in scans()["history"]] == [2, 1]

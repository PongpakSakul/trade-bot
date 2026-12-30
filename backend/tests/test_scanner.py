from itertools import permutations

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


def _mk(pair_id, mint, **changes):
    return dict(
        pair,
        pairAddress=pair_id,
        baseToken=dict(symbol=pair_id.upper(), address=mint),
        **changes,
    )


def test_select_mixed_malformed():
    malformed = [
        "RAW_BAD_ROW",
        ["RAW_BAD_LIST"],
        None,
        123,
        (now - 1000, "RAW_BAD_TUPLE"),
        dict(pair, pairAddress="badbase", baseToken="RAW_BAD_BASE"),
        _mk("badliq", "mliq", liquidity="RAW_BAD_LIQ"),
        _mk("badvol", "mvol", volume=["RAW_BAD_VOL"]),
        _mk("badtxns", "mtxns", txns="RAW_BAD_TXNS"),
        _mk("badm5", "mm5", txns=dict(m5="RAW_BAD_M5")),
        dict(pair, pairAddress="nosym", baseToken=dict(address="mnosym")),
        dict(pair, pairAddress="blanksym", baseToken=dict(symbol="   ", address="mblank")),
        _mk("nanliq", "mnliq", liquidity=dict(usd=float("nan"))),
        (now - 1000, _mk("infvol", "mivol", volume=dict(m5=float("inf")))),
        _mk("ninfmc", "mnmc", marketCap=float("-inf")),
        _mk("boolliq", "mbliq", liquidity=dict(usd=True)),
        _mk("boolvol", "mbvol", volume=dict(m5=True)),
        _mk("boolmc", "mbmc", marketCap=True),
        _mk("boolbuys", "mbbuys", txns=dict(m5=dict(buys=True, sells=20))),
        _mk("boolprice", "mbprice", priceUsd=True),
        _mk("negbuys", "mnbuys", txns=dict(m5=dict(buys=-1, sells=60))),
        _mk("negsells", "mnsells", txns=dict(m5=dict(buys=60, sells=-1))),
        _mk("badpricestr", "mpstr", priceUsd="RAW_BAD_PRICE"),
        _mk("badpriceneg", "mpneg", priceUsd="-1"),
        _mk("badpricenan", "mpnan", priceUsd=float("nan")),
    ]
    errors = []
    rows = sc.select([(now - 1000, pair), *malformed], now, errors=errors)
    assert sc.select([(now - 1000, pair), *malformed], now) == rows
    valid = [r for r in rows if r["pair"] == "one"]
    assert rows == valid
    assert len(valid) == 1 and valid[0]["state"] == "MOMENTUM"
    assert [r["pair"] for r in rows if r["state"] == "MOMENTUM"] == ["one"]
    assert errors
    for err in errors:
        assert isinstance(err, str) and err.strip()
        assert "\n" not in err and "Traceback" not in err and "RAW_BAD_" not in err
    for reason in ("invalid_liquidity", "invalid_volume", "invalid_txns", "invalid_price"):
        assert any(reason in err for err in errors)

    plain = sc.select([pair], now)
    timed = sc.select([(now - 1000, pair)], now)
    assert len(plain) == len(timed) == 1
    assert plain[0]["pair"] == timed[0]["pair"] == "one"
    assert plain[0]["state"] == timed[0]["state"] == "MOMENTUM"


def test_select_duplicates_and_conflicts():
    other = _mk("two", "mint2", volume=dict(m5=12000))
    dup_inputs = [pair, dict(pair), other]
    expected = sc.select(dup_inputs, now)
    assert len(expected) == 2
    for perm in permutations(dup_inputs):
        assert sc.select(list(perm), now) == expected

    equal_dups = sc.select([(now - 1000, pair), (now - 1000, dict(pair))], now)
    assert len(equal_dups) == 1 and equal_dups[0]["state"] == "MOMENTUM"

    conflict_a = dict(pair, volume=dict(m5=10000), liquidity=dict(usd=30000))
    conflict_b = dict(pair, volume=dict(m5=15000), liquidity=dict(usd=40000))
    for batch in [
        [conflict_a, conflict_b],
        [conflict_b, conflict_a],
        [(now - 1000, conflict_a), (now - 1000, conflict_b)],
        [(now - 1000, conflict_b), (now - 1000, conflict_a)],
    ]:
        rows = sc.select(batch, now)
        assert len(rows) == 1
        assert rows[0]["pair"] == "one"
        assert rows[0]["state"] == "VERIFY"
        assert rows[0]["baseline"] is False


def test_select_timestamps_and_future():
    baseline_p = dict(pair, volume=dict(m5=9999))
    verify_p = dict(pair, pairCreatedAt=None)

    triples = [
        (now - 3000, verify_p),
        (now - 2000, baseline_p),
        (now - 1000, pair),
    ]
    first = sc.select(triples, now)
    assert len(first) == 1 and first[0]["state"] == "MOMENTUM"
    for perm in permutations(triples):
        assert sc.select(list(perm), now) == first

    for batch in [
        [(now - 2000, pair), (now - 1000, baseline_p)],
        [(now - 1000, baseline_p), (now - 2000, pair)],
    ]:
        rows = sc.select(batch, now)
        assert len(rows) == 1 and rows[0]["state"] == "BASELINE"

    for batch, expected_state in [
        ([(now - 1000, baseline_p), (now + 3_600_000, pair)], "BASELINE"),
        ([(now + 3_600_000, pair), (now - 1000, baseline_p)], "BASELINE"),
        ([(now - 1000, pair), (now + 3_600_000, baseline_p)], "MOMENTUM"),
        ([(now + 3_600_000, baseline_p), (now - 1000, pair)], "MOMENTUM"),
    ]:
        rows = sc.select(batch, now)
        assert len(rows) == 1 and rows[0]["state"] == expected_state


def test_select_stable_ties():
    same_mint = [dict(pair, pairAddress=pid) for pid in ("a", "b", "c")]
    winner = sc.select(same_mint, now)
    assert len(winner) == 1 and winner[0]["pair"] == "a"
    for perm in permutations(same_mint):
        assert sc.select(list(perm), now) == winner

    across_mints = [
        _mk("hi", "minthi", volume=dict(m5=20000)),
        _mk("a", "minta", volume=dict(m5=10000)),
        _mk("b", "mintb", volume=dict(m5=10000)),
        _mk("c", "mintc", volume=dict(m5=10000)),
    ]
    ordered = sc.select(across_mints, now)
    assert len(ordered) == 4 and ordered[0]["pair"] == "hi"
    assert [r["pair"] for r in ordered[1:]] == ["a", "b", "c"]
    for perm in permutations(across_mints):
        assert sc.select(list(perm), now) == ordered


def test_select_invalid_ids():
    invalid = [
        dict(pair, pairAddress="RAW_BAD_PAIR", baseToken=dict(symbol="OK", address="mint1")),
        dict(pair, pairAddress="pair1", baseToken=dict(symbol="OK", address="RAW_BAD_MINT")),
        dict(pair, pairAddress="bad/pair", baseToken=dict(symbol="OK", address="mint2")),
        dict(pair, pairAddress="pair2", baseToken=dict(symbol="OK", address="bad-mint")),
        dict(pair, pairAddress="p\u00e9ir", baseToken=dict(symbol="OK", address="mint3")),
        dict(pair, pairAddress="pair3", baseToken=dict(symbol="OK", address="m\u00e9nt")),
        dict(pair, pairAddress="   ", baseToken=dict(symbol="OK", address="mint4")),
        dict(pair, pairAddress="pair4", baseToken=dict(symbol="OK", address="")),
        dict(pair, pairAddress=123, baseToken=dict(symbol="OK", address="mint5")),
        dict(pair, pairAddress="pair5", baseToken=dict(symbol="OK", address=None)),
    ]
    only_invalid_errors = []
    assert sc.select(invalid, now, errors=only_invalid_errors) == []
    assert only_invalid_errors

    errors = []
    rows = sc.select([pair, *invalid], now, errors=errors)
    assert rows == sc.select([pair], now)
    assert len(rows) == 1 and rows[0]["pair"] == "one" and rows[0]["state"] == "MOMENTUM"
    assert errors
    for err in errors:
        assert isinstance(err, str) and err.strip()
        assert "\n" not in err and "Traceback" not in err and "RAW_BAD_" not in err

import math
import re

from . import baseline, momentum

_PRICE_RE = re.compile(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


class _InvalidRow(ValueError):
    pass


def _check_now(now):
    if isinstance(now, bool) or not isinstance(now, int) or now < 0:
        raise ValueError("invalid_now")
    try:
        if not math.isfinite(float(now)):
            raise ValueError("invalid_now")
    except OverflowError:
        raise ValueError("invalid_now")


def _opt_dict(parent, key, err):
    val = parent.get(key)
    if val is None:
        return {}
    if not isinstance(val, dict):
        raise _InvalidRow(err)
    return val


def _opt_num(val, err, signed=False):
    if val is None:
        return None
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise _InvalidRow(err)
    try:
        num = float(val)
    except OverflowError:
        raise _InvalidRow(err)
    if not math.isfinite(num) or (not signed and num < 0):
        raise _InvalidRow(err)
    return 0.0 if num == 0 else num


def _opt_int(val, err):
    if val is None:
        return None
    if isinstance(val, bool) or not isinstance(val, int) or val < 0:
        raise _InvalidRow(err)
    try:
        if not math.isfinite(float(val)):
            raise _InvalidRow(err)
    except OverflowError:
        raise _InvalidRow(err)
    return val


def _opt_price(val):
    if val is None:
        return None
    if not isinstance(val, str) or not _PRICE_RE.fullmatch(val):
        raise _InvalidRow("invalid_price")
    num = float(val)
    if not math.isfinite(num) or num <= 0:
        raise _InvalidRow("invalid_price")
    return val


def _safe_id(val, err):
    if not isinstance(val, str) or not val.isascii() or not val.isalnum():
        raise _InvalidRow(err)
    return val


def _symbol(val):
    if (
        not isinstance(val, str)
        or not val.strip()
        or any(ord(c) < 32 or ord(c) == 127 or 0xD800 <= ord(c) <= 0xDFFF for c in val)
    ):
        raise _InvalidRow("invalid_symbol")
    return val


def _row_key(r):
    return (
        r["pair"],
        r["mint"],
        r["symbol"],
        (0,) if r["liquidity"] is None else (1, r["liquidity"]),
        (0,) if r["cap"] is None else (1, r["cap"]),
        (0,) if r["age"] is None else (1, r["age"]),
        (0,) if r["volume"] is None else (1, r["volume"]),
        (0,) if r["buys"] is None else (1, r["buys"]),
        (0,) if r["sells"] is None else (1, r["sells"]),
        (0,) if r["price"] is None else (1, r["price"]),
        (0,) if r["change"] is None else (1, r["change"]),
        r["state"],
        r["baseline"],
    )


def classify(p, now):
    _check_now(now)
    if not isinstance(p, dict):
        raise _InvalidRow("invalid_item")
    token = p.get("baseToken")
    if not isinstance(token, dict):
        raise _InvalidRow("invalid_base_token")
    symbol = _symbol(token.get("symbol"))
    mint = _safe_id(token.get("address"), "invalid_mint")
    pair = _safe_id(p.get("pairAddress"), "invalid_pair")
    price = _opt_price(p.get("priceUsd"))
    liq = _opt_num(_opt_dict(p, "liquidity", "invalid_liquidity").get("usd"), "invalid_liquidity")
    cap = _opt_num(p.get("marketCap"), "invalid_market_cap")
    created = _opt_int(p.get("pairCreatedAt"), "invalid_pair_created_at")
    age = (now - created) / 60000 if created else None
    vol = _opt_num(_opt_dict(p, "volume", "invalid_volume").get("m5"), "invalid_volume")
    tx = _opt_dict(_opt_dict(p, "txns", "invalid_txns"), "m5", "invalid_txns")
    b = _opt_int(tx.get("buys"), "invalid_txns")
    s = _opt_int(tx.get("sells"), "invalid_txns")
    change = _opt_num(
        _opt_dict(p, "priceChange", "invalid_price_change").get("m5"),
        "invalid_price_change",
        signed=True,
    )
    missing = None in (liq, cap, age) or age < 0
    base = bool(not missing and baseline.qualifies(liq, cap, age))
    if missing:
        state = "VERIFY"
    elif not base:
        state = "FILTERED"
    elif None in (b, s, vol) or not s:
        state = "VERIFY"
    elif momentum.qualifies(vol, b, s):
        state = "MOMENTUM"
    else:
        state = "BASELINE"
    return dict(
        symbol=symbol,
        mint=mint,
        pair=pair,
        price=price,
        liquidity=liq,
        cap=cap,
        age=age,
        volume=vol,
        buys=b,
        sells=s,
        state=state,
        baseline=base,
        change=change,
    )


def _unpack(item):
    if isinstance(item, dict):
        return None, item
    if isinstance(item, tuple) and len(item) == 2:
        rec, p = item
        rec = _opt_int(rec, "invalid_received_at")
        if rec is None:
            raise _InvalidRow("invalid_received_at")
        if not isinstance(p, dict):
            raise _InvalidRow("invalid_item")
        return rec, p
    raise _InvalidRow("invalid_item")


def select(pairs, now, errors=None):
    _check_now(now)
    counts = {}
    by_pair = {}
    for item in pairs:
        try:
            rec, p = _unpack(item)
            if rec is not None and rec > now:
                continue
            chain, dex = p.get("chainId"), p.get("dexId")
            if (isinstance(chain, str) and chain and chain != "solana") or (
                isinstance(dex, str) and dex and dex != "raydium"
            ):
                continue
            if chain != "solana" or dex != "raydium":
                raise _InvalidRow("invalid_dex")
            row = classify(p, now)
        except _InvalidRow as exc:
            code = exc.args[0]
            counts[code] = counts.get(code, 0) + 1
            continue
        by_pair.setdefault(row["pair"], []).append((rec, row))

    if errors is not None:
        errors.extend(f"{code}: {counts[code]}" for code in sorted(counts))

    best = {}
    for entries in by_pair.values():
        timed = [(rec, row) for rec, row in entries if rec is not None]
        untimed = [row for rec, row in entries if rec is None]
        if timed:
            latest = max(rec for rec, _ in timed)
            contenders = [row for rec, row in timed if rec == latest] + untimed
        else:
            contenders = untimed
        contenders.sort(key=_row_key)
        row = contenders[0]
        if any(other != row for other in contenders[1:]):
            row = dict(row, state="VERIFY", baseline=False)
        old = best.get(row["mint"])
        if old is None or (
            row["liquidity"] is None,
            -(row["liquidity"] or 0.0),
            row["pair"],
        ) < (
            old["liquidity"] is None,
            -(old["liquidity"] or 0.0),
            old["pair"],
        ):
            best[row["mint"]] = row

    return sorted(
        best.values(),
        key=lambda r: (r["volume"] is None, -(r["volume"] or 0.0), r["mint"], r["pair"]),
    )

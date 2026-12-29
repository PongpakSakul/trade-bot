from . import baseline, momentum


def classify(p, now):
    liq = (p.get("liquidity") or {}).get("usd")
    cap = p.get("marketCap")
    age = (now - p["pairCreatedAt"]) / 60000 if p.get("pairCreatedAt") else None
    vol = (p.get("volume") or {}).get("m5")
    tx = (p.get("txns") or {}).get("m5") or {}
    b, s = tx.get("buys"), tx.get("sells")
    missing = None in (liq, cap, age) or age < 0
    base = not missing and baseline.qualifies(liq, cap, age)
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
    token = p["baseToken"]
    return dict(
        symbol=token["symbol"],
        mint=token["address"],
        pair=p["pairAddress"],
        price=p.get("priceUsd"),
        liquidity=liq,
        cap=cap,
        age=age,
        volume=vol,
        buys=b,
        sells=s,
        state=state,
        baseline=base,
        change=(p.get("priceChange") or {}).get("m5"),
    )


def select(pairs, now):
    best = {}
    for p in pairs:
        if p.get("chainId") != "solana" or p.get("dexId") != "raydium":
            continue
        row = classify(p, now)
        old = best.get(row["mint"])
        if not old or (row["liquidity"] or 0) > (old["liquidity"] or 0):
            best[row["mint"]] = row
    return sorted(best.values(), key=lambda r: -(r["volume"] or 0))

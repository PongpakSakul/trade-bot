import asyncio
import logging
import time
import httpx
from backend.config import INTERVAL
from backend.database.repositories import save
from backend.providers import dexscreener as dex, raydium
from backend.strategies.screen import select
from backend.history import VERSION, SCANNER_RULE_VERSION, pair, digest


def _valid_id(value):
    return isinstance(value, str) and value.isascii() and value.isalnum()


async def _collect(client):
    errors, pairs, observed = [], [], {}

    async def fetch(name, url, params=None, path=()):
        try:
            res = await client.get(url, params=params)
            res.raise_for_status()
            data = res.json()
            for key in path:
                data = data[key]
            if not isinstance(data, list):
                raise ValueError()
            observed[name] = int(time.time() * 1000)
            return data
        except Exception as exc:
            errors.append(name + " " + type(exc).__name__)
            return []

    pools, profiles = await asyncio.gather(raydium.pools(fetch), dex.profiles(fetch))
    ids, bad_pools = [], 0
    for item in pools:
        pool_id = item.get("id") if isinstance(item, dict) else None
        if _valid_id(pool_id):
            ids.append(pool_id)
        else:
            bad_pools += 1
    if bad_pools:
        errors.append(f"Malformed pools: {bad_pools}")

    raw_mints, bad_profiles = [], 0
    for item in profiles:
        if not isinstance(item, dict):
            bad_profiles += 1
            continue
        chain = item.get("chainId")
        if not isinstance(chain, str) or not chain.strip():
            bad_profiles += 1
            continue
        if chain != "solana":
            continue
        mint = item.get("tokenAddress")
        if _valid_id(mint):
            raw_mints.append(mint)
        else:
            bad_profiles += 1
    mints = list(dict.fromkeys(raw_mints))[:30]
    if bad_profiles:
        errors.append(f"Malformed profiles: {bad_profiles}")

    pool_rows = await dex.pools(fetch, ids) if ids else []
    token_rows = await dex.tokens(fetch, mints) if mints else []
    now = int(time.time() * 1000)
    if pool_rows:
        received = observed.get("Pools", now)
        pairs.extend((received, pair(row), "Pools") for row in pool_rows)
    if token_rows:
        received = observed.get("Tokens", now)
        pairs.extend((received, pair(row), "Tokens") for row in token_rows)
    input_errors = errors.copy()
    rows = select([(received, row) for received, row, _ in pairs], now, errors)
    if not rows:
        errors.append("No Raydium pairs")
    snapshot = dict(
        ts=now,
        version=1,
        errors=errors,
        observed=observed,
        rows=rows,
        pools=len(ids),
        profiles=len(mints),
    )
    record = dict(version=VERSION, scanner_rule_version=SCANNER_RULE_VERSION, decision_ms=now, seed=0, errors=input_errors,
                  inputs=[dict(source=source, received_ms=received, event_ms=None, pair=row)
                          for received, row, source in pairs], expected=snapshot)
    record["digest"] = digest(record)
    return snapshot, record


async def collect(client):
    snapshot, _ = await _collect(client)
    return snapshot


async def loop():
    async with httpx.AsyncClient(timeout=10) as client:
        while True:
            try:
                try:
                    data, record = await _collect(client)
                except Exception as exc:
                    logging.exception("scan failed")
                    record = None
                    data = dict(
                        ts=int(time.time() * 1000), rows=[], errors=[type(exc).__name__]
                    )
                await asyncio.to_thread(save, data, record)
                print(data["ts"], len(data["rows"]), data["errors"], flush=True)
            except Exception:
                logging.exception("storage failed")
            await asyncio.sleep(INTERVAL)

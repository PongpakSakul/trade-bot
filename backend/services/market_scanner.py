import asyncio
import logging
import time
import httpx
from backend.config import INTERVAL
from backend.database.repositories import save
from backend.providers import dexscreener as dex, raydium
from backend.strategies.screen import select


async def collect(client):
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
    ids = [p["id"] for p in pools]
    mints = list(
        dict.fromkeys(
            p["tokenAddress"] for p in profiles if p.get("chainId") == "solana"
        )
    )[:30]
    if ids:
        pairs.extend(await dex.pools(fetch, ids))
    if mints:
        pairs.extend(await dex.tokens(fetch, mints))
    now = int(time.time() * 1000)
    rows = select(pairs, now)
    if not rows:
        errors.append("No Raydium pairs")
    return dict(
        ts=now,
        version=1,
        errors=errors,
        observed=observed,
        rows=rows,
        pools=len(ids),
        profiles=len(mints),
    )


async def loop():
    async with httpx.AsyncClient(timeout=10) as client:
        while True:
            try:
                try:
                    data = await collect(client)
                except Exception as exc:
                    logging.exception("scan failed")
                    data = dict(
                        ts=int(time.time() * 1000), rows=[], errors=[type(exc).__name__]
                    )
                await asyncio.to_thread(save, data)
                print(data["ts"], len(data["rows"]), data["errors"], flush=True)
            except Exception:
                logging.exception("storage failed")
            await asyncio.sleep(INTERVAL)

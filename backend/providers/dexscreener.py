from backend.config import DEX


async def profiles(fetch):
    return await fetch("Profiles", DEX + "/token-profiles/latest/v1")


async def pools(fetch, ids):
    return await fetch(
        "Pools", DEX + "/latest/dex/pairs/solana/" + ",".join(ids), path=("pairs",)
    )


async def tokens(fetch, mints):
    return await fetch("Tokens", DEX + "/tokens/v1/solana/" + ",".join(mints))

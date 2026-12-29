from backend.config import RAY


async def pools(fetch):
    return await fetch(
        "Raydium",
        RAY,
        dict(
            poolType="all",
            poolSortField="volume24h",
            sortType="desc",
            pageSize=20,
            page=1,
        ),
        path=("data", "data"),
    )

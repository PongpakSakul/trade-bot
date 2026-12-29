import asyncio

import httpx
from fastapi.testclient import TestClient
import pytest

from backend import config
from backend.database import repositories
from backend.main import app
from backend.services.market_scanner import collect
from scanner import app as legacy_app
from .test_scanner import pair


def test_api_contract(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SQLITE_PATH", tmp_path / "fixture.db")
    monkeypatch.setattr(config, "URL", None)
    repositories.init()
    assert legacy_app is app
    # Without lifespan, no network worker runs against the fixture.
    client = TestClient(app)
    assert client.get("/api/scans").json() == dict(
        interval=config.INTERVAL, latest=None, history=[]
    )
    for ts in range(61):
        snapshot = dict(ts=ts, rows=[pair], errors=[], version=1)
        repositories.save(snapshot)
    response = client.get("/api/scans")
    assert response.status_code == 200
    assert response.json() == dict(
        interval=config.INTERVAL,
        latest=snapshot,
        history=[dict(ts=i, count=1, errors=[]) for i in range(60, 0, -1)],
    )


@pytest.mark.parametrize("failed", [False, True])
def test_market_sources(failed):
    def handler(request):
        path = request.url.path
        if path == "/pools/info/list":
            return httpx.Response(
                503 if failed else 200, json={"data": {"data": [{"id": "one"}]}}
            )
        if path == "/token-profiles/latest/v1":
            return httpx.Response(
                200, json=[dict(chainId="solana", tokenAddress="mint")]
            )
        if path == "/latest/dex/pairs/solana/one":
            return httpx.Response(200, json={"pairs": [pair]})
        assert path == "/tokens/v1/solana/mint"
        return httpx.Response(200, json=[pair])

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await collect(client)

    data = asyncio.run(run())
    assert data["errors"] == (["Raydium HTTPStatusError"] if failed else [])
    assert len(data["rows"]) == 1
    assert data["pools"] == int(not failed)
    assert set(data["observed"]) == (
        {"Profiles", "Tokens"} if failed else {"Profiles", "Tokens", "Pools", "Raydium"}
    )

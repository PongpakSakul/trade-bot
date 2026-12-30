import asyncio
import time

import httpx
from fastapi.testclient import TestClient
import pytest

from backend import config
from backend.database import repositories
from backend.main import app
from backend.services.market_scanner import collect
from backend.strategies import screen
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


def test_market_sources_mixed_malformed():
    live_now = int(time.time() * 1000)
    valid_pool_pair = dict(pair, pairCreatedAt=live_now - 900000)
    valid_token_pair = dict(
        valid_pool_pair,
        pairAddress="two",
        baseToken=dict(symbol="TWO", address="mint2"),
    )

    def handler(request):
        path = request.url.path
        if path == "/pools/info/list":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "data": [
                            "RAW_BAD_POOL",
                            None,
                            {},
                            {"id": 123},
                            {"id": "  "},
                            {"id": "one"},
                        ]
                    }
                },
            )
        if path == "/token-profiles/latest/v1":
            return httpx.Response(
                200,
                json=[
                    "RAW_BAD_PROFILE",
                    None,
                    dict(chainId="solana"),
                    dict(chainId="solana", tokenAddress=""),
                    dict(chainId="solana", tokenAddress=123),
                    dict(chainId="solana", tokenAddress="mint2"),
                ],
            )
        if path == "/latest/dex/pairs/solana/one":
            return httpx.Response(
                200,
                json={
                    "pairs": [
                        "RAW_BAD_POOL_PAIR",
                        dict(
                            valid_pool_pair,
                            pairAddress="badsym",
                            baseToken=dict(symbol="", address="mb1"),
                        ),
                        dict(
                            valid_pool_pair,
                            pairAddress="badprice",
                            baseToken=dict(symbol="BP", address="mb2"),
                            priceUsd="RAW_BAD_PRICE",
                        ),
                        valid_pool_pair,
                    ]
                },
            )
        assert path == "/tokens/v1/solana/mint2"
        return httpx.Response(
            200,
            json=[
                "RAW_BAD_TOKEN_PAIR",
                dict(
                    valid_pool_pair,
                    pairAddress="badliq",
                    baseToken=dict(symbol="BL", address="mb3"),
                    liquidity="RAW_BAD_LIQ",
                ),
                dict(
                    valid_pool_pair,
                    pairAddress="badneg",
                    baseToken=dict(symbol="BN", address="mb4"),
                    txns=dict(m5=dict(buys=60, sells=-1)),
                ),
                valid_token_pair,
            ],
        )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await collect(client)

    data = asyncio.run(run())
    assert {r["pair"] for r in data["rows"] if r["state"] == "MOMENTUM"} == {"one", "two"}
    assert data["pools"] == 1
    assert set(data["observed"]) == {"Profiles", "Tokens", "Pools", "Raydium"}
    assert data["errors"]
    for err in data["errors"]:
        assert isinstance(err, str) and err.strip()
        assert "\n" not in err and "Traceback" not in err
        assert "RAW_BAD_" not in err and "://" not in err


def test_surrogate_symbol_rejected(monkeypatch):
    now = pair["pairCreatedAt"] + 900000
    bad = dict(
        pair,
        pairAddress="pairbad1",
        baseToken=dict(symbol=chr(55296), address="mintbad1"),
    )
    good = dict(
        pair,
        pairAddress="pairgood1",
        baseToken=dict(symbol="SOL🚀", address="mintgood1"),
    )
    errors = []
    rows = screen.select([bad, good], now, errors)
    assert errors == ["invalid_symbol: 1"]
    assert len(rows) == 1
    assert rows[0]["symbol"] == "SOL🚀"
    assert rows[0]["mint"] == "mintgood1"
    assert rows[0]["pair"] == "pairgood1"

    monkeypatch.setattr(
        "backend.api.scanner.recent",
        lambda: [dict(ts=now, rows=rows, errors=errors)],
    )
    response = TestClient(app).get("/api/scans")
    assert response.status_code == 200
    latest = response.json()["latest"]
    assert latest["rows"] == rows
    assert latest["errors"] == errors

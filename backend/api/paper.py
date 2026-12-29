import logging

from fastapi import APIRouter, HTTPException

from backend.database import paper
from backend.database.dashboard import dashboard
from backend.providers.stocks import Prices

router = APIRouter()
prices = Prices()


@router.get("/api/stocks")
async def stocks():
    return await prices.read()


@router.get("/api/paper")
def accounts():
    try:
        balances = paper.current()
    except Exception:
        logging.exception("Paper balances unavailable")
        raise HTTPException(503, "Paper balances unavailable")
    return dict(mode="PAPER TRADING", automatic=False, version=paper.VERSION,
                trial=paper.TRIAL, units_per_usd=10**10, units_per_share=10**6,
                accounts=balances)


@router.get("/api/portfolio")
def portfolio(trial: str = paper.TRIAL):
    try:
        result = dashboard(trial)
    except Exception:
        logging.exception("Portfolio unavailable")
        raise HTTPException(503, "Portfolio unavailable")
    if result is None:
        raise HTTPException(404, "Unknown trial")
    return result

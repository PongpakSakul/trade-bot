from fastapi import APIRouter
from backend.config import INTERVAL
from backend.database.repositories import recent

router = APIRouter()


@router.get("/api/scans")
def scans():
    history = recent()
    return dict(
        interval=INTERVAL,
        latest=history[0] if history else None,
        history=[
            dict(ts=h["ts"], count=len(h["rows"]), errors=h["errors"]) for h in history
        ],
    )

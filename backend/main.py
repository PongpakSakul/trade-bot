import asyncio
import logging
from backend import config
from backend.api.paper import router as paper_router
from backend.database import paper
from contextlib import asynccontextmanager
from fastapi import FastAPI
from backend.api.scanner import router
from backend.database.repositories import init
from backend.services.market_scanner import loop


@asynccontextmanager
async def lifespan(app):
    init()
    if config.URL:
        try:
            paper.current(setup=True)
        except Exception:
            logging.exception("Paper startup failed, continuing scanner only")
    task = asyncio.create_task(loop())
    yield
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


app = FastAPI(lifespan=lifespan)


app.include_router(router)
app.include_router(paper_router)

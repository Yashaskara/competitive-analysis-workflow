import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI

from app.config import get_settings
from app.db import create_all, init_engine, session_factory
from app.deps import current_customer
from app.logging_setup import configure_logging
from app.models import Customer
from app.routers import analyses, email_connection, internal
from app.schemas import EmailConnectionOut, MeOut
from app.services.analyses import expire_stale

log = logging.getLogger("app")


async def _watchdog(interval: int) -> None:
    while True:
        await asyncio.sleep(interval)
        try:
            db = session_factory()
            try:
                n = await asyncio.to_thread(expire_stale, db)
                if n:
                    log.warning("watchdog failed %d stale analyses", n)
            finally:
                db.close()
        except Exception:
            log.exception("watchdog iteration failed")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    configure_logging(settings.log_level)
    init_engine(settings.database_url)
    create_all()
    task = asyncio.create_task(_watchdog(settings.watchdog_interval_seconds))
    yield
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


app = FastAPI(
    title="Competitive Analysis PoC",
    version="1.0.0",
    description="Python backend that drives a reusable n8n workflow and emails reports from each customer's own Gmail.",
    lifespan=lifespan,
)
app.include_router(analyses.router)
app.include_router(email_connection.router)
app.include_router(internal.router)


@app.get("/health", tags=["meta"])
def health() -> dict:
    return {"status": "ok"}


@app.get("/me", response_model=MeOut, tags=["meta"])
def me(customer: Customer = Depends(current_customer)) -> MeOut:
    conn = customer.email_connection
    return MeOut(
        id=customer.id,
        name=customer.name,
        email_connection=EmailConnectionOut.model_validate(conn) if conn else None,
    )

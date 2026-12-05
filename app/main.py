import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.config import get_settings
from app.db import SessionLocal, init_db
from app.jobs.adapters import get_delivery_adapters
from app.jobs.engine import worker_loop
from app.routers import auth, bookings, contacts, deals, followups, inbox, leads, members, webhooks


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    settings = get_settings()
    stop_event = threading.Event()
    worker: threading.Thread | None = None
    if settings.jobs_enabled:
        worker = threading.Thread(
            target=worker_loop,
            args=(stop_event, SessionLocal, get_delivery_adapters(), settings),
            name="followup-worker",
            daemon=True,
        )
        worker.start()
    try:
        yield
    finally:
        stop_event.set()
        if worker is not None:
            worker.join(timeout=settings.jobs_poll_seconds + 5)


def create_app() -> FastAPI:
    app = FastAPI(title="Pipeline CRM", version="0.5.0", lifespan=lifespan)
    app.include_router(auth.router)
    app.include_router(contacts.router)
    app.include_router(deals.router)
    app.include_router(members.router)
    app.include_router(followups.router)
    app.include_router(bookings.router)
    app.include_router(webhooks.router)
    app.include_router(leads.router)
    app.include_router(inbox.router)

    @app.get("/health", tags=["health"])
    def health():
        return {"status": "ok"}

    frontend_dir = Path(__file__).resolve().parent.parent / "frontend"
    if frontend_dir.is_dir():
        app.mount("/app", StaticFiles(directory=str(frontend_dir), html=True), name="ui")

    return app


app = create_app()

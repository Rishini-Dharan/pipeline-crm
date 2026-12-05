from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.db import init_db
from app.routers import auth, contacts, deals, members


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    yield


def create_app() -> FastAPI:
    app = FastAPI(title="Pipeline CRM", version="0.1.0", lifespan=lifespan)
    app.include_router(auth.router)
    app.include_router(contacts.router)
    app.include_router(deals.router)
    app.include_router(members.router)

    @app.get("/health", tags=["health"])
    def health():
        return {"status": "ok"}

    return app


app = create_app()

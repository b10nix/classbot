"""FastAPI entrypoint for the Plumber Satellite Telegram Mini App API.

Run independently alongside the existing Telegram polling bot:
    uvicorn api.app:app --host 127.0.0.1 --port 8000
"""
from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

load_dotenv(override=False)

from api.routes.bootstrap import router as bootstrap_router
from api.routes.campus import router as campus_router
from api.routes.ec import router as ec_router
from api.routes.feed import router as feed_router
from api.routes.finance import router as finance_router
from api.routes.owner import router as owner_router
from database.db import close_db, connect_db, get_shared_db
from services.miniapp_service import ensure_miniapp_indexes

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    import asyncio
    if os.getenv("MONGO_URI"):
        for attempt in range(3):
            try:
                await connect_db()
                db = get_shared_db()
                if db is not None:
                    await ensure_miniapp_indexes(db)
                break
            except Exception:
                logger.exception("Mini App API MongoDB connect attempt %d failed", attempt + 1)
                if attempt < 2:
                    await asyncio.sleep(2.0)
    yield
    await close_db()


def create_app() -> FastAPI:
    app = FastAPI(
        title="Plumber Satellite Mini App API",
        version="4.5.0",
        lifespan=lifespan,
    )
    allowed_origins = [
        o.strip()
        for o in os.getenv("MINIAPP_CORS_ORIGINS", "http://127.0.0.1:5173,http://localhost:5173").split(",")
        if o.strip()
    ]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "X-Telegram-Init-Data", "X-Dev-User-Id", "X-Dev-First-Name", "X-Dev-Username"],
    )

    @app.get("/api/health")
    async def health():
        return {"status": "ok", "service": "plumber-miniapp-api"}

    app.include_router(bootstrap_router)
    app.include_router(feed_router)
    app.include_router(campus_router)
    app.include_router(finance_router)
    app.include_router(ec_router)
    app.include_router(owner_router)
    return app


app = create_app()

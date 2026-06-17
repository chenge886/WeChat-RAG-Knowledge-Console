from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from backend.app.core.config import FRONTEND_DIR, ensure_base_dirs
from backend.app.db.bootstrap import init_db
from backend.app.routers import (
    auth,
    chat,
    conversations,
    documents,
    eval,
    frontend,
    knowledge,
    settings,
    status,
    tasks,
    token_usage,
    users,
)


def create_app() -> FastAPI:
    ensure_base_dirs()
    app = FastAPI(title="Wechat RAG System", version="0.1.0")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(auth.router)
    app.include_router(knowledge.router)
    app.include_router(users.router)
    app.include_router(token_usage.router)
    app.include_router(settings.router)
    app.include_router(documents.router)
    app.include_router(conversations.router)
    app.include_router(chat.router)
    app.include_router(tasks.router)
    app.include_router(eval.router)
    app.include_router(status.router)

    if FRONTEND_DIR.exists() and (FRONTEND_DIR / "assets").exists():
        app.mount("/assets", StaticFiles(directory=FRONTEND_DIR / "assets"), name="assets")

    app.include_router(frontend.router)

    @app.on_event("startup")
    def startup() -> None:
        init_db()

    return app


app = create_app()

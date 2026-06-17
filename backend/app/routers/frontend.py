from fastapi import APIRouter
from fastapi.responses import FileResponse

from backend.app.core.config import FRONTEND_DIR


router = APIRouter()


@router.get("/")
def index() -> FileResponse:
    return frontend_file(FRONTEND_DIR / "index.html")


@router.get("/{path:path}")
def spa(path: str) -> FileResponse:
    candidate = FRONTEND_DIR / path
    if candidate.exists() and candidate.is_file():
        return frontend_file(candidate)
    return frontend_file(FRONTEND_DIR / "index.html")


def frontend_file(path) -> FileResponse:
    return FileResponse(path, headers={"Cache-Control": "no-store, no-cache, must-revalidate"})

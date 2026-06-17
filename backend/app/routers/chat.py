import sqlite3
from typing import Any

from fastapi import APIRouter, Depends

from backend.app.core.security import current_user
from backend.app.schemas.api import ChatIn
from backend.app.services.chat_service import answer_chat


router = APIRouter()


@router.post("/api/chat")
def chat(payload: ChatIn, user: sqlite3.Row = Depends(current_user)) -> dict[str, Any]:
    return answer_chat(payload, user)

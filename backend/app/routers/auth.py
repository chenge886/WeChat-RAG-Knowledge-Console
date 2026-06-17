import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from backend.app.core.config import now_iso
from backend.app.core.security import create_token, current_user, verify_password
from backend.app.db.session import db
from backend.app.repositories.users import get_user_by_id, get_user_by_username
from backend.app.schemas.api import LoginIn
from backend.app.services.token_service import quota_snapshot


router = APIRouter()


def public_user(user: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": user["id"],
        "username": user["username"],
        "role": user["role"],
        "status": user["status"],
        "daily_token_limit": user["daily_token_limit"],
        "created_at": user["created_at"],
        "last_login_at": user["last_login_at"],
    }


@router.post("/api/auth/login")
def login(payload: LoginIn) -> dict[str, Any]:
    with db() as conn:
        user = get_user_by_username(conn, payload.username)
        if not user or user["status"] != "active" or not verify_password(payload.password, user["password_hash"]):
            raise HTTPException(status_code=401, detail="用户名或密码错误")
        conn.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (now_iso(), user["id"]))
        user = get_user_by_id(conn, user["id"])
        quota = quota_snapshot(conn, user["id"])
    return {"token": create_token(user), "user": public_user(user), "quota": quota}


@router.get("/api/me")
def me(user: sqlite3.Row = Depends(current_user)) -> dict[str, Any]:
    with db() as conn:
        quota = quota_snapshot(conn, user["id"])
    return {"user": public_user(user), "quota": quota}

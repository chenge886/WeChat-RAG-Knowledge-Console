import sqlite3
from typing import Any

from fastapi import APIRouter, Depends

from backend.app.core.security import admin_user
from backend.app.db.session import db


router = APIRouter()


@router.get("/api/admin/token-usage")
def token_usage(_: sqlite3.Row = Depends(admin_user)) -> dict[str, Any]:
    with db() as conn:
        total = conn.execute(
            "SELECT COALESCE(SUM(total_tokens), 0) AS total FROM token_usage_logs WHERE blocked_reason IS NULL"
        ).fetchone()["total"]
        daily = [
            dict(row)
            for row in conn.execute(
                """
                SELECT usage_date, COALESCE(SUM(total_tokens), 0) AS total_tokens, COUNT(*) AS request_count
                FROM token_usage_logs
                WHERE blocked_reason IS NULL
                GROUP BY usage_date
                ORDER BY usage_date DESC
                LIMIT 14
                """
            ).fetchall()
        ]
        by_user = [
            dict(row)
            for row in conn.execute(
                """
                SELECT u.username, COALESCE(SUM(l.total_tokens), 0) AS total_tokens
                FROM users u
                LEFT JOIN token_usage_logs l ON l.user_id = u.id AND l.blocked_reason IS NULL
                GROUP BY u.id
                ORDER BY total_tokens DESC
                """
            ).fetchall()
        ]
        logs = [
            dict(row)
            for row in conn.execute(
                """
                SELECT l.*, u.username
                FROM token_usage_logs l
                JOIN users u ON u.id = l.user_id
                ORDER BY l.id DESC
                LIMIT 100
                """
            ).fetchall()
        ]
    return {"total_tokens": int(total), "daily": daily, "by_user": by_user, "logs": logs}

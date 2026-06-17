import json
import sqlite3

from fastapi import APIRouter, Depends, HTTPException

from backend.app.core.security import admin_user, current_user
from backend.app.db.session import db


router = APIRouter()


@router.get("/api/conversations")
def conversations(user: sqlite3.Row = Depends(current_user)) -> list[dict]:
    with db() as conn:
        rows = conn.execute(
            """
            SELECT c.*, kb.name AS knowledge_base_name
            FROM conversations c
            LEFT JOIN knowledge_bases kb ON kb.id = c.knowledge_base_id
            WHERE c.user_id = ?
            ORDER BY c.updated_at DESC
            """,
            (user["id"],),
        ).fetchall()
    return [dict(row) for row in rows]


@router.get("/api/admin/conversations")
def admin_conversations(_: sqlite3.Row = Depends(admin_user)) -> list[dict]:
    with db() as conn:
        rows = conn.execute(
            """
            SELECT c.id, c.user_id, c.knowledge_base_id, c.title, c.created_at, c.updated_at,
                   u.username, kb.name AS knowledge_base_name
            FROM conversations c
            JOIN users u ON u.id = c.user_id
            LEFT JOIN knowledge_bases kb ON kb.id = c.knowledge_base_id
            ORDER BY c.updated_at DESC
            LIMIT 200
            """
        ).fetchall()
    return [dict(row) for row in rows]


@router.get("/api/conversations/{conversation_id}/messages")
def conversation_messages(conversation_id: str, user: sqlite3.Row = Depends(current_user)) -> list[dict]:
    with db() as conn:
        if user["role"] == "admin":
            conv = conn.execute("SELECT * FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
        else:
            conv = conn.execute(
                "SELECT * FROM conversations WHERE id = ? AND user_id = ?",
                (conversation_id, user["id"]),
            ).fetchone()
        if not conv:
            raise HTTPException(status_code=404, detail="会话不存在")
        rows = conn.execute("SELECT * FROM messages WHERE conversation_id = ? ORDER BY id", (conversation_id,)).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["sources"] = json.loads(item.pop("sources_json") or "[]")
        result.append(item)
    return result


@router.delete("/api/conversations/{conversation_id}")
def delete_conversation(conversation_id: str, user: sqlite3.Row = Depends(current_user)) -> dict:
    with db() as conn:
        if user["role"] == "admin":
            conv = conn.execute("SELECT * FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
        else:
            conv = conn.execute(
                "SELECT * FROM conversations WHERE id = ? AND user_id = ?",
                (conversation_id, user["id"]),
            ).fetchone()
        if not conv:
            raise HTTPException(status_code=404, detail="会话不存在")
        conn.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,))
    return {"ok": True}

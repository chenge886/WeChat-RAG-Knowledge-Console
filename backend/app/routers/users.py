import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from backend.app.core.config import now_iso
from backend.app.core.security import admin_user, hash_password
from backend.app.db.session import db
from backend.app.repositories.knowledge import list_knowledge_bases
from backend.app.repositories.users import get_public_user_by_id, get_user_by_id, list_users as list_user_rows
from backend.app.routers.auth import public_user
from backend.app.schemas.api import UserCreate, UserKnowledgeBasesIn, UserUpdate
from backend.app.services.knowledge_service import default_knowledge_base, serialize_knowledge_base
from backend.app.services.token_service import quota_snapshot


router = APIRouter()


@router.get("/api/admin/users")
def list_users(_: sqlite3.Row = Depends(admin_user)) -> list[dict[str, Any]]:
    with db() as conn:
        rows = list_user_rows(conn)
        result = []
        for row in rows:
            item = public_user(row)
            item.update(quota_snapshot(conn, row["id"]))
            total = conn.execute(
                "SELECT COALESCE(SUM(total_tokens), 0) AS total FROM token_usage_logs WHERE user_id = ? AND blocked_reason IS NULL",
                (row["id"],),
            ).fetchone()["total"]
            item["total_tokens"] = int(total)
            kb_rows = conn.execute(
                """
                SELECT kb.id, kb.name
                FROM knowledge_bases kb
                JOIN user_knowledge_bases ukb ON ukb.knowledge_base_id = kb.id
                WHERE ukb.user_id = ?
                ORDER BY kb.id
                """,
                (row["id"],),
            ).fetchall()
            item["knowledge_bases"] = [dict(kb) for kb in kb_rows]
            item["knowledge_base_ids"] = [int(kb["id"]) for kb in kb_rows]
            result.append(item)
    return result


@router.post("/api/admin/users")
def create_user(payload: UserCreate, _: sqlite3.Row = Depends(admin_user)) -> dict[str, Any]:
    if payload.role not in {"user", "admin"}:
        raise HTTPException(status_code=400, detail="角色只能是 user 或 admin")
    with db() as conn:
        try:
            cursor = conn.execute(
                """
                INSERT INTO users(username, password_hash, role, status, daily_token_limit, created_at)
                VALUES(?, ?, ?, 'active', ?, ?)
                """,
                (payload.username, hash_password(payload.password), payload.role, payload.daily_token_limit, now_iso()),
            )
            default_kb = default_knowledge_base(conn)
            conn.execute(
                """
                INSERT OR IGNORE INTO user_knowledge_bases(user_id, knowledge_base_id, created_at)
                VALUES(?, ?, ?)
                """,
                (cursor.lastrowid, default_kb["id"], now_iso()),
            )
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=400, detail="用户名已存在") from exc
    return {"ok": True}


@router.patch("/api/admin/users/{user_id}")
def update_user(user_id: int, payload: UserUpdate, _: sqlite3.Row = Depends(admin_user)) -> dict[str, Any]:
    updates = []
    params: list[Any] = []
    if payload.role is not None:
        if payload.role not in {"user", "admin"}:
            raise HTTPException(status_code=400, detail="角色只能是 user 或 admin")
        updates.append("role = ?")
        params.append(payload.role)
    if payload.status is not None:
        if payload.status not in {"active", "disabled"}:
            raise HTTPException(status_code=400, detail="状态只能是 active 或 disabled")
        updates.append("status = ?")
        params.append(payload.status)
    if payload.daily_token_limit is not None:
        updates.append("daily_token_limit = ?")
        params.append(payload.daily_token_limit)
    if payload.password:
        updates.append("password_hash = ?")
        params.append(hash_password(payload.password))
    if not updates:
        return {"ok": True}
    params.append(user_id)
    with db() as conn:
        conn.execute(f"UPDATE users SET {', '.join(updates)} WHERE id = ?", params)
    return {"ok": True}


@router.delete("/api/admin/users/{user_id}")
def delete_user(user_id: int, admin: sqlite3.Row = Depends(admin_user)) -> dict[str, Any]:
    if int(admin["id"]) == int(user_id):
        raise HTTPException(status_code=400, detail="不能删除当前登录账号")
    with db() as conn:
        user = get_user_by_id(conn, user_id)
        if not user:
            raise HTTPException(status_code=404, detail="用户不存在")
        conn.execute("DELETE FROM messages WHERE conversation_id IN (SELECT id FROM conversations WHERE user_id = ?)", (user_id,))
        conn.execute("DELETE FROM conversations WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM token_usage_logs WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM user_knowledge_bases WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
    return {"ok": True}


@router.get("/api/admin/users/{user_id}/knowledge-bases")
def user_knowledge_bases(user_id: int, _: sqlite3.Row = Depends(admin_user)) -> dict[str, Any]:
    with db() as conn:
        user = get_public_user_by_id(conn, user_id)
        if not user:
            raise HTTPException(status_code=404, detail="用户不存在")
        all_kbs = [serialize_knowledge_base(row) for row in list_knowledge_bases(conn)]
        selected = [
            int(row["knowledge_base_id"])
            for row in conn.execute("SELECT knowledge_base_id FROM user_knowledge_bases WHERE user_id = ?", (user_id,)).fetchall()
        ]
    return {"user": dict(user), "knowledge_bases": all_kbs, "selected_ids": selected}


@router.put("/api/admin/users/{user_id}/knowledge-bases")
def update_user_knowledge_bases(
    user_id: int,
    payload: UserKnowledgeBasesIn,
    _: sqlite3.Row = Depends(admin_user),
) -> dict[str, Any]:
    selected_ids = sorted({int(kb_id) for kb_id in payload.knowledge_base_ids})
    if not selected_ids:
        raise HTTPException(status_code=400, detail="至少保留一个可用知识库")
    with db() as conn:
        user = get_user_by_id(conn, user_id)
        if not user:
            raise HTTPException(status_code=404, detail="用户不存在")
        placeholders = ",".join("?" for _ in selected_ids)
        found = conn.execute(f"SELECT id FROM knowledge_bases WHERE id IN ({placeholders})", selected_ids).fetchall()
        if len(found) != len(selected_ids):
            raise HTTPException(status_code=400, detail="包含不存在的知识库")
        conn.execute("DELETE FROM user_knowledge_bases WHERE user_id = ?", (user_id,))
        for kb_id in selected_ids:
            conn.execute(
                """
                INSERT INTO user_knowledge_bases(user_id, knowledge_base_id, created_at)
                VALUES(?, ?, ?)
                """,
                (user_id, kb_id, now_iso()),
            )
    return {"ok": True}

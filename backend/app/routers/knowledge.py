import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from backend.app.core.config import DEFAULT_KB_NAME, kb_markdown_dir, kb_minirag_dir, now_iso
from backend.app.core.security import admin_user, current_user
from backend.app.db.session import db
from backend.app.repositories.knowledge import count_documents_for_kb, list_knowledge_bases
from backend.app.schemas.api import KnowledgeBaseCreate
from backend.app.services.knowledge_service import (
    default_knowledge_base,
    serialize_knowledge_base,
    unique_kb_path_name,
)


router = APIRouter()


@router.get("/api/knowledge-bases")
def knowledge_bases(user: sqlite3.Row = Depends(current_user)) -> list[dict[str, Any]]:
    with db() as conn:
        if user["role"] == "admin":
            rows = list_knowledge_bases(conn)
        else:
            rows = conn.execute(
                """
                SELECT kb.*
                FROM knowledge_bases kb
                JOIN user_knowledge_bases ukb ON ukb.knowledge_base_id = kb.id
                WHERE ukb.user_id = ?
                ORDER BY CASE WHEN kb.name = ? THEN 0 ELSE 1 END, kb.id
                """,
                (user["id"], DEFAULT_KB_NAME),
            ).fetchall()
            if not rows:
                default_kb = default_knowledge_base(conn)
                conn.execute(
                    """
                    INSERT OR IGNORE INTO user_knowledge_bases(user_id, knowledge_base_id, created_at)
                    VALUES(?, ?, ?)
                    """,
                    (user["id"], default_kb["id"], now_iso()),
                )
                rows = [default_kb]
        result = []
        for row in rows:
            item = serialize_knowledge_base(row)
            item["document_count"] = count_documents_for_kb(conn, row["id"])
            result.append(item)
    return result


@router.post("/api/admin/knowledge-bases")
def create_knowledge_base(payload: KnowledgeBaseCreate, _: sqlite3.Row = Depends(admin_user)) -> dict[str, Any]:
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="知识库名称不能为空")
    with db() as conn:
        path_name = unique_kb_path_name(conn, name)
        try:
            conn.execute(
                """
                INSERT INTO knowledge_bases(name, path_name, description, created_at)
                VALUES(?, ?, ?, ?)
                """,
                (name, path_name, payload.description.strip(), now_iso()),
            )
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=400, detail="知识库名称已存在") from exc
        row = conn.execute("SELECT * FROM knowledge_bases WHERE name = ?", (name,)).fetchone()
    kb_markdown_dir(path_name)
    kb_minirag_dir(path_name)
    return serialize_knowledge_base(row)

import sqlite3
from typing import Any

from fastapi import APIRouter, Depends

from backend.app.core.security import current_user
from backend.app.db.session import db
from backend.app.services.knowledge_service import get_rag_service
from backend.app.services.llm_service import get_llm_status


router = APIRouter()


@router.get("/api/status")
def status(_: sqlite3.Row = Depends(current_user)) -> dict[str, Any]:
    with db() as conn:
        doc_count = conn.execute("SELECT COUNT(*) AS c FROM documents").fetchone()["c"]
        kb_rows = conn.execute("SELECT * FROM knowledge_bases ORDER BY id").fetchall()
        task_count = conn.execute("SELECT COUNT(*) AS c FROM tasks WHERE status IN ('queued','running')").fetchone()["c"]
        user_count = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
        total_tokens = conn.execute(
            "SELECT COALESCE(SUM(total_tokens), 0) AS total FROM token_usage_logs WHERE blocked_reason IS NULL"
        ).fetchone()["total"]
        kb_count = len(kb_rows)
    minirag_items = []
    for kb in kb_rows:
        health = get_rag_service(kb).health()
        health["knowledge_base_id"] = kb["id"]
        health["knowledge_base_name"] = kb["name"]
        minirag_items.append(health)
    return {
        "documents": doc_count,
        "knowledge_bases": kb_count,
        "running_tasks": task_count,
        "users": user_count,
        "total_tokens": total_tokens,
        "minirag": {
            "available": any(item.get("available") for item in minirag_items),
            "indexed_documents": sum(int(item.get("indexed_documents") or 0) for item in minirag_items),
            "items": minirag_items,
        },
        "llm": get_llm_status(),
    }

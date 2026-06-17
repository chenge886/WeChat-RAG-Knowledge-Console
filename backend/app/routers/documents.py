import re
import shutil
import sqlite3
import time
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile

from backend.app.core.config import KNOWLEDGE_ROOT, kb_markdown_dir
from backend.app.core.security import admin_user, current_user
from backend.app.db.session import db
from backend.app.services.knowledge_service import (
    add_document_from_file,
    default_knowledge_base,
    get_knowledge_base,
    user_allowed_kb_ids,
)


router = APIRouter()


@router.get("/api/documents")
def documents(user: sqlite3.Row = Depends(current_user)) -> list[dict]:
    with db() as conn:
        allowed_ids = user_allowed_kb_ids(conn, user)
        if not allowed_ids:
            return []
        placeholders = ",".join("?" for _ in allowed_ids)
        rows = conn.execute(
            f"""
            SELECT d.id, d.knowledge_base_id, d.title, d.source_url, d.account_name, d.publish_date,
                   d.file_path, d.created_at, kb.name AS knowledge_base_name
            FROM documents d
            LEFT JOIN knowledge_bases kb ON kb.id = d.knowledge_base_id
            WHERE d.knowledge_base_id IN ({placeholders})
            ORDER BY d.created_at DESC
            """,
            allowed_ids,
        ).fetchall()
    return [dict(row) for row in rows]


@router.post("/api/admin/documents/upload")
async def upload_document(
    file: UploadFile = File(...),
    account_name: str = Form(default=""),
    knowledge_base_id: int = Form(...),
    _: sqlite3.Row = Depends(admin_user),
) -> dict:
    if not file.filename or not file.filename.lower().endswith(".md"):
        raise HTTPException(status_code=400, detail="只支持上传 Markdown 文件")
    with db() as conn:
        kb = get_knowledge_base(conn, knowledge_base_id)
    safe_name = re.sub(r'[\\/*?:"<>|]', "", file.filename)
    target = kb_markdown_dir(kb["path_name"]) / f"{int(time.time())}_{safe_name}"
    with target.open("wb") as out:
        shutil.copyfileobj(file.file, out)
    result = add_document_from_file(target, knowledge_base_id, account_name)
    if result.get("duplicate"):
        try:
            target.unlink()
        except OSError:
            pass
    return {"ok": True, "document_id": result["id"], "duplicate": result.get("duplicate", False)}


@router.post("/api/admin/documents/import-local")
def import_local(payload: dict | None = None, _: sqlite3.Row = Depends(admin_user)) -> dict:
    kb_id = int((payload or {}).get("knowledge_base_id") or 0)
    count = 0
    skipped = 0
    with db() as conn:
        kb = get_knowledge_base(conn, kb_id) if kb_id else default_knowledge_base(conn)
    for path in kb_markdown_dir(kb["path_name"]).glob("*.md"):
        result = add_document_from_file(path, int(kb["id"]))
        if result.get("duplicate"):
            skipped += 1
        else:
            count += 1
    return {"ok": True, "count": count, "skipped": skipped}


@router.delete("/api/admin/documents/{doc_id}")
def delete_document(doc_id: str, _: sqlite3.Row = Depends(admin_user)) -> dict:
    with db() as conn:
        row = conn.execute("SELECT file_path FROM documents WHERE id = ?", (doc_id,)).fetchone()
        conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
    if row:
        path = Path(row["file_path"])
        if path.exists() and KNOWLEDGE_ROOT.resolve() in path.resolve().parents:
            path.unlink()
    return {"ok": True}

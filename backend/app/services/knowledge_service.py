import hashlib
import re
import sqlite3
import threading
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi import HTTPException

from backend.app.core.config import DEFAULT_KB_NAME, kb_minirag_dir, now_iso, safe_dir_name
from backend.app.db.bootstrap import ensure_default_knowledge_base
from backend.app.db.session import db
from backend.app.repositories.knowledge import get_default_knowledge_base, get_knowledge_base_by_id
from backend.app.rag_service import MiniRAGService
from backend.app.services.llm_service import minirag_llm_answer
from backend.app.services.utils import count_tokens


rag_services: dict[int, MiniRAGService] = {}
rag_services_lock = threading.Lock()


def parse_markdown_metadata(content: str, fallback_name: str) -> dict[str, str]:
    title_match = re.search(r"^#\s+(.+)$", content, re.MULTILINE)
    date_match = re.search(r"发布时间[:：]\s*(.+)", content)
    url_match = re.search(r"(https?://[^\s)]+)", content)
    return {
        "title": title_match.group(1).strip() if title_match else Path(fallback_name).stem,
        "publish_date": date_match.group(1).strip() if date_match else "",
        "source_url": url_match.group(1).strip() if url_match else "",
    }


def normalize_source_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        return ""
    try:
        parts = urlsplit(url)
        query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True) if key not in {"chksm"}]
        normalized_query = urlencode(query, doseq=True)
        return urlunsplit((parts.scheme, parts.netloc, parts.path, normalized_query, ""))
    except Exception:
        return url.split("#", 1)[0]


def find_duplicate_document(conn: sqlite3.Connection, knowledge_base_id: int, source_url: str) -> sqlite3.Row | None:
    normalized = normalize_source_url(source_url)
    if not normalized:
        return None
    rows = conn.execute(
        """
        SELECT id, title, source_url, file_path
        FROM documents
        WHERE knowledge_base_id = ? AND source_url IS NOT NULL AND source_url != ''
        """,
        (knowledge_base_id,),
    ).fetchall()
    for row in rows:
        if normalize_source_url(row["source_url"]) == normalized:
            return row
    return None


def get_knowledge_base(conn: sqlite3.Connection, knowledge_base_id: int) -> sqlite3.Row:
    row = get_knowledge_base_by_id(conn, knowledge_base_id)
    if not row:
        raise HTTPException(status_code=404, detail="知识库不存在")
    return row


def default_knowledge_base(conn: sqlite3.Connection) -> sqlite3.Row:
    row = get_default_knowledge_base(conn)
    if not row:
        default_kb_id = ensure_default_knowledge_base(conn)
        row = get_knowledge_base(conn, default_kb_id)
    return row


def user_allowed_kb_ids(conn: sqlite3.Connection, user: sqlite3.Row) -> list[int]:
    if user["role"] == "admin":
        return [int(row["id"]) for row in conn.execute("SELECT id FROM knowledge_bases ORDER BY id").fetchall()]
    rows = conn.execute(
        """
        SELECT kb.id
        FROM knowledge_bases kb
        JOIN user_knowledge_bases ukb ON ukb.knowledge_base_id = kb.id
        WHERE ukb.user_id = ?
        ORDER BY CASE WHEN kb.name = ? THEN 0 ELSE 1 END, kb.id
        """,
        (user["id"], DEFAULT_KB_NAME),
    ).fetchall()
    if rows:
        return [int(row["id"]) for row in rows]
    default_kb = default_knowledge_base(conn)
    conn.execute(
        """
        INSERT OR IGNORE INTO user_knowledge_bases(user_id, knowledge_base_id, created_at)
        VALUES(?, ?, ?)
        """,
        (user["id"], default_kb["id"], now_iso()),
    )
    return [int(default_kb["id"])]


def resolve_user_kb(conn: sqlite3.Connection, user: sqlite3.Row, requested_kb_id: int | None) -> sqlite3.Row:
    allowed_ids = user_allowed_kb_ids(conn, user)
    if requested_kb_id is None:
        if not allowed_ids:
            raise HTTPException(status_code=403, detail="当前账号没有可用知识库")
        return get_knowledge_base(conn, allowed_ids[0])
    if int(requested_kb_id) not in allowed_ids:
        raise HTTPException(status_code=403, detail="无权使用该知识库")
    return get_knowledge_base(conn, int(requested_kb_id))


def serialize_knowledge_base(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "path_name": row["path_name"],
        "description": row["description"],
        "created_at": row["created_at"],
    }


def unique_kb_path_name(conn: sqlite3.Connection, name: str) -> str:
    base = safe_dir_name(name)
    path_name = base
    idx = 2
    while conn.execute("SELECT id FROM knowledge_bases WHERE path_name = ?", (path_name,)).fetchone():
        path_name = f"{base}_{idx}"
        idx += 1
    return path_name


def get_rag_service(kb_row: sqlite3.Row) -> MiniRAGService:
    kb_id = int(kb_row["id"])
    with rag_services_lock:
        service = rag_services.get(kb_id)
        if not service:
            service = MiniRAGService(kb_minirag_dir(kb_row["path_name"]), minirag_llm_answer)
            rag_services[kb_id] = service
        return service


def add_document_from_file(
    path: Path,
    knowledge_base_id: int,
    account_name: str = "",
    index_now: bool = True,
) -> dict[str, Any]:
    content = path.read_text(encoding="utf-8", errors="ignore")
    meta = parse_markdown_metadata(content, path.name)
    id_seed = normalize_source_url(meta["source_url"]) or content[:1000]
    doc_id = hashlib.sha256(f"{knowledge_base_id}:{id_seed}".encode("utf-8", errors="ignore")).hexdigest()[:24]
    with db() as conn:
        kb = get_knowledge_base(conn, knowledge_base_id)
        duplicate = find_duplicate_document(conn, knowledge_base_id, meta["source_url"])
        if duplicate and duplicate["id"] != doc_id:
            return {
                "id": duplicate["id"],
                "title": duplicate["title"],
                "duplicate": True,
                "duplicate_reason": "source_url",
                "file_path": duplicate["file_path"],
            }
        existing = conn.execute("SELECT id, title, file_path FROM documents WHERE id = ?", (doc_id,)).fetchone()
        if existing:
            return {
                "id": existing["id"],
                "title": existing["title"],
                "duplicate": True,
                "duplicate_reason": "document_id",
                "file_path": existing["file_path"],
            }
        conn.execute(
            """
            INSERT INTO documents(
                id, knowledge_base_id, title, source_url, account_name, publish_date, file_path, content, created_at
            )
            VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                doc_id,
                knowledge_base_id,
                meta["title"],
                meta["source_url"],
                account_name,
                meta["publish_date"],
                str(path),
                content,
                now_iso(),
            ),
        )
    if index_now:
        get_rag_service(kb).index_document(doc_id, content)
    return {"id": doc_id, "title": meta["title"], "duplicate": False, "file_path": str(path)}


def index_document_by_id(doc_id: str) -> bool:
    with db() as conn:
        row = conn.execute(
            """
            SELECT d.id AS document_id, d.content,
                   kb.id, kb.name, kb.path_name, kb.description, kb.created_at
            FROM documents d
            JOIN knowledge_bases kb ON kb.id = d.knowledge_base_id
            WHERE d.id = ?
            """,
            (doc_id,),
        ).fetchone()
    if not row:
        return False
    return get_rag_service(row).index_document(row["document_id"], row["content"])


def index_documents_by_ids(doc_ids: list[str]) -> dict[str, Any]:
    if not doc_ids:
        return {"ok": True, "indexed": 0, "skipped": 0, "failed": 0, "error": ""}
    with db() as conn:
        placeholders = ",".join("?" for _ in doc_ids)
        rows = conn.execute(
            f"""
            SELECT d.id AS document_id, d.content,
                   kb.id, kb.name, kb.path_name, kb.description, kb.created_at
            FROM documents d
            JOIN knowledge_bases kb ON kb.id = d.knowledge_base_id
            WHERE d.id IN ({placeholders})
            ORDER BY d.created_at
            """,
            doc_ids,
        ).fetchall()
    if not rows:
        return {"ok": False, "indexed": 0, "skipped": 0, "failed": len(doc_ids), "error": "未找到待索引文档"}

    grouped: dict[int, dict[str, Any]] = {}
    for row in rows:
        kb_id = int(row["id"])
        grouped.setdefault(kb_id, {"kb": row, "documents": []})
        grouped[kb_id]["documents"].append((row["document_id"], row["content"]))

    total_indexed = 0
    total_skipped = 0
    errors: list[str] = []
    for group in grouped.values():
        service = get_rag_service(group["kb"])
        result = service.index_documents(group["documents"])
        total_indexed += int(result.get("indexed") or 0)
        total_skipped += int(result.get("skipped") or 0)
        if not result.get("ok"):
            errors.append(str(result.get("error") or service.last_error or "未知索引错误"))

    return {
        "ok": not errors,
        "indexed": total_indexed,
        "skipped": total_skipped,
        "failed": 0 if not errors else len(doc_ids) - total_indexed - total_skipped,
        "error": "；".join(errors),
    }


def clean_source_excerpt(text: str) -> str:
    text = re.sub(r"原文链接[:：]?\s*https?://\S+", "", text)
    text = re.sub(r"https?://\S+", "", text)
    return re.sub(r"\s+", " ", text).strip()


def is_profile_list_query(query: str) -> bool:
    return any(word in query for word in ["考研", "上岸", "考取", "录取"]) and any(
        word in query for word in ["谁", "哪些人", "有谁", "学校", "院校", "专业"]
    )


def build_context_excerpt(content: str, query: str, start: int) -> str:
    if not is_profile_list_query(query):
        return clean_source_excerpt(content[start : start + 1200])

    windows: list[tuple[int, int]] = []
    for pattern in ["考取", "考上", "上岸", "录取"]:
        for match in re.finditer(pattern, content):
            win_start = max(0, match.start() - 220)
            win_end = min(len(content), match.end() + 360)
            windows.append((win_start, win_end))
    if not windows:
        return clean_source_excerpt(content[start : start + 1600])

    merged: list[tuple[int, int]] = []
    for win_start, win_end in sorted(windows):
        if merged and win_start <= merged[-1][1] + 80:
            merged[-1] = (merged[-1][0], max(merged[-1][1], win_end))
        else:
            merged.append((win_start, win_end))
    snippets = [clean_source_excerpt(content[win_start:win_end]) for win_start, win_end in merged[:8]]
    return "\n".join(snippet for snippet in snippets if snippet)


COMMON_QUERY_TERMS = {
    "示例学院",
    "示例学院名称",
    "示例学院公众号",
    "我院",
    "具体",
    "分别",
    "什么",
    "哪些",
    "怎么",
    "怎样",
    "主要",
    "以及",
    "是什么",
    "有哪些",
}


def query_terms(query: str) -> list[str]:
    terms: list[str] = []
    for value in re.findall(r"[\u4e00-\u9fff]{2,24}|[A-Za-z0-9_]+", query.lower()):
        for part in split_query_phrase(value):
            if useful_query_term(part) and part not in terms:
                terms.append(part)
        if useful_query_term(value) and value not in terms:
            terms.append(value)
    for value in re.findall(r"\d{4}年|\d{1,2}月\d{1,2}日|第[一二三四五六七八九十0-9]+届|[一二三四五六七八九十0-9]+等奖", query):
        if value not in terms:
            terms.append(value)
    if not terms:
        terms = [term.lower() for term in re.findall(r"[\u4e00-\u9fff]|[A-Za-z0-9_]+", query)]
    return terms


def split_query_phrase(value: str) -> list[str]:
    parts = re.split(r"[，。；：、（）()【】\[\]《》|/\s]+|(?:在|中|的|和|与|及|以及|分别|主要|具体|哪些|什么|是什么|有哪些)", value)
    result = [part for part in parts if useful_query_term(part)]
    for pattern in [
        r"[\u4e00-\u9fff]{2,4}(?=在|的|获得|参加|获|于)",
        r"[\u4e00-\u9fff]{2,20}(?:竞赛|大赛|培训会|选拔赛|评选|活动|讲座|会议|比赛)",
        r"[\u4e00-\u9fff]{2,20}(?:奖项|奖学金|获奖|论文名称|评审老师|获奖名单)",
    ]:
        for item in re.findall(pattern, value):
            if useful_query_term(item):
                result.append(item)
    return result


def useful_query_term(value: str) -> bool:
    value = (value or "").strip().lower()
    if len(value) < 2 or value in COMMON_QUERY_TERMS:
        return False
    if value.isdigit():
        return False
    if value[-1:] in {"在", "中", "的", "和", "与", "及"}:
        return False
    for common in COMMON_QUERY_TERMS:
        if value.startswith(common) and len(value) <= len(common) + 2:
            return False
        if value.endswith(common) and len(value) <= len(common) + 2:
            return False
    if any(word in value for word in ["时间", "地点", "参与对象", "主要目的", "具体内容"]) and len(value) > 16:
        return False
    return True


def rerank_documents(query: str, sources: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    terms = query_terms(query)
    strong_terms = [term for term in terms if len(term) >= 3 and term not in COMMON_QUERY_TERMS]
    title_match = re.search(r"《([^》]+)》", query)
    quoted_title = title_match.group(1).strip().lower() if title_match else ""
    profile_list_query = is_profile_list_query(query)
    reranked: list[dict[str, Any]] = []
    for rank, source in enumerate(sources, 1):
        title = str(source.get("title") or "")
        context = str(source.get("context") or source.get("excerpt") or "")
        title_lower = title.lower()
        context_lower = context.lower()
        base_score = float(source.get("score") or 0)
        rerank_score = base_score * 0.35
        rerank_score += max(0, len(sources) - rank + 1) * 0.08
        if quoted_title and (quoted_title in title_lower or title_lower in quoted_title):
            rerank_score += 900
        for term in strong_terms:
            term_lower = term.lower()
            if term_lower in title_lower:
                rerank_score += 180 + len(term_lower) * 16
            if term_lower in context_lower:
                rerank_score += min(120, context_lower.count(term_lower) * (18 + len(term_lower) * 2))
        if profile_list_query:
            if any(word in title for word in ["考研", "经验", "上岸"]):
                rerank_score += 120
            rerank_score += min(140, context.count("考取") * 18 + context.count("录取") * 12 + context.count("上岸") * 10)
        updated = dict(source)
        updated["base_score"] = round(base_score, 4)
        updated["rerank_score"] = round(rerank_score, 4)
        updated["score"] = round(rerank_score, 4)
        updated["reranked"] = True
        reranked.append(updated)
    reranked.sort(key=lambda item: float(item.get("rerank_score") or item.get("score") or 0), reverse=True)
    return reranked[:limit]


def search_documents(
    query: str,
    rag_mode: str,
    knowledge_base_ids: list[int],
    limit: int = 8,
    rerank: bool = False,
    candidate_limit: int | None = None,
) -> tuple[list[dict[str, Any]], int]:
    terms = query_terms(query)
    name_terms = [term for term in terms if re.fullmatch(r"[\u4e00-\u9fff]{2,4}", term)]
    profile_list_query = is_profile_list_query(query)
    with db() as conn:
        if not knowledge_base_ids:
            rows = []
        else:
            placeholders = ",".join("?" for _ in knowledge_base_ids)
            rows = conn.execute(
                f"""
                SELECT d.*, kb.name AS knowledge_base_name
                FROM documents d
                LEFT JOIN knowledge_bases kb ON kb.id = d.knowledge_base_id
                WHERE d.knowledge_base_id IN ({placeholders})
                ORDER BY d.created_at DESC
                """,
                knowledge_base_ids,
            ).fetchall()
    scored: list[tuple[int, sqlite3.Row, str, str]] = []
    for row in rows:
        content = row["content"]
        lower = content.lower()
        title_lower = row["title"].lower()
        score = 0
        for term in terms:
            if len(term) <= 1:
                score += lower.count(term)
                continue
            term_lower = term.lower()
            score += lower.count(term_lower) * min(12, 2 + len(term_lower))
            score += title_lower.count(term_lower) * min(160, 40 + len(term_lower) * 12)
            if re.fullmatch(r"[\u4e00-\u9fff]{2,4}", term) and term in row["title"]:
                score += 220
        for name in name_terms:
            if name in row["title"]:
                score += 500
            elif name in content[:1000]:
                score += 180
        if query and query in content:
            score += 120
        if query and query in row["title"]:
            score += 300
        if profile_list_query:
            score += content.count("考取") * 8
            score += content.count("上岸") * 4
            if "考研" in row["title"]:
                score += 20
        if score <= 0 and rag_mode != "naive":
            title_terms = sum(row["title"].lower().count(term) for term in terms)
            score += title_terms * 3
        if score > 0:
            idx = min([lower.find(term) for term in terms if lower.find(term) >= 0] or [0])
            start = max(0, idx - 120)
            excerpt = clean_source_excerpt(content[start : start + 320])
            context = build_context_excerpt(content, query, start)
            scored.append((score, row, excerpt, context))
    scored.sort(key=lambda item: item[0], reverse=True)
    fetch_limit = max(limit, candidate_limit or limit)
    sources = [
        {
            "id": row["id"],
            "title": row["title"],
            "date": row["publish_date"],
            "url": row["source_url"],
            "excerpt": excerpt,
            "score": score,
            "knowledge_base_id": row["knowledge_base_id"],
            "knowledge_base_name": row["knowledge_base_name"] or "",
            "context": context,
        }
        for score, row, excerpt, context in scored[:fetch_limit]
    ]
    if rerank:
        sources = rerank_documents(query, sources, limit)
    else:
        sources = sources[:limit]
    embedding_tokens = max(0, len(rows) // 4 + count_tokens(query))
    return sources, embedding_tokens

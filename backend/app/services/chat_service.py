import json
import re
import sqlite3
import uuid
from typing import Any

from fastapi import HTTPException

from backend.app.core.config import now_iso
from backend.app.db.session import db
from backend.app.schemas.api import ChatIn
from backend.app.services.knowledge_service import (
    get_rag_service,
    resolve_user_kb,
    search_documents,
    serialize_knowledge_base,
)
from backend.app.services.llm_service import call_llm, get_llm_status, remote_llm_ready, set_llm_status
from backend.app.services.settings_service import get_settings
from backend.app.services.token_service import quota_snapshot, record_token_usage
from backend.app.services.utils import count_tokens


def local_answer(question: str, sources: list[dict[str, Any]]) -> str:
    if not sources:
        return "当前知识库里没有检索到足够相关的文章。你可以先在管理员后台导入 Markdown，或触发公众号爬取后再提问。"
    lines = [f"根据知识库中检索到的 {len(sources)} 篇相关文章，可以先给出以下回答："]
    for idx, source in enumerate(sources, 1):
        excerpt = source["excerpt"][:220]
        lines.append(f"{idx}. {excerpt}")
    lines.append("以上答案来自本地兜底检索；MiniRAG 不可用时系统会自动使用该结果保持问答流程可用。")
    return "\n".join(lines)


def minirag_local_answer(prompt: str) -> str:
    question_match = re.search(r"用户问题[:：]\s*(.+)", prompt)
    question = question_match.group(1).strip() if question_match else "该问题"
    chunks = []
    for part in re.split(r"(?:--New Chunk--|-----Sources-----|```csv|```)", prompt):
        part = re.sub(r"\s+", " ", part).strip()
        if not part:
            continue
        if any(marker in part for marker in ["---Role---", "---Goal---", "用户问题："]):
            continue
        if len(part) >= 30:
            chunks.append(part)
        if len(chunks) >= 3:
            break
    if not chunks:
        return "MiniRAG 已完成图增强检索，但当前上下文不足以生成可靠回答。请检查知识库文档或切换检索模式后重试。"
    lines = [f"基于 MiniRAG 检索到的上下文，关于“{question}”可以概括为："]
    for idx, chunk in enumerate(chunks, 1):
        lines.append(f"{idx}. {chunk[:220]}")
    lines.append("以上内容来自 MiniRAG 检索上下文，前端下方同时保留文章溯源，便于核验。")
    return "\n".join(lines)


def build_prompt(question: str, sources: list[dict[str, Any]]) -> str:
    context = "\n\n".join(
        f"[资料{idx}]\n标题：{source['title']}\n日期：{source.get('date') or ''}\n正文片段：{source.get('context') or source['excerpt']}"
        for idx, source in enumerate(sources, 1)
    )
    return f"""请基于以下资料直接回答用户问题。

回答规则：
1. 只输出答案内容，不要输出“出处”“来源”“发布时间”“链接”“查看原文”等引用信息。
2. 不要输出任何 URL。引用来源已经由系统在回答下方单独展示。
3. 如果问题是在问“有哪些人/是谁/分别考到哪里”，请尽量从所有资料中完整抽取姓名、班级、考取学校和专业，不要只列前三条。
4. 如果资料中同一个人重复出现，请合并去重。
5. 如果资料不足，请明确说“目前资料中只检索到以下信息”，不要编造。
6. 使用简洁的编号列表回答。

用户问题：{question}

资料：
{context}"""


def strip_inline_sources(answer: str) -> str:
    lines = []
    skip_url_continuation = False
    for line in answer.splitlines():
        stripped = line.strip()
        if not stripped:
            skip_url_continuation = False
            lines.append(line)
            continue
        if re.search(r"https?://|www\.|mp\.weixin\.qq\.com", stripped, re.I):
            skip_url_continuation = True
            continue
        if skip_url_continuation and re.search(r"^(?:__biz=|&?[a-z_]+=?|[A-Za-z0-9/_#?=&%.-]{20,})", stripped):
            continue
        skip_url_continuation = False
        if re.match(r"^[-–—]?\s*(出处|来源|发布(?:时间)?|发布时间|链接|查看原文)[:：]", stripped):
            continue
        if "以上信息来源于" in stripped or "相应的链接" in stripped or "供核验" in stripped:
            continue
        lines.append(line)
    cleaned = "\n".join(lines)
    cleaned = re.sub(r"\[链接\]\([^)]*\)", "", cleaned)
    cleaned = re.sub(r"\[查看原文\]\([^)]*\)", "", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned or answer


def sources_from_minirag_context(context: str) -> list[dict[str, Any]]:
    if not context:
        return []
    excerpts = [part.strip() for part in re.split(r"(?:--New Chunk--|-----Sources-----|```csv)", context) if part.strip()]
    sources = []
    for idx, excerpt in enumerate(excerpts[:3], 1):
        sources.append(
            {
                "id": f"minirag-context-{idx}",
                "title": f"MiniRAG 检索上下文 {idx}",
                "date": "",
                "url": "",
                "excerpt": re.sub(r"\s+", " ", excerpt)[:320],
                "score": 0,
            }
        )
    return sources


def is_minirag_fail_answer(answer: str) -> bool:
    normalized = answer.strip().lower()
    return normalized in {
        "sorry, i'm not able to provide an answer to that question.",
        "sorry, i am not able to provide an answer to that question.",
    }


def answer_chat(payload: ChatIn, user: sqlite3.Row) -> dict[str, Any]:
    question = payload.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="问题不能为空")
    settings = get_settings()
    rag_mode = settings.get("rag_mode", "mini")
    provider = settings.get("llm_provider", "local")
    model = settings.get("llm_model", "local-extractive")
    llm_billable = remote_llm_ready(settings)
    with db() as conn:
        quota = quota_snapshot(conn, user["id"])
        if llm_billable and quota["remaining_today"] <= 0:
            record_token_usage(conn, user["id"], payload.conversation_id, provider, model, rag_mode, blocked_reason="daily_quota_exceeded")
            raise HTTPException(status_code=429, detail="今日 Token 额度已用完，请联系管理员调整额度")
        conversation_id = payload.conversation_id or str(uuid.uuid4())
        conv = conn.execute(
            "SELECT * FROM conversations WHERE id = ? AND user_id = ?",
            (conversation_id, user["id"]),
        ).fetchone()
        if payload.conversation_id and not conv:
            raise HTTPException(status_code=403, detail="只能继续自己的会话")
        if conv:
            kb = resolve_user_kb(conn, user, int(conv["knowledge_base_id"]))
        else:
            kb = resolve_user_kb(conn, user, payload.knowledge_base_id)
        if not conv:
            conn.execute(
                """
                INSERT INTO conversations(id, user_id, knowledge_base_id, title, created_at, updated_at)
                VALUES(?, ?, ?, ?, ?, ?)
                """,
                (conversation_id, user["id"], kb["id"], question[:25], now_iso(), now_iso()),
            )
        conn.execute(
            "INSERT INTO messages(conversation_id, role, content, created_at) VALUES(?, 'user', ?, ?)",
            (conversation_id, question, now_iso()),
        )
    sources, embedding_tokens = search_documents(question, rag_mode, [int(kb["id"])])
    if llm_billable:
        set_llm_status(provider, False, f"{provider}/{model} 本次尚未调用远程模型")
    else:
        set_llm_status(provider, True, "local")
    rag_result = get_rag_service(kb).query(question, rag_mode)
    prompt = build_prompt(question, sources)
    if rag_result.get("context"):
        prompt += f"\n\nMiniRAG Context:\n{rag_result['context']}"
    prompt_tokens = 0
    completion_tokens = 0
    embedding_tokens_billable = 0
    usage_note = "未调用远程模型，本次不计入 Token 额度"
    llm_called = False
    llm_succeeded = False
    try:
        if llm_billable:
            key_name = "siliconflow_api_key" if provider == "siliconflow" else "zhipu_api_key"
            api_key = settings.get(key_name, "")
            if not api_key:
                raise ValueError("missing api key")
            answer = call_llm(provider, model, api_key, prompt)
            set_llm_status(provider, True, f"{provider}/{model} 调用成功")
            llm_called = True
            llm_succeeded = True
        elif rag_result.get("used") and rag_result.get("answer"):
            answer = rag_result["answer"]
            status = get_llm_status()
            llm_called = provider in {"siliconflow", "zhipu"} and bool(status.get("time")) and status.get("provider") == provider
            llm_succeeded = llm_called and bool(status.get("ok"))
            if not sources:
                sources = sources_from_minirag_context(rag_result.get("context", ""))
            if not sources:
                sources, embedding_tokens = search_documents(question, "naive", [int(kb["id"])])
            if is_minirag_fail_answer(answer):
                answer = local_answer(question, sources)
                if rag_result.get("context"):
                    answer += "\n\n系统提示：MiniRAG 已完成检索，但回答生成阶段返回空答案，已根据检索上下文和溯源生成本地回答。"
        else:
            answer = local_answer(question, sources)
    except Exception as exc:
        if provider in {"siliconflow", "zhipu"}:
            set_llm_status(provider, False, f"{provider}/{model} 调用失败：{type(exc).__name__}: {exc}")
            llm_called = True
        answer = local_answer(question, sources)
        answer += f"\n\n系统提示：远程 LLM 调用失败，已使用本地兜底回答。原因：{exc}"
    answer = strip_inline_sources(answer)
    if not rag_result.get("used") and rag_result.get("error"):
        answer += f"\n\n系统提示：MiniRAG 当前不可用，已回退到本地检索。原因：{rag_result['error']}"
    if llm_succeeded:
        prompt_tokens = count_tokens(prompt)
        completion_tokens = count_tokens(answer)
        usage_note = "已调用远程模型，Token 为本地估算值"
    with db() as conn:
        used = 0
        if llm_succeeded:
            used = record_token_usage(
                conn,
                user["id"],
                conversation_id,
                provider,
                model,
                rag_mode,
                prompt_tokens,
                completion_tokens,
                embedding_tokens_billable,
            )
        conn.execute(
            """
            INSERT INTO messages(conversation_id, role, content, sources_json, token_usage, created_at)
            VALUES(?, 'assistant', ?, ?, ?, ?)
            """,
            (conversation_id, answer, json.dumps(sources, ensure_ascii=False), used, now_iso()),
        )
        conn.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (now_iso(), conversation_id))
        quota = quota_snapshot(conn, user["id"])
    return {
        "conversation_id": conversation_id,
        "answer": answer,
        "sources": sources,
        "token_usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "embedding_tokens": embedding_tokens_billable,
            "total_tokens": used,
            "billable": llm_succeeded,
            "llm_called": llm_called,
            "note": usage_note,
        },
        "quota": quota,
        "knowledge_base": serialize_knowledge_base(kb),
    }

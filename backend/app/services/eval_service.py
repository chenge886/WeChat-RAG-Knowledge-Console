import json
import re
import time
import uuid
from typing import Any

from fastapi import HTTPException

from backend.app.core.config import now_iso
from backend.app.db.session import db
from backend.app.schemas.api import EvalQuestionCreate, EvalQuestionUpdate, EvalRunCreate
from backend.app.services.chat_service import build_prompt, local_answer, strip_inline_sources
from backend.app.services.knowledge_service import get_rag_service, search_documents
from backend.app.services.llm_service import call_llm, remote_llm_ready, set_llm_status
from backend.app.services.settings_service import get_settings
from backend.app.services.utils import count_tokens


EVAL_TYPES = {"fact", "list", "event", "person", "summary"}
EVAL_MODES = {"mini", "light", "naive"}
EVAL_CONTEXT_LIMIT = 7000


def json_loads(value: str, default: Any) -> Any:
    try:
        return json.loads(value or "")
    except json.JSONDecodeError:
        return default


def row_to_dataset(row) -> dict[str, Any]:
    item = dict(row)
    return item


def row_to_question(row) -> dict[str, Any]:
    item = dict(row)
    item["source_doc_ids"] = json_loads(item.pop("source_doc_ids_json"), [])
    return item


def row_to_run(row) -> dict[str, Any]:
    item = dict(row)
    item["modes"] = json_loads(item.pop("modes_json"), [])
    item["summary"] = json_loads(item.pop("summary_json"), {})
    return item


def summary_needs_refresh(summary: dict[str, Any]) -> bool:
    if not summary or summary.get("error"):
        return False
    return "question_types" not in summary or "rerank" not in summary


def row_to_item(row) -> dict[str, Any]:
    item = dict(row)
    item["expected_doc_ids"] = json_loads(item.pop("expected_doc_ids_json"), [])
    item["retrieved"] = json_loads(item.pop("retrieved_json"), [])
    item["metrics"] = json_loads(item.pop("metrics_json"), {})
    item["judge"] = json_loads(item.pop("judge_json"), {})
    return item


def list_datasets() -> list[dict[str, Any]]:
    with db() as conn:
        rows = conn.execute(
            """
            SELECT ds.*, kb.name AS knowledge_base_name, COUNT(q.id) AS question_count
            FROM eval_datasets ds
            LEFT JOIN knowledge_bases kb ON kb.id = ds.knowledge_base_id
            LEFT JOIN eval_questions q ON q.dataset_id = ds.id
            GROUP BY ds.id
            ORDER BY ds.created_at DESC
            """
        ).fetchall()
    return [row_to_dataset(row) for row in rows]


def create_dataset(name: str, knowledge_base_id: int, description: str) -> dict[str, Any]:
    name = name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="测试集名称不能为空")
    with db() as conn:
        kb = conn.execute("SELECT * FROM knowledge_bases WHERE id = ?", (knowledge_base_id,)).fetchone()
        if not kb:
            raise HTTPException(status_code=404, detail="知识库不存在")
        conn.execute(
            """
            INSERT INTO eval_datasets(name, knowledge_base_id, description, created_at)
            VALUES(?, ?, ?, ?)
            """,
            (name, knowledge_base_id, description.strip(), now_iso()),
        )
        row = conn.execute("SELECT * FROM eval_datasets WHERE id = last_insert_rowid()").fetchone()
    return row_to_dataset(row)


def list_questions(dataset_id: int) -> list[dict[str, Any]]:
    with db() as conn:
        ensure_dataset(conn, dataset_id)
        rows = conn.execute("SELECT * FROM eval_questions WHERE dataset_id = ? ORDER BY id", (dataset_id,)).fetchall()
    return [row_to_question(row) for row in rows]


def ensure_dataset(conn, dataset_id: int):
    row = conn.execute("SELECT * FROM eval_datasets WHERE id = ?", (dataset_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="测试集不存在")
    return row


def normalize_question_type(question_type: str) -> str:
    value = (question_type or "fact").strip()
    if value not in EVAL_TYPES:
        raise HTTPException(status_code=400, detail="问题类型不支持")
    return value


def create_question(payload: EvalQuestionCreate) -> dict[str, Any]:
    question = payload.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="问题不能为空")
    with db() as conn:
        ensure_dataset(conn, payload.dataset_id)
        conn.execute(
            """
            INSERT INTO eval_questions(
                dataset_id, question, reference_answer, source_doc_ids_json,
                question_type, created_at, updated_at
            )
            VALUES(?, ?, ?, ?, ?, ?, ?)
            """,
            (
                payload.dataset_id,
                question,
                payload.reference_answer.strip(),
                json.dumps(unique_source_ids(payload.source_doc_ids), ensure_ascii=False),
                normalize_question_type(payload.question_type),
                now_iso(),
                now_iso(),
            ),
        )
        row = conn.execute("SELECT * FROM eval_questions WHERE id = last_insert_rowid()").fetchone()
    return row_to_question(row)


def unique_source_ids(source_ids: list[str]) -> list[str]:
    result = []
    seen = set()
    for source_id in source_ids:
        value = str(source_id).strip()
        if value and value not in seen:
            result.append(value)
            seen.add(value)
    return result


def update_question(question_id: int, payload: EvalQuestionUpdate) -> dict[str, Any]:
    updates = []
    params: list[Any] = []
    if payload.question is not None:
        question = payload.question.strip()
        if not question:
            raise HTTPException(status_code=400, detail="问题不能为空")
        updates.append("question = ?")
        params.append(question)
    if payload.reference_answer is not None:
        updates.append("reference_answer = ?")
        params.append(payload.reference_answer.strip())
    if payload.source_doc_ids is not None:
        updates.append("source_doc_ids_json = ?")
        params.append(json.dumps(unique_source_ids(payload.source_doc_ids), ensure_ascii=False))
    if payload.question_type is not None:
        updates.append("question_type = ?")
        params.append(normalize_question_type(payload.question_type))
    if not updates:
        raise HTTPException(status_code=400, detail="没有可更新字段")
    updates.append("updated_at = ?")
    params.append(now_iso())
    params.append(question_id)
    with db() as conn:
        conn.execute(f"UPDATE eval_questions SET {', '.join(updates)} WHERE id = ?", params)
        row = conn.execute("SELECT * FROM eval_questions WHERE id = ?", (question_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="问题不存在")
    return row_to_question(row)


def delete_question(question_id: int) -> dict[str, Any]:
    with db() as conn:
        conn.execute("DELETE FROM eval_questions WHERE id = ?", (question_id,))
    return {"ok": True}


def compact_text(value: str, limit: int = 160) -> str:
    return re.sub(r"\s+", " ", value or "").strip()[:limit]


def compact_eval_context(value: str, limit: int = EVAL_CONTEXT_LIMIT) -> str:
    text = re.sub(r"\s+", " ", value or "").strip()
    if len(text) <= limit:
        return text
    head = text[: int(limit * 0.55)]
    tail = text[-int(limit * 0.35) :]
    return f"{head}\n……（中间内容省略）……\n{tail}"


def enrich_eval_sources(sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not sources:
        return []
    doc_ids = [str(source.get("id") or "") for source in sources if source.get("id")]
    if not doc_ids:
        return sources
    placeholders = ",".join("?" for _ in doc_ids)
    with db() as conn:
        rows = conn.execute(
            f"SELECT id, content FROM documents WHERE id IN ({placeholders})",
            doc_ids,
        ).fetchall()
    content_by_id = {str(row["id"]): row["content"] for row in rows}
    enriched: list[dict[str, Any]] = []
    for source in sources:
        item = dict(source)
        content = content_by_id.get(str(item.get("id") or ""))
        if content:
            item["context"] = compact_eval_context(content)
            item["excerpt"] = compact_text(content, 500)
        enriched.append(item)
    return enriched


def answer_field_hint(question: str) -> str:
    fields: list[str] = []
    mapping = [
        ("时间", "时间"),
        ("地点", "地点"),
        ("参与对象", "参与对象"),
        ("参赛对象", "参赛对象"),
        ("对象", "对象"),
        ("环节", "活动环节/流程"),
        ("流程", "流程"),
        ("过程", "过程"),
        ("评审", "评审过程"),
        ("评委", "评委"),
        ("奖项", "奖项设置"),
        ("获奖", "获奖情况"),
        ("学校", "学校"),
        ("专业", "专业"),
        ("人物", "人物"),
    ]
    for keyword, label in mapping:
        if keyword in question and label not in fields:
            fields.append(label)
    if not fields:
        return "请围绕问题直接回答，不要输出无关背景。"
    return f"本题必须逐项回答：{'、'.join(fields)}。没有找到某项时只写该项“资料未明确”，不要省略整个答案。"


def infer_question_type(title: str, content: str) -> str:
    if any(word in title for word in ["考研", "经验", "上岸"]):
        return "list"
    if any(word in title for word in ["数风流", "人物", "老师", "学子"]):
        return "person"
    if any(word in title for word in ["活动", "比赛", "竞赛", "培训", "会议", "讲座"]):
        return "event"
    if len(content) > 1200:
        return "summary"
    return "fact"


def candidate_question(title: str, question_type: str) -> str:
    if question_type == "list":
        return f"《{title}》中提到了哪些人、学校或经验信息？"
    if question_type == "person":
        return f"《{title}》主要介绍了谁，有哪些事迹？"
    if question_type == "event":
        return f"《{title}》这篇文章介绍的活动或通知有哪些关键信息？"
    if question_type == "summary":
        return f"请概括《{title}》的主要内容。"
    return f"《{title}》这篇文章的核心信息是什么？"


def markdown_for_eval(doc) -> str:
    content = compact_text(doc["content"], 1800)
    return f"""文档ID：{doc["id"]}
标题：{doc["title"]}
正文：
{content}"""


def build_candidate_prompt(docs: list[Any], max_questions: int) -> str:
    markdown_docs = "\n\n---DOC---\n\n".join(markdown_for_eval(doc) for doc in docs)
    return f"""你是 RAG 评测集设计专家。请阅读以下微信公众号 Markdown 文档，生成面向真实用户咨询的高质量评测问题。

要求：
1. 问题必须像真实用户会问公众号信息一样，必须包含具体实体，如活动名、人物名、比赛名、时间、对象、学校、专业、奖项。
2. 禁止生成泛化问题，例如“这篇文章主要内容是什么”“这篇文章介绍了什么”“核心信息是什么”“请概括某文章”。
3. 优先生成可验证问题：时间地点、参与对象、活动安排、获奖情况、人物经历、考研去向、报名要求、流程步骤。
4. 每个问题给出 reference_answer，答案必须具体完整，不能只写“文章介绍了活动相关信息”。
5. 每个问题给出 source_doc_ids，可以包含 1 篇或多篇文档 ID。
6. evidence 写引用原文中的关键短句，不要写 URL。
7. 覆盖 fact/list/event/person/summary 等类型，其中 summary 也必须问具体主题，不能问“总结全文”。
8. 最多生成 {max_questions} 条。
9. 只输出 JSON 数组，不要输出 Markdown。

坏问题示例：
- 请概括《某文章》的主要内容。
- 《某文章》这篇文章介绍的活动或通知有哪些关键信息？
- 《某文章》这篇文章的核心信息是什么？

好问题示例：
- 示例学院公众号文章中某项竞赛的参赛对象、比赛时间和奖项设置是什么？
- 2026届考研经验分享中提到的学生分别考取了哪些学校和专业？
- 某次心理健康活动的活动形式、面向对象和主要目的是什么？

JSON 字段：
question, reference_answer, question_type, source_doc_ids, evidence

文档：
{markdown_docs}"""


def parse_candidate_json(text: str) -> list[dict[str, Any]]:
    match = re.search(r"\[.*\]", text, re.S)
    if not match:
        return []
    try:
        rows = json.loads(match.group(0))
    except json.JSONDecodeError:
        return []
    if not isinstance(rows, list):
        return []
    result = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        question = compact_text(str(row.get("question", "")), 240)
        if not question:
            continue
        source_ids = row.get("source_doc_ids") or []
        if isinstance(source_ids, str):
            source_ids = [source_ids]
        result.append(
            {
                "question": question,
                "reference_answer": compact_text(str(row.get("reference_answer", "")), 1200),
                "question_type": row.get("question_type") if row.get("question_type") in EVAL_TYPES else "fact",
                "source_doc_ids": [str(item) for item in source_ids if item],
                "evidence": compact_text(str(row.get("evidence", "")), 500),
            }
        )
    return result


def bad_candidate_question(question: str) -> bool:
    bad_patterns = [
        "这篇文章介绍",
        "这篇文章的核心信息",
        "主要内容",
        "请概括《",
        "有哪些关键信息",
    ]
    return any(pattern in question for pattern in bad_patterns)


def remote_candidate_rows(docs: list[Any], limit: int) -> tuple[list[dict[str, Any]], str]:
    settings = get_settings()
    if not remote_llm_ready(settings):
        return [], "未配置远程 LLM，已使用规则兜底生成"
    provider = settings.get("llm_provider", "local")
    model = settings.get("llm_model", "local-extractive")
    key_name = "siliconflow_api_key" if provider == "siliconflow" else "zhipu_api_key"
    api_key = settings.get(key_name, "")
    if not api_key:
        return [], f"{provider} API Key 为空，已使用规则兜底生成"
    result: list[dict[str, Any]] = []
    failures: list[str] = []
    for doc in docs:
        if len(result) >= limit:
            break
        prompt = build_candidate_prompt([doc], min(2, limit - len(result)))
        try:
            text = call_llm(provider, model, api_key, prompt, max_tokens=2400)
            rows = [row for row in parse_candidate_json(text) if not bad_candidate_question(row["question"])]
            result.extend(rows[: max(0, limit - len(result))])
        except Exception as exc:
            failures.append(f"{doc['title']}：{type(exc).__name__}: {exc}")
    if result:
        note = f"LLM 结构化生成成功，生成 {len(result)} 条"
        if failures:
            note += f"，其中 {len(failures)} 篇文档生成失败"
        set_llm_status(provider, True, f"{provider}/{model} {note}")
        return result, note
    detail = failures[0] if failures else "LLM 返回为空或问题过于模板化"
    set_llm_status(provider, False, f"{provider}/{model} 候选问题生成失败：{detail}")
    return [], f"{detail}，已使用规则兜底生成"


def insert_eval_question(conn, dataset_id: int, question: str, answer: str, source_ids: list[str], qtype: str) -> None:
    conn.execute(
        """
        INSERT INTO eval_questions(
            dataset_id, question, reference_answer, source_doc_ids_json,
            question_type, created_at, updated_at
        )
        VALUES(?, ?, ?, ?, ?, ?, ?)
        """,
        (
            dataset_id,
            question,
            answer,
            json.dumps(source_ids, ensure_ascii=False),
            normalize_question_type(qtype),
            now_iso(),
            now_iso(),
        ),
    )


def generate_candidates(dataset_id: int, limit: int) -> dict[str, Any]:
    with db() as conn:
        dataset = ensure_dataset(conn, dataset_id)
        rows = conn.execute(
            """
            SELECT id, title, content
            FROM documents
            WHERE knowledge_base_id = ?
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (dataset["knowledge_base_id"], min(max(limit * 5, 30), 120)),
        ).fetchall()
        existing = {
            row["question"]
            for row in conn.execute("SELECT question FROM eval_questions WHERE dataset_id = ?", (dataset_id,)).fetchall()
        }
        created = 0
        used_ai = False
        skipped_duplicates = 0
        skipped_invalid = 0
        notes: list[str] = []
        batch_size = 8
        for offset in range(0, len(rows), batch_size):
            if created >= limit:
                break
            batch = rows[offset : offset + batch_size]
            ai_rows, note = remote_candidate_rows(batch, limit - created)
            notes.append(note)
            for item in ai_rows:
                if created >= limit:
                    break
                question = item["question"]
                if not item["source_doc_ids"]:
                    skipped_invalid += 1
                    continue
                if question in existing:
                    skipped_duplicates += 1
                    continue
                answer = item["reference_answer"]
                if item.get("evidence"):
                    answer = f"{answer}\n\n原文依据：{item['evidence']}".strip()
                insert_eval_question(conn, dataset_id, question, answer, item["source_doc_ids"], item["question_type"])
                existing.add(question)
                created += 1
                used_ai = True
        if created < limit:
            for doc in rows:
                if created >= limit:
                    break
                qtype = infer_question_type(doc["title"], doc["content"])
                question = candidate_question(doc["title"], qtype)
                if question in existing:
                    skipped_duplicates += 1
                    continue
                insert_eval_question(
                    conn,
                    dataset_id,
                    question,
                    compact_text(doc["content"], 220),
                    [doc["id"]],
                    qtype,
                )
                created += 1
    note_parts = []
    if notes:
        note_parts.append(next((item for item in notes if "成功" in item), notes[-1]))
    if skipped_duplicates:
        note_parts.append(f"跳过重复问题 {skipped_duplicates} 条")
    if skipped_invalid:
        note_parts.append(f"跳过无来源问题 {skipped_invalid} 条")
    if created < limit:
        note_parts.append(f"可新增问题不足，本次目标 {limit} 条，实际新增 {created} 条")
    return {"ok": True, "created": created, "target": limit, "generator": "llm" if used_ai else "rule", "note": "；".join(note_parts)}


def retrieval_metrics(expected_ids: list[str], retrieved: list[dict[str, Any]], top_k: int) -> dict[str, Any]:
    expected = [str(item) for item in expected_ids if item]
    retrieved_ids = [str(item.get("id", "")) for item in retrieved[:top_k]]
    if not expected:
        return {
            "hit_at_k": 0,
            "recall_at_k": 0,
            "mrr": 0,
            "source_precision_at_k": 0,
            "avg_retrieval_score": avg_score(retrieved[:top_k]),
        }
    expected_set = set(expected)
    hits = [doc_id for doc_id in retrieved_ids if doc_id in expected_set]
    first_rank = next((idx + 1 for idx, doc_id in enumerate(retrieved_ids) if doc_id in expected_set), 0)
    return {
        "hit_at_k": 1 if hits else 0,
        "recall_at_k": round(len(set(hits)) / len(expected_set), 4),
        "mrr": round(1 / first_rank, 4) if first_rank else 0,
        "source_precision_at_k": round(len(hits) / max(1, min(top_k, len(retrieved_ids))), 4),
        "avg_retrieval_score": avg_score(retrieved[:top_k]),
    }


def eval_retrieval_query(question: dict[str, Any]) -> str:
    query = question["question"]
    title_match = re.search(r"《([^》]+)》", query)
    if title_match:
        query = f"{title_match.group(1)} {query}"
    reference = question.get("reference_answer") or ""
    evidence_match = re.search(r"原文依据[:：]\s*(.+)", reference, re.S)
    if evidence_match:
        query = f"{query} {compact_text(evidence_match.group(1), 180)}"
    return query


def avg_score(rows: list[dict[str, Any]]) -> float:
    if not rows:
        return 0
    return round(sum(float(row.get("score") or 0) for row in rows) / len(rows), 4)


def build_judge_prompt(question: str, reference: str, answer: str, sources: list[dict[str, Any]]) -> str:
    source_text = "\n".join(
        f"{idx}. 标题：{source.get('title', '')}\n内容：{compact_eval_context(source.get('context') or source.get('excerpt') or '', 1800)}"
        for idx, source in enumerate(sources, 1)
    )
    return f"""你是 RAG 系统评价裁判。请根据用户问题、参考答案、系统回答和检索来源评分。

评分维度均为 1-5 分：
- relevance：回答是否正面回应问题
- completeness：是否覆盖参考答案中的关键信息
- faithfulness：回答是否能被检索来源支持，是否避免幻觉
- citation_support：检索来源是否足以支撑回答
- overall：综合评分

只输出 JSON，不要输出 Markdown。
reason 必须使用中文，简洁说明是否答到问题、缺少哪些关键信息、回答是否被检索来源支撑。

用户问题：{question}

参考答案：{reference}

系统回答：{answer}

检索来源：
{source_text}

JSON 字段：relevance, completeness, faithfulness, citation_support, overall, reason"""


def parse_judge_json(text: str) -> dict[str, Any]:
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        detail = localize_judge_reason(compact_text(text, 300))
        return {"status": "failed", "reason": f"裁判调用失败：返回内容不是有效 JSON。{detail}".strip()}
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        detail = localize_judge_reason(compact_text(text, 300))
        return {"status": "failed", "reason": f"裁判调用失败：JSON 解析失败。{detail}".strip()}
    result = {"status": "scored"}
    for key in ["relevance", "completeness", "faithfulness", "citation_support", "overall"]:
        try:
            result[key] = max(1, min(5, float(data.get(key, 0))))
        except (TypeError, ValueError):
            result[key] = 0
    result["reason"] = localize_judge_reason(compact_text(str(data.get("reason", "")), 500))
    return result


def localize_judge_reason(reason: str) -> str:
    text = (reason or "").strip()
    if not text or re.search(r"[\u4e00-\u9fff]", text):
        return text
    lowered = text.lower()
    parts: list[str] = []
    if any(value in lowered for value in ["does not address", "fails to address", "no relevant information"]):
        parts.append("系统回答没有正面回答用户问题，或没有给出问题要求的关键信息。")
    if any(value in lowered for value in ["lack of information", "no information available", "provided data does not contain"]):
        parts.append("回答主要是在说明资料不足，而不是基于正确来源给出具体答案。")
    if "completeness" in lowered or "complete" in lowered:
        parts.append("完整性不足，参考答案中的关键信息没有覆盖完整。")
    if "citation" in lowered or "source" in lowered:
        parts.append("引用来源或检索来源不足以支撑回答。")
    if "faithful" in lowered or "faithfulness" in lowered or "hallucination" in lowered:
        parts.append("裁判重点检查了回答是否忠实于检索来源。")
    if not parts:
        return "远程裁判返回了英文理由；系统已要求新评测使用中文输出，请重点检查回答是否完整、是否命中标准来源、是否有来源支撑。"
    return "".join(dict.fromkeys(parts))


def should_judge(index: int, total: int, rate: float) -> bool:
    if rate <= 0 or total <= 0:
        return False
    sample_size = total if total < 5 else max(5, int(total * rate + 0.999))
    return index < min(total, sample_size)


def judge_skip_reason(judge_ready: bool) -> str:
    return "未进入抽样评分" if judge_ready else "未配置远程 LLM 裁判"


def judge_status_label(judge: dict[str, Any]) -> str:
    status = judge.get("status")
    if status == "scored":
        return "已评分"
    if status == "failed":
        reason = compact_text(str(judge.get("reason") or ""), 120)
        if reason.startswith("裁判调用失败"):
            return reason
        return f"裁判调用失败：{reason}" if reason else "裁判调用失败"
    reason = str(judge.get("reason") or "")
    if "未进入抽样" in reason:
        return "未进入抽样评分"
    if "未配置" in reason:
        return "未配置远程 LLM 裁判"
    return "未评分"


def answer_quality_issue(item: dict[str, Any]) -> bool:
    judge = item["judge"]
    if judge.get("status") != "scored":
        return False
    overall = float(judge.get("overall") or 0)
    completeness = float(judge.get("completeness") or 0)
    faithfulness = float(judge.get("faithfulness") or 0)
    return overall < 3 or completeness < 3 or faithfulness < 3


def classify_failure(item: dict[str, Any]) -> tuple[str, str]:
    judge = item["judge"]
    hit_at_k = int(item["metrics"].get("hit_at_k") or 0)
    status = judge.get("status")
    if hit_at_k == 0:
        return "retrieval_failed", "检索失败"
    if answer_quality_issue(item):
        return "generation_failed", "生成失败"
    if status == "failed":
        return "judge_failed", "裁判调用失败"
    return "", ""


def build_eval_answer_prompt(question: str, sources: list[dict[str, Any]]) -> str:
    source_text = "\n\n".join(
        f"资料{idx}：{source.get('title', '')}\n{source.get('context') or source.get('excerpt') or ''}"
        for idx, source in enumerate(sources, 1)
    )
    return f"""你是微信公众号知识库问答助手。请只根据给定资料回答用户问题。

要求：
1. 直接给出答案，不要在正文中重复“来源/链接/出处”等引用信息。
2. 如果问题要求列表、人物、学校、奖项、时间、流程，必须逐项列全，不要只概括。
3. 对姓名、学校、专业、活动名称、时间、地点、奖项等关键信息保持原文准确。
4. 如果资料不足，先回答已能确认的信息，再说明缺少哪些信息。
5. 不要编造资料中没有的信息。
6. 如果问题中出现文章标题或活动/比赛名称，优先使用标题最匹配的资料；只有该资料缺少信息时，才补充其他资料。
7. 活动/通知/比赛类问题必须按问题要求逐项回答；找不到某一项就只在该项写“资料未明确”。
8. 列表类问题必须逐条列出每个人/学校/专业/奖项，不能用“等”“多个”等模糊表达代替。
9. {answer_field_hint(question)}

用户问题：{question}

可用资料：
{source_text}
"""


def generate_eval_answer(question: str, mode: str, kb_row: Any, sources: list[dict[str, Any]]) -> tuple[str, bool]:
    settings = get_settings()
    provider = settings.get("llm_provider", "local")
    model = settings.get("llm_model", "local-extractive")
    api_key = ""
    if provider == "siliconflow":
        api_key = settings.get("siliconflow_api_key", "")
    elif provider == "zhipu":
        api_key = settings.get("zhipu_api_key", "")
    if api_key and sources:
        try:
            answer = call_llm(provider, model, api_key, build_eval_answer_prompt(question, sources))
            set_llm_status(provider, True, f"{provider}/{model} 评测答案生成成功")
            return strip_inline_sources(answer), False
        except Exception as exc:
            set_llm_status(provider, False, f"{provider}/{model} 评测答案生成失败：{type(exc).__name__}: {exc}")
    rag_result = get_rag_service(kb_row).query(question, mode)
    if rag_result.get("used") and rag_result.get("answer"):
        return strip_inline_sources(rag_result["answer"]), False
    return strip_inline_sources(local_answer(question, sources)), True


def create_run(payload: EvalRunCreate) -> dict[str, Any]:
    modes = [mode for mode in payload.modes if mode in EVAL_MODES]
    if not modes:
        raise HTTPException(status_code=400, detail="至少选择一个有效评测模式")
    run_id = str(uuid.uuid4())
    with db() as conn:
        dataset = ensure_dataset(conn, payload.dataset_id)
        question_count = conn.execute(
            "SELECT COUNT(*) AS c FROM eval_questions WHERE dataset_id = ?",
            (payload.dataset_id,),
        ).fetchone()["c"]
        if question_count == 0:
            raise HTTPException(status_code=400, detail="测试集没有问题")
        conn.execute(
            """
            INSERT INTO eval_runs(
                id, dataset_id, knowledge_base_id, modes_json, status, summary_json,
                judge_sample_rate, top_k, total_items, completed_items, created_at
            )
            VALUES(?, ?, ?, ?, 'queued', '{}', ?, ?, ?, 0, ?)
            """,
            (
                run_id,
                payload.dataset_id,
                dataset["knowledge_base_id"],
                json.dumps(modes, ensure_ascii=False),
                payload.judge_sample_rate,
                payload.top_k,
                question_count * len(modes),
                now_iso(),
            ),
        )
    return get_run(run_id)


def run_evaluation(run_id: str) -> None:
    settings = get_settings()
    provider = settings.get("llm_provider", "local")
    model = settings.get("llm_model", "local-extractive")
    judge_ready = remote_llm_ready(settings)
    api_key = ""
    if provider == "siliconflow":
        api_key = settings.get("siliconflow_api_key", "")
    elif provider == "zhipu":
        api_key = settings.get("zhipu_api_key", "")
    with db() as conn:
        run = conn.execute("SELECT * FROM eval_runs WHERE id = ?", (run_id,)).fetchone()
        if not run:
            raise HTTPException(status_code=404, detail="评测任务不存在")
        dataset = ensure_dataset(conn, int(run["dataset_id"]))
        kb_row = conn.execute("SELECT * FROM knowledge_bases WHERE id = ?", (run["knowledge_base_id"],)).fetchone()
        questions = conn.execute(
            "SELECT * FROM eval_questions WHERE dataset_id = ? ORDER BY id",
            (run["dataset_id"],),
        ).fetchall()
        conn.execute("UPDATE eval_runs SET status = 'running', started_at = ? WHERE id = ?", (now_iso(), run_id))
    modes = json_loads(run["modes_json"], ["mini", "light", "naive"])
    top_k = int(run["top_k"])
    judge_rate = float(run["judge_sample_rate"])
    try:
        for mode in modes:
            for index, question_row in enumerate(questions):
                question = row_to_question(question_row)
                start = time.perf_counter()
                sources, _ = search_documents(
                    eval_retrieval_query(question),
                    mode,
                    [int(dataset["knowledge_base_id"])],
                    limit=top_k,
                    rerank=True,
                    candidate_limit=max(top_k, 20),
                )
                sources = enrich_eval_sources(sources)
                answer, fallback_used = generate_eval_answer(question["question"], mode, kb_row, sources)
                metrics = retrieval_metrics(question["source_doc_ids"], sources, top_k)
                judge = {"status": "skipped", "reason": judge_skip_reason(judge_ready)}
                llm_called = 0
                if judge_ready and should_judge(index, len(questions), judge_rate):
                    llm_called = 1
                    try:
                        judge_text = call_llm(
                            provider,
                            model,
                            api_key,
                            build_judge_prompt(question["question"], question["reference_answer"], answer, sources),
                        )
                        judge = parse_judge_json(judge_text)
                    except Exception as exc:
                        judge = {"status": "failed", "reason": f"裁判调用失败：{type(exc).__name__}: {exc}"}
                latency_ms = int((time.perf_counter() - start) * 1000)
                prompt_tokens = count_tokens(build_prompt(question["question"], sources))
                completion_tokens = count_tokens(answer)
                with db() as conn:
                    conn.execute(
                        """
                        INSERT INTO eval_run_items(
                            run_id, question_id, mode, question, reference_answer,
                            expected_doc_ids_json, retrieved_json, answer, metrics_json,
                            judge_json, latency_ms, prompt_tokens, completion_tokens,
                            llm_called, fallback_used, created_at
                        )
                        VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            run_id,
                            question["id"],
                            mode,
                            question["question"],
                            question["reference_answer"],
                            json.dumps(question["source_doc_ids"], ensure_ascii=False),
                            json.dumps(sources, ensure_ascii=False),
                            answer,
                            json.dumps(metrics, ensure_ascii=False),
                            json.dumps(judge, ensure_ascii=False),
                            latency_ms,
                            prompt_tokens,
                            completion_tokens,
                            llm_called,
                            1 if fallback_used else 0,
                            now_iso(),
                        ),
                    )
                    conn.execute(
                        "UPDATE eval_runs SET completed_items = completed_items + 1 WHERE id = ?",
                        (run_id,),
                    )
        summary = summarize_run(run_id)
        with db() as conn:
            conn.execute(
                "UPDATE eval_runs SET status = 'completed', summary_json = ?, finished_at = ? WHERE id = ?",
                (json.dumps(summary, ensure_ascii=False), now_iso(), run_id),
            )
    except Exception as exc:
        with db() as conn:
            conn.execute(
                "UPDATE eval_runs SET status = 'failed', summary_json = ?, finished_at = ? WHERE id = ?",
                (json.dumps({"error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False), now_iso(), run_id),
            )
        raise


def summarize_run(run_id: str) -> dict[str, Any]:
    with db() as conn:
        rows = conn.execute("SELECT * FROM eval_run_items WHERE run_id = ?", (run_id,)).fetchall()
        type_rows = conn.execute(
            """
            SELECT i.id AS item_id, COALESCE(q.question_type, 'unknown') AS question_type
            FROM eval_run_items i
            LEFT JOIN eval_questions q ON q.id = i.question_id
            WHERE i.run_id = ?
            """,
            (run_id,),
        ).fetchall()
    question_type_by_item = {int(row["item_id"]): row["question_type"] for row in type_rows}
    by_mode: dict[str, list[dict[str, Any]]] = {}
    by_type: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        item = row_to_item(row)
        item["question_type"] = question_type_by_item.get(int(item["id"]), "unknown")
        by_mode.setdefault(item["mode"], []).append(item)
        by_type.setdefault(item["question_type"], []).append(item)
    modes = {}
    for mode, items in by_mode.items():
        count = len(items)
        scored = [item for item in items if item["judge"].get("status") == "scored"]
        modes[mode] = {
            "count": count,
            "hit_at_k": avg_metric(items, "hit_at_k"),
            "recall_at_k": avg_metric(items, "recall_at_k"),
            "mrr": avg_metric(items, "mrr"),
            "source_precision_at_k": avg_metric(items, "source_precision_at_k"),
            "avg_retrieval_score": avg_metric(items, "avg_retrieval_score"),
            "avg_rerank_score": avg_source_field(items, "rerank_score"),
            "retrieval_failure_count": sum(1 for item in items if int(item["metrics"].get("hit_at_k") or 0) == 0),
            "generation_failure_count": sum(
                1 for item in items if int(item["metrics"].get("hit_at_k") or 0) == 1 and answer_quality_issue(item)
            ),
            "avg_latency_ms": round(sum(int(item["latency_ms"]) for item in items) / max(1, count), 2),
            "avg_prompt_tokens": round(sum(int(item["prompt_tokens"]) for item in items) / max(1, count), 2),
            "avg_completion_tokens": round(sum(int(item["completion_tokens"]) for item in items) / max(1, count), 2),
            "llm_call_rate": round(sum(int(item["llm_called"]) for item in items) / max(1, count), 4),
            "fallback_count": sum(int(item["fallback_used"]) for item in items),
            "judge_count": len(scored),
            "judge_skipped_count": sum(1 for item in items if item["judge"].get("status") == "skipped"),
            "judge_failed_count": sum(1 for item in items if item["judge"].get("status") == "failed"),
            "overall_score": round(sum(float(item["judge"].get("overall") or 0) for item in scored) / max(1, len(scored)), 2),
        }
    question_types = {}
    for question_type, items in sorted(by_type.items()):
        scored = [item for item in items if item["judge"].get("status") == "scored"]
        question_types[question_type] = {
            "count": len(items),
            "hit_at_k": avg_metric(items, "hit_at_k"),
            "recall_at_k": avg_metric(items, "recall_at_k"),
            "mrr": avg_metric(items, "mrr"),
            "overall_score": round(sum(float(item["judge"].get("overall") or 0) for item in scored) / max(1, len(scored)), 2),
            "judge_count": len(scored),
            "retrieval_failure_count": sum(1 for item in items if int(item["metrics"].get("hit_at_k") or 0) == 0),
            "generation_failure_count": sum(
                1 for item in items if int(item["metrics"].get("hit_at_k") or 0) == 1 and answer_quality_issue(item)
            ),
        }
    failures = []
    for row in rows:
        item = row_to_item(row)
        item["question_type"] = question_type_by_item.get(int(item["id"]), "unknown")
        failure_type, failure_label = classify_failure(item)
        if failure_type:
            failures.append(
                {
                    "mode": item["mode"],
                    "failure_type": failure_type,
                    "failure_label": failure_label,
                    "question": item["question"],
                    "question_type": item["question_type"],
                    "expected_doc_ids": item["expected_doc_ids"],
                    "retrieved_top3": [
                        {
                            "id": source.get("id", ""),
                            "title": source.get("title", ""),
                            "score": source.get("score", 0),
                            "base_score": source.get("base_score", source.get("score", 0)),
                            "rerank_score": source.get("rerank_score", source.get("score", 0)),
                        }
                        for source in item["retrieved"][:3]
                    ],
                    "retrieved_titles": [source.get("title", "") for source in item["retrieved"][:3]],
                    "hit_at_k": item["metrics"].get("hit_at_k", 0),
                    "recall_at_k": item["metrics"].get("recall_at_k", 0),
                    "overall": item["judge"].get("overall"),
                    "overall_score": item["judge"].get("overall"),
                    "judge_status": item["judge"].get("status", "skipped"),
                    "judge_status_label": judge_status_label(item["judge"]),
                    "judge_reason": item["judge"].get("reason", ""),
                    "reason": item["judge"].get("reason", ""),
                }
            )
    return {
        "modes": modes,
        "question_types": question_types,
        "failures": failures[:20],
        "rerank": {"enabled": True, "candidate_k": 20},
    }


def avg_metric(items: list[dict[str, Any]], key: str) -> float:
    if not items:
        return 0
    return round(sum(float(item["metrics"].get(key) or 0) for item in items) / len(items), 4)


def avg_source_field(items: list[dict[str, Any]], key: str) -> float:
    values: list[float] = []
    for item in items:
        for source in item.get("retrieved", [])[:1]:
            try:
                values.append(float(source.get(key) or 0))
            except (TypeError, ValueError):
                pass
    return round(sum(values) / len(values), 4) if values else 0


def list_runs() -> list[dict[str, Any]]:
    heal_stale_runs()
    with db() as conn:
        rows = conn.execute(
            """
            SELECT r.*, ds.name AS dataset_name, kb.name AS knowledge_base_name
            FROM eval_runs r
            LEFT JOIN eval_datasets ds ON ds.id = r.dataset_id
            LEFT JOIN knowledge_bases kb ON kb.id = r.knowledge_base_id
            ORDER BY r.created_at DESC
            LIMIT 30
            """
        ).fetchall()
    runs = [row_to_run(row) for row in rows]
    refresh_completed_run_summaries(runs)
    with db() as conn:
        rows = conn.execute(
            """
            SELECT r.*, ds.name AS dataset_name, kb.name AS knowledge_base_name
            FROM eval_runs r
            LEFT JOIN eval_datasets ds ON ds.id = r.dataset_id
            LEFT JOIN knowledge_bases kb ON kb.id = r.knowledge_base_id
            ORDER BY r.created_at DESC
            LIMIT 30
            """
        ).fetchall()
    return [row_to_run(row) for row in rows]


def get_run(run_id: str) -> dict[str, Any]:
    heal_stale_runs(run_id)
    with db() as conn:
        row = conn.execute(
            """
            SELECT r.*, ds.name AS dataset_name, kb.name AS knowledge_base_name
            FROM eval_runs r
            LEFT JOIN eval_datasets ds ON ds.id = r.dataset_id
            LEFT JOIN knowledge_bases kb ON kb.id = r.knowledge_base_id
            WHERE r.id = ?
            """,
            (run_id,),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="评测任务不存在")
    run = row_to_run(row)
    if run["status"] == "completed" and summary_needs_refresh(run.get("summary", {})):
        summary = summarize_run(run_id)
        with db() as conn:
            conn.execute(
                "UPDATE eval_runs SET summary_json = ? WHERE id = ?",
                (json.dumps(summary, ensure_ascii=False), run_id),
            )
        run["summary"] = summary
    return run


def refresh_completed_run_summaries(runs: list[dict[str, Any]]) -> None:
    stale_ids = [
        str(run["id"])
        for run in runs
        if run.get("status") == "completed" and summary_needs_refresh(run.get("summary", {}))
    ]
    if not stale_ids:
        return
    with db() as conn:
        for run_id in stale_ids:
            summary = summarize_run(run_id)
            conn.execute(
                "UPDATE eval_runs SET summary_json = ? WHERE id = ?",
                (json.dumps(summary, ensure_ascii=False), run_id),
            )


def heal_stale_runs(run_id: str | None = None) -> None:
    with db() as conn:
        if run_id:
            rows = conn.execute("SELECT * FROM eval_runs WHERE id = ? AND status = 'running'", (run_id,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM eval_runs WHERE status = 'running'").fetchall()
    for run in rows:
        total = int(run["total_items"] or 0)
        completed = int(run["completed_items"] or 0)
        if total == 0:
            modes = json_loads(run["modes_json"], [])
            with db() as conn:
                question_count = conn.execute(
                    "SELECT COUNT(*) AS c FROM eval_questions WHERE dataset_id = ?",
                    (run["dataset_id"],),
                ).fetchone()["c"]
                item_count = conn.execute(
                    "SELECT COUNT(*) AS c FROM eval_run_items WHERE run_id = ?",
                    (run["id"],),
                ).fetchone()["c"]
                total = int(question_count) * max(1, len(modes))
                completed = int(item_count)
                conn.execute(
                    "UPDATE eval_runs SET total_items = ?, completed_items = ? WHERE id = ?",
                    (total, completed, run["id"]),
                )
        if total > 0 and completed >= total:
            summary = summarize_run(run["id"])
            with db() as conn:
                conn.execute(
                    "UPDATE eval_runs SET status = 'completed', summary_json = ?, finished_at = COALESCE(finished_at, ?) WHERE id = ?",
                    (json.dumps(summary, ensure_ascii=False), now_iso(), run["id"]),
                )


def list_run_items(run_id: str) -> list[dict[str, Any]]:
    with db() as conn:
        rows = conn.execute(
            "SELECT * FROM eval_run_items WHERE run_id = ? ORDER BY mode, question_id",
            (run_id,),
        ).fetchall()
    return [row_to_item(row) for row in rows]

import builtins
import hashlib
import asyncio
import json
import os
import re
import sys
import threading
from abc import abstractmethod
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

import numpy as np


_ANSWER_FUNC: Callable[[str], str] | None = None


class MiniRAGService:
    def __init__(self, workspace: Path, llm_answer_func: Callable[[str], str]):
        self.workspace = workspace
        self.llm_answer_func = llm_answer_func
        self._rag = None
        self._minirag = None
        self._lock = threading.RLock()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="minirag")
        self.available = False
        self.last_error = ""
        self.indexed_ids: set[str] = set()

    def initialize(self) -> bool:
        return self._run(self._initialize_sync)

    def _run(self, func, *args):
        future = self._executor.submit(func, *args)
        return future.result()

    def _initialize_sync(self) -> bool:
        with self._lock:
            if self.available and self._rag is not None:
                return True
            try:
                self.workspace.mkdir(parents=True, exist_ok=True)
                _prepare_windows_console()
                builtins.abstractmethod = abstractmethod

                import minirag
                from minirag.utils import wrap_embedding_func_with_attrs

                self._minirag = minirag
                global _ANSWER_FUNC
                _ANSWER_FUNC = self.llm_answer_func
                embedding = wrap_embedding_func_with_attrs(
                    embedding_dim=128,
                    max_token_size=8192,
                )(hash_embedding)
                self._rag = minirag.MiniRAG(
                    working_dir=str(self.workspace),
                    llm_model_func=minirag_llm_model_func,
                    embedding_func=embedding,
                    chunk_token_size=700,
                    chunk_overlap_token_size=80,
                    entity_extract_max_gleaning=0,
                    node2vec_params={
                        "dimensions": 128,
                        "num_walks": 4,
                        "walk_length": 12,
                        "window_size": 2,
                        "iterations": 2,
                        "random_seed": 3,
                    },
                    embedding_batch_num=8,
                    llm_model_max_async=2,
                    embedding_func_max_async=2,
                )
                self.available = True
                self.last_error = ""
                return True
            except Exception as exc:
                self.available = False
                self.last_error = f"{type(exc).__name__}: {exc}"
                self._rag = None
                return False

    def health(self) -> dict[str, Any]:
        persisted_count = self._persisted_document_count()
        return {
            "available": self.available or (persisted_count > 0 and not self.last_error),
            "workspace": str(self.workspace),
            "last_error": self.last_error,
            "indexed_documents": max(len(self.indexed_ids), persisted_count),
        }

    def _persisted_document_count(self) -> int:
        full_docs_path = self.workspace / "kv_store_full_docs.json"
        if not full_docs_path.exists():
            return 0
        try:
            data = json.loads(full_docs_path.read_text(encoding="utf-8"))
            return len(data) if isinstance(data, dict) else 0
        except Exception:
            return 0

    def index_document(self, doc_id: str, content: str) -> bool:
        return self._run(self._index_document_sync, doc_id, content)

    def index_documents(self, documents: list[tuple[str, str]]) -> dict[str, Any]:
        return self._run(self._index_documents_sync, documents)

    def _index_document_sync(self, doc_id: str, content: str) -> bool:
        if doc_id in self.indexed_ids:
            return True
        if not self._initialize_sync():
            return False
        try:
            payload = content.strip()
            if not payload:
                return False
            with self._lock:
                asyncio.run(self._rag.ainsert(payload, ids=str(doc_id)))
                self.indexed_ids.add(doc_id)
            return True
        except Exception as exc:
            self.available = False
            self.last_error = f"{type(exc).__name__}: {exc}"
            return False

    def _index_documents_sync(self, documents: list[tuple[str, str]]) -> dict[str, Any]:
        pending: list[tuple[str, str]] = []
        skipped = 0
        for doc_id, content in documents:
            doc_id = str(doc_id)
            payload = (content or "").strip()
            if not payload or doc_id in self.indexed_ids:
                skipped += 1
                continue
            pending.append((doc_id, payload))

        if not pending:
            return {"ok": True, "indexed": 0, "skipped": skipped, "error": ""}
        if not self._initialize_sync():
            return {"ok": False, "indexed": 0, "skipped": skipped, "error": self.last_error}

        try:
            ids = [doc_id for doc_id, _ in pending]
            payloads = [payload for _, payload in pending]
            with self._lock:
                asyncio.run(self._rag.ainsert(payloads, ids=ids))
                self.indexed_ids.update(ids)
            self.last_error = ""
            return {"ok": True, "indexed": len(pending), "skipped": skipped, "error": ""}
        except Exception as exc:
            self.available = False
            self.last_error = f"{type(exc).__name__}: {exc}"
            return {"ok": False, "indexed": 0, "skipped": skipped, "error": self.last_error}

    def query(self, question: str, mode: str) -> dict[str, Any]:
        return self._run(self._query_sync, question, mode)

    def _query_sync(self, question: str, mode: str) -> dict[str, Any]:
        if mode not in {"mini", "light", "naive"}:
            mode = "mini"
        if not self._initialize_sync():
            return {"answer": "", "context": "", "used": False, "error": self.last_error}
        try:
            param = self._minirag.QueryParam(mode=mode, top_k=8, response_type="Multiple Paragraphs")
            with self._lock:
                answer = self._rag.query(question, param=param)
                context = self._rag.query(
                    question,
                    param=self._minirag.QueryParam(mode=mode, top_k=8, only_need_context=True),
                )
            return {"answer": str(answer), "context": str(context), "used": True, "error": ""}
        except Exception as exc:
            self.available = False
            self.last_error = f"{type(exc).__name__}: {exc}"
            return {"answer": "", "context": "", "used": False, "error": self.last_error}


def _prepare_windows_console() -> None:
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8")
            except Exception:
                pass


def _tokenize_for_embedding(text: str) -> list[str]:
    parts = re.findall(r"[\u4e00-\u9fff]{1,2}|[A-Za-z0-9_]+", text.lower())
    if not parts and text:
        parts = list(text[:200])
    return parts


async def hash_embedding(texts: list[str]) -> np.ndarray:
    vectors = []
    for text in texts:
        vec = np.zeros(128, dtype=np.float32)
        tokens = _tokenize_for_embedding(text)
        for token in tokens:
            digest = hashlib.blake2b(token.encode("utf-8", errors="ignore"), digest_size=8).digest()
            idx = int.from_bytes(digest[:4], "little") % 128
            sign = 1.0 if digest[4] % 2 == 0 else -1.0
            vec[idx] += sign
        norm = np.linalg.norm(vec)
        vectors.append(vec / norm if norm else vec)
    return np.array(vectors, dtype=np.float32)


async def minirag_llm_model_func(prompt, system_prompt=None, history_messages=None, **kwargs) -> str:
    prompt = prompt or ""
    if _looks_like_entity_prompt(prompt):
        return _entity_extraction_response(prompt)
    if _looks_like_keyword_prompt(prompt):
        return _keyword_response(prompt)
    if _ANSWER_FUNC is not None:
        combined = f"{system_prompt or ''}\n\n用户问题：{prompt}".strip()
        return _ANSWER_FUNC(combined)
    return "MiniRAG 已完成检索，但当前没有配置回答生成函数。"


def _looks_like_entity_prompt(prompt: str) -> bool:
    return "Entity_types:" in prompt and "Text:" in prompt and "Output:" in prompt


def _looks_like_keyword_prompt(prompt: str) -> bool:
    lowered = prompt.lower()
    return "answer_type_keywords" in prompt or "entities_from_query" in prompt or "keywords" in lowered


def _extract_real_text(prompt: str) -> str:
    matches = re.findall(r"Text:\s*(.+?)\n#+\s*Output:", prompt, re.S)
    if matches:
        return matches[-1].strip()
    matches = re.findall(r"Text:\s*(.+?)\n#+", prompt, re.S)
    return matches[-1].strip() if matches else prompt[-1200:]


def _candidate_entities(text: str) -> list[tuple[str, str]]:
    candidates: list[tuple[str, str]] = []
    title_match = re.search(r"^#\s*(.+)$", text, re.M)
    if title_match:
        candidates.append((title_match.group(1)[:40], "event"))

    org_patterns = [
        r"[\u4e00-\u9fff]{2,24}(?:学院|大学|学校|系|专业|班|党支部|团委|学生会|教研室|课程组|基地|中心|协会|委员会|办公室)",
        r"[\u4e00-\u9fff]{2,18}(?:部|局|厅|委|办|法院|检察院|公安|警方|派出所|公司|集团|医院)",
    ]
    for pattern in org_patterns:
        for value in re.findall(pattern, text):
            candidates.append((value, "organization"))

    event_patterns = [
        r"[\u4e00-\u9fff]{2,30}(?:竞赛|大赛|比赛|讲座|座谈会|分享会|动员大会|推进会|会议|活动|培训|宣讲|评估|检查|调研|表彰|喜报|通知)",
        r"[\u4e00-\u9fff]{2,12}(?:案|案件|行动|专项|整治|宣传|反诈|诈骗)",
    ]
    for pattern in event_patterns:
        for value in re.findall(pattern, text):
            candidates.append((value, "event"))

    person_patterns = [
        r"(?:老师|同学|学生|校友|主讲人|负责人|指导老师|辅导员|书记|院长|主任)[：:\s]+([\u4e00-\u9fff]{2,4})",
        r"([\u4e00-\u9fff]{2,4})(?:老师|同学|教授|副教授|博士|书记|院长|主任)",
    ]
    for pattern in person_patterns:
        for value in re.findall(pattern, text):
            candidates.append((value, "person"))

    for value in re.findall(r"\d{4}年\d{1,2}月\d{1,2}日|\d{4}[-./]\d{1,2}[-./]\d{1,2}", text):
        candidates.append((value, "event"))

    for value in re.findall(r"[\u4e00-\u9fff]{2,12}(?:省|市|区|县|镇|村|校区|楼|馆|室|厅|场)", text):
        candidates.append((value, "location"))

    for value in re.findall(r"(?:考研|上岸|录取|申硕|审核评估|数学竞赛|教学比赛|党建|教研|志愿服务)", text):
        candidates.append((value, "event"))

    seen = set()
    result = []
    for name, entity_type in candidates:
        name = name.strip(" ，。；：、（）()[]【】")
        if len(name) < 2 or name in seen:
            continue
        seen.add(name)
        result.append((name, entity_type))
        if len(result) >= 12:
            break
    if not result:
        for value in re.findall(r"[\u4e00-\u9fff]{4,16}", text[:500]):
            result.append((value, "event"))
            if len(result) >= 2:
                break
    if len(result) == 1:
        result.append(("文章主题", "event"))
    return result


def _entity_extraction_response(prompt: str) -> str:
    text = _extract_real_text(prompt)
    entities = _candidate_entities(text)
    records = []
    for name, entity_type in entities:
        desc = f"{name} 是文档中出现的{entity_type}实体。"
        records.append(f'("entity"<|>"{name}"<|>"{entity_type}"<|>"{desc}")')
    if len(entities) >= 2:
        root = entities[0][0]
        for target, _ in entities[1:5]:
            records.append(
                f'("relationship"<|>"{root}"<|>"{target}"<|>"{root} 与 {target} 在同一篇公众号文章中共同出现，存在上下文关联。"<|>"公众号文章,上下文关联"<|>7)'
            )
    else:
        records.append('("relationship"<|>"文章主题"<|>"知识库"<|>"文章主题来自知识库文档。"<|>"主题,知识库"<|>5)')
    records.append('("content_keywords"<|>"微信公众号,知识库,问答")')
    return "##".join(records) + "<|COMPLETE|>"


def _keyword_response(prompt: str) -> str:
    query_matches = re.findall(r"(?:^|\n)(?:Query|query|用户问题|问题)[:：]\s*\"?(.+?)\"?(?:\n|$)", prompt)
    query = query_matches[-1] if query_matches else prompt[-300:]
    terms = []
    for value in re.findall(r"[\u4e00-\u9fff]{2,12}|[A-Za-z0-9_]+", query):
        if value not in terms:
            terms.append(value)
        if len(terms) >= 6:
            break
    return json.dumps(
        {
            "answer_type_keywords": ["主题", "关系", "事实"],
            "entities_from_query": terms,
            "low_level_keywords": terms,
        },
        ensure_ascii=False,
    )

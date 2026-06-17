import json
import re
import sqlite3
import threading
import time
import uuid
from datetime import date, datetime
from typing import Any

import html2text
import requests
from bs4 import BeautifulSoup
from fastapi import HTTPException

from backend.app.core.config import LOCAL_TZ, kb_markdown_dir, now_iso
from backend.app.db.session import db
from backend.app.schemas.api import CrawlIn
from backend.app.services.knowledge_service import (
    add_document_from_file,
    default_knowledge_base,
    get_knowledge_base,
    index_documents_by_ids,
)


task_events: dict[str, list[dict[str, Any]]] = {}
task_lock = threading.Lock()


def display_time(value: str) -> str:
    return str(value or "").replace("T", " ").split("+", 1)[0][:19]


def create_crawl_task_record(payload: CrawlIn) -> dict[str, str]:
    task_id = str(uuid.uuid4())
    payload_dict = payload.model_dump()
    with db() as conn:
        kb = get_knowledge_base(conn, payload.knowledge_base_id) if payload.knowledge_base_id else default_knowledge_base(conn)
        payload_dict["knowledge_base_id"] = int(kb["id"])
        conn.execute(
            """
            INSERT INTO tasks(id, type, status, payload_json, progress, created_at, updated_at)
            VALUES(?, 'crawl', 'queued', ?, 0, ?, ?)
            """,
            (task_id, json.dumps(payload_dict, ensure_ascii=False), now_iso(), now_iso()),
        )
    with task_lock:
        task_events[task_id] = [{"time": now_iso(), "message": "任务已创建，等待执行"}]
    thread = threading.Thread(target=run_crawl_task, args=(task_id, payload_dict), daemon=True)
    thread.start()
    return {"task_id": task_id}


def list_task_records() -> list[dict[str, Any]]:
    with db() as conn:
        rows = conn.execute("SELECT * FROM tasks ORDER BY created_at DESC LIMIT 50").fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["payload"] = json.loads(item.pop("payload_json"))
        item["result"] = json.loads(item.pop("result_json") or "{}")
        item["created_at"] = display_time(item.get("created_at", ""))
        item["updated_at"] = display_time(item.get("updated_at", ""))
        result.append(item)
    return result


def task_event_list(task_id: str) -> list[dict[str, Any]]:
    with task_lock:
        return [
            {**event, "time": display_time(event.get("time", ""))}
            for event in task_events.get(task_id, [])
        ]


def append_task_event(task_id: str, message: str, progress: int | None = None, status: str | None = None) -> None:
    with task_lock:
        task_events.setdefault(task_id, []).append({"time": now_iso(), "message": message})
        task_events[task_id] = task_events[task_id][-200:]
    with db() as conn:
        updates = ["updated_at = ?"]
        params: list[Any] = [now_iso()]
        if progress is not None:
            updates.append("progress = ?")
            params.append(progress)
        if status is not None:
            updates.append("status = ?")
            params.append(status)
        params.append(task_id)
        conn.execute(f"UPDATE tasks SET {', '.join(updates)} WHERE id = ?", params)


def task_cancelled(task_id: str) -> bool:
    with db() as conn:
        row = conn.execute("SELECT status FROM tasks WHERE id = ?", (task_id,)).fetchone()
    return bool(row and row["status"] == "cancelled")


def cancel_task_record(task_id: str) -> dict[str, Any]:
    with db() as conn:
        row = conn.execute("SELECT status, result_json FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="任务不存在")
        if row["status"] in {"completed", "failed", "cancelled"}:
            return {"ok": True, "status": row["status"]}
        result = json.loads(row["result_json"] or "{}")
        result["cancelled_reason"] = "管理员手动取消"
        conn.execute(
            "UPDATE tasks SET status = 'cancelled', progress = 100, result_json = ?, updated_at = ? WHERE id = ?",
            (json.dumps(result, ensure_ascii=False), now_iso(), task_id),
        )
    append_task_event(task_id, "任务已请求取消", 100, "cancelled")
    return {"ok": True, "status": "cancelled"}


def run_crawl_task(task_id: str, payload: dict[str, Any]) -> None:
    append_task_event(task_id, "开始执行公众号采集任务", 5, "running")
    try:
        account = payload["account_name"]
        max_articles = int(payload.get("max_articles") or 5)
        with db() as conn:
            kb = get_knowledge_base(conn, int(payload["knowledge_base_id"]))
        md_dir = kb_markdown_dir(kb["path_name"])
        if payload.get("token") and payload.get("cookie"):
            append_task_event(task_id, "检测到微信凭证，开始调用微信公众平台接口获取 URL", 10)
            urls = get_wechat_urls(
                account,
                payload["token"],
                payload["cookie"],
                int(payload.get("start_page") or 0),
                int(payload.get("end_page") or 1),
                max_articles,
            )
            append_task_event(task_id, f"微信接口返回 {len(urls)} 条 URL", 25)
        else:
            raise RuntimeError("未填写微信 Token/Cookie，无法获取文章 URL。请在爬取表单中填写微信凭证后重试。")
        saved = 0
        failed = 0
        skipped = 0
        failed_urls: list[str] = []
        saved_docs: list[dict[str, str]] = []
        for idx, url in enumerate(urls, 1):
            if task_cancelled(task_id):
                append_task_event(task_id, "任务已取消，停止继续抓取正文", 100, "cancelled")
                return
            try:
                fetch_started = time.time()
                append_task_event(task_id, f"开始抓取正文 {idx}/{len(urls)}：{url}", 25 + int(idx / max(1, len(urls)) * 45))
                content, title = fetch_wechat_article_markdown(url, account, payload.get("cookie", ""), payload.get("appmsg_token", ""))
            except Exception as exc:
                failed += 1
                failed_urls.append(url)
                append_task_event(task_id, f"正文抓取失败，未入库：{url}；原因：{exc}", 25 + int(idx / max(1, len(urls)) * 45))
                continue
            file_name = re.sub(r'[\\/*?:"<>|]', "", f"{int(time.time())}_{idx}_{title}.md")
            path = md_dir / file_name
            path.write_text(content, encoding="utf-8")
            result = add_document_from_file(path, int(kb["id"]), account, index_now=False)
            if result.get("duplicate"):
                skipped += 1
                try:
                    path.unlink()
                except OSError:
                    pass
                append_task_event(task_id, f"重复文章，已跳过：{result['title']}", 25 + int(idx / max(1, len(urls)) * 45))
                time.sleep(0.3)
                continue
            saved += 1
            saved_docs.append({"id": result["id"], "title": title})
            elapsed = time.time() - fetch_started
            append_task_event(task_id, f"正文已保存：{title}（{elapsed:.1f}s，待索引）", 25 + int(idx / max(1, len(urls)) * 45))
            time.sleep(0.3)
        indexed = 0
        index_failed = 0
        if saved_docs:
            append_task_event(task_id, f"采集阶段完成，开始 MiniRAG 索引 {len(saved_docs)} 篇文章", 72)
        if saved_docs and task_cancelled(task_id):
            append_task_event(task_id, "任务已取消，停止继续索引", 100, "cancelled")
            return
        if saved_docs:
            if task_cancelled(task_id):
                append_task_event(task_id, "任务已取消，停止继续索引", 100, "cancelled")
                return
            index_started = time.time()
            append_task_event(task_id, f"开始批量索引 {len(saved_docs)} 篇文章", 75)
            index_result = index_documents_by_ids([doc["id"] for doc in saved_docs])
            if index_result.get("ok"):
                indexed = int(index_result.get("indexed") or 0)
                skipped_index = int(index_result.get("skipped") or 0)
                append_task_event(
                    task_id,
                    f"MiniRAG 索引完成：新增 {indexed} 篇，已存在/空文档跳过 {skipped_index} 篇（{time.time() - index_started:.1f}s）",
                    97,
                )
            else:
                index_failed = int(index_result.get("failed") or len(saved_docs))
                append_task_event(
                    task_id,
                    f"MiniRAG 索引失败：{index_result.get('error') or '未知错误'}",
                    97,
                )
        result = {
            "saved": saved,
            "failed": failed,
            "skipped": skipped,
            "indexed": indexed,
            "index_failed": index_failed,
            "failed_urls": failed_urls[:120],
        }
        with db() as conn:
            conn.execute("UPDATE tasks SET result_json = ? WHERE id = ?", (json.dumps(result, ensure_ascii=False), task_id))
        append_task_event(task_id, f"任务完成，正文保存 {saved} 篇，重复跳过 {skipped} 篇，索引 {indexed} 篇，抓取失败 {failed} 条，索引失败 {index_failed} 篇", 100, "completed")
    except Exception as exc:
        result = {"error": str(exc)}
        with db() as conn:
            conn.execute("UPDATE tasks SET result_json = ? WHERE id = ?", (json.dumps(result, ensure_ascii=False), task_id))
        append_task_event(task_id, f"任务失败：{exc}", 100, "failed")


def get_wechat_urls(account_name: str, token: str, cookie: str, start_page: int, end_page: int, max_articles: int) -> list[str]:
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Cookie": cookie,
    }
    search_resp = requests.get(
        "https://mp.weixin.qq.com/cgi-bin/searchbiz",
        params={
            "action": "search_biz",
            "begin": "0",
            "count": "5",
            "query": account_name,
            "token": token,
            "lang": "zh_CN",
            "f": "json",
            "ajax": "1",
        },
        headers=headers,
        timeout=15,
    )
    search_resp.raise_for_status()
    search_data = search_resp.json()
    fakeid = None
    for item in search_data.get("list", []):
        if item.get("nickname") == account_name:
            fakeid = item.get("fakeid")
            break
    if not fakeid:
        raise RuntimeError("未找到公众号，或 Token/Cookie 已失效")

    urls: list[str] = []
    for page in range(start_page, max(start_page + 1, end_page)):
        resp = requests.get(
            "https://mp.weixin.qq.com/cgi-bin/appmsg",
            params={
                "token": token,
                "lang": "zh_CN",
                "f": "json",
                "ajax": "1",
                "action": "list_ex",
                "begin": str(page * 5),
                "count": "5",
                "query": "",
                "fakeid": fakeid,
                "type": "9",
            },
            headers=headers,
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
        ret = data.get("base_resp", {}).get("ret")
        if ret == 200013:
            raise RuntimeError("触发微信频率限制 200013，请降低采集频率后重试")
        if ret == 200003:
            raise RuntimeError("Token/Cookie 已过期")
        for item in data.get("app_msg_list") or []:
            if item.get("link"):
                urls.append(item["link"])
                if len(urls) >= max_articles:
                    return urls
        time.sleep(1.5)
    return urls


def fetch_wechat_article_markdown(url: str, account_name: str, cookie: str, appmsg_token: str) -> tuple[str, str]:
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Cookie": cookie,
        "Referer": "https://mp.weixin.qq.com/",
    }
    resp = requests.get(url, headers=headers, timeout=20)
    resp.raise_for_status()
    resp.encoding = "utf-8"
    soup = BeautifulSoup(resp.text, "html.parser")
    title_node = soup.find("h1", {"id": "activity-name"})
    title = title_node.get_text().strip() if title_node else "无标题"
    content_div = soup.find("div", {"id": "js_content"})
    if not content_div:
        raise RuntimeError("未找到文章正文，可能触发验证或链接失效")
    for img in content_div.find_all("img"):
        img.decompose()
    converter = html2text.HTML2Text()
    converter.ignore_links = False
    converter.ignore_images = True
    markdown = converter.handle(str(content_div))
    ct_match = re.search(r'var ct = "(\d+)";', resp.text)
    publish_date = date.today().isoformat()
    if ct_match:
        publish_date = datetime.fromtimestamp(int(ct_match.group(1)), LOCAL_TZ).date().isoformat()
    stats = fetch_article_stats(url, cookie, appmsg_token) if appmsg_token else {}
    stats_line = ""
    if stats:
        stats_line = f"阅读量: {stats.get('read_num', '')}  点赞数: {stats.get('like_num', '')}  在看数: {stats.get('old_like_num', '')}\n\n"
    return (
        f"# {title}\n\n公众号: {account_name}\n\n发布时间: {publish_date}\n\n原文链接: {url}\n\n{stats_line}---\n\n{markdown}",
        title,
    )


def fetch_article_stats(url: str, cookie: str, appmsg_token: str) -> dict[str, Any]:
    params = {key: match.group(1) for key in ["__biz", "mid", "idx", "sn"] if (match := re.search(f"{key}=([^&]+)", url))}
    if "__biz" not in params:
        return {}
    resp = requests.post(
        "https://mp.weixin.qq.com/mp/getappmsgext",
        params={
            "f": "json",
            "r": time.time(),
            "uin": "777",
            "key": "777",
            "pass_ticket": "",
            "wxtoken": "777",
            "devicetype": "Windows-10",
            "clientversion": "62090529",
            "__biz": params["__biz"],
            "appmsg_token": appmsg_token,
            "x5": "0",
        },
        data={"is_only_read": "1", "is_temp_url": "0", "appmsg_type": "9", "reward_uin_count": "0"},
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Cookie": cookie,
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        },
        timeout=8,
    )
    data = resp.json()
    return data.get("appmsgstat") or {}

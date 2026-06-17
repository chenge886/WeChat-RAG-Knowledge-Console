import sqlite3
from typing import Any

from fastapi import APIRouter, Depends

from backend.app.core.security import admin_user
from backend.app.schemas.api import CrawlIn
from backend.app.services.crawl_service import (
    cancel_task_record,
    create_crawl_task_record,
    list_task_records,
    task_event_list,
)


router = APIRouter()


@router.post("/api/admin/crawl-tasks")
def create_crawl_task(payload: CrawlIn, _: sqlite3.Row = Depends(admin_user)) -> dict[str, str]:
    return create_crawl_task_record(payload)


@router.get("/api/admin/tasks")
def list_tasks(_: sqlite3.Row = Depends(admin_user)) -> list[dict[str, Any]]:
    return list_task_records()


@router.get("/api/admin/tasks/{task_id}/events")
def task_events(task_id: str, _: sqlite3.Row = Depends(admin_user)) -> list[dict[str, Any]]:
    return task_event_list(task_id)


@router.post("/api/admin/tasks/{task_id}/cancel")
def cancel_task(task_id: str, _: sqlite3.Row = Depends(admin_user)) -> dict[str, Any]:
    return cancel_task_record(task_id)

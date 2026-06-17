import sqlite3

from fastapi import APIRouter, BackgroundTasks, Depends

from backend.app.core.security import admin_user
from backend.app.schemas.api import (
    EvalCandidateGenerateIn,
    EvalDatasetCreate,
    EvalQuestionCreate,
    EvalQuestionUpdate,
    EvalRunCreate,
)
from backend.app.services.eval_service import (
    create_dataset,
    create_question,
    create_run,
    delete_question,
    generate_candidates,
    get_run,
    list_datasets,
    list_questions,
    list_run_items,
    list_runs,
    run_evaluation,
    update_question,
)


router = APIRouter()


@router.get("/api/admin/eval/datasets")
def eval_datasets(_: sqlite3.Row = Depends(admin_user)) -> list[dict]:
    return list_datasets()


@router.post("/api/admin/eval/datasets")
def eval_dataset_create(payload: EvalDatasetCreate, _: sqlite3.Row = Depends(admin_user)) -> dict:
    return create_dataset(payload.name, payload.knowledge_base_id, payload.description)


@router.post("/api/admin/eval/datasets/{dataset_id}/generate-candidates")
def eval_generate_candidates(
    dataset_id: int,
    payload: EvalCandidateGenerateIn,
    _: sqlite3.Row = Depends(admin_user),
) -> dict:
    return generate_candidates(dataset_id, payload.limit)


@router.get("/api/admin/eval/datasets/{dataset_id}/questions")
def eval_questions(dataset_id: int, _: sqlite3.Row = Depends(admin_user)) -> list[dict]:
    return list_questions(dataset_id)


@router.post("/api/admin/eval/questions")
def eval_question_create(payload: EvalQuestionCreate, _: sqlite3.Row = Depends(admin_user)) -> dict:
    return create_question(payload)


@router.put("/api/admin/eval/questions/{question_id}")
def eval_question_update(question_id: int, payload: EvalQuestionUpdate, _: sqlite3.Row = Depends(admin_user)) -> dict:
    return update_question(question_id, payload)


@router.delete("/api/admin/eval/questions/{question_id}")
def eval_question_delete(question_id: int, _: sqlite3.Row = Depends(admin_user)) -> dict:
    return delete_question(question_id)


@router.post("/api/admin/eval/runs")
def eval_run_create(payload: EvalRunCreate, background_tasks: BackgroundTasks, _: sqlite3.Row = Depends(admin_user)) -> dict:
    run = create_run(payload)
    background_tasks.add_task(run_evaluation, run["id"])
    return run


@router.get("/api/admin/eval/runs")
def eval_runs(_: sqlite3.Row = Depends(admin_user)) -> list[dict]:
    return list_runs()


@router.get("/api/admin/eval/runs/{run_id}")
def eval_run(run_id: str, _: sqlite3.Row = Depends(admin_user)) -> dict:
    return get_run(run_id)


@router.get("/api/admin/eval/runs/{run_id}/items")
def eval_run_items(run_id: str, _: sqlite3.Row = Depends(admin_user)) -> list[dict]:
    return list_run_items(run_id)

import sqlite3

from fastapi import APIRouter, Depends, HTTPException

from backend.app.core.security import admin_user, current_user
from backend.app.db.session import db
from backend.app.schemas.api import SettingsIn
from backend.app.services.settings_service import get_settings, mask_secret, provider_default_model


router = APIRouter()


@router.get("/api/settings")
def read_settings(user: sqlite3.Row = Depends(current_user)) -> dict[str, str | bool]:
    settings = get_settings()
    if user["role"] != "admin":
        settings.pop("siliconflow_api_key", None)
        settings.pop("zhipu_api_key", None)
    else:
        settings["siliconflow_api_key_saved"] = bool(settings.get("siliconflow_api_key", ""))
        settings["zhipu_api_key_saved"] = bool(settings.get("zhipu_api_key", ""))
        settings["siliconflow_api_key"] = mask_secret(settings.get("siliconflow_api_key", ""))
        settings["zhipu_api_key"] = mask_secret(settings.get("zhipu_api_key", ""))
    return settings


@router.put("/api/admin/settings")
def update_settings(payload: SettingsIn, _: sqlite3.Row = Depends(admin_user)) -> dict[str, bool]:
    if payload.rag_mode not in {"mini", "light", "naive"}:
        raise HTTPException(status_code=400, detail="RAG 模式只能是 mini/light/naive")
    if payload.llm_provider not in {"local", "siliconflow", "zhipu"}:
        raise HTTPException(status_code=400, detail="LLM Provider 只能是 local/siliconflow/zhipu")
    values = payload.model_dump()
    values["llm_model"] = str(values.get("llm_model") or "").strip()
    if values["llm_model"] in {"", "local-extractive"} and payload.llm_provider != "local":
        values["llm_model"] = provider_default_model(payload.llm_provider)
    if payload.llm_provider == "local":
        values["llm_model"] = values["llm_model"] or provider_default_model("local")
    with db() as conn:
        for key, value in values.items():
            if key.endswith("_api_key") and not value:
                continue
            conn.execute("INSERT OR REPLACE INTO settings(key, value) VALUES(?, ?)", (key, str(value)))
    return {"ok": True}

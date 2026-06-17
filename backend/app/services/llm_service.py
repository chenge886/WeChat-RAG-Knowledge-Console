import threading
from typing import Any

import requests

from backend.app.core.config import now_iso
from backend.app.services.settings_service import get_settings


llm_status_lock = threading.Lock()
llm_last_status: dict[str, Any] = {"provider": "local", "ok": True, "message": "local"}

LLM_CONNECT_TIMEOUT_SECONDS = 10
LLM_READ_TIMEOUT_SECONDS = 120
LLM_MAX_TOKENS = 1200


def call_llm(provider: str, model: str, api_key: str, prompt: str, max_tokens: int | None = None) -> str:
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.2,
        "max_tokens": max_tokens or LLM_MAX_TOKENS,
    }
    timeout = (LLM_CONNECT_TIMEOUT_SECONDS, LLM_READ_TIMEOUT_SECONDS)
    if provider == "siliconflow":
        resp = requests.post(
            "https://api.siliconflow.cn/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json=payload,
            timeout=timeout,
        )
        resp.raise_for_status()
        return resp.json()["choices"][0]["message"]["content"]
    if provider == "zhipu":
        resp = requests.post(
            "https://open.bigmodel.cn/api/paas/v4/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json=payload,
            timeout=timeout,
        )
        resp.raise_for_status()
        return resp.json()["choices"][0]["message"]["content"]
    raise ValueError("unsupported provider")


def set_llm_status(provider: str, ok: bool, message: str) -> None:
    with llm_status_lock:
        llm_last_status.update({"provider": provider, "ok": ok, "message": message, "time": now_iso()})


def get_llm_status() -> dict[str, Any]:
    with llm_status_lock:
        return dict(llm_last_status)


def remote_llm_ready(settings: dict[str, str]) -> bool:
    provider = settings.get("llm_provider", "local")
    if provider == "siliconflow":
        return bool(settings.get("siliconflow_api_key", ""))
    if provider == "zhipu":
        return bool(settings.get("zhipu_api_key", ""))
    return False


def minirag_llm_answer(prompt: str) -> str:
    from backend.app.services.chat_service import minirag_local_answer

    settings = get_settings()
    provider = settings.get("llm_provider", "local")
    model = settings.get("llm_model", "local-extractive")
    try:
        if provider in {"siliconflow", "zhipu"}:
            key_name = "siliconflow_api_key" if provider == "siliconflow" else "zhipu_api_key"
            api_key = settings.get(key_name, "")
            if api_key:
                answer = call_llm(provider, model, api_key, prompt)
                set_llm_status(provider, True, f"{provider}/{model} 调用成功")
                return answer
            set_llm_status(provider, False, f"{provider} 未配置 API Key")
    except Exception as exc:
        set_llm_status(provider, False, f"{provider}/{model} 调用失败：{type(exc).__name__}: {exc}")
        return minirag_local_answer(prompt) + f"\n\n系统提示：{provider}/{model} 调用失败，已临时回退到本地 MiniRAG 摘要。原因：{exc}"
    set_llm_status(provider, True, "local")
    return minirag_local_answer(prompt)

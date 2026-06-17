from backend.app.db.session import db


def provider_default_model(provider: str) -> str:
    if provider == "zhipu":
        return "glm-4-flash-250414"
    if provider == "siliconflow":
        return "Qwen/Qwen2.5-7B-Instruct"
    return "local-extractive"


def effective_llm_model(provider: str, model: str) -> str:
    model = (model or "").strip()
    if provider != "local" and model in {"", "local-extractive"}:
        return provider_default_model(provider)
    if provider == "local" and not model:
        return provider_default_model("local")
    return model


def get_settings() -> dict[str, str]:
    with db() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    settings = {row["key"]: row["value"] for row in rows}
    settings["llm_model"] = effective_llm_model(settings.get("llm_provider", "local"), settings.get("llm_model", ""))
    return settings


def mask_secret(value: str) -> str:
    if not value:
        return ""
    return value[:4] + "..." + value[-4:] if len(value) > 8 else "******"

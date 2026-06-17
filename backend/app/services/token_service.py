import sqlite3

from backend.app.core.config import now_iso, today_text


def quota_snapshot(conn: sqlite3.Connection, user_id: int) -> dict[str, int]:
    usage_date = today_text()
    user = conn.execute("SELECT daily_token_limit FROM users WHERE id = ?", (user_id,)).fetchone()
    used = conn.execute(
        "SELECT COALESCE(SUM(total_tokens), 0) AS used FROM token_usage_logs WHERE user_id = ? AND usage_date = ? AND blocked_reason IS NULL",
        (user_id, usage_date),
    ).fetchone()["used"]
    limit = int(user["daily_token_limit"])
    return {"daily_limit": limit, "used_today": int(used), "remaining_today": max(0, limit - int(used))}


def record_token_usage(
    conn: sqlite3.Connection,
    user_id: int,
    conversation_id: str | None,
    provider: str,
    model: str,
    rag_mode: str,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    embedding_tokens: int = 0,
    blocked_reason: str | None = None,
) -> int:
    total = prompt_tokens + completion_tokens + embedding_tokens
    conn.execute(
        """
        INSERT INTO token_usage_logs(
            user_id, conversation_id, provider, model, rag_mode,
            prompt_tokens, completion_tokens, embedding_tokens, total_tokens,
            blocked_reason, created_at, usage_date
        ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            user_id,
            conversation_id,
            provider,
            model,
            rag_mode,
            prompt_tokens,
            completion_tokens,
            embedding_tokens,
            total,
            blocked_reason,
            now_iso(),
            today_text(),
        ),
    )
    return total

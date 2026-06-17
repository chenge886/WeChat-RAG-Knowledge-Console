import shutil
import sqlite3

from backend.app.core.config import (
    BASE_DIR,
    DEFAULT_ADMIN_PASSWORD,
    DEFAULT_ADMIN_USERNAME,
    DEFAULT_KB_NAME,
    DEFAULT_USER_PASSWORD,
    DEFAULT_USER_USERNAME,
    LEGACY_KB_DIR,
    LEGACY_MINIRAG_DIR,
    ensure_base_dirs,
    kb_markdown_dir,
    kb_minirag_dir,
    kb_root,
    now_iso,
    safe_dir_name,
)
from backend.app.core.security import hash_password
from backend.app.db.session import db
from backend.app.services.utils import unique_target


def init_db() -> None:
    ensure_base_dirs()
    with db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('user','admin')),
                status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','disabled')),
                daily_token_limit INTEGER NOT NULL DEFAULT 20000,
                created_at TEXT NOT NULL,
                last_login_at TEXT
            );
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS knowledge_bases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE NOT NULL,
                path_name TEXT UNIQUE NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS user_knowledge_bases (
                user_id INTEGER NOT NULL,
                knowledge_base_id INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY(user_id, knowledge_base_id),
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE,
                FOREIGN KEY(knowledge_base_id) REFERENCES knowledge_bases(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS conversations (
                id TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                knowledge_base_id INTEGER,
                title TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY(user_id) REFERENCES users(id),
                FOREIGN KEY(knowledge_base_id) REFERENCES knowledge_bases(id)
            );
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                sources_json TEXT NOT NULL DEFAULT '[]',
                token_usage INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                FOREIGN KEY(conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS documents (
                id TEXT PRIMARY KEY,
                knowledge_base_id INTEGER,
                title TEXT NOT NULL,
                source_url TEXT,
                account_name TEXT,
                publish_date TEXT,
                file_path TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY(knowledge_base_id) REFERENCES knowledge_bases(id)
            );
            CREATE TABLE IF NOT EXISTS token_usage_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                conversation_id TEXT,
                provider TEXT NOT NULL,
                model TEXT NOT NULL,
                rag_mode TEXT NOT NULL,
                prompt_tokens INTEGER NOT NULL DEFAULT 0,
                completion_tokens INTEGER NOT NULL DEFAULT 0,
                embedding_tokens INTEGER NOT NULL DEFAULT 0,
                total_tokens INTEGER NOT NULL DEFAULT 0,
                blocked_reason TEXT,
                created_at TEXT NOT NULL,
                usage_date TEXT NOT NULL,
                FOREIGN KEY(user_id) REFERENCES users(id)
            );
            CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY,
                type TEXT NOT NULL,
                status TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                progress INTEGER NOT NULL DEFAULT 0,
                result_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS eval_datasets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                knowledge_base_id INTEGER NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                FOREIGN KEY(knowledge_base_id) REFERENCES knowledge_bases(id)
            );
            CREATE TABLE IF NOT EXISTS eval_questions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                dataset_id INTEGER NOT NULL,
                question TEXT NOT NULL,
                reference_answer TEXT NOT NULL DEFAULT '',
                source_doc_ids_json TEXT NOT NULL DEFAULT '[]',
                question_type TEXT NOT NULL DEFAULT 'fact',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY(dataset_id) REFERENCES eval_datasets(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS eval_runs (
                id TEXT PRIMARY KEY,
                dataset_id INTEGER NOT NULL,
                knowledge_base_id INTEGER NOT NULL,
                modes_json TEXT NOT NULL,
                status TEXT NOT NULL,
                summary_json TEXT NOT NULL DEFAULT '{}',
                judge_sample_rate REAL NOT NULL DEFAULT 0.3,
                top_k INTEGER NOT NULL DEFAULT 5,
                total_items INTEGER NOT NULL DEFAULT 0,
                completed_items INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                started_at TEXT,
                finished_at TEXT,
                FOREIGN KEY(dataset_id) REFERENCES eval_datasets(id),
                FOREIGN KEY(knowledge_base_id) REFERENCES knowledge_bases(id)
            );
            CREATE TABLE IF NOT EXISTS eval_run_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                question_id INTEGER NOT NULL,
                mode TEXT NOT NULL,
                question TEXT NOT NULL,
                reference_answer TEXT NOT NULL DEFAULT '',
                expected_doc_ids_json TEXT NOT NULL DEFAULT '[]',
                retrieved_json TEXT NOT NULL DEFAULT '[]',
                answer TEXT NOT NULL DEFAULT '',
                metrics_json TEXT NOT NULL DEFAULT '{}',
                judge_json TEXT NOT NULL DEFAULT '{}',
                latency_ms INTEGER NOT NULL DEFAULT 0,
                prompt_tokens INTEGER NOT NULL DEFAULT 0,
                completion_tokens INTEGER NOT NULL DEFAULT 0,
                llm_called INTEGER NOT NULL DEFAULT 0,
                fallback_used INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                FOREIGN KEY(run_id) REFERENCES eval_runs(id) ON DELETE CASCADE,
                FOREIGN KEY(question_id) REFERENCES eval_questions(id) ON DELETE CASCADE
            );
            """
        )
        seed_user(conn, DEFAULT_ADMIN_USERNAME, DEFAULT_ADMIN_PASSWORD, "admin", 200000)
        seed_user(conn, DEFAULT_USER_USERNAME, DEFAULT_USER_PASSWORD, "user", 20000)
        migrate_schema(conn)
        default_kb_id = ensure_default_knowledge_base(conn)
        ensure_default_permissions(conn, default_kb_id)
        migrate_existing_rows(conn, default_kb_id)
        migrate_legacy_files(conn, default_kb_id)
        defaults = {
            "rag_mode": "mini",
            "llm_provider": "local",
            "llm_model": "local-extractive",
            "default_daily_token_limit": "20000",
            "siliconflow_api_key": "",
            "zhipu_api_key": "",
        }
        for key, value in defaults.items():
            conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES(?, ?)", (key, value))


def seed_user(conn: sqlite3.Connection, username: str, password: str, role: str, quota: int) -> None:
    exists = conn.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
    if not exists:
        conn.execute(
            """
            INSERT INTO users(username, password_hash, role, status, daily_token_limit, created_at)
            VALUES(?, ?, ?, 'active', ?, ?)
            """,
            (username, hash_password(password), role, quota, now_iso()),
        )


def table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def migrate_schema(conn: sqlite3.Connection) -> None:
    doc_cols = table_columns(conn, "documents")
    if "knowledge_base_id" not in doc_cols:
        conn.execute("ALTER TABLE documents ADD COLUMN knowledge_base_id INTEGER")
    conv_cols = table_columns(conn, "conversations")
    if "knowledge_base_id" not in conv_cols:
        conn.execute("ALTER TABLE conversations ADD COLUMN knowledge_base_id INTEGER")
    eval_run_cols = table_columns(conn, "eval_runs")
    if "total_items" not in eval_run_cols:
        conn.execute("ALTER TABLE eval_runs ADD COLUMN total_items INTEGER NOT NULL DEFAULT 0")
    if "completed_items" not in eval_run_cols:
        conn.execute("ALTER TABLE eval_runs ADD COLUMN completed_items INTEGER NOT NULL DEFAULT 0")


def ensure_default_knowledge_base(conn: sqlite3.Connection) -> int:
    path_name = safe_dir_name(DEFAULT_KB_NAME)
    description = "默认知识库，用于保存上传或爬取后的公众号 Markdown 正文。"
    conn.execute(
        """
        INSERT OR IGNORE INTO knowledge_bases(name, path_name, description, created_at)
        VALUES(?, ?, ?, ?)
        """,
        (DEFAULT_KB_NAME, path_name, description, now_iso()),
    )
    row = conn.execute("SELECT id FROM knowledge_bases WHERE name = ?", (DEFAULT_KB_NAME,)).fetchone()
    conn.execute("UPDATE knowledge_bases SET description = ? WHERE id = ?", (description, row["id"]))
    kb_markdown_dir(path_name)
    kb_minirag_dir(path_name)
    return int(row["id"])


def ensure_default_permissions(conn: sqlite3.Connection, default_kb_id: int) -> None:
    rows = conn.execute("SELECT id FROM users").fetchall()
    for row in rows:
        conn.execute(
            """
            INSERT OR IGNORE INTO user_knowledge_bases(user_id, knowledge_base_id, created_at)
            VALUES(?, ?, ?)
            """,
            (row["id"], default_kb_id, now_iso()),
        )


def migrate_existing_rows(conn: sqlite3.Connection, default_kb_id: int) -> None:
    conn.execute("UPDATE documents SET knowledge_base_id = ? WHERE knowledge_base_id IS NULL", (default_kb_id,))
    conn.execute("UPDATE conversations SET knowledge_base_id = ? WHERE knowledge_base_id IS NULL", (default_kb_id,))
    conn.execute(
        """
        UPDATE token_usage_logs
        SET blocked_reason = 'non_billable_local'
        WHERE blocked_reason IS NULL
          AND provider NOT IN ('siliconflow', 'zhipu')
        """
    )


def migrate_legacy_files(conn: sqlite3.Connection, default_kb_id: int) -> None:
    kb = conn.execute("SELECT * FROM knowledge_bases WHERE id = ?", (default_kb_id,)).fetchone()
    if not kb:
        return
    md_dir = kb_markdown_dir(kb["path_name"])

    if LEGACY_KB_DIR.exists() and LEGACY_KB_DIR.resolve() != md_dir.resolve():
        for path in LEGACY_KB_DIR.glob("*.md"):
            target = unique_target(md_dir / path.name)
            shutil.move(str(path), str(target))
            conn.execute("UPDATE documents SET file_path = ? WHERE file_path = ?", (str(target), str(path)))
        try:
            LEGACY_KB_DIR.rmdir()
        except OSError:
            pass

    legacy_txt_dir = kb_root(kb["path_name"]) / "txt"
    if legacy_txt_dir.exists():
        try:
            legacy_txt_dir.rmdir()
        except OSError:
            pass

    minirag_dir = kb_minirag_dir(kb["path_name"])
    if LEGACY_MINIRAG_DIR.exists() and LEGACY_MINIRAG_DIR.resolve() != minirag_dir.resolve():
        for path in LEGACY_MINIRAG_DIR.iterdir():
            target = unique_target(minirag_dir / path.name)
            shutil.move(str(path), str(target))
        try:
            LEGACY_MINIRAG_DIR.rmdir()
        except OSError:
            pass

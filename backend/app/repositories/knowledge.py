import sqlite3

from backend.app.core.config import DEFAULT_KB_NAME


def get_knowledge_base_by_id(conn: sqlite3.Connection, knowledge_base_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM knowledge_bases WHERE id = ?", (knowledge_base_id,)).fetchone()


def get_default_knowledge_base(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM knowledge_bases WHERE name = ?", (DEFAULT_KB_NAME,)).fetchone()


def list_knowledge_bases(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM knowledge_bases ORDER BY id").fetchall()


def count_documents_for_kb(conn: sqlite3.Connection, knowledge_base_id: int) -> int:
    row = conn.execute("SELECT COUNT(*) AS c FROM documents WHERE knowledge_base_id = ?", (knowledge_base_id,)).fetchone()
    return int(row["c"])

import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parents[3]
FRONTEND_DIR = BASE_DIR / "frontend"
DATA_DIR = BASE_DIR / "data"
KNOWLEDGE_ROOT = BASE_DIR / "knowledge_base"
LEGACY_KB_DIR = KNOWLEDGE_ROOT / "markdown"
LEGACY_MINIRAG_DIR = KNOWLEDGE_ROOT / "minirag_workspace"
DEFAULT_KB_NAME = "示例公众号文章"
DB_PATH = DATA_DIR / "app.db"
SECRET_KEY = os.getenv("APP_SECRET_KEY", "dev-secret-change-me")
DEFAULT_ADMIN_USERNAME = os.getenv("DEFAULT_ADMIN_USERNAME", "admin")
DEFAULT_ADMIN_PASSWORD = os.getenv("DEFAULT_ADMIN_PASSWORD", "admin123")
DEFAULT_USER_USERNAME = os.getenv("DEFAULT_USER_USERNAME", "user")
DEFAULT_USER_PASSWORD = os.getenv("DEFAULT_USER_PASSWORD", "user123")
LOCAL_TZ = timezone(timedelta(hours=8))


def ensure_base_dirs() -> None:
    DATA_DIR.mkdir(exist_ok=True)
    KNOWLEDGE_ROOT.mkdir(parents=True, exist_ok=True)


def now_iso() -> str:
    return datetime.now(LOCAL_TZ).isoformat(timespec="seconds")


def today_text() -> str:
    return datetime.now(LOCAL_TZ).date().isoformat()


def safe_dir_name(name: str) -> str:
    value = re.sub(r'[\\/*?:"<>|]', "", name).strip()
    return value or "knowledge_base"


def kb_root(path_name: str) -> Path:
    return KNOWLEDGE_ROOT / path_name


def kb_markdown_dir(path_name: str) -> Path:
    path = kb_root(path_name) / "markdown"
    path.mkdir(parents=True, exist_ok=True)
    return path


def kb_minirag_dir(path_name: str) -> Path:
    path = kb_root(path_name) / "minirag_workspace"
    path.mkdir(parents=True, exist_ok=True)
    return path

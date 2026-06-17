@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Creating virtual environment...
  python -m venv .venv
)
set PYTHONIOENCODING=utf-8
echo Starting WeChat RAG System...
echo.
echo URL: http://127.0.0.1:8000
echo Admin: admin / admin123
echo User : user  / user123
echo.
".venv\Scripts\python.exe" -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000

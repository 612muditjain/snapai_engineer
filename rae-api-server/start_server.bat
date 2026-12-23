@echo off
cd /d "%~dp0"
if not exist ".venv" (
    echo Creating Python virtual environment...
    python -m venv .venv
)
call ".venv\Scripts\activate.bat"
pip install -r requirements.txt playwright --quiet
echo Starting SnapAPI Server on http://127.0.0.1:8787 ...
uvicorn app:app --host 127.0.0.1 --port 8787

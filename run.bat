@echo off
REM One-command start on Windows: serves the API + dashboard on http://localhost:8000
cd /d "%~dp0"
where npm >nul 2>nul && (cd frontend && call npm install && call npm run build && cd ..) || echo npm not found: using the prebuilt dashboard
if not exist .venv python -m venv .venv
call .venv\Scripts\activate.bat
python -m pip install -q -r backend\requirements.txt || exit /b 1
cd backend
python -m uvicorn samiksha.main:app --port 8000

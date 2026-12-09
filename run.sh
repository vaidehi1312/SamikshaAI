#!/usr/bin/env bash
# One-command start: serves the API + dashboard on http://localhost:8000
# Needs Python 3.10+. Node.js is optional (a prebuilt dashboard ships in frontend/dist).
set -e
cd "$(dirname "$0")"
[ -f .env ] && set -a && . ./.env && set +a

PY=""
for c in python3.13 python3.12 python3.11 python3.10 python3 python; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then PY="$c"; break; fi
done
if [ -z "$PY" ]; then
  echo "Python 3.10 or newer is required. Install it from https://www.python.org/downloads/ (or: brew install python@3.12), then re-run ./run.sh"
  exit 1
fi

# Find Node even when it is only on the PATH of your zsh profile (Homebrew, nvm, Volta, fnm).
export PATH="$PATH:/opt/homebrew/bin:/usr/local/bin:$HOME/.volta/bin"
if ! command -v npm >/dev/null 2>&1 && [ -s "${NVM_DIR:-$HOME/.nvm}/nvm.sh" ]; then
  . "${NVM_DIR:-$HOME/.nvm}/nvm.sh" >/dev/null 2>&1 || true
fi
if ! command -v npm >/dev/null 2>&1 && command -v zsh >/dev/null 2>&1; then
  ZPATH="$(zsh -ic 'echo $PATH' 2>/dev/null | tail -1)"; [ -n "$ZPATH" ] && export PATH="$PATH:$ZPATH"
fi

if command -v npm >/dev/null 2>&1; then
  (cd frontend && npm install --silent && npm run build --silent)
elif [ -f frontend/dist/index.html ]; then
  echo "npm not found: using the prebuilt dashboard in frontend/dist"
else
  echo "Node.js is needed to build the dashboard. Install it from https://nodejs.org (or: brew install node)"; exit 1
fi

[ -d .venv ] || "$PY" -m venv .venv
. .venv/bin/activate
python -m pip install -q --upgrade pip
python -m pip install -q -r backend/requirements.txt
cd backend && echo "Starting on http://localhost:8000" && exec python -m uvicorn samiksha.main:app --port 8000

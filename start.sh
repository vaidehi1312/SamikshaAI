#!/usr/bin/env sh
# Hosted start (Render / Docker): the example external agent "shopbot" on :9100 in the background,
# then Samiksha on $PORT. Locally, use ./run.sh instead.
set -e
cd "$(dirname "$0")"
PORT="${PORT:-8000}"
export SAMIKSHA_EXAMPLE_AGENT="${SAMIKSHA_EXAMPLE_AGENT:-1}"
if [ "$SAMIKSHA_EXAMPLE_AGENT" = "1" ]; then
  # the agent reads PORT too, so give it its own
  PORT=9100 python examples/external_agent/agent_server.py > /tmp/shopbot.log 2>&1 &
fi
cd backend
exec uvicorn samiksha.main:app --host 0.0.0.0 --port "$PORT"

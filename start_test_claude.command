#!/bin/bash

# Test server on port 8001 with Claude Code as the AI provider.
# Uses your local `claude` CLI (Claude subscription) — no Gemini quota needed.
# The normal Gemini server (start_app.command, port 8000) can run at the same time.

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
cd "$DIR"

echo "=========================================="
echo "🍱 Vibe Food TEST server (Claude Code) 🤖"
echo "=========================================="

if ! command -v claude &> /dev/null; then
    echo "❌ 'claude' CLI not found. Install Claude Code first: https://claude.com/claude-code"
    exit 1
fi

# Load env vars for the Maps API key (restaurant search still uses Google Maps)
if [ -f "env_variable_setups.rc" ]; then
    source env_variable_setups.rc
    export GOOGLE_API_KEY
fi

if [ -d ".venv" ]; then
    source .venv/bin/activate
fi

export AI_PROVIDER=claude
# Optional: change the Claude model (sonnet is a good default; haiku is faster)
export CLAUDE_MODEL="${CLAUDE_MODEL:-sonnet}"

echo "🤖 AI provider: Claude Code (model: $CLAUDE_MODEL)"
echo "🌍 Open http://localhost:8001 in your browser"
python3 -m uvicorn main:app --port 8001

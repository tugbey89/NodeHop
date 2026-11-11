#!/usr/bin/env bash
# NodeHop Launcher Script
set -e

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
cd "$DIR"

# Virtual environment check
if [ ! -d ".venv" ]; then
    echo "📦 Initializing virtual environment (.venv)..."
    if command -v uv &> /dev/null; then
        uv venv .venv
        source .venv/bin/activate
        uv pip install -r requirements.txt
    else
        python3 -m venv .venv
        source .venv/bin/activate
        pip install -r requirements.txt
    fi
else
    source .venv/bin/activate
fi

# Launch NodeHop
echo "🚀 Starting NodeHop..."
exec python3 main.py "$@"

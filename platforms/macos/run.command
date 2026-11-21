#!/usr/bin/env bash
# NodeHop launcher for macOS. Double-click in Finder or run from Terminal.
set -e

# The shared code (main.py, nodehop/) lives two levels up, at the repo root
ROOT="$( cd "$( dirname "${BASH_SOURCE[0]}" )/../.." >/dev/null 2>&1 && pwd )"
cd "$ROOT"

if [ ! -x ".venv/bin/python" ]; then
    echo "Initializing virtual environment (.venv)..."
    if command -v uv >/dev/null 2>&1; then
        uv venv .venv
        uv pip install --python .venv/bin/python -r requirements.txt
    else
        PY_BIN=""
        for cand in python3 python3.13 python3.12 python3.11 python3.10 /opt/homebrew/bin/python3 /usr/local/bin/python3; do
            if command -v "$cand" >/dev/null 2>&1 && "$cand" -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" 2>/dev/null; then
                PY_BIN="$cand"
                break
            fi
        done
        if [ -z "$PY_BIN" ]; then
            echo "Python 3.10+ was not found. Install it from python.org or via 'brew install python'."
            exit 1
        fi
        "$PY_BIN" -m venv .venv
        .venv/bin/python -m pip install -r requirements.txt
    fi
fi

echo "Starting NodeHop..."
exec .venv/bin/python main.py "$@"

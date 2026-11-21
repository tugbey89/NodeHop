#!/usr/bin/env bash
# NodeHop Local Test SFTP Server Launcher for macOS
set -e
ROOT="$( cd "$( dirname "${BASH_SOURCE[0]}" )/../.." >/dev/null 2>&1 && pwd )"
cd "$ROOT"

if [ -x ".venv/bin/python" ]; then
    exec .venv/bin/python test_server.py 2222
fi
exec python3 test_server.py 2222

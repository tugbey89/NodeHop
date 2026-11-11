#!/usr/bin/env bash
# Filecan Yerel Test Sunucusu Başlatıcı
DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
cd "$DIR"

if [ -d ".venv" ]; then
    source .venv/bin/activate
fi

exec python3 test_server.py 2222

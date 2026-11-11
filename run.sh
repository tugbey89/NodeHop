#!/usr/bin/env bash
# Filecan Başlatıcı Script
set -e

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
cd "$DIR"

# Sanal ortam kontrolü
if [ ! -d ".venv" ]; then
    echo "📦 Sanal ortam (.venv) oluşturuluyor..."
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

# Filecan'ı başlat
echo "🚀 Filecan başlatılıyor..."
exec python3 main.py "$@"

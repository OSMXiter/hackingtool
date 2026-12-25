#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

if ! python3 -m nuitka --version >/dev/null 2>&1; then
    echo "Nuitka is not installed for this Python."
    echo "Run: python3 -m pip install --user --break-system-packages -U nuitka"
    exit 1
fi

mkdir -p dist

python3 -m nuitka \
    --standalone \
    --onefile \
    --enable-plugin=anti-bloat \
    --include-package=rich \
    --include-package=tools \
    --include-package-data=rich \
    --nofollow-import-to=tkinter \
    --nofollow-import-to=matplotlib \
    --output-dir=dist \
    --output-filename=hackingtool-linux \
    hackingtool.py

echo "Built dist/hackingtool-linux"

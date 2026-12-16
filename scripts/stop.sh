#!/usr/bin/env bash
# Frena el desk FEBO.
set -euo pipefail
cd "$(dirname "$0")/.."
if [ -f .desk/desk.pid ] && kill "$(cat .desk/desk.pid)" 2>/dev/null; then
  rm -f .desk/desk.pid; echo "Desk frenado."
else
  echo "El desk no estaba corriendo."
fi

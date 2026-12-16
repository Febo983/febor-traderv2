#!/usr/bin/env bash
# Frena el desk FEBO (y el caffeinate que lo envuelve en la Mac).
set -euo pipefail
cd "$(dirname "$0")/.."
stopped=0
if [ -f .desk/desk.pid ]; then
  pid="$(cat .desk/desk.pid)"
  pkill -P "$pid" 2>/dev/null && stopped=1 || true   # el python hijo de caffeinate
  kill "$pid" 2>/dev/null && stopped=1 || true
  rm -f .desk/desk.pid
fi
if [ "$stopped" = 1 ]; then echo "Desk frenado."; else echo "El desk no estaba corriendo."; fi

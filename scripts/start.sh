#!/usr/bin/env bash
# Arranca el desk FEBO en segundo plano. Log en .desk/desk.log
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p .desk
if [ -f .desk/desk.pid ] && kill -0 "$(cat .desk/desk.pid)" 2>/dev/null; then
  echo "El desk ya está corriendo (pid $(cat .desk/desk.pid))"; exit 0
fi
nohup python3 -m febo run >> .desk/desk.log 2>&1 &
echo $! > .desk/desk.pid
echo "DESK FEBO INICIADO (pid $!). Log: .desk/desk.log"

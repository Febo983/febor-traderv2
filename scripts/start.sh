#!/usr/bin/env bash
# Arranca el desk FEBO en segundo plano. Log en .desk/desk.log
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p .desk
if [ -f .desk/desk.pid ] && kill -0 "$(cat .desk/desk.pid)" 2>/dev/null; then
  echo "El desk ya está corriendo (pid $(cat .desk/desk.pid))"; exit 0
fi
# En la Mac, caffeinate evita que se duerma mientras el bot corre (con la tapa cerrada igual se duerme).
if command -v caffeinate >/dev/null 2>&1; then
  nohup caffeinate -i python3 -m febo run >> .desk/desk.log 2>&1 &
else
  nohup python3 -m febo run >> .desk/desk.log 2>&1 &
fi
echo $! > .desk/desk.pid
echo "DESK FEBO INICIADO (pid $!). Log: .desk/desk.log"

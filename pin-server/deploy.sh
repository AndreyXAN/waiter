#!/usr/bin/env bash
# Обновление уже установленного сервера Пина. Запускает автодеплой Кати (deploy_pin в waiter-deploy) из свежего
# репозитория при каждом новом коммите — поэтому вся логика обновления Пина живёт здесь, в папке Пина,
# и для её изменения не нужно трогать скрипт автодеплоя. Последняя строка вывода — итог для deploy-status.txt.
# Перезапускает только pin-server; Катю и кабинеты не трогает. Если новая версия не поднялась — откат.
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
SHORT="${SHORT:-?}"
BACKUPS="${BACKUPS:-/var/lib/waiter-deploy/backups}"
APP=/opt/pin
ENVF=/etc/pin/env
UNIT=/etc/systemd/system/pin-server.service
PORT=8810

healthy() {
  local i
  for i in $(seq 1 15); do
    sleep 1
    [ "$(curl -s -o /dev/null -w '%{http_code}' -m 3 "http://127.0.0.1:$PORT/health")" = "200" ] && return 0
  done
  return 1
}

changed=0
# настройки службы (папка для базы /var/lib/pin и т.п.)
if ! cmp -s "$HERE/pin-server.service" "$UNIT"; then
  cp -a "$UNIT" "$BACKUPS/pin-server.service.prev" 2>/dev/null || true
  install -m 644 "$HERE/pin-server.service" "$UNIT"
  systemctl daemon-reload
  changed=1
fi
# порт (первая установка 05.12.2026 взяла занятый 8780)
if grep -qx 'PIN_PORT=8780' "$ENVF" 2>/dev/null; then sed -i "s/^PIN_PORT=8780\$/PIN_PORT=$PORT/" "$ENVF"; changed=1; fi
# сам сервер
if ! cmp -s "$HERE/pin_server.py" "$APP/pin_server.py"; then
  if ! python3 -m py_compile "$HERE/pin_server.py"; then
    echo "CHECK_FAILED $SHORT: новая версия не компилируется, работает прежняя"; exit 0
  fi
  cp -a "$APP/pin_server.py" "$BACKUPS/pin_server.py.prev"
  install -m 644 "$HERE/pin_server.py" "$APP/pin_server.py"
  changed=1
fi
[ "$changed" = 1 ] || { echo ""; exit 0; }

systemctl restart pin-server
if healthy; then
  echo "OK $SHORT"
  exit 0
fi
# откат
[ -f "$BACKUPS/pin_server.py.prev" ] && install -m 644 "$BACKUPS/pin_server.py.prev" "$APP/pin_server.py"
[ -f "$BACKUPS/pin-server.service.prev" ] && install -m 644 "$BACKUPS/pin-server.service.prev" "$UNIT" && systemctl daemon-reload
systemctl restart pin-server
echo "ROLLED_BACK $SHORT: новая версия не запустилась, вернул прежнюю ($(journalctl -u pin-server -n 2 --no-pager -o cat | tr '\n' ' ' | head -c 150))"

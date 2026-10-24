#!/usr/bin/env bash
# Показывает адреса и пароли сервера помощника. Запуск:  sudo bash deploy/show-links.sh
set -euo pipefail
ENVF=/etc/waiter/env
if [ "$(id -u)" -ne 0 ]; then echo "Запустите через sudo:  sudo bash deploy/show-links.sh"; exit 1; fi
if [ ! -f "$ENVF" ]; then echo "Сервер ещё не установлен: sudo bash deploy/setup.sh"; exit 1; fi
get() { grep -E "^$1=" "$ENVF" | head -n1 | cut -d= -f2-; }
URL="$(get PUBLIC_URL)"; DEV="$(get DEVICE_TOKEN)"; WAI="$(get WAITER_TOKEN)"
HOSTNAME_ONLY="${URL#https://}"

cat <<EOF

====================================================================
 Сервер помощника работает:  $URL
====================================================================

 Приложение официанта (откройте ОДИН раз на телефоне официанта, пароль запомнится):
   $URL/waiter?key=$WAI

 Тестовая страница стола (микрофон работает, https уже есть):
   $URL/?key=$DEV

 Настройки для скетча ESP32 (esp32_client.ino):
   SERVER_HOST  = "$HOSTNAME_ONLY"
   SERVER_PORT  = 443
   USE_SSL      = true
   DEVICE_TOKEN = "$DEV"

 Пароль официанта: $WAI
 Пароль устройств: $DEV
 Не публикуйте эти ссылки: по ним открывается доступ к серверу.

 Полезные команды:
   sudo journalctl -u waiter -f          журнал сервера в реальном времени (выход: Ctrl+C)
   sudo systemctl restart waiter         перезапустить сервер
   sudo nano /etc/waiter/env             изменить ключ, пароли, настройки (потом перезапустить)
   sudo bash deploy/show-links.sh        показать этот текст ещё раз
====================================================================
EOF

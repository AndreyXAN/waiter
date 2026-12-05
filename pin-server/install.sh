#!/usr/bin/env bash
# Установка сервера Пина рядом с сервером Кати. Запускает сам автодеплой (waiter-deploy, deploy_pin) один раз,
# когда в репозитории есть pin-server/, а службы pin-server ещё нет. Вручную: sudo bash pin-server/install.sh
# deploy/setup.sh Кати переписывает Caddyfile целиком — после его ручного запуска снова запустить этот скрипт.
# Что делает:
#   - кладёт pin_server.py в /opt/pin, служба pin-server (порт 8780, только для этой машины);
#   - ключ Yandex AI берёт из /etc/waiter/env (Кати), свой пароль для телефона — /etc/pin/env (создаёт один раз);
#   - в Caddy добавляет ОТДЕЛЬНЫЙ адрес https://pin.<ip>.sslip.io — настройки Кати не меняются,
#     сам сервер Кати не перезапускается (Caddy только перечитывает настройки).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
APP=/opt/pin
ENVF=/etc/pin/env
UNIT=/etc/systemd/system/pin-server.service

[ "$(id -u)" = 0 ] || { echo "Запустите через sudo"; exit 1; }
[ -f /etc/waiter/env ] || { echo "Нет /etc/waiter/env (сервер Кати) — ключ Yandex брать неоткуда"; exit 1; }

id pin >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin pin
install -d -m 755 "$APP"
install -m 644 "$HERE/pin_server.py" "$APP/pin_server.py"
python3 -m py_compile "$APP/pin_server.py"

install -d -m 750 /etc/pin
if [ ! -f "$ENVF" ]; then
  {
    echo "# Сервер Пина. После правки: sudo systemctl restart pin-server"
    echo "PIN_TOKEN=$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
    echo "PIN_MODEL=aliceai-llm"
    echo "PIN_PORT=8780"
  } > "$ENVF"
  echo "Создан пароль для телефона в $ENVF"
fi
chmod 600 "$ENVF"; chown root:root "$ENVF"

cat > "$UNIT" <<EOF
[Unit]
Description=Pin server (razbor teksta s chasov)
After=network-online.target
Wants=network-online.target

[Service]
User=pin
Group=pin
EnvironmentFile=/etc/waiter/env
EnvironmentFile=$ENVF
Environment=PYTHONUNBUFFERED=1
ExecStart=/usr/bin/python3 $APP/pin_server.py
Restart=always
RestartSec=3
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable pin-server >/dev/null 2>&1
systemctl restart pin-server

# отдельный адрес в Caddy (добавляется в конец, один раз)
IP=$(curl -s -4 --max-time 5 https://api.ipify.org || hostname -I | awk '{print $1}')
HOST="pin.${IP//./-}.sslip.io"
if ! grep -q "^$HOST" /etc/caddy/Caddyfile; then
  cp /etc/caddy/Caddyfile "/etc/caddy/Caddyfile.bak.$(date +%Y%m%d-%H%M%S)"
  cat >> /etc/caddy/Caddyfile <<EOF

# Пин (сервер разбора текста с часов) — отдельный адрес, см. ~/pin-server/install.sh
$HOST {
    encode gzip
    reverse_proxy 127.0.0.1:8780
}
EOF
  if caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null 2>&1; then
    systemctl reload caddy
  else
    echo "Caddy не принял настройки — возвращаю прежние"; cp "$(ls -t /etc/caddy/Caddyfile.bak.* | head -1)" /etc/caddy/Caddyfile; exit 1
  fi
fi

sleep 2
systemctl is-active --quiet pin-server && echo "pin-server работает" || { journalctl -u pin-server -n 20 --no-pager; exit 1; }
curl -s "http://127.0.0.1:8780/health"; echo
echo "Адрес для телефона: https://$HOST"
echo "Пароль для телефона лежит в $ENVF (строка PIN_TOKEN)."

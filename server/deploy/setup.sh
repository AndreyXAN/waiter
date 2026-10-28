#!/usr/bin/env bash
# Установка и обновление сервера «Помощник официанта» на Ubuntu 22.04 / 24.04 (например, в Yandex Cloud).
#
# Запуск из папки server на облачном сервере:
#     sudo bash deploy/setup.sh
#
# Первый запуск: ставит программы, спрашивает ключ Яндекса, создаёт пароли, включает https и автозапуск.
# Повторный запуск (после того как вы скопировали новые файлы): обновляет программу, ключ и пароли не трогает.
#
# Необязательно: свой домен вместо бесплатного адреса sslip.io
#     sudo DOMAIN=bot.moe-kafe.ru bash deploy/setup.sh
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "Запустите через sudo:  sudo bash deploy/setup.sh"
  exit 1
fi

SRC="$(cd "$(dirname "$0")/.." && pwd)"
APP=/opt/waiter
DATA=/var/lib/waiter
ENVDIR=/etc/waiter
ENVF=$ENVDIR/env
UNIT=/etc/systemd/system/waiter.service

say() { printf '\n\033[1;32m== %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m%s\033[0m\n' "$*"; }

for f in server.py menu_logic.py llm.py phone_test.html waiter.html; do
  if [ ! -f "$SRC/$f" ]; then
    echo "Не найден файл $SRC/$f. Запускайте скрипт из папки server:  cd ~/server && sudo bash deploy/setup.sh"
    exit 1
  fi
done

# ---------------------------------------------------------------- 1. программы
say "1/7 Устанавливаю программы (это несколько минут при первом запуске)"
export DEBIAN_FRONTEND=noninteractive
apt-get update -y -q
apt-get install -y -q python3 python3-venv python3-pip curl ca-certificates gnupg

if ! command -v caddy >/dev/null 2>&1; then
  if ! apt-get install -y -q caddy; then
    warn "Caddy нет в стандартных пакетах, подключаю официальный репозиторий Caddy"
    apt-get install -y -q debian-keyring debian-archive-keyring apt-transport-https
    curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
    curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' > /etc/apt/sources.list.d/caddy-stable.list
    apt-get update -y -q
    apt-get install -y -q caddy
  fi
fi

# ---------------------------------------------------------------- 2. пользователь и файлы
say "2/7 Копирую программу в $APP"
# служебная учётная запись без входа и без прав администратора (не путать с логином, под которым вы заходите по SSH)
SVC=pomoshnik
id "$SVC" >/dev/null 2>&1 || useradd --system --home-dir "$DATA" --shell /usr/sbin/nologin "$SVC"
mkdir -p "$APP" "$DATA" "$ENVDIR"
for f in server.py menu_logic.py llm.py check_logic.py test_client.py make_stories.py import_menu.py phone_test.html waiter.html; do
  [ -f "$SRC/$f" ] && install -m 644 "$SRC/$f" "$APP/$f"
done
# меню: все xlsx из папки (чтобы можно было положить своё меню рядом); учебное меню для проверок — в tests/
cp -f "$SRC"/*.xlsx "$APP"/ 2>/dev/null || true
install -d -m 755 "$APP/tests"
cp -f "$SRC"/tests/*.xlsx "$APP/tests/" 2>/dev/null || true
rm -f "$APP/menu_test.xlsx"     # старое учебное меню больше не рабочее
chown -R root:root "$APP"
chown -R "$SVC":"$SVC" "$DATA"
chmod 755 "$DATA"

# ---------------------------------------------------------------- 3. Python
say "3/7 Готовлю Python и библиотеки"
if [ ! -x "$APP/venv/bin/python" ]; then
  python3 -m venv "$APP/venv"
fi
"$APP/venv/bin/pip" install -q --upgrade pip
"$APP/venv/bin/pip" install -q --upgrade yandexcloud websockets openpyxl

# ---------------------------------------------------------------- 4. адрес сервера
say "4/7 Определяю адрес сервера"
DOMAIN="${DOMAIN:-}"
if [ -z "$DOMAIN" ] && [ -f "$ENVF" ]; then
  DOMAIN="$(grep -E '^PUBLIC_URL=' "$ENVF" | sed -E 's#^PUBLIC_URL=https?://##; s#/.*$##' || true)"
fi
if [ -z "$DOMAIN" ]; then
  IP="$(curl -s -m 3 -H 'Metadata-Flavor: Google' \
        http://169.254.169.254/computeMetadata/v1/instance/network-interfaces/0/access-configs/0/external-ip || true)"
  if ! [[ "$IP" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    IP="$(curl -s -m 5 https://ifconfig.me || true)"
  fi
  if ! [[ "$IP" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    echo "Не удалось узнать публичный IP-адрес сервера. Запустите так:  sudo DOMAIN=1-2-3-4.sslip.io bash deploy/setup.sh"
    echo "(вместо 1-2-3-4 подставьте IP-адрес машины из консоли Яндекса, точки замените на дефисы)"
    exit 1
  fi
  DOMAIN="${IP//./-}.sslip.io"
fi
echo "Адрес сервера: https://$DOMAIN"

# ---------------------------------------------------------------- 5. ключ и пароли
say "5/7 Ключ Яндекса и пароли"
newtoken() { python3 -c 'import secrets; print(secrets.token_urlsafe(12))'; }
if [ ! -f "$ENVF" ]; then
  echo "Вставьте секрет API-ключа Яндекса (тот же, что вы задавали в YC_API_KEY)."
  echo "Символы при вставке не видны, это нормально. Вставка: правая кнопка мыши. Затем Enter."
  YCKEY=""
  while [ -z "$YCKEY" ]; do
    read -rsp "Ключ: " YCKEY; echo
  done
  read -rp "Идентификатор каталога для языковой модели (b1g...; Enter, чтобы не включать модель): " FOLDER
  DEV="$(newtoken)"; WAI="$(newtoken)"
  umask 077
  {
    echo "# Настройки сервера помощника. После правки:  sudo systemctl restart waiter"
    echo "YC_API_KEY=$YCKEY"
    echo "DEVICE_TOKEN=$DEV"
    echo "WAITER_TOKEN=$WAI"
    echo "HOST=127.0.0.1"
    echo "PORT=8765"
    echo "MENU_FILE=$APP/menu.xlsx"
    echo "SESSIONS_FILE=$DATA/table_sessions.json"
    echo "PUBLIC_URL=https://$DOMAIN"
    if [ -n "$FOLDER" ]; then
      echo "LLM=1"
      echo "YC_FOLDER_ID=$FOLDER"
    else
      echo "LLM=0"
    fi
  } > "$ENVF"
  unset YCKEY
  echo "Настройки сохранены в $ENVF (читать может только администратор)."
else
  echo "Настройки уже есть ($ENVF): ключ и пароли не меняю."
  if grep -q "^MENU_FILE=$APP/menu_test.xlsx" "$ENVF"; then
    sed -i "s#^MENU_FILE=$APP/menu_test.xlsx#MENU_FILE=$APP/menu.xlsx#" "$ENVF"
    echo "Меню: вместо учебного menu_test.xlsx теперь меню ресторана menu.xlsx."
  fi
  if grep -qE '^PUBLIC_URL=' "$ENVF"; then
    sed -i -E "s#^PUBLIC_URL=.*#PUBLIC_URL=https://$DOMAIN#" "$ENVF"
  else
    echo "PUBLIC_URL=https://$DOMAIN" >> "$ENVF"
  fi
fi
chmod 600 "$ENVF"
chown root:root "$ENVF"

# ---------------------------------------------------------------- 6. автозапуск
say "6/7 Включаю автозапуск сервера"
cat > "$UNIT" <<EOF
[Unit]
Description=Pomoshnik oficianta (server)
After=network-online.target
Wants=network-online.target

[Service]
User=$SVC
Group=$SVC
WorkingDirectory=$DATA
EnvironmentFile=$ENVF
Environment=PYTHONUNBUFFERED=1
ExecStart=$APP/venv/bin/python $APP/server.py
Restart=always
RestartSec=3
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
ReadWritePaths=$DATA

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable waiter >/dev/null 2>&1
systemctl restart waiter

# ---------------------------------------------------------------- 7. https
say "7/7 Включаю https (бесплатный сертификат Let's Encrypt)"
if [ -f /etc/caddy/Caddyfile ] && ! grep -q "Помощник официанта" /etc/caddy/Caddyfile; then
  cp /etc/caddy/Caddyfile /etc/caddy/Caddyfile.bak
fi
cat > /etc/caddy/Caddyfile <<EOF
# Помощник официанта: https и проброс к серверу на этой машине
$DOMAIN {
    encode gzip
    # итог последнего автообновления (без секретов), см. deploy/autodeploy
    handle /deploy-status.txt {
        root * /var/lib/waiter-deploy/public
        file_server
    }
    # кабинет ресторанов (служба waiter-cabinet, см. cabinet/deploy/install.sh)
    handle /cabinet* {
        reverse_proxy 127.0.0.1:8770
    }
    handle {
        reverse_proxy 127.0.0.1:8765
    }
}
EOF
mkdir -p /var/lib/waiter-deploy/public
if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "Status: active"; then
  ufw allow 80/tcp >/dev/null; ufw allow 443/tcp >/dev/null
fi
systemctl enable caddy >/dev/null 2>&1
systemctl restart caddy

# ---------------------------------------------------------------- проверка
sleep 3
if ! systemctl is-active --quiet waiter; then
  warn "Сервер не запустился. Последние строки журнала:"
  journalctl -u waiter -n 30 --no-pager
  exit 1
fi
echo "Жду сертификат https (до 90 секунд)..."
CODE=""
for _ in $(seq 1 30); do
  CODE="$(curl -s -o /dev/null -w '%{http_code}' -m 5 "https://$DOMAIN/" || true)"
  [ "$CODE" = "200" ] && break
  sleep 3
done
if [ "$CODE" != "200" ]; then
  warn "Сервер работает, но https пока не отвечает (код: ${CODE:-нет ответа})."
  warn "Чаще всего закрыты порты 80 и 443 в группе безопасности Yandex Cloud. Журнал Caddy:"
  journalctl -u caddy -n 20 --no-pager || true
fi

bash "$SRC/deploy/show-links.sh"

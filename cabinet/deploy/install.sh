#!/usr/bin/env bash
# Включает кабинет ресторанов на сервере Кати. Запускается ОДИН раз (после того как изменения попали в main):
#
#     sudo bash /var/lib/waiter-deploy/repo/cabinet/deploy/install.sh ВАША_ПОЧТА
#
# Что делает: копирует кабинет в /opt/waiter/cabinet, заводит службу waiter-cabinet (порт 8770, только для этой
# машины), добавляет в Caddy адрес https://сервер/cabinet/ и печатает ссылку-приглашение администратора сервиса
# для указанной почты. Катю не перезапускает. Дальше кабинет обновляется сам вместе с автообновлением.
# Повторный запуск безопасен: база не трогается, просто печатается новая ссылка-приглашение.
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "Запустите через sudo:  sudo bash install.sh ВАША_ПОЧТА"; exit 1
fi
EMAIL="${1:-}"
if ! [[ "$EMAIL" =~ ^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$ ]]; then
  echo "Укажите свою почту (ею вы будете входить в кабинет):  sudo bash install.sh you@example.com"; exit 1
fi
APP=/opt/waiter
CAB=$APP/cabinet
DATA=/var/lib/waiter/cabinet
ENVF=/etc/waiter/cabinet.env
UNIT=/etc/systemd/system/waiter-cabinet.service
SVC=pomoshnik
SRC="$(cd "$(dirname "$0")/.." && pwd)"
if [ ! -x $APP/venv/bin/python ] || [ ! -f /etc/waiter/env ]; then
  echo "Сначала должен быть установлен сервер Кати (server/deploy/setup.sh)."; exit 1
fi
say() { printf '\n\033[1;32m== %s\033[0m\n' "$*"; }

say "1/5 Проверка кабинета"
( cd "$SRC" && WAITER_SERVER_DIR=$APP $APP/venv/bin/python check_cabinet.py | tail -n 1 )

say "2/5 Файлы"
install -d -m 755 "$CAB"
for f in cabinet.py store.py menu_check.py finance.py check_cabinet.py cabinet.html menu_template.xlsx; do install -m 644 "$SRC/$f" "$CAB/$f"; done
install -d -m 750 -o "$SVC" -g "$SVC" "$DATA"

say "3/5 Настройки и служба waiter-cabinet"
PUBLIC_URL="$(grep -E '^PUBLIC_URL=' /etc/waiter/env | head -n 1 | cut -d= -f2-)"
cat > "$ENVF" <<CONF
# Кабинет ресторанов. Секретов здесь нет. После правки:  sudo systemctl restart waiter-cabinet
CABINET_HOST=127.0.0.1
CABINET_PORT=8770
CABINET_DATA=$DATA
WAITER_SERVER_DIR=$APP
PUBLIC_URL=$PUBLIC_URL
CONF
chmod 644 "$ENVF"
cat > "$UNIT" <<UNITF
[Unit]
Description=Pomoshnik oficianta (kabinet restoranov)
After=network-online.target
Wants=network-online.target

[Service]
User=$SVC
Group=$SVC
WorkingDirectory=$CAB
EnvironmentFile=$ENVF
EnvironmentFile=-/etc/waiter/iiko.env
Environment=PYTHONUNBUFFERED=1
ExecStart=$APP/venv/bin/python $CAB/cabinet.py
Restart=always
RestartSec=3
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
ReadWritePaths=$DATA

[Install]
WantedBy=multi-user.target
UNITF
systemctl daemon-reload
systemctl enable waiter-cabinet >/dev/null 2>&1
systemctl restart waiter-cabinet
for _ in $(seq 1 10); do
  sleep 1
  [ "$(curl -s -o /dev/null -w '%{http_code}' -m 3 http://127.0.0.1:8770/cabinet/health)" = "200" ] && break
done
systemctl is-active --quiet waiter-cabinet || { journalctl -u waiter-cabinet -n 30 --no-pager; exit 1; }

say "4/5 Адрес /cabinet/ в Caddy"
CF=/etc/caddy/Caddyfile
if grep -q "/cabinet\*" "$CF"; then
  echo "Уже есть."
else
  BK="$CF.bak.$(date +%Y%m%d-%H%M%S)"
  cp "$CF" "$BK"
  # вставляем перед общим «handle {», который ведёт к Кате
  awk 'BEGIN{done=0} /^[[:space:]]*handle[[:space:]]*\{[[:space:]]*$/ && !done {
         print "    # кабинет ресторанов (служба waiter-cabinet)"
         print "    handle /cabinet* {"
         print "        reverse_proxy 127.0.0.1:8770"
         print "    }"
         done=1 }
       {print}' "$BK" > "$CF"
  if ! grep -q "/cabinet\*" "$CF" || ! caddy validate --config "$CF" --adapter caddyfile >/dev/null 2>&1; then
    cp "$BK" "$CF"
    echo "Не получилось добавить адрес в $CF автоматически (файл вернул как был)."
    echo "Добавьте вручную внутрь блока сайта, перед «handle {»:"
    echo "    handle /cabinet* {"
    echo "        reverse_proxy 127.0.0.1:8770"
    echo "    }"
    exit 1
  fi
  systemctl reload caddy
fi

say "5/5 Приглашение администратора сервиса"
cd "$CAB"
sudo -u "$SVC" env CABINET_DATA="$DATA" PUBLIC_URL="$PUBLIC_URL" WAITER_SERVER_DIR="$APP" \
  $APP/venv/bin/python cabinet.py invite-super "$EMAIL"
echo
echo "Откройте ссылку, задайте имя и пароль. Кабинет: ${PUBLIC_URL:-https://сервер}/cabinet/"

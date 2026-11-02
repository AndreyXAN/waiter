#!/usr/bin/env bash
# Включает кабинет управляющего (отчёты iiko) на сервере Кати. Запускается ОДИН раз, после того как изменения
# попали в main:
#
#     sudo bash /var/lib/waiter-deploy/repo/manager/deploy/install.sh ПОЧТА_УПРАВЛЯЮЩЕГО
#
# Что делает: копирует кабинет в /opt/waiter/manager, заводит службу waiter-manager (порт 8780, только для этой
# машины), добавляет в Caddy адрес https://сервер/manager/ и печатает ссылку-приглашение для указанной почты.
# Ни Катю, ни кабинет ресторанов не перезапускает. Дальше кабинет обновляется сам вместе с автообновлением.
# Ключи iiko — в /etc/waiter/iiko-server.env (root, 600), см. manager/reports.py.
# Повторный запуск безопасен: база не трогается, просто печатается новая ссылка-приглашение.
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "Запустите через sudo:  sudo bash install.sh ПОЧТА"; exit 1
fi
EMAIL="${1:-}"
if ! [[ "$EMAIL" =~ ^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$ ]]; then
  echo "Укажите почту управляющего (ею он будет входить):  sudo bash install.sh you@example.com"; exit 1
fi
APP=/opt/waiter
MGR=$APP/manager
DATA=/var/lib/waiter/manager
ENVF=/etc/waiter/manager.env
UNIT=/etc/systemd/system/waiter-manager.service
SVC=pomoshnik
SRC="$(cd "$(dirname "$0")/.." && pwd)"
if [ ! -x $APP/venv/bin/python ] || [ ! -f /etc/waiter/env ]; then
  echo "Сначала должен быть установлен сервер Кати (server/deploy/setup.sh)."; exit 1
fi
[ -f /etc/waiter/iiko-server.env ] || echo "Внимание: нет /etc/waiter/iiko-server.env — без него отчётов не будет."
say() { printf '\n\033[1;32m== %s\033[0m\n' "$*"; }

say "1/5 Проверка кабинета управляющего"
( cd "$SRC" && $APP/venv/bin/python check_manager.py | tail -n 1 )

say "2/5 Файлы"
install -d -m 755 "$MGR"
for f in manager.py reports.py check_manager.py manager.html; do install -m 644 "$SRC/$f" "$MGR/$f"; done
install -d -m 750 -o "$SVC" -g "$SVC" "$DATA"

say "3/5 Настройки и служба waiter-manager"
PUBLIC_URL="$(grep -E '^PUBLIC_URL=' /etc/waiter/env | head -n 1 | cut -d= -f2-)"
cat > "$ENVF" <<CONF
# Кабинет управляющего. Секретов здесь нет (ключи iiko — в iiko-server.env). После правки:
#   sudo systemctl restart waiter-manager
MANAGER_HOST=127.0.0.1
MANAGER_PORT=8780
MANAGER_DATA=$DATA
PUBLIC_URL=$PUBLIC_URL
CONF
chmod 644 "$ENVF"
cat > "$UNIT" <<UNITF
[Unit]
Description=Pomoshnik oficianta (kabinet upravlyayushchego)
After=network-online.target
Wants=network-online.target

[Service]
User=$SVC
Group=$SVC
WorkingDirectory=$MGR
EnvironmentFile=$ENVF
EnvironmentFile=-/etc/waiter/iiko-server.env
Environment=PYTHONUNBUFFERED=1
ExecStart=$APP/venv/bin/python $MGR/manager.py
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
systemctl enable waiter-manager >/dev/null 2>&1
systemctl restart waiter-manager
for _ in $(seq 1 10); do
  sleep 1
  [ "$(curl -s -o /dev/null -w '%{http_code}' -m 3 http://127.0.0.1:8780/manager/health)" = "200" ] && break
done
systemctl is-active --quiet waiter-manager || { journalctl -u waiter-manager -n 30 --no-pager; exit 1; }

say "4/5 Адрес /manager/ в Caddy"
CF=/etc/caddy/Caddyfile
if grep -q "/manager\*" "$CF"; then
  echo "Уже есть."
else
  BK="$CF.bak.$(date +%Y%m%d-%H%M%S)"
  cp "$CF" "$BK"
  # вставляем перед общим «handle {», который ведёт к Кате
  awk 'BEGIN{done=0} /^[[:space:]]*handle[[:space:]]*\{[[:space:]]*$/ && !done {
         print "    # кабинет управляющего (служба waiter-manager)"
         print "    handle /manager* {"
         print "        reverse_proxy 127.0.0.1:8780"
         print "    }"
         done=1 }
       {print}' "$BK" > "$CF"
  if ! grep -q "/manager\*" "$CF" || ! caddy validate --config "$CF" --adapter caddyfile >/dev/null 2>&1; then
    cp "$BK" "$CF"
    echo "Не получилось добавить адрес в $CF автоматически (файл вернул как был)."
    echo "Добавьте вручную внутрь блока сайта, перед «handle {»:"
    echo "    handle /manager* {"
    echo "        reverse_proxy 127.0.0.1:8780"
    echo "    }"
    exit 1
  fi
  systemctl reload caddy
fi

say "5/5 Приглашение управляющему"
cd "$MGR"
sudo -u "$SVC" env MANAGER_DATA="$DATA" PUBLIC_URL="$PUBLIC_URL" $APP/venv/bin/python manager.py invite "$EMAIL"
echo
echo "Откройте ссылку, задайте имя и пароль. Кабинет управляющего: ${PUBLIC_URL:-https://сервер}/manager/"

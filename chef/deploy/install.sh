#!/usr/bin/env bash
# Включает кабинет шефа (остатки склада кухни, вопросы голосом) на сервере Кати. Запускается ОДИН раз, после того
# как изменения попали в main:
#
#     sudo bash /var/lib/waiter-deploy/repo/chef/deploy/install.sh ПОЧТА_ШЕФА
#
# Что делает: копирует кабинет в /opt/waiter/chef, заводит службу waiter-chef (порт 8790, только для этой машины),
# добавляет в Caddy адрес https://сервер/chef/ и печатает ссылку-приглашение для указанной почты.
# Ни Катю, ни кабинеты не перезапускает. Дальше кабинет обновляется сам вместе с автообновлением.
# Ключи iiko — в /etc/waiter/iiko-server.env (тот же, что у кабинета управляющего, только чтение).
# Ключи ИИ и распознавания (Яндекс, GigaChat) копируются из /etc/waiter/env в /etc/waiter/chef-ai.env (root, 600):
# службе шефа не нужны остальные секреты Кати. Сменили ключ в /etc/waiter/env — запустите этот скрипт ещё раз.
# Повторный запуск безопасен: база не трогается, просто печатается новая ссылка-приглашение.
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "Запустите через sudo:  sudo bash install.sh ПОЧТА"; exit 1
fi
EMAIL="${1:-}"
if ! [[ "$EMAIL" =~ ^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$ ]]; then
  echo "Укажите почту шефа (ею он будет входить):  sudo bash install.sh chef@example.com"; exit 1
fi
APP=/opt/waiter
CHEF=$APP/chef
DATA=/var/lib/waiter/chef
ENVF=/etc/waiter/chef.env
AIENV=/etc/waiter/chef-ai.env
UNIT=/etc/systemd/system/waiter-chef.service
SVC=pomoshnik
SRC="$(cd "$(dirname "$0")/.." && pwd)"
if [ ! -x $APP/venv/bin/python ] || [ ! -f /etc/waiter/env ] || [ ! -f $APP/llm.py ]; then
  echo "Сначала должен быть установлен сервер Кати (server/deploy/setup.sh)."; exit 1
fi
[ -f /etc/waiter/iiko-server.env ] || echo "Внимание: нет /etc/waiter/iiko-server.env — без него остатков не будет."
say() { printf '\n\033[1;32m== %s\033[0m\n' "$*"; }

say "1/5 Проверка кабинета шефа"
( cd "$SRC" && $APP/venv/bin/python check_chef.py | tail -n 1 )

say "2/5 Файлы"
install -d -m 755 "$CHEF"
for f in chef.py stock.py brain.py speech.py invoice.py check_chef.py chef.html; do install -m 644 "$SRC/$f" "$CHEF/$f"; done
install -d -m 750 -o "$SVC" -g "$SVC" "$DATA"

say "3/5 Настройки и служба waiter-chef"
PUBLIC_URL="$(grep -E '^PUBLIC_URL=' /etc/waiter/env | head -n 1 | cut -d= -f2-)"
cat > "$ENVF" <<CONF
# Кабинет шефа. Секретов здесь нет (iiko — в iiko-server.env, ИИ — в chef-ai.env). После правки:
#   sudo systemctl restart waiter-chef
CHEF_HOST=127.0.0.1
CHEF_PORT=8790
CHEF_DATA=$DATA
PUBLIC_URL=$PUBLIC_URL
WAITER_SERVER_DIR=$APP
# модели по очереди: первая ответившая побеждает (тест 03.11.2026: GigaChat 3 Ultra 18/18, YandexGPT 5.1 Pro 16/18)
CHEF_MODELS=giga:GigaChat-3-Ultra,yandex:yandexgpt-5.1
CONF
chmod 644 "$ENVF"
( umask 077
  grep -E '^(YC_API_KEY|YC_FOLDER_ID|GIGACHAT_AUTH_KEY|GIGACHAT_SCOPE)=' /etc/waiter/env > "$AIENV.tmp" || true
  mv -f "$AIENV.tmp" "$AIENV" )
chmod 600 "$AIENV"
grep -q '^YC_API_KEY=' "$AIENV" || echo "Внимание: в /etc/waiter/env нет YC_API_KEY — голос и YandexGPT работать не будут."
cat > "$UNIT" <<UNITF
[Unit]
Description=Pomoshnik oficianta (kabinet shefa)
After=network-online.target
Wants=network-online.target

[Service]
User=$SVC
Group=$SVC
WorkingDirectory=$CHEF
EnvironmentFile=$ENVF
EnvironmentFile=-/etc/waiter/iiko-server.env
EnvironmentFile=-$AIENV
Environment=PYTHONUNBUFFERED=1
ExecStart=$APP/venv/bin/python $CHEF/chef.py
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
systemctl enable waiter-chef >/dev/null 2>&1
systemctl restart waiter-chef
for _ in $(seq 1 10); do
  sleep 1
  [ "$(curl -s -o /dev/null -w '%{http_code}' -m 3 http://127.0.0.1:8790/chef/health)" = "200" ] && break
done
systemctl is-active --quiet waiter-chef || { journalctl -u waiter-chef -n 30 --no-pager; exit 1; }

say "4/5 Адрес /chef/ в Caddy"
CF=/etc/caddy/Caddyfile
if grep -q "/chef\*" "$CF"; then
  echo "Уже есть."
else
  BK="$CF.bak.$(date +%Y%m%d-%H%M%S)"
  cp "$CF" "$BK"
  # вставляем перед общим «handle {», который ведёт к Кате
  awk 'BEGIN{done=0} /^[[:space:]]*handle[[:space:]]*\{[[:space:]]*$/ && !done {
         print "    # кабинет шефа (служба waiter-chef)"
         print "    handle /chef* {"
         print "        reverse_proxy 127.0.0.1:8790"
         print "    }"
         done=1 }
       {print}' "$BK" > "$CF"
  if ! grep -q "/chef\*" "$CF" || ! caddy validate --config "$CF" --adapter caddyfile >/dev/null 2>&1; then
    cp "$BK" "$CF"
    echo "Не получилось добавить адрес в $CF автоматически (файл вернул как был)."
    echo "Добавьте вручную внутрь блока сайта, перед «handle {»:"
    echo "    handle /chef* {"
    echo "        reverse_proxy 127.0.0.1:8790"
    echo "    }"
    exit 1
  fi
  systemctl reload caddy
fi

say "5/5 Приглашение шефу"
cd "$CHEF"
sudo -u "$SVC" env CHEF_DATA="$DATA" PUBLIC_URL="$PUBLIC_URL" $APP/venv/bin/python chef.py invite "$EMAIL"
echo
echo "Откройте ссылку на телефоне шефа, задайте имя и пароль. Кабинет шефа: ${PUBLIC_URL:-https://сервер}/chef/"
echo "На телефоне: меню браузера → «Добавить на главный экран» — кабинет откроется как приложение."

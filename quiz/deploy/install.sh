#!/usr/bin/env bash
# Включает игру-тренажёр для официантов на сервере Кати. Запускается ОДИН раз, после того как изменения
# попали в main:
#
#     sudo bash /var/lib/waiter-deploy/repo/quiz/deploy/install.sh
#
# Что делает: копирует игру в /opt/waiter/quiz, заводит службу waiter-quiz (порт 8800, только для этой машины),
# добавляет в Caddy адрес https://сервер/quiz/, показывает игру в кабинете управляющего (вкладка «Игра»)
# и ставит команду waiter-quiz для приглашений:
#     sudo waiter-quiz staff              сотрудники из iiko с номерами
#     sudo waiter-quiz invite 12 15 Анна  ссылки-приглашения (каждому — на его телефон)
#     sudo waiter-quiz players            кто играет;   sudo waiter-quiz remove Анна   убрать игрока
# Ни Катю, ни кабинеты не перезапускает (кабинет управляющего — только чтобы увидел базу игры).
# Дальше игра обновляется сама вместе с автообновлением.
# Ключи ИИ и речи (Яндекс, GigaChat) копируются из /etc/waiter/env в /etc/waiter/quiz-ai.env (root, 600):
# службе игры не нужны остальные секреты Кати. Сменили ключ в /etc/waiter/env — запустите этот скрипт ещё раз.
# Ключи iiko (только чтение списка сотрудников) копируются в /etc/waiter/quiz-iiko.env (root, 600).
# Приглашать можно и из кабинета управляющего (вкладка «Игра»): общий секрет — /etc/waiter/quiz-internal.env.
# Повторный запуск безопасен: база не трогается.
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "Запустите через sudo:  sudo bash install.sh"; exit 1
fi
APP=/opt/waiter
QUIZ=$APP/quiz
DATA=/var/lib/waiter/quiz
ENVF=/etc/waiter/quiz.env
AIENV=/etc/waiter/quiz-ai.env
IIKOENV=/etc/waiter/quiz-iiko.env
TOKENV=/etc/waiter/quiz-internal.env
UNIT=/etc/systemd/system/waiter-quiz.service
CMD=/usr/local/sbin/waiter-quiz
SVC=pomoshnik
SRC="$(cd "$(dirname "$0")/.." && pwd)"
if [ ! -x $APP/venv/bin/python ] || [ ! -f /etc/waiter/env ] || [ ! -f $APP/llm.py ] || [ ! -f $APP/menu_logic.py ]; then
  echo "Сначала должен быть установлен сервер Кати (server/deploy/setup.sh)."; exit 1
fi
say() { printf '\n\033[1;32m== %s\033[0m\n' "$*"; }

say "1/6 Проверка игры"
( cd "$SRC" && WAITER_SERVER_DIR="$SRC/../server" $APP/venv/bin/python check_quiz.py | tail -n 1 )

say "2/6 Файлы"
install -d -m 755 "$QUIZ"
for f in quiz.py game.py rating.py speech.py check_quiz.py quiz.html; do install -m 644 "$SRC/$f" "$QUIZ/$f"; done
install -d -m 750 -o "$SVC" -g "$SVC" "$DATA"

say "3/6 Настройки и служба waiter-quiz"
PUBLIC_URL="$(grep -E '^PUBLIC_URL=' /etc/waiter/env | head -n 1 | cut -d= -f2-)"
cat > "$ENVF" <<CONF
# Игра-тренажёр официантов. Секретов здесь нет (ИИ и речь — в quiz-ai.env). После правки:
#   sudo systemctl restart waiter-quiz
QUIZ_HOST=127.0.0.1
QUIZ_PORT=8800
QUIZ_DATA=$DATA
PUBLIC_URL=$PUBLIC_URL
WAITER_SERVER_DIR=$APP
CABINET_DIR=$APP/cabinet
CABINET_DB=/var/lib/waiter/cabinet/cabinet.db
MENU_FILE=$APP/menu.xlsx
# модели по очереди: первая ответившая побеждает (как у кабинета шефа, тест 03.11.2026)
QUIZ_MODELS=giga:GigaChat-3-Ultra,yandex:yandexgpt-5.1
# месяц рейтинга — по времени ресторана
TZ=Europe/Moscow
CONF
chmod 644 "$ENVF"
( umask 077
  grep -E '^(YC_API_KEY|YC_FOLDER_ID|GIGACHAT_AUTH_KEY|GIGACHAT_SCOPE|VOICE|VOICE_ROLE|TTS_SPEED)=' /etc/waiter/env > "$AIENV.tmp" || true
  mv -f "$AIENV.tmp" "$AIENV" )
chmod 600 "$AIENV"
# ключи iiko (только чтение списка сотрудников): из общего env Кати и iiko.env кабинета
( umask 077
  grep -hE '^IIKO_(API_LOGIN|APP_ID|CLIENT_SECRET)=' /etc/waiter/env /etc/waiter/iiko.env 2>/dev/null > "$IIKOENV.tmp" || true
  mv -f "$IIKOENV.tmp" "$IIKOENV" )
chmod 600 "$IIKOENV"
# общий секрет игры и кабинета управляющего (приглашения из кабинета); создаётся один раз
if ! grep -q '^QUIZ_INTERNAL_TOKEN=' "$TOKENV" 2>/dev/null; then
  ( umask 077; echo "QUIZ_INTERNAL_TOKEN=$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')" > "$TOKENV" )
fi
chmod 600 "$TOKENV"
grep -q '^YC_API_KEY=' "$AIENV" || echo "Внимание: в /etc/waiter/env нет YC_API_KEY — без него нет голоса (только текст)."
cat > "$UNIT" <<UNITF
[Unit]
Description=Pomoshnik oficianta (igra-trenazhyor)
After=network-online.target
Wants=network-online.target

[Service]
User=$SVC
Group=$SVC
WorkingDirectory=$QUIZ
EnvironmentFile=$ENVF
EnvironmentFile=-$AIENV
EnvironmentFile=-$IIKOENV
EnvironmentFile=-$TOKENV
Environment=PYTHONUNBUFFERED=1
ExecStart=$APP/venv/bin/python $QUIZ/quiz.py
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
systemctl enable waiter-quiz >/dev/null 2>&1
systemctl restart waiter-quiz
for _ in $(seq 1 10); do
  sleep 1
  [ "$(curl -s -o /dev/null -w '%{http_code}' -m 3 http://127.0.0.1:8800/quiz/health)" = "200" ] && break
done
systemctl is-active --quiet waiter-quiz || { journalctl -u waiter-quiz -n 30 --no-pager; exit 1; }

say "4/6 Адрес /quiz/ в Caddy"
CF=/etc/caddy/Caddyfile
if grep -q "/quiz\*" "$CF"; then
  echo "Уже есть."
else
  BK="$CF.bak.$(date +%Y%m%d-%H%M%S)"
  cp "$CF" "$BK"
  # вставляем перед общим «handle {», который ведёт к Кате
  awk 'BEGIN{done=0} /^[[:space:]]*handle[[:space:]]*\{[[:space:]]*$/ && !done {
         print "    # игра-тренажёр официантов (служба waiter-quiz)"
         print "    handle /quiz* {"
         print "        reverse_proxy 127.0.0.1:8800"
         print "    }"
         done=1 }
       {print}' "$BK" > "$CF"
  if ! grep -q "/quiz\*" "$CF" || ! caddy validate --config "$CF" --adapter caddyfile >/dev/null 2>&1; then
    cp "$BK" "$CF"
    echo "Не получилось добавить адрес в $CF автоматически (файл вернул как был)."
    echo "Добавьте вручную внутрь блока сайта, перед «handle {»:"
    echo "    handle /quiz* {"
    echo "        reverse_proxy 127.0.0.1:8800"
    echo "    }"
    exit 1
  fi
  systemctl reload caddy
fi

say "5/6 Вкладка «Игра» в кабинете управляющего"
if [ -f /etc/systemd/system/waiter-manager.service ]; then
  # отдельный файл настроек службы: его не перетирает повторная установка кабинета управляющего
  install -d -m 755 /etc/systemd/system/waiter-manager.service.d
  cat > /etc/systemd/system/waiter-manager.service.d/quiz.conf <<DROP
[Service]
Environment=QUIZ_DIR=$QUIZ
Environment=QUIZ_DB=$DATA/quiz.db
EnvironmentFile=-$TOKENV
DROP
  systemctl daemon-reload
  systemctl restart waiter-manager
  echo "Готово: кабинет управляющего читает базу игры (только чтение) и выдаёт приглашения."
else
  echo "Кабинет управляющего не установлен — пропускаю."
fi

say "6/6 Команда waiter-quiz (приглашения)"
cat > "$CMD" <<'WRAP'
#!/usr/bin/env bash
# Приглашения в игру-тренажёр: sudo waiter-quiz staff | invite НОМЕР|ИМЯ ... | players | remove ИМЯ
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo "Запустите через sudo:  sudo waiter-quiz $*"; exit 1; }
set -a
. /etc/waiter/quiz.env
. /etc/waiter/quiz-iiko.env
set +a
cd /opt/waiter/quiz
exec sudo -E -u pomoshnik /opt/waiter/venv/bin/python quiz.py "$@"
WRAP
chmod 755 "$CMD"
echo "Игра: ${PUBLIC_URL:-https://сервер}/quiz/"
echo "Дальше: sudo waiter-quiz staff  — список сотрудников iiko с номерами;"
echo "        sudo waiter-quiz invite 3 7 12  — ссылки-приглашения; каждую отправьте официанту на телефон."

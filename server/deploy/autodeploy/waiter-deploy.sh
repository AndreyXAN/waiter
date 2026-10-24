#!/usr/bin/env bash
# Автообновление сервера помощника из GitHub. Запускается таймером waiter-deploy.timer раз в минуту.
#
# Что делает:
#   1. Забирает ветку из GitHub (ключ только на чтение, лежит на этом сервере).
#   2. Если появилась новая версия: проверяет её (Python компилируется, check_logic.py проходит без ошибок).
#   3. Сохраняет копию текущей версии, ставит новую, перезапускает waiter.
#   4. Если сервер не поднялся за 30 секунд, возвращает прежнюю версию.
#      Прошивка для плат firmware/firmware.bin (если есть в репозитории) кладётся в /opt/waiter/firmware/.
#   5. Пишет итог в /var/lib/waiter-deploy/public/deploy-status.txt (виден по https, без секретов).
#
# Ручной запуск:  sudo /usr/local/sbin/waiter-deploy        (обновить, если есть новое)
#                 sudo /usr/local/sbin/waiter-deploy --force (поставить заново, даже если версия та же)
set -uo pipefail

CONF=/etc/waiter/autodeploy.conf
APP=/opt/waiter
STATE=/var/lib/waiter-deploy
REPO=$STATE/repo
PUB=$STATE/public
BACKUPS=$STATE/backups
KEY=/root/.ssh/waiter_deploy_key
KNOWN=$STATE/known_hosts
FILES="server.py menu_logic.py llm.py feedback.py check_logic.py test_client.py make_stories.py import_menu.py phone_test.html waiter.html"
FORCE=0; [ "${1:-}" = "--force" ] && FORCE=1

[ -f "$CONF" ] || { echo "Нет $CONF. Сначала: sudo bash deploy/autodeploy/install.sh"; exit 1; }
# shellcheck disable=SC1090
. "$CONF"
BRANCH="${BRANCH:-main}"

mkdir -p "$PUB" "$BACKUPS"
exec 9>"$STATE/lock"
flock -n 9 || exit 0          # предыдущий запуск ещё идёт

export GIT_SSH_COMMAND="ssh -i $KEY -o IdentitiesOnly=yes -o UserKnownHostsFile=$KNOWN -o StrictHostKeyChecking=yes -o BatchMode=yes"

status() {   # status ИТОГ КОММИТ "пояснение" [файл с подробностями]
  {
    echo "result: $1"
    echo "commit: $2"
    echo "time:   $(date -u +%Y-%m-%dT%H:%M:%SZ)"
    echo "note:   $3"
    if [ -n "${4:-}" ] && [ -f "$4" ]; then
      echo "----"
      # на всякий случай вырезаем всё похожее на пароли из адресов
      sed -E 's/(token|key)=[^&[:space:]"]*/\1=***/Ig' "$4" | tail -n 40
    fi
  } > "$PUB/deploy-status.txt.tmp"
  chmod 644 "$PUB/deploy-status.txt.tmp"
  mv -f "$PUB/deploy-status.txt.tmp" "$PUB/deploy-status.txt"
  logger -t waiter-deploy "$1 $2 $3"
  echo "$1 $2 $3"
}

if ! git -C "$REPO" fetch -q origin "$BRANCH" 2>"$STATE/fetch.err"; then
  # сеть могла мигнуть: статус не трогаем, просто попробуем через минуту
  logger -t waiter-deploy "fetch failed: $(head -c 300 "$STATE/fetch.err")"
  exit 1
fi
NEW="$(git -C "$REPO" rev-parse "origin/$BRANCH")"
CUR="$(cat "$STATE/deployed" 2>/dev/null || true)"
BAD="$(cat "$STATE/rejected" 2>/dev/null || true)"
if [ "$FORCE" = 0 ] && { [ "$NEW" = "$CUR" ] || [ "$NEW" = "$BAD" ]; }; then
  exit 0                       # ничего нового (или эта версия уже была отвергнута)
fi

git -C "$REPO" reset -q --hard "$NEW"
git -C "$REPO" clean -qfdx
SRC="$REPO/server"
SHORT="${NEW:0:7}"
MSG="$(git -C "$REPO" log -1 --format=%s "$NEW" | head -c 200)"

# ---------------------------------------------------------------- проверка до установки
CHECK=$(mktemp -d)
trap 'rm -rf "$CHECK"' EXIT
cp -a "$SRC"/. "$CHECK"/
OUT="$STATE/check.log"
if ! ( cd "$CHECK" && "$APP/venv/bin/python" -m py_compile ./*.py && timeout 120 "$APP/venv/bin/python" check_logic.py ) >"$OUT" 2>&1; then
  echo "$NEW" > "$STATE/rejected"
  status CHECK_FAILED "$SHORT" "новая версия не прошла проверку, на сервере осталась прежняя ($MSG)" "$OUT"
  exit 1
fi

# ---------------------------------------------------------------- копия текущей версии
BK="$BACKUPS/$(date +%Y%m%d-%H%M%S)"
mkdir -p "$BK"
for f in $FILES; do [ -f "$APP/$f" ] && cp -a "$APP/$f" "$BK/"; done
cp -a "$APP"/*.xlsx "$BK"/ 2>/dev/null || true
[ -f "$APP/requirements.txt" ] && cp -a "$APP/requirements.txt" "$BK/"
[ -f "$APP/firmware/firmware.bin" ] && cp -a "$APP/firmware/firmware.bin" "$BK/"
echo "${CUR:-unknown}" > "$BK/commit"
ls -1dt "$BACKUPS"/*/ 2>/dev/null | tail -n +11 | xargs -r rm -rf     # хранить 10 последних

# ---------------------------------------------------------------- установка
for f in $FILES; do [ -f "$SRC/$f" ] && install -m 644 "$SRC/$f" "$APP/$f"; done
cp -f "$SRC"/*.xlsx "$APP"/ 2>/dev/null || true
# прошивка для плат (сервер сам проверяет файл и не раздаёт негодный)
if [ -f "$REPO/firmware/firmware.bin" ]; then
  install -d -m 755 "$APP/firmware"
  install -m 644 "$REPO/firmware/firmware.bin" "$APP/firmware/firmware.bin"
fi
if [ -f "$SRC/requirements.txt" ] && ! cmp -s "$SRC/requirements.txt" "$APP/requirements.txt"; then
  "$APP/venv/bin/pip" install -q -r "$SRC/requirements.txt" >"$STATE/pip.log" 2>&1 || {
    status PIP_FAILED "$SHORT" "не удалось поставить библиотеки, возвращаю прежнюю версию" "$STATE/pip.log"
    for f in $FILES; do [ -f "$BK/$f" ] && install -m 644 "$BK/$f" "$APP/$f"; done
    echo "$NEW" > "$STATE/rejected"
    exit 1
  }
  install -m 644 "$SRC/requirements.txt" "$APP/requirements.txt"
fi

healthy() {
  # сервер жив 30 секунд подряд и отвечает на http://127.0.0.1:8765/
  local since
  since="$(date +%s)"
  sleep 3
  local restarts0
  restarts0="$(systemctl show waiter -p NRestarts --value)"
  for _ in $(seq 1 15); do
    sleep 2
    systemctl is-active --quiet waiter || return 1
    [ "$(systemctl show waiter -p NRestarts --value)" = "$restarts0" ] || return 1
  done
  [ "$(curl -s -o /dev/null -w '%{http_code}' -m 5 http://127.0.0.1:8765/)" = "200" ] || return 1
  return 0
}

START="$(date '+%Y-%m-%d %H:%M:%S')"
systemctl restart waiter
if healthy; then
  echo "$NEW" > "$STATE/deployed"
  rm -f "$STATE/rejected"
  # сам этот скрипт тоже обновляется из репозитория (только после удачной установки и если он без ошибок)
  NEWSELF="$REPO/server/deploy/autodeploy/waiter-deploy.sh"
  if [ -f "$NEWSELF" ] && ! cmp -s "$NEWSELF" /usr/local/sbin/waiter-deploy && bash -n "$NEWSELF"; then
    install -m 755 "$NEWSELF" /usr/local/sbin/waiter-deploy.new && mv -f /usr/local/sbin/waiter-deploy.new /usr/local/sbin/waiter-deploy
    logger -t waiter-deploy "скрипт автообновления обновлён из репозитория"
  fi
  status OK "$SHORT" "$MSG"
  exit 0
fi

# ---------------------------------------------------------------- откат
journalctl -u waiter --since "$START" --no-pager -o cat 2>/dev/null | awk '/Traceback/{buf=""} {buf=buf $0 "\n"} END{printf "%s", buf}' > "$STATE/crash.log"
for f in $FILES; do [ -f "$BK/$f" ] && install -m 644 "$BK/$f" "$APP/$f"; done
cp -f "$BK"/*.xlsx "$APP"/ 2>/dev/null || true
if [ -f "$BK/firmware.bin" ]; then install -m 644 "$BK/firmware.bin" "$APP/firmware/firmware.bin"; else rm -f "$APP/firmware/firmware.bin"; fi
systemctl restart waiter
echo "$NEW" > "$STATE/rejected"
if healthy; then
  status ROLLED_BACK "$SHORT" "новая версия не запустилась, вернул прежнюю ($MSG)" "$STATE/crash.log"
else
  status BROKEN "$SHORT" "новая версия не запустилась, и прежняя тоже не поднимается: нужна ручная проверка" "$STATE/crash.log"
fi
exit 1

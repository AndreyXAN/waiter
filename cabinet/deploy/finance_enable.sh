#!/usr/bin/env bash
# Открывает раздел «Финансы» в кабинете (/cabinet/) ОДНОМУ человеку. Запускается один раз, после того как изменения
# попали в main, и ещё раз, если нужно сменить почту владельца:
#
#     sudo bash /var/lib/waiter-deploy/repo/cabinet/deploy/finance_enable.sh ПОЧТА_ВЛАДЕЛЬЦА
#
# Что делает:
#   1. Проверяет, что эта почта есть в кабинете и у неё роль суперадминистратора; если нет — ничего не меняет.
#   2. Кладёт finance.py в /opt/waiter/cabinet и обновляет скрипт автообновления (он дальше ставит finance.py сам).
#   3. Пишет почту в /etc/waiter/finance.env (root, 600). Статьи на людей: добавьте туда же строку
#      FINANCE_PERSONAL_ACCOUNTS=Имя 1;Имя 2 (имена только на сервере, в репозиторий не кладём).
#   4. Дополнение службы waiter-cabinet: ключи iiko (только просмотр) и этот файл. Перезапускает только кабинет.
# Катю, кабинет управляющего и кабинет шефа не трогает. В iiko ничего не пишет. Запуск можно повторять.
#
# Закрыть раздел для всех:  sudo rm /etc/waiter/finance.env && sudo systemctl restart waiter-cabinet
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "Запустите через sudo:  sudo bash finance_enable.sh ПОЧТА"; exit 1
fi
EMAIL="$(printf '%s' "${1:-}" | tr '[:upper:]' '[:lower:]')"
if ! [[ "$EMAIL" =~ ^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$ ]]; then
  echo "Укажите почту владельца (ею вы входите в /cabinet/):  sudo bash finance_enable.sh you@example.com"; exit 1
fi
APP=/opt/waiter
CAB=$APP/cabinet
DB=/var/lib/waiter/cabinet/cabinet.db
ENVF=/etc/waiter/finance.env
DROP=/etc/systemd/system/waiter-cabinet.service.d
SRC="$(cd "$(dirname "$0")/.." && pwd)"
say() { printf '\n\033[1;32m== %s\033[0m\n' "$*"; }

say "1/4 Проверка учётной записи"
[ -f /etc/waiter/iiko-server.env ] || { echo "Нет /etc/waiter/iiko-server.env: финансам неоткуда брать данные."; exit 1; }
$APP/venv/bin/python - "$DB" "$EMAIL" <<'PY'
import sqlite3, sys
db, email = sys.argv[1], sys.argv[2]
con = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
me = con.execute("SELECT is_super FROM users WHERE lower(email) = ?", (email,)).fetchone()
if not me:
    sys.exit("Почты %s нет в кабинете. Сначала войдите в /cabinet/ или проверьте написание." % email)
if not me[0]:
    sys.exit("У %s нет роли суперадминистратора. Раздел откроется только суперадминистратору." % email)
others = [r[0] for r in con.execute("SELECT email FROM users WHERE is_super = 1 AND lower(email) != ?", (email,))]
print("Подходит: %s, суперадминистратор." % email)
print("Другие суперадминистраторы:", ", ".join(others) if others else "нет", "(финансы им закрыты)")
PY

say "2/4 Файлы"
( cd "$SRC" && WAITER_SERVER_DIR=$APP $APP/venv/bin/python check_cabinet.py | tail -n 1 )
for f in cabinet.py finance.py check_cabinet.py cabinet.html; do install -m 644 "$SRC/$f" "$CAB/$f"; done
install -m 755 "$SRC/../server/deploy/autodeploy/waiter-deploy.sh" /usr/local/sbin/waiter-deploy

say "3/4 Настройка"
PERSONAL=""
[ -f "$ENVF" ] && PERSONAL="$(grep -E '^FINANCE_PERSONAL_ACCOUNTS=' "$ENVF" || true)"
umask 077
{ echo "# Раздел «Финансы» виден только этому человеку. После правки: sudo systemctl restart waiter-cabinet"
  echo "FINANCE_OWNER_EMAIL=$EMAIL"
  [ -n "$PERSONAL" ] && echo "$PERSONAL"
} > "$ENVF"
chmod 600 "$ENVF"
install -d -m 755 "$DROP"
cat > "$DROP/finance.conf" <<CONF
# Раздел «Финансы»: ключи iiko (учётка только на просмотр) и почта единственного владельца раздела.
[Service]
EnvironmentFile=-/etc/waiter/iiko-server.env
EnvironmentFile=-$ENVF
CONF

say "4/4 Перезапуск кабинета"
systemctl daemon-reload
systemctl restart waiter-cabinet
for _ in $(seq 1 10); do
  sleep 1
  [ "$(curl -s -o /dev/null -w '%{http_code}' -m 3 http://127.0.0.1:8770/cabinet/health)" = "200" ] && break
done
systemctl is-active --quiet waiter-cabinet || { journalctl -u waiter-cabinet -n 30 --no-pager; exit 1; }
echo
echo "Готово. Войдите в /cabinet/ под $EMAIL: вверху появится кнопка «Финансы»."

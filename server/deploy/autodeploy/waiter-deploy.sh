#!/usr/bin/env bash
# Автообновление сервера помощника из GitHub. Запускается таймером waiter-deploy.timer раз в минуту.
#
# Что делает:
#   1. Забирает ветку из GitHub (ключ только на чтение, лежит на этом сервере).
#   2. Если появилась новая версия: проверяет её (Python компилируется, check_logic.py проходит без ошибок).
#   3. Сохраняет копию текущей версии, ставит новую, перезапускает waiter.
#   4. Если сервер не поднялся за 30 секунд, возвращает прежнюю версию.
#      Прошивка для плат firmware/firmware.bin (если есть в репозитории) кладётся в /opt/waiter/firmware/.
#      Если файлы Кати (и прошивка) не менялись, Катя не перезапускается: разговоры за столами не обрываются.
#   0. До всего этого — кабинет ресторанов (папка cabinet/, служба waiter-cabinet), если он установлен
#      (cabinet/deploy/install.sh): своя проверка check_cabinet.py, своя копия, перезапуск только кабинета, откат.
#      Так же — кабинет управляющего (manager/), кабинет шефа (chef/) и игра-тренажёр (quiz/), каждый своей службой.
#      Кабинет старшего бармена (служба waiter-bar, /bar/) — тот же код кабинета шефа с CHEF_ROLE=bar: ставится сам
#      (setup_bar), обновляется и откатывается вместе с кабинетом шефа.
#   Каждую минуту, ещё до проверки GitHub, — свои домены (embiant.ru, эмбиант.рф): см. sync_domains.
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
FILES="server.py staff_voice.py menu_logic.py dialog.py agent.py dish_stories.json service_standard.json wine_stories.py wine_stories.json llm.py feedback.py check_logic.py test_client.py make_stories.py import_menu.py phone_test.html waiter.html jsqr.js"
FORCE=0; [ "${1:-}" = "--force" ] && FORCE=1
IIKO_CHANGED=0                # обновился cabinet/iiko.py, которым пользуется и Катя
CAB_NOTE=""                   # итог обновления кабинета ресторанов (строка «cabinet:» в deploy-status.txt)
MGR_NOTE=""                   # итог обновления кабинета управляющего (строка «manager:»)
CHEF_NOTE=""                  # итог обновления кабинета шефа (строка «chef:»)
QUIZ_NOTE=""                  # итог обновления игры-тренажёра (строка «quiz:»)
PIN_NOTE=""                   # итог обновления сервера Пина — часы-диктофон (строка «pin:»)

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
    [ -n "$CAB_NOTE" ] && echo "cabinet: $CAB_NOTE"
    [ -n "$MGR_NOTE" ] && echo "manager: $MGR_NOTE"
    [ -n "$CHEF_NOTE" ] && echo "chef: $CHEF_NOTE"
    [ -n "$QUIZ_NOTE" ] && echo "quiz: $QUIZ_NOTE"
    [ -n "$PIN_NOTE" ] && echo "pin: $PIN_NOTE"
    [ -s "$DOM_NOTE_FILE" ] && echo "domains: $(cat "$DOM_NOTE_FILE")"
    [ -s "$BAR_NOTE_FILE" ] && echo "bar: $(cat "$BAR_NOTE_FILE")"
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

# ---------------------------------------------------------------- свои домены (решение Андрея 17.11.2026)
# embiant.ru — все кабинеты: добавляется к сайту Кати в Caddy рядом со старым адресом sslip.io (старый
# продолжает работать: на нём платы, установленные на телефоны приложения, ссылки в старых накладных iiko).
# Когда embiant.ru открывается по https с настоящим сертификатом, PUBLIC_URL (ссылки-приглашения, ссылки в
# примечаниях накладных iiko) переключается на него, и перезапускаются только кабинеты и игра; Катя возьмёт
# новый адрес при своём следующем обновлении. эмбиант.рф (рекламный сайт) и www-адреса ставятся каждый сам,
# как только его A-запись ведёт на этот сервер и нет чужой AAAA-записи. Работает каждую минуту, до проверки
# GitHub; когда всё уже сделано, только читает Caddyfile. Итог — строка «domains:» в deploy-status.txt.
MAIN_DOMAIN=embiant.ru
SITE_DOMAIN=xn--80abvoi4a1e.xn--p1ai          # эмбиант.рф
SITE_DIR=/var/www/embiant-site                 # страница рекламного сайта (папка site/ репозитория)
PORTAL_DIR=/var/www/embiant-portal             # главная embiant.ru с выбором кабинета (папка portal/)
DOM_NOTE_FILE=$STATE/domains-note
BAR_NOTE_FILE=$STATE/bar-note
CF=/etc/caddy/Caddyfile

dom_note() {   # запомнить итог и сразу поправить строку «domains:» в deploy-status.txt
  [ "$(cat "$DOM_NOTE_FILE" 2>/dev/null)" = "$1" ] && return 0
  echo "$1" > "$DOM_NOTE_FILE"
  logger -t waiter-deploy "domains: $1"
  local st="$PUB/deploy-status.txt"
  [ -f "$st" ] || return 0
  awk -v n="domains: $1" '/^domains: /{next} /^----$/ && !d {print n; d=1} {print} END{if(!d) print n}' "$st" > "$st.tmp" \
    && chmod 644 "$st.tmp" && mv -f "$st.tmp" "$st"
}

my_ips() {     # адреса этого сервера: из имени sslip.io в Caddyfile и с сетевых карт
  local h
  h="$(awk '/^[^#{[:space:]].*\{[[:space:]]*$/{sub(/[ ,{].*/, ""); print; exit}' "$CF")"
  [[ "$h" =~ ^([0-9]+)-([0-9]+)-([0-9]+)-([0-9]+)\.sslip\.io$ ]] && echo "${BASH_REMATCH[1]}.${BASH_REMATCH[2]}.${BASH_REMATCH[3]}.${BASH_REMATCH[4]}"
  hostname -I 2>/dev/null | tr ' ' '\n' | grep -v '^$'
}

dns_ready() {  # dns_ready ИМЯ → пусто, если имя ведёт сюда; иначе причина
  python3 - "$1" "$(my_ips | sort -u | tr '\n' ' ')" <<'PY'
import socket, sys
name, mine = sys.argv[1], set(sys.argv[2].split())
def addrs(fam):
    try:
        return sorted({a[4][0] for a in socket.getaddrinfo(name, 443, fam, socket.SOCK_STREAM)})
    except OSError:
        return []
v4, v6 = addrs(socket.AF_INET), addrs(socket.AF_INET6)
if not v4:
    print("нет A-записи")
elif not set(v4) <= mine:
    print("A-запись ведёт на %s, а не сюда" % ", ".join(v4))
elif [a for a in v6 if a not in mine and not a.startswith("::ffff:")]:
    print("удалите AAAA-запись %s (из-за неё не выдают сертификат)" % ", ".join(a for a in v6 if a not in mine))
PY
}

caddy_apply() {  # caddy_apply НОВЫЙ_ФАЙЛ → поставить, проверить, перезагрузить Caddy; при ошибке вернуть прежний
  local bk
  bk="$CF.bak.$(date +%Y%m%d-%H%M%S)"
  cp -a "$CF" "$bk"
  cat "$1" > "$CF"
  if caddy validate --config "$CF" --adapter caddyfile >"$STATE/caddy.log" 2>&1 && systemctl reload caddy >>"$STATE/caddy.log" 2>&1; then
    return 0
  fi
  cat "$bk" > "$CF"
  systemctl reload caddy >/dev/null 2>&1
  return 1
}

https_ok() {   # https_ok ИМЯ → сайт отвечает по https с настоящим сертификатом
  [ "$(curl -s -o /dev/null -w '%{http_code}' -m 10 --resolve "$1:443:127.0.0.1" "https://$1/deploy-status.txt")" = "200" ]
}

switch_public_url() {  # PUBLIC_URL → https://embiant.ru у Кати, кабинетов и игры
  local url="https://$MAIN_DOMAIN" f s changed=0
  for f in /etc/waiter/env /etc/waiter/cabinet.env /etc/waiter/manager.env /etc/waiter/chef.env /etc/waiter/bar.env /etc/waiter/quiz.env; do
    [ -f "$f" ] && grep -qE '^PUBLIC_URL=' "$f" || continue
    grep -qxF "PUBLIC_URL=$url" "$f" && continue
    [ -f "$f.before-domain" ] || cp -a "$f" "$f.before-domain"
    sed -i -E "s#^PUBLIC_URL=.*#PUBLIC_URL=$url#" "$f"
    changed=1
  done
  [ "$changed" = 1 ] || return 0
  for s in waiter-cabinet waiter-manager waiter-chef waiter-bar waiter-quiz; do
    systemctl is-active --quiet "$s" && systemctl restart "$s"
  done
  logger -t waiter-deploy "PUBLIC_URL переключён на $url (кабинеты и игра перезапущены, Катя — при следующем обновлении)"
}

sync_domains() {
  [ -f "$CF" ] && command -v caddy >/dev/null || return 0
  local tmp why note="" w
  tmp=$(mktemp)
  # главная embiant.ru (папка portal/) и рекламный сайт (папка site/, пока заглушка) — просто файлы
  local d
  for d in "portal:$PORTAL_DIR" "site:$SITE_DIR"; do
    if [ -d "$REPO/${d%%:*}" ] && ! diff -rq "$REPO/${d%%:*}" "${d#*:}" >/dev/null 2>&1; then
      install -d -m 755 "${d#*:}" && cp -a "$REPO/${d%%:*}"/. "${d#*:}"/ && chmod -R a+rX "${d#*:}"
    fi
  done

  # 1. embiant.ru — тот же сайт, что и sslip.io (дописываем к первой строке-адресу Caddyfile)
  if ! grep -qE "^([^#{[:space:]][^{]*[ ,])?${MAIN_DOMAIN//./\\.}[ ,{]" "$CF"; then
    why="$(dns_ready "$MAIN_DOMAIN")"
    if [ -n "$why" ]; then
      note="$MAIN_DOMAIN ждёт: $why"
    else
      awk -v d="$MAIN_DOMAIN" '!done && /^[^#{[:space:]].*\{[[:space:]]*$/ {sub(/[[:space:]]*\{[[:space:]]*$/, ", " d " {"); done=1} {print}' "$CF" > "$tmp"
      if caddy_apply "$tmp"; then note="$MAIN_DOMAIN добавлен в Caddy, жду сертификат"
      else note="$MAIN_DOMAIN: Caddy не принял настройку, вернул прежнюю ($(tail -c 200 "$STATE/caddy.log" | tr '\n' ' '))"; fi
    fi
  elif grep -qxF "PUBLIC_URL=https://$MAIN_DOMAIN" /etc/waiter/env 2>/dev/null || https_ok "$MAIN_DOMAIN"; then
    switch_public_url
    note="https://$MAIN_DOMAIN работает, ссылки ведут на него; старый адрес sslip.io тоже работает"
  else
    note="$MAIN_DOMAIN в Caddy, сертификата пока нет (Caddy пробует сам)"
  fi

  # 1а. на https://embiant.ru/ — главная с выбором кабинета; остальные адреса как были (на sslip.io корень — Катя)
  if grep -qE "^([^#{[:space:]][^{]*[ ,])?${MAIN_DOMAIN//./\\.}[ ,{]" "$CF" && ! grep -q "@portal" "$CF" && [ -f "$PORTAL_DIR/index.html" ]; then
    awk -v d="$MAIN_DOMAIN" -v r="$PORTAL_DIR" 'BEGIN{done=0} /^[[:space:]]*handle[[:space:]]*\{[[:space:]]*$/ && !done {
           print "    # главная " d ": выбор кабинета (папка portal/ репозитория, ставит waiter-deploy)"
           print "    @portal {"
           print "        host " d
           print "        path / /index.html"
           print "        not header Connection *Upgrade*"
           print "    }"
           print "    handle @portal {"
           print "        root * " r
           print "        rewrite * /index.html"
           print "        file_server"
           print "    }"
           done=1 }
         {print}' "$CF" > "$tmp"
    if grep -q "@portal" "$tmp" && caddy_apply "$tmp"; then note="$note; главная с кабинетами включена"
    else note="$note; главную с кабинетами Caddy не принял, вернул прежнюю настройку"; fi
  fi

  # 1б. у главной embiant.ru корень «/» отдаётся порталом, но живая связь Кати (приложение официанта, столы,
  # вход по QR) идёт WebSocket-ом тоже на «/». Без этой строки запрос-апгрейд попадает на портал и возвращает
  # обычную страницу (HTTP 200) — связь не поднимается. Добавляем в уже стоящий @portal исключение для апгрейда.
  if grep -q "@portal" "$CF" && ! awk '/@portal[[:space:]]*\{/{p=1} p&&/not header Connection \*Upgrade\*/{f=1} /^[[:space:]]*\}/&&p{p=0} END{exit !f}' "$CF"; then
    awk 'BEGIN{inp=0;have=0}
         /^[[:space:]]*@portal[[:space:]]*\{[[:space:]]*$/ {inp=1;have=0;print;next}
         inp && /not header Connection \*Upgrade\*/ {have=1}
         inp && /^([[:space:]]*)\}[[:space:]]*$/ {
             if(!have){match($0,/^[[:space:]]*/); print substr($0,1,RLENGTH) "    not header Connection *Upgrade*"}
             inp=0;print;next}
         {print}' "$CF" > "$tmp"
    if caddy_apply "$tmp"; then note="$note; связь Кати на embiant.ru починена"
    else note="$note; правку связи Кати Caddy не принял, вернул прежнюю настройку"; fi
  fi

  # 2. эмбиант.рф и www-адреса — отдельные блоки в конце Caddyfile, каждый когда его DNS готов
  for w in "$SITE_DOMAIN" "www.$MAIN_DOMAIN" "www.$SITE_DOMAIN"; do
    grep -qE "^$w([ ,{]|$)" "$CF" && continue
    why="$(dns_ready "$w")"
    if [ -n "$why" ]; then
      # www без записи — обычное дело, о нём не пишем
      [ "$w" = "$SITE_DOMAIN" ] && note="$note; эмбиант.рф ждёт: $why"
      continue
    fi
    cp "$CF" "$tmp"
    {
      echo
      case "$w" in
        "$SITE_DOMAIN") echo "# эмбиант.рф — рекламный сайт (папка site/ репозитория, ставит waiter-deploy)"
                        echo "$w {"; echo "    encode gzip"; echo "    root * $SITE_DIR"; echo "    file_server"; echo "}" ;;
        "www.$MAIN_DOMAIN") echo "$w {"; echo "    redir https://$MAIN_DOMAIN{uri} permanent"; echo "}" ;;
        *)              echo "$w {"; echo "    redir https://$SITE_DOMAIN{uri} permanent"; echo "}" ;;
      esac
    } >> "$tmp"
    if caddy_apply "$tmp"; then note="$note; $w добавлен в Caddy"
    else note="$note; $w: Caddy не принял настройку, вернул прежнюю"; fi
  done
  rm -f "$tmp"
  dom_note "$note"
}
sync_domains

# ---------------------------------------------------------------- кабинет старшего бармена (просьба Андрея 19.11.2026)
# Тот же код, что у кабинета шефа (/opt/waiter/chef), своя служба waiter-bar: CHEF_ROLE=bar, порт 8791, база
# /var/lib/waiter/bar, адрес /bar/ в Caddy. Ставится сам один раз, как только на сервере стоит кабинет шефа с поддержкой
# роли; дальше обновляется вместе с кабинетом шефа (deploy_chef). Первый вход — почтой и паролем владельца кабинета шефа,
# бармена он приглашает с экрана «Доступ». Ход — строка «bar:» в deploy-status.txt.
BAR_UNIT=/etc/systemd/system/waiter-bar.service
bar_note() {
  [ "$(cat "$BAR_NOTE_FILE" 2>/dev/null)" = "$1" ] && return 0
  echo "$1" > "$BAR_NOTE_FILE"
  logger -t waiter-deploy "bar: $1"
  local st="$PUB/deploy-status.txt"
  [ -f "$st" ] || return 0
  awk -v n="bar: $1" '/^bar: /{next} /^----$/ && !d {print n; d=1} {print} END{if(!d) print n}' "$st" > "$st.tmp" \
    && chmod 644 "$st.tmp" && mv -f "$st.tmp" "$st"
}
bar_healthy() {
  local i
  for i in $(seq 1 10); do
    sleep 1
    [ "$(curl -s -o /dev/null -w '%{http_code}' -m 3 http://127.0.0.1:8791/bar/health)" = "200" ] && return 0
  done
  return 1
}
setup_bar() {
  local chef_unit=/etc/systemd/system/waiter-chef.service svc data=/var/lib/waiter/bar envf=/etc/waiter/bar.env tmp pub
  [ -f "$chef_unit" ] && grep -q "CHEF_ROLE" "$APP/chef/chef.py" 2>/dev/null || return 0
  if [ ! -f "$BAR_UNIT" ]; then
    svc="$(sed -n 's/^User=//p' "$chef_unit" | head -n 1)"
    [ -n "$svc" ] || svc=pomoshnik
    pub="$(grep -hE '^PUBLIC_URL=' /etc/waiter/chef.env /etc/waiter/env 2>/dev/null | head -n 1 | cut -d= -f2-)"
    install -d -m 750 -o "$svc" -g "$svc" "$data"
    cat > "$envf" <<CONF
# Кабинет старшего бармена: код кабинета шефа (/opt/waiter/chef) с ролью bar. Секретов здесь нет (iiko — в
# iiko-server.env, ИИ — в chef-ai.env). Склад бара по умолчанию «Склад бар»; другой — BAR_STORE=... или экран «Доступ».
# После правки:  sudo systemctl restart waiter-bar
CHEF_ROLE=bar
CHEF_HOST=127.0.0.1
CHEF_PORT=8791
CHEF_DATA=$data
PUBLIC_URL=$pub
WAITER_SERVER_DIR=$APP
CHEF_MODELS=giga:GigaChat-3-Ultra,yandex:yandexgpt-5.1
CONF
    chmod 644 "$envf"
    cat > "$BAR_UNIT" <<UNITF
[Unit]
Description=Pomoshnik oficianta (kabinet barmena)
After=network-online.target
Wants=network-online.target

[Service]
User=$svc
Group=$svc
WorkingDirectory=$APP/chef
EnvironmentFile=-/etc/waiter/iiko-server.env
EnvironmentFile=-/etc/waiter/chef-ai.env
EnvironmentFile=$envf
Environment=PYTHONUNBUFFERED=1
ExecStart=$APP/venv/bin/python $APP/chef/chef.py
Restart=always
RestartSec=3
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
ReadWritePaths=$data

[Install]
WantedBy=multi-user.target
UNITF
    systemctl daemon-reload
    systemctl enable waiter-bar >/dev/null 2>&1
    systemctl restart waiter-bar
    if ! bar_healthy; then
      bar_note "служба waiter-bar не запустилась: $(journalctl -u waiter-bar -n 3 --no-pager -o cat 2>/dev/null | tr '\n' ' ' | head -c 300)"
      return 0
    fi
  fi
  # адрес /bar/ в Caddy — перед общим «handle {», который ведёт к Кате (как у /chef/); только когда служба работает
  systemctl is-active --quiet waiter-bar || return 0
  if [ -f "$CF" ] && command -v caddy >/dev/null && ! grep -q "handle /bar\*" "$CF"; then
    tmp=$(mktemp)
    awk 'BEGIN{done=0} /^[[:space:]]*handle[[:space:]]*\{[[:space:]]*$/ && !done {
           print "    # кабинет старшего бармена (служба waiter-bar, код кабинета шефа)"
           print "    handle /bar* {"
           print "        reverse_proxy 127.0.0.1:8791"
           print "    }"
           done=1 }
         {print}' "$CF" > "$tmp"
    if grep -q "handle /bar\*" "$tmp" && caddy_apply "$tmp"; then
      bar_note "кабинет бармена работает: /bar/"
    else
      bar_note "служба работает, но Caddy не принял адрес /bar/ (вернул прежнюю настройку)"
    fi
    rm -f "$tmp"
  elif systemctl is-active --quiet waiter-bar; then
    bar_note "кабинет бармена работает: /bar/"
  fi
}
setup_bar

# ---------------------------------------------------------------- «Доступ» в кабинете ресторана (просьба Андрея 19.11.2026)
# Кабинет ресторана показывает и меняет вход в кабинеты шефа, бармена и управляющего: ходит к их службам напрямую
# (127.0.0.1, адреса /internal/, не через Caddy) с общим секретом. Секрет создаётся здесь один раз и подключается
# службам дополнением systemd (access.conf); служба, которой его только что подключили, перезапускается.
setup_access() {
  local f=/etc/waiter/access-internal.env u d restart=""
  [ -d /etc/waiter ] || return 0
  if [ ! -s "$f" ]; then
    ( umask 077; echo "ACCESS_INTERNAL_TOKEN=$(head -c 32 /dev/urandom | base64 | tr -d '/+=\n' | head -c 40)" > "$f" )
    chown root:root "$f"; chmod 600 "$f"
  fi
  for u in waiter-cabinet waiter-chef waiter-bar waiter-manager; do
    [ -f "/etc/systemd/system/$u.service" ] || continue
    d="/etc/systemd/system/$u.service.d"
    [ -f "$d/access.conf" ] && continue
    install -d -m 755 "$d"
    printf '[Service]\nEnvironmentFile=-%s\n' "$f" > "$d/access.conf"
    restart="$restart $u"
  done
  [ -n "$restart" ] || return 0
  systemctl daemon-reload
  for u in $restart; do
    systemctl is-active --quiet "$u" && systemctl restart "$u"
  done
  logger -t waiter-deploy "access: секрет «Доступа» подключён:$restart"
}
setup_access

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
# ---------------------------------------------------------------- кабинет ресторанов
CAB_APP=$APP/cabinet
CAB_FILES="cabinet.py store.py menu_check.py iiko.py finance.py check_cabinet.py cabinet.html menu_template.xlsx"
cabinet_changed() {
  local f
  for f in $CAB_FILES; do cmp -s "$REPO/cabinet/$f" "$CAB_APP/$f" || return 0; done
  return 1
}
cabinet_healthy() {
  local i
  for i in $(seq 1 10); do
    sleep 1
    [ "$(curl -s -o /dev/null -w '%{http_code}' -m 3 http://127.0.0.1:8770/cabinet/health)" = "200" ] && return 0
  done
  return 1
}
deploy_cabinet() {
  [ -f /etc/systemd/system/waiter-cabinet.service ] && [ -d "$REPO/cabinet" ] || return 0
  cabinet_changed || return 0
  local chk bk f
  chk=$(mktemp -d)
  cp -a "$REPO/cabinet"/. "$chk"/
  # проверяем с той версией menu_logic, которая сейчас работает на сервере
  if ! ( cd "$chk" && "$APP/venv/bin/python" -m py_compile ./*.py && \
         WAITER_SERVER_DIR="$APP" timeout 120 "$APP/venv/bin/python" check_cabinet.py ) >"$STATE/cabinet-check.log" 2>&1; then
    rm -rf "$chk"
    CAB_NOTE="CHECK_FAILED $SHORT: новая версия кабинета не прошла проверку, работает прежняя"
    logger -t waiter-deploy "cabinet $CAB_NOTE"
    return 0
  fi
  rm -rf "$chk"
  bk="$BACKUPS/cabinet-$(date +%Y%m%d-%H%M%S)"
  mkdir -p "$bk"
  for f in $CAB_FILES; do [ -f "$CAB_APP/$f" ] && cp -a "$CAB_APP/$f" "$bk/"; done
  ls -1dt "$BACKUPS"/cabinet-*/ 2>/dev/null | tail -n +6 | xargs -r rm -rf
  install -d -m 755 "$CAB_APP"
  # iiko.py нужен и Кате (заказ в iiko из приложения официанта): изменился — Катю тоже перезапускаем
  cmp -s "$REPO/cabinet/iiko.py" "$CAB_APP/iiko.py" || IIKO_CHANGED=1
  for f in $CAB_FILES; do install -m 644 "$REPO/cabinet/$f" "$CAB_APP/$f"; done
  systemctl restart waiter-cabinet
  if cabinet_healthy; then
    CAB_NOTE="OK $SHORT"
  else
    for f in $CAB_FILES; do [ -f "$bk/$f" ] && install -m 644 "$bk/$f" "$CAB_APP/$f"; done
    systemctl restart waiter-cabinet
    CAB_NOTE="ROLLED_BACK $SHORT: новая версия кабинета не запустилась, вернул прежнюю"
  fi
  logger -t waiter-deploy "cabinet $CAB_NOTE"
}
deploy_cabinet

# ---------------------------------------------------------------- кабинет управляющего
# Отдельная служба waiter-manager (manager/deploy/install.sh): отчёты iiko. Своя проверка, копия, откат;
# ни Катю, ни кабинет ресторанов не перезапускает.
MGR_APP=$APP/manager
MGR_FILES="manager.py reports.py check_manager.py manager.html"
manager_changed() {
  local f
  for f in $MGR_FILES; do cmp -s "$REPO/manager/$f" "$MGR_APP/$f" || return 0; done
  return 1
}
manager_healthy() {
  local i
  for i in $(seq 1 10); do
    sleep 1
    [ "$(curl -s -o /dev/null -w '%{http_code}' -m 3 http://127.0.0.1:8780/manager/health)" = "200" ] && return 0
  done
  return 1
}
deploy_manager() {
  [ -f /etc/systemd/system/waiter-manager.service ] && [ -d "$REPO/manager" ] || return 0
  manager_changed || return 0
  local chk bk f
  chk=$(mktemp -d)
  cp -a "$REPO/manager"/. "$chk"/
  if ! ( cd "$chk" && "$APP/venv/bin/python" -m py_compile ./*.py && \
         timeout 120 "$APP/venv/bin/python" check_manager.py ) >"$STATE/manager-check.log" 2>&1; then
    rm -rf "$chk"
    MGR_NOTE="CHECK_FAILED $SHORT: новая версия кабинета управляющего не прошла проверку, работает прежняя"
    logger -t waiter-deploy "manager $MGR_NOTE"
    return 0
  fi
  rm -rf "$chk"
  bk="$BACKUPS/manager-$(date +%Y%m%d-%H%M%S)"
  mkdir -p "$bk"
  for f in $MGR_FILES; do [ -f "$MGR_APP/$f" ] && cp -a "$MGR_APP/$f" "$bk/"; done
  ls -1dt "$BACKUPS"/manager-*/ 2>/dev/null | tail -n +6 | xargs -r rm -rf
  install -d -m 755 "$MGR_APP"
  for f in $MGR_FILES; do install -m 644 "$REPO/manager/$f" "$MGR_APP/$f"; done
  systemctl restart waiter-manager
  if manager_healthy; then
    MGR_NOTE="OK $SHORT"
  else
    for f in $MGR_FILES; do [ -f "$bk/$f" ] && install -m 644 "$bk/$f" "$MGR_APP/$f"; done
    systemctl restart waiter-manager
    MGR_NOTE="ROLLED_BACK $SHORT: новая версия кабинета управляющего не запустилась, вернул прежнюю"
  fi
  logger -t waiter-deploy "manager $MGR_NOTE"
}
deploy_manager

# Отдельная служба waiter-chef (chef/deploy/install.sh): остатки склада кухни. Своя проверка, копия, откат;
# ни Катю, ни кабинеты не перезапускает.
CHEF_APP=$APP/chef
CHEF_FILES="chef.py stock.py brain.py speech.py invoice.py check_chef.py chef.html"
chef_changed() {
  local f
  for f in $CHEF_FILES; do cmp -s "$REPO/chef/$f" "$CHEF_APP/$f" || return 0; done
  return 1
}
chef_healthy() {
  local i
  for i in $(seq 1 10); do
    sleep 1
    [ "$(curl -s -o /dev/null -w '%{http_code}' -m 3 http://127.0.0.1:8790/chef/health)" = "200" ] && return 0
  done
  return 1
}
deploy_chef() {
  [ -f /etc/systemd/system/waiter-chef.service ] && [ -d "$REPO/chef" ] || return 0
  chef_changed || return 0
  local chk bk f
  chk=$(mktemp -d)
  cp -a "$REPO/chef"/. "$chk"/
  if ! ( cd "$chk" && "$APP/venv/bin/python" -m py_compile ./*.py &&          timeout 120 "$APP/venv/bin/python" check_chef.py ) >"$STATE/chef-check.log" 2>&1; then
    rm -rf "$chk"
    CHEF_NOTE="CHECK_FAILED $SHORT: новая версия кабинета шефа не прошла проверку, работает прежняя"
    logger -t waiter-deploy "chef $CHEF_NOTE"
    return 0
  fi
  rm -rf "$chk"
  bk="$BACKUPS/chef-$(date +%Y%m%d-%H%M%S)"
  mkdir -p "$bk"
  for f in $CHEF_FILES; do [ -f "$CHEF_APP/$f" ] && cp -a "$CHEF_APP/$f" "$bk/"; done
  ls -1dt "$BACKUPS"/chef-*/ 2>/dev/null | tail -n +6 | xargs -r rm -rf
  install -d -m 755 "$CHEF_APP"
  for f in $CHEF_FILES; do install -m 644 "$REPO/chef/$f" "$CHEF_APP/$f"; done
  systemctl restart waiter-chef
  # кабинет бармена — тот же код: перезапускается и откатывается вместе с кабинетом шефа
  [ -f "$BAR_UNIT" ] && systemctl restart waiter-bar
  if chef_healthy && { [ ! -f "$BAR_UNIT" ] || bar_healthy; }; then
    CHEF_NOTE="OK $SHORT"
  else
    for f in $CHEF_FILES; do [ -f "$bk/$f" ] && install -m 644 "$bk/$f" "$CHEF_APP/$f"; done
    systemctl restart waiter-chef
    [ -f "$BAR_UNIT" ] && systemctl restart waiter-bar
    CHEF_NOTE="ROLLED_BACK $SHORT: новая версия кабинета шефа (и бармена) не запустилась, вернул прежнюю"
  fi
  logger -t waiter-deploy "chef $CHEF_NOTE"
}
deploy_chef

# Отдельная служба waiter-quiz (quiz/deploy/install.sh): игра-тренажёр официантов. Своя проверка, копия, откат;
# ни Катю, ни кабинеты не перезапускает. Проверке нужна папка сервера Кати из репозитория (меню, menu_logic.py).
QUIZ_APP=$APP/quiz
QUIZ_FILES="quiz.py game.py rating.py speech.py check_quiz.py quiz.html"
quiz_changed() {
  local f
  for f in $QUIZ_FILES; do cmp -s "$REPO/quiz/$f" "$QUIZ_APP/$f" || return 0; done
  return 1
}
quiz_healthy() {
  local i
  for i in $(seq 1 10); do
    sleep 1
    [ "$(curl -s -o /dev/null -w '%{http_code}' -m 3 http://127.0.0.1:8800/quiz/health)" = "200" ] && return 0
  done
  return 1
}
deploy_quiz() {
  [ -f /etc/systemd/system/waiter-quiz.service ] && [ -d "$REPO/quiz" ] || return 0
  quiz_changed || return 0
  local chk bk f
  chk=$(mktemp -d)
  cp -a "$REPO/quiz"/. "$chk"/
  if ! ( cd "$chk" && "$APP/venv/bin/python" -m py_compile ./*.py &&
         WAITER_SERVER_DIR="$REPO/server" timeout 120 "$APP/venv/bin/python" check_quiz.py ) >"$STATE/quiz-check.log" 2>&1; then
    rm -rf "$chk"
    QUIZ_NOTE="CHECK_FAILED $SHORT: новая версия игры-тренажёра не прошла проверку, работает прежняя"
    logger -t waiter-deploy "quiz $QUIZ_NOTE"
    return 0
  fi
  rm -rf "$chk"
  bk="$BACKUPS/quiz-$(date +%Y%m%d-%H%M%S)"
  mkdir -p "$bk"
  for f in $QUIZ_FILES; do [ -f "$QUIZ_APP/$f" ] && cp -a "$QUIZ_APP/$f" "$bk/"; done
  ls -1dt "$BACKUPS"/quiz-*/ 2>/dev/null | tail -n +6 | xargs -r rm -rf
  install -d -m 755 "$QUIZ_APP"
  for f in $QUIZ_FILES; do install -m 644 "$REPO/quiz/$f" "$QUIZ_APP/$f"; done
  systemctl restart waiter-quiz
  if quiz_healthy; then
    QUIZ_NOTE="OK $SHORT"
  else
    for f in $QUIZ_FILES; do [ -f "$bk/$f" ] && install -m 644 "$bk/$f" "$QUIZ_APP/$f"; done
    systemctl restart waiter-quiz
    QUIZ_NOTE="ROLLED_BACK $SHORT: новая версия игры-тренажёра не запустилась, вернул прежнюю"
  fi
  logger -t waiter-deploy "quiz $QUIZ_NOTE"
}
deploy_quiz

# ---------------------------------------------------------------- сервер Пина (часы-диктофон Андрея, 05.12.2026)
# Папка pin-server/, служба pin-server (порт 8810, отдельный адрес pin.<ip>.sslip.io): разбирает текст с часов
# по папкам через Alice AI LLM, ключ берёт из /etc/waiter/env. Ни Катю, ни кабинеты не перезапускает.
# Первый раз — pin-server/install.sh (служба, пароль телефона в /etc/pin/env, адрес в Caddy);
# дальше — замена pin_server.py, перезапуск только pin-server, откат, если не поднялся.
PIN_APP=/opt/pin
PIN_PORT=8810
pin_healthy() {
  local i
  for i in $(seq 1 10); do
    sleep 1
    [ "$(curl -s -o /dev/null -w '%{http_code}' -m 3 "http://127.0.0.1:$PIN_PORT/health")" = "200" ] && return 0
  done
  return 1
}
# 05.12.2026: первая установка взяла порт 8780, а он у кабинета управляющего. Переносим Пин на 8810:
# строку в /etc/pin/env и адрес в блоке pin.* Caddyfile (другие блоки с 8780 — кабинет управляющего — не трогаем).
pin_repair() {
  local fixed=0 tmp
  if grep -qx 'PIN_PORT=8780' /etc/pin/env 2>/dev/null; then
    sed -i "s/^PIN_PORT=8780\$/PIN_PORT=$PIN_PORT/" /etc/pin/env
    fixed=1
  fi
  if [ -f "$CF" ] && awk '/^pin\./{p=1} p&&/127\.0\.0\.1:8780/{f=1} p&&/^}/{p=0} END{exit !f}' "$CF"; then
    tmp=$(mktemp)
    awk -v port="$PIN_PORT" '/^pin\./{p=1} p{sub(/127\.0\.0\.1:8780/, "127.0.0.1:" port)} p&&/^}/{p=0} {print}' "$CF" > "$tmp"
    caddy_apply "$tmp" && fixed=1
    rm -f "$tmp"
  fi
  if [ "$fixed" = 1 ]; then
    install -m 644 "$REPO/pin-server/pin_server.py" "$PIN_APP/pin_server.py"
    systemctl restart pin-server
    if pin_healthy; then PIN_NOTE="REPAIRED $SHORT: перенесён на порт $PIN_PORT, работает"
    else PIN_NOTE="REPAIR_FAILED $SHORT: после переноса на $PIN_PORT не поднялся"; fi
    logger -t waiter-deploy "pin $PIN_NOTE"
  fi
}
deploy_pin() {
  [ -f "$REPO/pin-server/pin_server.py" ] || return 0
  if [ -f /etc/systemd/system/pin-server.service ]; then
    pin_repair
    [ -n "$PIN_NOTE" ] && return 0
  fi
  if [ ! -f /etc/systemd/system/pin-server.service ]; then
    if bash "$REPO/pin-server/install.sh" >"$STATE/pin-install.log" 2>&1 && pin_healthy; then
      PIN_NOTE="INSTALLED $SHORT"
    else
      PIN_NOTE="INSTALL_FAILED $SHORT: $(tail -n 3 "$STATE/pin-install.log" | tr '\n' ' ' | head -c 200)"
    fi
    logger -t waiter-deploy "pin $PIN_NOTE"
    return 0
  fi
  # дальше всё обновление Пина — в его собственном pin-server/deploy.sh (меняется без правки этого скрипта)
  if [ -f "$REPO/pin-server/deploy.sh" ]; then
    PIN_NOTE="$(SHORT="$SHORT" BACKUPS="$BACKUPS" bash "$REPO/pin-server/deploy.sh" 2>"$STATE/pin-deploy.log" | tail -n 1)"
    [ -n "$PIN_NOTE" ] && logger -t waiter-deploy "pin $PIN_NOTE"
    return 0
  fi
  cmp -s "$REPO/pin-server/pin_server.py" "$PIN_APP/pin_server.py" && return 0
  if ! python3 -m py_compile "$REPO/pin-server/pin_server.py" >"$STATE/pin-check.log" 2>&1; then
    PIN_NOTE="CHECK_FAILED $SHORT: новая версия не компилируется, работает прежняя"
    logger -t waiter-deploy "pin $PIN_NOTE"
    return 0
  fi
  cp -a "$PIN_APP/pin_server.py" "$BACKUPS/pin_server.py.prev"
  install -m 644 "$REPO/pin-server/pin_server.py" "$PIN_APP/pin_server.py"
  systemctl restart pin-server
  if pin_healthy; then
    PIN_NOTE="OK $SHORT"
  else
    install -m 644 "$BACKUPS/pin_server.py.prev" "$PIN_APP/pin_server.py"
    systemctl restart pin-server
    PIN_NOTE="ROLLED_BACK $SHORT: новая версия не запустилась, вернул прежнюю"
  fi
  logger -t waiter-deploy "pin $PIN_NOTE"
}
deploy_pin

# ---------------------------------------------------------------- изменилось ли что-то у Кати
server_changed() {
  local f
  [ "$IIKO_CHANGED" = 1 ] && return 0
  for f in $FILES requirements.txt; do
    if [ -f "$SRC/$f" ] || [ -f "$APP/$f" ]; then cmp -s "$SRC/$f" "$APP/$f" || return 0; fi
  done
  for f in "$SRC"/*.xlsx; do [ -f "$f" ] && { cmp -s "$f" "$APP/$(basename "$f")" || return 0; }; done
  if [ -f "$REPO/firmware/firmware.bin" ]; then cmp -s "$REPO/firmware/firmware.bin" "$APP/firmware/firmware.bin" || return 0; fi
  for f in waiter-watch.apk version.txt; do
    if [ -f "$REPO/watch/release/$f" ]; then cmp -s "$REPO/watch/release/$f" "$APP/watch/$f" || return 0; fi
  done
  return 1
}

self_update() {
  # сам этот скрипт тоже обновляется из репозитория (только после удачной установки и если он без ошибок)
  NEWSELF="$REPO/server/deploy/autodeploy/waiter-deploy.sh"
  if [ -f "$NEWSELF" ] && ! cmp -s "$NEWSELF" /usr/local/sbin/waiter-deploy && bash -n "$NEWSELF"; then
    install -m 755 "$NEWSELF" /usr/local/sbin/waiter-deploy.new && mv -f /usr/local/sbin/waiter-deploy.new /usr/local/sbin/waiter-deploy
    logger -t waiter-deploy "скрипт автообновления обновлён из репозитория"
  fi
}

if [ "$FORCE" = 0 ] && ! server_changed; then
  echo "$NEW" > "$STATE/deployed"
  rm -f "$STATE/rejected"
  self_update
  status OK "$SHORT" "Катя не менялась, перезапуска не было ($MSG)"
  exit 0
fi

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
[ -f "$APP/watch/waiter-watch.apk" ] && cp -a "$APP/watch/waiter-watch.apk" "$APP/watch/version.txt" "$BK/" 2>/dev/null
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
# приложение часов для автообновления (собирает GitHub Actions, подписано ключом часов)
if [ -f "$REPO/watch/release/waiter-watch.apk" ] && [ -f "$REPO/watch/release/version.txt" ]; then
  install -d -m 755 "$APP/watch"
  install -m 644 "$REPO/watch/release/waiter-watch.apk" "$APP/watch/waiter-watch.apk"
  install -m 644 "$REPO/watch/release/version.txt" "$APP/watch/version.txt"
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
  self_update
  status OK "$SHORT" "$MSG"
  exit 0
fi

# ---------------------------------------------------------------- откат
journalctl -u waiter --since "$START" --no-pager -o cat 2>/dev/null | awk '/Traceback/{buf=""} {buf=buf $0 "\n"} END{printf "%s", buf}' > "$STATE/crash.log"
for f in $FILES; do [ -f "$BK/$f" ] && install -m 644 "$BK/$f" "$APP/$f"; done
cp -f "$BK"/*.xlsx "$APP"/ 2>/dev/null || true
if [ -f "$BK/firmware.bin" ]; then install -m 644 "$BK/firmware.bin" "$APP/firmware/firmware.bin"; else rm -f "$APP/firmware/firmware.bin"; fi
if [ -f "$BK/waiter-watch.apk" ]; then install -m 644 "$BK/waiter-watch.apk" "$APP/watch/waiter-watch.apk"; install -m 644 "$BK/version.txt" "$APP/watch/version.txt"
else rm -f "$APP/watch/waiter-watch.apk" "$APP/watch/version.txt"; fi
systemctl restart waiter
echo "$NEW" > "$STATE/rejected"
if healthy; then
  status ROLLED_BACK "$SHORT" "новая версия не запустилась, вернул прежнюю ($MSG)" "$STATE/crash.log"
else
  status BROKEN "$SHORT" "новая версия не запустилась, и прежняя тоже не поднимается: нужна ручная проверка" "$STATE/crash.log"
fi
exit 1

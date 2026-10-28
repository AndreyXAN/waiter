#!/usr/bin/env bash
# Включает автообновление сервера помощника из GitHub. Запускается ОДИН раз на сервере:
#
#     sudo bash install.sh ВЛАДЕЛЕЦ/РЕПОЗИТОРИЙ
#
# Повторный запуск безопасен: ключ не пересоздаётся, настройки обновляются.
# Сервер сам забирает код из GitHub (ключ только на чтение). Входящих подключений к серверу не нужно,
# ключей от сервера нигде вне сервера нет.
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "Запустите через sudo:  sudo bash install.sh ВЛАДЕЛЕЦ/РЕПОЗИТОРИЙ"; exit 1
fi
REPO_NAME="${1:-}"
BRANCH="${2:-main}"
if ! [[ "$REPO_NAME" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
  echo "Укажите репозиторий в виде владелец/имя, например:  sudo bash install.sh andrey/waiter"; exit 1
fi
if [ ! -x /opt/waiter/venv/bin/python ] || [ ! -f /etc/waiter/env ]; then
  echo "Сначала должен быть установлен сам сервер (deploy/setup.sh)."; exit 1
fi

say() { printf '\n\033[1;32m== %s\033[0m\n' "$*"; }
HERE="$(cd "$(dirname "$0")" && pwd)"
STATE=/var/lib/waiter-deploy
KEY=/root/.ssh/waiter_deploy_key

say "1/5 Программы"
command -v git >/dev/null 2>&1 || { apt-get update -y -q; DEBIAN_FRONTEND=noninteractive apt-get install -y -q git; }

say "2/5 Ключ для чтения репозитория"
mkdir -p /root/.ssh "$STATE/public"; chmod 700 /root/.ssh; chmod 711 "$STATE"; chmod 755 "$STATE/public"   # 711: Caddy отдаёт public/deploy-status.txt
if [ ! -f "$KEY" ]; then
  ssh-keygen -q -t ed25519 -N "" -C "waiter-server-deploy (read-only)" -f "$KEY"
fi
# Официальные ключи GitHub (https://docs.github.com/ru/authentication/keeping-your-account-and-data-secure/githubs-ssh-key-fingerprints)
cat > "$STATE/known_hosts" <<'EOF'
github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl
EOF

cat > /etc/waiter/autodeploy.conf <<EOF
# Автообновление сервера. После правки ничего перезапускать не нужно.
REPO_URL=git@github.com:$REPO_NAME.git
BRANCH=$BRANCH
EOF
chmod 644 /etc/waiter/autodeploy.conf

export GIT_SSH_COMMAND="ssh -i $KEY -o IdentitiesOnly=yes -o UserKnownHostsFile=$STATE/known_hosts -o StrictHostKeyChecking=yes -o BatchMode=yes"
until git ls-remote "git@github.com:$REPO_NAME.git" >/dev/null 2>&1; do
  echo
  echo "GitHub пока не пускает этот сервер в репозиторий $REPO_NAME. Добавьте ключ:"
  echo "  GitHub → репозиторий $REPO_NAME → Settings → Deploy keys → Add deploy key"
  echo "  Title: waiter-server   Key: строка ниже целиком   галочку «Allow write access» НЕ ставить"
  echo
  cat "$KEY.pub"
  echo
  read -rp "Добавили? Нажмите Enter, чтобы проверить ещё раз (Ctrl+C — выйти): " _
done
echo "Доступ к репозиторию есть."

say "3/5 Копия репозитория на сервере"
if [ ! -d "$STATE/repo/.git" ]; then
  rm -rf "$STATE/repo"
  git clone -q --branch "$BRANCH" "git@github.com:$REPO_NAME.git" "$STATE/repo"
else
  git -C "$STATE/repo" remote set-url origin "git@github.com:$REPO_NAME.git"
fi

say "4/5 Таймер автообновления"
install -m 755 "$HERE/waiter-deploy.sh" /usr/local/sbin/waiter-deploy
install -m 644 "$HERE/waiter-deploy.service" /etc/systemd/system/waiter-deploy.service
install -m 644 "$HERE/waiter-deploy.timer" /etc/systemd/system/waiter-deploy.timer
systemctl daemon-reload

say "5/5 Страница статуса https://…/deploy-status.txt"
if ! grep -q "deploy-status" /etc/caddy/Caddyfile; then
  DOMAIN="$(grep -E '^PUBLIC_URL=' /etc/waiter/env | sed -E 's#^PUBLIC_URL=https?://##; s#/.*$##')"
  cp /etc/caddy/Caddyfile "/etc/caddy/Caddyfile.bak.$(date +%Y%m%d-%H%M%S)"
  cat > /etc/caddy/Caddyfile <<EOF
# Помощник официанта: https и проброс к серверу на этой машине
$DOMAIN {
    encode gzip
    # итог последнего автообновления (без секретов), см. deploy/autodeploy
    handle /deploy-status.txt {
        root * $STATE/public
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
  caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null
  systemctl reload caddy
fi

echo "Первое обновление (до минуты)..."
/usr/local/sbin/waiter-deploy --force || true
systemctl enable --now waiter-deploy.timer >/dev/null 2>&1
echo
cat "$STATE/public/deploy-status.txt" 2>/dev/null || true
echo
echo "Готово. Сервер раз в минуту проверяет GitHub и сам ставит новую версию."
echo "Выключить:  sudo systemctl disable --now waiter-deploy.timer"

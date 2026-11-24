"""
Кабинет ресторанов для ИИ-официанта: сайт, где у каждого ресторана свой личный кабинет.

В кабинете: настройки ресторана, столы (и ключи плат на столах), официанты (и их личные коды входа),
загрузка меню с проверкой, приглашения администраторов. Рестораны создаёт суперадминистратор (Андрей),
владелец приходит по ссылке-приглашению. Открытой регистрации нет.

Это отдельная служба (waiter-cabinet) рядом с сервером Кати: правки кабинета не перезапускают Катю.
Работает за тем же Caddy по адресу https://сервер/cabinet/ .

Запуск:
    python3 cabinet.py                         сервер кабинета (по умолчанию 127.0.0.1:8770)
    python3 cabinet.py invite-super ПОЧТА      ссылка-приглашение суперадминистратора (печатается в окне)

Настройки через переменные окружения:
    CABINET_HOST, CABINET_PORT  адрес и порт, по умолчанию 127.0.0.1 и 8770
    CABINET_DATA                папка базы и меню, по умолчанию ./cabinet_data
    PUBLIC_URL                  внешний адрес (https://...), для ссылок-приглашений
    WAITER_SERVER_DIR           папка сервера Кати (menu_logic.py), по умолчанию ../server
    FINANCE_OWNER_EMAIL, IIKO_SERVER_*  раздел «Финансы»: только для одного человека, см. finance.py
"""
import datetime
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import menu_check
try:
    import wine_stories           # истории о винах (папка сервера Кати); нет файла — раздела нет
except ImportError:
    wine_stories = None
from store import Store, check_password, norm_email

try:
    import iiko
except ImportError:     # старый скрипт автообновления ставит только прежний список файлов кабинета, без iiko.py
    iiko = None

try:
    import finance
except ImportError:     # старый скрипт автообновления ещё не ставит finance.py: раздел просто закрыт
    finance = None

HERE = os.path.dirname(os.path.abspath(__file__))
HOST = os.environ.get("CABINET_HOST", "127.0.0.1")
PORT = int(os.environ.get("CABINET_PORT", "8770"))
DATA = os.environ.get("CABINET_DATA", os.path.join(HERE, "cabinet_data"))
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")
PREFIX = "/cabinet"
COOKIE = "cab_session"
MAX_JSON = 64 * 1024
MAX_MENU = 10 * 1024 * 1024
TABLE_NAME_MAX = 40          # «номер» стола: «12» или, для столов из iiko, «Винный зал 15»
VOICES = ["alena", "marina", "dasha", "lera", "julia", "jane", "omazh", "filipp", "ermil", "zahar"]
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
LOGIN_FAILS = {}            # ip или почта -> [время неудачных попыток]
LOGIN_LIMIT = (10, 900)     # не больше 10 неудачных попыток за 15 минут

store = None
IIKO = None             # клиент iiko (только чтение); создаётся по ключам из окружения, проверка подставляет свой
FINANCE = None          # финансы (только чтение, цифры только в памяти); проверка подставляет свой сервер iiko
# «Доступ» к кабинетам сотрудников (шеф, бармен, управляющий): отдельные службы на этой машине, у каждой своя база входа.
# Кабинет ресторана ходит к ним напрямую (не через Caddy) с общим секретом из /etc/waiter/access-internal.env.
# Видит и меняет только администратор сервиса. Ключ, заголовок экрана, адрес для людей, адрес службы.
ACCESS_TOKEN = os.environ.get("ACCESS_INTERNAL_TOKEN", "")
STAFF_CABINETS = [
    ("chef", "Шеф-повар", "/chef/", os.environ.get("ACCESS_CHEF_URL", "http://127.0.0.1:8790/chef")),
    ("bar", "Старший бармен", "/bar/", os.environ.get("ACCESS_BAR_URL", "http://127.0.0.1:8791/bar")),
    ("manager", "Управляющий", "/manager/", os.environ.get("ACCESS_MANAGER_URL", "http://127.0.0.1:8780/manager")),
]
FINANCE_REFRESH_GAP = 60     # «Обновить данные» не чаще раза в минуту: каждый поход в iiko занимает лицензию
finance_refreshed = [0.0]


def log(*args):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *args, flush=True)


# приложение часов: сюда его кладёт автообновление сервера (waiter-deploy.sh, из watch/release/ репозитория)
WATCH_APK = os.environ.get("WATCH_APK") or os.path.join(menu_check.SERVER_DIR, "watch", "waiter-watch.apk")


def watch_app_info():
    """(версия, размер) выложенного APK часов или None."""
    try:
        with open(os.path.join(os.path.dirname(WATCH_APK), "version.txt"), encoding="utf-8") as f:
            ver = int(f.read().strip())
        return (ver, os.path.getsize(WATCH_APK)) if ver > 0 else None
    except (OSError, ValueError):
        return None


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def need(cond, message, status=HTTPStatus.BAD_REQUEST):
    if not cond:
        raise ApiError(status, message)


def text_field(body, name, maxlen=200, required=False):
    v = body.get(name, "")
    v = "" if v is None else str(v).strip()
    need(len(v) <= maxlen, "Поле «%s» слишком длинное." % name)
    if required:
        need(v, "Заполните поле «%s»." % name)
    return v


def int_field(body, name, lo=0, hi=10000):
    try:
        v = int(body.get(name) or 0)
    except (TypeError, ValueError):
        raise ApiError(HTTPStatus.BAD_REQUEST, "Поле «%s» должно быть числом." % name)
    need(lo <= v <= hi, "Поле «%s»: число от %d до %d." % (name, lo, hi))
    return v


def rate_limited(keys):
    t = time.time()
    for k in keys:
        LOGIN_FAILS[k] = [x for x in LOGIN_FAILS.get(k, []) if t - x < LOGIN_LIMIT[1]]
        if len(LOGIN_FAILS[k]) >= LOGIN_LIMIT[0]:
            return True
    return False


def note_fail(keys):
    for k in keys:
        LOGIN_FAILS.setdefault(k, []).append(time.time())


def restaurant_dir(rid):
    d = os.path.join(DATA, "restaurants", str(int(rid)))
    os.makedirs(d, exist_ok=True)
    return d


def iiko_client():
    global IIKO
    if IIKO is None:
        IIKO = (iiko and iiko.from_env()) or False
    return IIKO or None


def finance_open(user):
    """Открыт ли раздел «Финансы» этому человеку. Единственная проверка доступа к финансам."""
    return bool(finance and finance.allowed(user))


def finance_reports():
    global FINANCE
    if FINANCE is None:
        server = finance.from_env()
        FINANCE = finance.Finance(server) if server else False
    return FINANCE or None


class StaffDown(Exception):
    pass


def staff_call(url, what, body=None):
    """Запрос к службе кабинета сотрудников по адресу /internal/... с общим секретом; ответ — JSON."""
    req = urllib.request.Request(url.rstrip("/") + "/internal/" + what, method="POST" if body is not None else "GET",
                                 data=json.dumps(body, ensure_ascii=False).encode() if body is not None else None,
                                 headers={"X-Access-Internal": ACCESS_TOKEN, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read() or b"{}").get("error") or ""
        except ValueError:
            msg = ""
        if e.code == 404 and not msg.startswith("Это") and what == "users":
            raise StaffDown("кабинет ещё не обновился на сервере (через пару минут заработает)")
        raise ApiError(HTTPStatus.BAD_REQUEST if e.code < 500 else HTTPStatus.BAD_GATEWAY, msg or "Кабинет ответил ошибкой %d." % e.code)
    except (urllib.error.URLError, OSError, ValueError):
        raise StaffDown("кабинет не установлен или не отвечает")


def iiko_hall(name):
    """Название зала из iiko без кавычек: «"Италия"» → «Италия»."""
    return " ".join((name or "").replace('"', " ").replace("«", " ").replace("»", " ").split())


def iiko_table_label(hall, number):
    """Стол в кабинете называется так же, как в iiko: зал и номер в зале («Италия 5»). Номера в iiko свои
    в каждом зале, поэтому без зала стол не однозначен."""
    hall = iiko_hall(hall)
    return ("%s %s" % (hall, number)).strip()[:TABLE_NAME_MAX]


def norm_name(name):
    """Название блюда для сравнения меню iiko и Кати: без регистра, «ё», кавычек и лишних пробелов."""
    s = (name or "").lower().replace("ё", "е")
    s = "".join(ch if ch.isalnum() else " " for ch in s)
    return " ".join(s.split())


def public_restaurant(r, role):
    # пароль Wi-Fi наружу не отдаём: только есть он или нет (сам пароль уходит светильнику при привязке)
    try:
        norms = json.loads(r.get("kitchen_norms") or "{}")
    except ValueError:
        norms = {}
    return {k: r[k] for k in ("id", "name", "address", "hours", "assistant", "greeting", "voice")} | \
        {"role": role, "wifi_ssid": r.get("wifi_ssid") or "", "wifi_pass_set": bool(r.get("wifi_pass")),
         "kitchen_norms": {k: norms.get(k) or m for k, _, m in KITCHEN_SHOPS}, "kitchen_shops":
             [{"key": k, "label": lab, "default": m} for k, lab, m in KITCHEN_SHOPS]}


# цеха кухни и стандартные нормы, минут (те же ключи, что в server.py KITCHEN_SHOPS): Катя считает «когда будет готово»
KITCHEN_SHOPS = (("cold", "Холодный цех (салаты, холодные закуски)", 12), ("hot", "Горячий цех", 20),
                 ("pizza", "Пицца", 15), ("sushi", "Роллы и суши", 15), ("pastry", "Десерты", 10), ("bar", "Бар", 5))
# слова цехов — те же и в том же порядке, что в server.py KITCHEN_SHOPS (check_cabinet.py сверяет): блюдо из отчёта iiko
# попадает в тот же цех, что и у Кати; ничего не подошло — горячий
KITCHEN_WORDS = (("bar", ("напит", "чай", "кофе", "коктейл", "бар", "лимонад", "сок", "вино", "пиво", "фреш", "настойк",
                          "виски", "водк", "коньяк", "ром", "джин", "текил", "вермут", "ликер", "биттер", "газиров")),
                 ("pastry", ("десерт", "морожен", "джелато", "торт", "чизкейк", "тирамису")),
                 ("sushi", ("ролл", "суши", "сашими", "сет", "гункан")),
                 ("pizza", ("пицц", "кальцоне")),
                 ("cold", ("салат", "холодн", "антипаст", "тар-тар", "тартар", "карпаччо")),
                 ("hot", ()))


def kitchen_shop(group, name):
    t = f"{group} {name}".lower().replace("ё", "е")
    return next((k for k, words in KITCHEN_WORDS if any(w in t for w in words)), "hot")


# Кабинет как приложение на телефоне (PWA): значок на экране, без рамки браузера. Значки — те же, что
# у приложения официанта (их раздаёт сервер Кати по адресу /icon-192.png). Всё здесь: автообновление
# ставит только известные ему файлы кабинета.
MANIFEST = json.dumps({
    "name": "Кабинет ресторана", "short_name": "Кабинет", "id": PREFIX + "/", "start_url": PREFIX + "/",
    "scope": PREFIX + "/", "display": "standalone", "background_color": "#f6efe5", "theme_color": "#f6efe5",
    "icons": [{"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
              {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"}],
}, ensure_ascii=False)
SERVICE_WORKER = """"use strict";
// Служба кабинета: без неё телефон не предлагает «Установить приложение». Ничего не кэширует:
// кабинет всегда показывает свежие данные с сервера.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));
self.addEventListener("fetch", () => {});
"""
LAMP_SETUP_URL = "http://192.168.4.1/pair"     # страница светильника в его собственной сети Katya-XXXX
LAMP_RE = re.compile(r"^\d{4}$")


class Handler(BaseHTTPRequestHandler):
    server_version = "cabinet"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):     # обычный журнал http.server слишком подробный
        pass

    # ---------------------------------------------------------------- ответы

    def send(self, status, body, ctype="application/json; charset=utf-8", headers=()):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")     # в адресе бывает приглашение
        for h, v in headers:
            self.send_header(h, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def client_ip(self):
        fwd = self.headers.get("X-Forwarded-For", "")
        return fwd.split(",")[-1].strip() if fwd else self.client_address[0]

    def https(self):
        return self.headers.get("X-Forwarded-Proto", "") == "https"

    def base_url(self):
        if PUBLIC_URL:
            return PUBLIC_URL
        return ("https://" if self.https() else "http://") + self.headers.get("Host", "%s:%d" % (HOST, PORT))

    def session_cookie(self, token, max_age):
        c = "%s=%s; Path=%s; HttpOnly; SameSite=Strict; Max-Age=%d" % (COOKIE, token, PREFIX, max_age)
        return c + "; Secure" if self.https() else c

    def session_token(self):
        c = SimpleCookie()
        try:
            c.load(self.headers.get("Cookie", ""))
        except Exception:
            return ""
        return c[COOKIE].value if COOKIE in c else ""

    # ---------------------------------------------------------------- приём запросов

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    def do_PUT(self):
        self.dispatch("PUT")

    def do_DELETE(self):
        self.dispatch("DELETE")

    def read_body(self, limit):
        need(len(self.raw) <= limit, "Файл слишком большой (больше %d МБ)." % (limit // 1024 // 1024 or 1),
             HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        return self.raw

    def json_body(self):
        raw = self.read_body(MAX_JSON)
        if not raw:
            return {}
        try:
            body = json.loads(raw)
        except ValueError:
            raise ApiError(HTTPStatus.BAD_REQUEST, "Неверный запрос.")
        need(isinstance(body, dict), "Неверный запрос.")
        return body

    def dispatch(self, method):
        url = urlparse(self.path)
        path = url.path
        self.raw = b""
        try:
            # тело читаем сразу целиком: иначе при ответе с ошибкой его остаток примется за следующий запрос
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_MENU:
                self.close_connection = True
                raise ApiError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Файл слишком большой (больше 10 МБ).")
            self.raw = self.rfile.read(n) if n > 0 else b""
            if method == "GET" and path in (PREFIX, PREFIX + "/", PREFIX + "/index.html"):
                if path == PREFIX:
                    return self.send(HTTPStatus.MOVED_PERMANENTLY, "", "text/plain", [("Location", PREFIX + "/")])
                with open(os.path.join(HERE, "cabinet.html"), "rb") as f:
                    return self.send(HTTPStatus.OK, f.read(), "text/html; charset=utf-8")
            if method == "GET" and path == PREFIX + "/health":
                return self.send(HTTPStatus.OK, {"ok": True})
            if method == "GET" and path == PREFIX + "/manifest.webmanifest":
                return self.send(HTTPStatus.OK, MANIFEST, "application/manifest+json")
            if method == "GET" and path == PREFIX + "/sw.js":
                return self.send(HTTPStatus.OK, SERVICE_WORKER, "application/javascript; charset=utf-8")
            if not path.startswith(PREFIX + "/api/"):
                return self.send(HTTPStatus.NOT_FOUND, {"error": "Нет такой страницы."})
            if method != "GET":
                # защита от подделки запросов с чужих сайтов: такой заголовок чужая страница без нашего
                # разрешения (CORS) поставить не может, а мы его никому не разрешаем
                need(self.headers.get("X-Cabinet") == "1", "Запрос отклонён.", HTTPStatus.FORBIDDEN)
            parts = [p for p in path[len(PREFIX + "/api/"):].split("/") if p]
            self.query = parse_qs(url.query)
            return self.api(method, parts)
        except ApiError as e:
            return self.send(e.status, {"error": e.message})
        except Exception as e:     # ошибка в программе: в журнал подробно, пользователю коротко
            log("ОШИБКА", method, path, repr(e))
            import traceback
            traceback.print_exc()
            return self.send(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Ошибка на сервере. Попробуйте ещё раз."})

    # ---------------------------------------------------------------- API

    def current_user(self):
        u = store.session_user(self.session_token())
        need(u, "Войдите в кабинет.", HTTPStatus.UNAUTHORIZED)
        return u

    def api(self, method, parts):
        head = parts[0] if parts else ""
        if head == "login" and method == "POST":
            return self.api_login()
        if head == "logout" and method == "POST":
            store.end_session(self.session_token())
            return self.send(HTTPStatus.OK, {"ok": True}, headers=[("Set-Cookie", self.session_cookie("", 0))])
        if head == "invite" and len(parts) == 1 and method == "GET":
            return self.api_invite_info()
        if head == "invite" and parts[1:] == ["accept"] and method == "POST":
            return self.api_invite_accept()
        if head == "lamp" and parts[1:] == ["claim"] and method == "POST":
            return self.api_lamp_claim()
        if head == "menu-template" and method == "GET":
            return self.send(HTTPStatus.OK, menu_check.template_bytes(),
                             "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             [("Content-Disposition", "attachment; filename=\"menu_template.xlsx\"")])

        user = self.current_user()
        if head == "watch-app" and method == "GET":
            return self.api_watch_app(parts[1:])
        if head == "me" and method == "GET":
            return self.send(HTTPStatus.OK, {
                "user": {"id": user["id"], "email": user["email"], "name": user["name"], "is_super": bool(user["is_super"])},
                "restaurants": [public_restaurant(r, r["role"] or "super") for r in store.restaurants_for(user)],
                "voices": VOICES, "finance": finance_open(user), "kitchen_iiko": finance_open(user)})
        if head == "finance" and len(parts) == 1 and method == "GET":
            return self.api_finance(user)
        if head == "finance" and parts[1:] in (["kitchen"], ["staff"], ["menu"], ["analysis"]) and method == "GET":
            return self.api_finance(user, parts[1])
        if head == "access":
            return self.api_access(method, user, parts[1:])
        if head == "restaurants" and len(parts) == 1:
            if method == "GET":
                return self.send(HTTPStatus.OK, [public_restaurant(r, r["role"] or "super")
                                                 for r in store.restaurants_for(user)])
            if method == "POST":
                return self.api_create_restaurant(user)
        if head == "r" and len(parts) >= 2 and parts[1].isdigit():
            rid = int(parts[1])
            role = store.role_in(user, rid)
            need(role and store.restaurant(rid), "Нет доступа к этому ресторану.", HTTPStatus.FORBIDDEN)
            return self.api_restaurant(method, user, rid, role, parts[2:])
        raise ApiError(HTTPStatus.NOT_FOUND, "Нет такого действия.")

    def api_watch_app(self, parts):
        """Последняя подписанная версия приложения часов (просьба Андрея 23.11.2026: ставить часы с телефона).
        Тот же файл, что часы берут для автообновления; секретов в нём нет (пароль сервера вводится на часах),
        поэтому хватает входа в кабинет. Нет файла на сервере — версия 0, кнопки нет."""
        info = watch_app_info()
        if not parts:
            return self.send(HTTPStatus.OK, {"version": info[0], "size": info[1]} if info else {"version": 0})
        need(parts == ["waiter-watch.apk"] and info, "Приложение для часов на сервере ещё не выложено.", HTTPStatus.NOT_FOUND)
        with open(WATCH_APK, "rb") as f:
            data = f.read()
        return self.send(HTTPStatus.OK, data, "application/vnd.android.package-archive",
                         [("Content-Disposition", "attachment; filename=\"waiter-watch-%d.apk\"" % info[0])])

    def api_finance(self, user, mode="report"):
        """Финансы, кухня по цехам и явки сотрудников: только владелец из настроек сервера. Остальным — как будто такого адреса нет."""
        if not finance_open(user):
            log("Финансы: отказано", user["email"], self.client_ip())
            raise ApiError(HTTPStatus.NOT_FOUND, "Нет такого действия.")
        reports = finance_reports()
        need(reports, "Связь с iiko для финансов на сервере не настроена.", HTTPStatus.SERVICE_UNAVAILABLE)
        try:
            d_from, d_to = (datetime.date.fromisoformat((self.query.get(k) or [""])[0]) for k in ("from", "to"))
        except ValueError:
            raise ApiError(HTTPStatus.BAD_REQUEST, "Укажите период: from и to в виде ГГГГ-ММ-ДД.")
        need(abs((d_to - d_from).days) < finance.MAX_DAYS, "Слишком длинный период: не больше %d дней." % finance.MAX_DAYS)
        refresh = (self.query.get("refresh") or [""])[0] == "1"
        if refresh:
            wait = int(FINANCE_REFRESH_GAP - (time.time() - finance_refreshed[0]))
            need(wait <= 0, "Данные только что обновлялись. Повторите через %d с." % max(wait, 1),
                 HTTPStatus.TOO_MANY_REQUESTS)
            finance_refreshed[0] = time.time()
        log("Финансы: открыл", {"kitchen": "кухню", "staff": "явки", "menu": "блюда", "analysis": "анализ"}.get(mode, ""), user["email"], d_from, d_to)      # только кто и период, без цифр
        try:
            build = getattr(reports, mode)
            return self.send(HTTPStatus.OK, build(d_from, d_to, refresh=refresh))
        except finance.FinanceError as e:
            log("Финансы: iiko:", e)
            raise ApiError(HTTPStatus.BAD_GATEWAY, str(e))

    def api_access(self, method, user, parts):
        """Доступ к кабинетам сотрудников: шеф, бармен, управляющий. Список, ссылка входа (новому — приглашение,
        забывшему пароль — новая ссылка, по ней задают пароль заново), убрать доступ. Только администратор сервиса."""
        need(user["is_super"], "Нет такого действия.", HTTPStatus.NOT_FOUND)
        if not parts and method == "GET":
            out = []
            for key, title, path, url in STAFF_CABINETS:
                c = {"key": key, "title": title, "path": path, "users": [], "invites": [], "error": ""}
                if not ACCESS_TOKEN:
                    c["error"] = "связь с кабинетами ещё не настроена на сервере (автообновление сделает это само)"
                else:
                    try:
                        c.update(staff_call(url, "users"))
                    except StaffDown as e:
                        c["error"] = str(e)
                out.append(c)
            return self.send(HTTPStatus.OK, {"cabinets": out})
        cab = next((c for c in STAFF_CABINETS if parts and c[0] == parts[0]), None)
        need(cab and len(parts) == 2 and parts[1] in ("invite", "remove", "cancel") and method == "POST", "Нет такого действия.",
             HTTPStatus.NOT_FOUND)
        need(ACCESS_TOKEN, "Связь с кабинетами ещё не настроена на сервере.", HTTPStatus.SERVICE_UNAVAILABLE)
        body = self.json_body()
        email = norm_email(text_field(body, "email", 200, required=True))
        need(EMAIL_RE.match(email), "Проверьте почту.")
        req = {"email": email, "by": user["email"]}
        if parts[1] == "invite":
            req.update(name=text_field(body, "name", 100), base=self.base_url())
        try:
            res = staff_call(cab[3], parts[1], req)
        except StaffDown as e:
            raise ApiError(HTTPStatus.BAD_GATEWAY, "%s: %s." % (cab[1], e))
        log("Доступ: %s %s %s (%s)" % (cab[0], {"invite": "ссылка входа", "remove": "убран", "cancel": "ссылки отменены"}[parts[1]], email, user["email"]))
        return self.send(HTTPStatus.OK, res)

    def api_login(self):
        body = self.json_body()
        email = norm_email(text_field(body, "email", 200))
        password = str(body.get("password") or "")
        keys = ["ip:" + self.client_ip(), "email:" + email]
        need(not rate_limited(keys), "Слишком много попыток. Подождите 15 минут.", HTTPStatus.TOO_MANY_REQUESTS)
        u = store.login(email, password)
        if not u:
            note_fail(keys)
            log("Вход: неверная почта или пароль", email, self.client_ip())
            raise ApiError(HTTPStatus.UNAUTHORIZED, "Неверная почта или пароль.")
        token = store.new_session(u["id"])
        log("Вход:", email)
        return self.send(HTTPStatus.OK, {"ok": True},
                         headers=[("Set-Cookie", self.session_cookie(token, 30 * 86400))])

    def api_invite_info(self):
        inv = store.invite((self.query.get("token") or [""])[0])
        need(inv, "Приглашение не найдено или уже использовано. Попросите прислать новое.", HTTPStatus.NOT_FOUND)
        return self.send(HTTPStatus.OK, {"email": inv["email"], "role": inv["role"],
                                         "restaurant": inv["restaurant_name"] or "",
                                         "user_exists": bool(store.user_by_email(inv["email"]))})

    def api_invite_accept(self):
        body = self.json_body()
        token = str(body.get("token") or "")
        inv = store.invite(token)
        need(inv, "Приглашение не найдено или уже использовано. Попросите прислать новое.", HTTPStatus.NOT_FOUND)
        password = str(body.get("password") or "")
        existing = store.user_by_email(inv["email"])
        keys = ["ip:" + self.client_ip(), "email:" + inv["email"]]
        need(not rate_limited(keys), "Слишком много попыток. Подождите 15 минут.", HTTPStatus.TOO_MANY_REQUESTS)
        if inv["role"] == "reset":
            need(existing, "Приглашение не найдено или уже использовано.", HTTPStatus.NOT_FOUND)
            need(len(password) >= 8, "Пароль: не меньше 8 символов.")
            name = existing["name"]
        elif existing:
            if not check_password(password, existing["pw_hash"]):
                note_fail(keys)
                raise ApiError(HTTPStatus.UNAUTHORIZED, "Неверный пароль. Это почта уже зарегистрирована: "
                                                        "введите пароль от кабинета.")
            name = existing["name"]
        else:
            name = text_field(body, "name", 100, required=True)
            need(len(password) >= 8, "Пароль: не меньше 8 символов.")
        u = store.accept_invite(token, name, password)
        need(u, "Приглашение не найдено или уже использовано.", HTTPStatus.NOT_FOUND)
        log("Приглашение принято:", inv["email"], inv["role"], inv["restaurant_name"] or "")
        session = store.new_session(u["id"])
        return self.send(HTTPStatus.OK, {"ok": True, "restaurant_id": inv["restaurant_id"]},
                         headers=[("Set-Cookie", self.session_cookie(session, 30 * 86400))])

    def api_lamp_claim(self):
        """Светильник после привязки с телефона: {"ticket", "lamp"} → ключ стола. Без входа в кабинет:
        билет одноразовый и короткоживущий, его выдал кабинет тому, кто вошёл."""
        body = self.json_body()
        ticket = "".join(ch for ch in str(body.get("ticket") or "").upper() if ch.isalnum())[:20]
        lamp = str(body.get("lamp") or "")
        need(LAMP_RE.match(lamp), "Неверный номер светильника.")
        keys = ["ip:" + self.client_ip()]
        need(not rate_limited(keys), "Слишком много попыток. Подождите 15 минут.", HTTPStatus.TOO_MANY_REQUESTS)
        res = store.claim_lamp(ticket, lamp)
        if not res:
            note_fail(keys)
            log("Светильник %s: билет привязки не подошёл" % lamp, self.client_ip())
            raise ApiError(HTTPStatus.NOT_FOUND, "Билет привязки не найден или устарел. Начните привязку заново.")
        log("Светильник %s привязан: ресторан %s, стол %s" % (lamp, res["restaurant_id"], res["number"]))
        return self.send(HTTPStatus.OK, {"key": res["key"], "table": res["number"], "restaurant": res["restaurant"]})

    def invite_link(self, token):
        return "%s%s/#invite=%s" % (self.base_url(), PREFIX, token)

    def api_create_restaurant(self, user):
        need(user["is_super"], "Создавать рестораны может только администратор сервиса.", HTTPStatus.FORBIDDEN)
        body = self.json_body()
        name = text_field(body, "name", 100, required=True)
        email = norm_email(text_field(body, "owner_email", 200, required=True))
        need(EMAIL_RE.match(email), "Проверьте почту владельца.")
        rid = store.create_restaurant(name)
        restaurant_dir(rid)
        token = store.create_invite(email, "owner", rid, user["id"])
        log("Создан ресторан", rid, name, "владелец", email)
        return self.send(HTTPStatus.OK, {"id": rid, "invite_link": self.invite_link(token)})

    def api_restaurant(self, method, user, rid, role, parts):
        head = parts[0] if parts else ""
        manage_people = role in ("owner", "super")
        if not parts:
            if method == "GET":
                r = store.restaurant(rid)
                active = [m for m in store.menus(rid) if m["active"]]
                return self.send(HTTPStatus.OK, {
                    "restaurant": public_restaurant(r, role),
                    "members": store.members(rid),
                    "invites": store.pending_invites(rid) if manage_people else [],
                    "counts": {"tables": len(store.tables(rid)), "waiters": len(store.waiters(rid)),
                               "lamps": sum(1 for t in store.tables(rid) if t["has_key"]),
                               "dishes": active[0]["dishes"] if active else 0}})
            if method == "PUT":
                body = self.json_body()
                fields = {}
                for k, n in (("name", 100), ("address", 200), ("hours", 200), ("assistant", 40), ("greeting", 300)):
                    if k in body:
                        fields[k] = text_field(body, k, n, required=(k == "name"))
                if "voice" in body:
                    need(body["voice"] in VOICES, "Нет такого голоса.")
                    fields["voice"] = body["voice"]
                if "wifi_ssid" in body:
                    fields["wifi_ssid"] = text_field(body, "wifi_ssid", 32)
                if body.get("wifi_pass"):     # пустое поле = пароль не менять
                    pw = str(body["wifi_pass"])
                    need(8 <= len(pw) <= 63, "Пароль Wi-Fi: от 8 до 63 символов.")
                    fields["wifi_pass"] = pw
                if body.get("wifi_open"):     # сеть без пароля
                    fields["wifi_pass"] = ""
                if any(("norm_" + k) in body for k, _, _ in KITCHEN_SHOPS):
                    norms = {}
                    for k, lab, m in KITCHEN_SHOPS:
                        v = str(body.get("norm_" + k, "")).strip()
                        if v:
                            need(v.isdigit() and 1 <= int(v) <= 180, f"{lab}: минуты от 1 до 180.")
                            if int(v) != m:
                                norms[k] = int(v)
                    fields["kitchen_norms"] = json.dumps(norms)
                store.update_restaurant(rid, fields)
                return self.send(HTTPStatus.OK, {"ok": True})

        # ---------- нормы цехов из iiko: среднее время готовки за 60 дней (только владелец финансов: его учётка отчётов)
        if head == "kitchen_iiko" and method == "POST":
            need(finance_open(user), "Нет такого действия.", HTTPStatus.NOT_FOUND)
            reports = finance_reports()
            need(reports, "Связь с отчётами iiko на сервере не настроена.", HTTPStatus.SERVICE_UNAVAILABLE)
            try:
                got = reports.cook_norms(kitchen_shop)
            except finance.FinanceError as e:
                log("Время кухни из iiko:", e)
                raise ApiError(HTTPStatus.BAD_GATEWAY, str(e))
            need(got["norms"], "В отчётах iiko нет времени готовки за %d дней: его пишет кухонный экран (KDS) или отметки "
                               "«готово» на кассе. Нормы остались прежними." % got["days"], HTTPStatus.CONFLICT)
            try:
                norms = json.loads(store.restaurant(rid).get("kitchen_norms") or "{}")
            except ValueError:
                norms = {}
            for k, _, m in KITCHEN_SHOPS:
                if k in got["norms"]:
                    v = got["norms"][k]["min"]
                    if v == m:
                        norms.pop(k, None)
                    else:
                        norms[k] = v
            store.update_restaurant(rid, {"kitchen_norms": json.dumps(norms)})
            log("Время кухни из iiko:", rid, ", ".join("%s %d мин" % (k, v["min"]) for k, v in got["norms"].items()))
            return self.send(HTTPStatus.OK, {"ok": True, "days": got["days"], "shops": [
                {"key": k, "label": lab, "min": got["norms"][k]["min"], "qty": got["norms"][k]["qty"]}
                for k, lab, _ in KITCHEN_SHOPS if k in got["norms"]],
                "missing": [lab for k, lab, _ in KITCHEN_SHOPS if k not in got["norms"]]})

        # ---------- люди: приглашения и администраторы
        if head == "invites":
            need(manage_people, "Приглашать может только владелец.", HTTPStatus.FORBIDDEN)
            if method == "POST" and len(parts) == 1:
                body = self.json_body()
                email = norm_email(text_field(body, "email", 200, required=True))
                need(EMAIL_RE.match(email), "Проверьте почту.")
                inv_role = body.get("role") or "admin"
                need(inv_role in ("admin", "owner"), "Неверная роль.")
                token = store.create_invite(email, inv_role, rid, user["id"])
                return self.send(HTTPStatus.OK, {"invite_link": self.invite_link(token)})
            if method == "DELETE" and len(parts) == 2 and parts[1].isdigit():
                store.run("DELETE FROM invites WHERE id = ? AND restaurant_id = ? AND used IS NULL", int(parts[1]), rid)
                return self.send(HTTPStatus.OK, {"ok": True})
        if head == "members" and method == "POST" and len(parts) == 3 and parts[1].isdigit() and parts[2] == "reset":
            # «Новая ссылка входа»: забыл пароль — по ссылке задаёт новый. Владелец — только тем, кто есть лишь в его ресторане
            need(manage_people, "Это может только владелец.", HTTPStatus.FORBIDDEN)
            uid = int(parts[1])
            target = store.user(uid)
            need(target and store.one("SELECT 1 FROM members WHERE user_id = ? AND restaurant_id = ?", uid, rid),
                 "Такого человека в ресторане нет.", HTTPStatus.NOT_FOUND)
            if not user["is_super"]:
                need(not target["is_super"] and not store.one(
                    "SELECT 1 FROM members WHERE user_id = ? AND restaurant_id != ?", uid, rid),
                     "У этого человека доступ и к другим ресторанам: новую ссылку входа выдаёт администратор сервиса.",
                     HTTPStatus.FORBIDDEN)
            token = store.create_invite(target["email"], "reset", rid, user["id"])
            log("Новая ссылка входа:", target["email"], "ресторан", rid, "выдал", user["email"])
            return self.send(HTTPStatus.OK, {"invite_link": self.invite_link(token)})
        if head == "members" and method == "DELETE" and len(parts) == 2 and parts[1].isdigit():
            uid = int(parts[1])
            need(manage_people or uid == user["id"], "Удалять людей может только владелец.", HTTPStatus.FORBIDDEN)
            res = store.remove_member(rid, uid)
            need(res != "last_owner", "Это единственный владелец. Сначала пригласите другого владельца.")
            return self.send(HTTPStatus.OK, {"ok": res == "ok"})

        # ---------- столы
        if head == "tables":
            return self.api_tables(method, rid, parts[1:])
        # ---------- официанты
        if head == "waiters":
            return self.api_waiters(method, rid, parts[1:])
        # ---------- меню
        if head == "menu":
            return self.api_menu(method, user, rid, parts[1:])
        # ---------- iiko (только чтение из iiko)
        if head == "iiko":
            return self.api_iiko(method, user, rid, parts[1:])
        raise ApiError(HTTPStatus.NOT_FOUND, "Нет такого действия.")

    def api_tables(self, method, rid, parts):
        if not parts:
            if method == "GET":
                return self.send(HTTPStatus.OK, store.tables(rid))
            if method == "POST":
                body = self.json_body()
                number = text_field(body, "number", TABLE_NAME_MAX, required=True)
                need(not store.one("SELECT 1 FROM tables WHERE restaurant_id = ? AND number = ?", rid, number),
                     "Стол %s уже есть." % number)
                need(len(store.tables(rid)) < 500, "Слишком много столов.")
                tid = store.add_table(rid, number, text_field(body, "zone", 50), int_field(body, "seats", 0, 100))
                return self.send(HTTPStatus.OK, {"id": tid})
        if parts == ["count"] and method == "POST":
            count = int_field(self.json_body(), "count", 1, 500)
            return self.send(HTTPStatus.OK, {"added": store.set_table_count(rid, count)})
        if parts and parts[0].isdigit():
            tid = int(parts[0])
            need(store.table(rid, tid), "Нет такого стола.", HTTPStatus.NOT_FOUND)
            if len(parts) == 1 and method == "PUT":
                body = self.json_body()
                number = text_field(body, "number", TABLE_NAME_MAX, required=True)
                other = store.one("SELECT id FROM tables WHERE restaurant_id = ? AND number = ?", rid, number)
                need(not other or other["id"] == tid, "Стол %s уже есть." % number)
                store.update_table(rid, tid, number, text_field(body, "zone", 50), int_field(body, "seats", 0, 100))
                return self.send(HTTPStatus.OK, {"ok": True})
            if len(parts) == 1 and method == "DELETE":
                store.delete_table(rid, tid)
                return self.send(HTTPStatus.OK, {"ok": True})
            if parts[1:] == ["key"] and method == "POST":
                return self.send(HTTPStatus.OK, {"device_key": store.new_table_key(rid, tid)})
            if parts[1:] == ["lamp"] and method == "POST":
                # начало привязки светильника: билет + Wi-Fi ресторана, приложение передаст их светильнику
                r = store.restaurant(rid)
                need(r["wifi_ssid"], "Сначала укажите Wi-Fi ресторана в настройках.")
                return self.send(HTTPStatus.OK, {"ticket": store.new_lamp_ticket(rid, tid), "ssid": r["wifi_ssid"],
                                                 "pass": r["wifi_pass"], "url": LAMP_SETUP_URL})
            if parts[1:] == ["lamp"] and method == "DELETE":
                store.unpair_lamp(rid, tid)
                return self.send(HTTPStatus.OK, {"ok": True})
        raise ApiError(HTTPStatus.NOT_FOUND, "Нет такого действия.")

    def waiter_fields(self, body):
        ids = body.get("table_ids") or []
        need(isinstance(ids, list) and all(isinstance(x, int) for x in ids), "Неверный список столов.")
        return text_field(body, "name", 60, required=True), text_field(body, "phone", 30), ids

    def api_waiters(self, method, rid, parts):
        if not parts:
            if method == "GET":
                return self.send(HTTPStatus.OK, store.waiters(rid))
            if method == "POST":
                name, phone, ids = self.waiter_fields(self.json_body())
                need(len(store.waiters(rid)) < 300, "Слишком много официантов.")
                wid, code = store.add_waiter(rid, name, phone, ids)
                return self.send(HTTPStatus.OK, {"id": wid, "code": code, "pin": store.new_waiter_pin(rid, wid)})
        if parts and parts[0].isdigit():
            wid = int(parts[0])
            need(store.waiter(rid, wid), "Нет такого официанта.", HTTPStatus.NOT_FOUND)
            if len(parts) == 1 and method == "PUT":
                body = self.json_body()
                name, phone, ids = self.waiter_fields(body)
                store.update_waiter(rid, wid, name, phone, body.get("active", True), ids)
                return self.send(HTTPStatus.OK, {"ok": True})
            if len(parts) == 1 and method == "DELETE":
                store.delete_waiter(rid, wid)
                return self.send(HTTPStatus.OK, {"ok": True})
            if parts[1:] == ["code"] and method == "POST":
                return self.send(HTTPStatus.OK, {"code": store.new_waiter_code(rid, wid)})
            if parts[1:] == ["pin"] and method == "POST":
                pin = self.json_body().get("pin")
                need(pin is None or isinstance(pin, str), "ПИН — ровно 4 цифры.")
                try:
                    return self.send(HTTPStatus.OK, {"pin": store.new_waiter_pin(rid, wid, pin or None)})
                except ValueError as e:
                    raise ApiError(HTTPStatus.BAD_REQUEST, str(e))
        raise ApiError(HTTPStatus.NOT_FOUND, "Нет такого действия.")

    def api_menu(self, method, user, rid, parts):
        if not parts:
            if method == "GET":
                return self.send(HTTPStatus.OK, store.menus(rid))
            if method == "POST":
                # файл приходит телом запроса как есть (без multipart), имя — в заголовке
                data = self.read_body(MAX_MENU)
                need(data, "Файл пустой.")
                original = text_field({"n": self.headers.get("X-File-Name", "")}, "n", 300)
                try:
                    original = bytes(original, "latin-1").decode("utf-8")   # заголовки приходят в latin-1
                except (UnicodeEncodeError, UnicodeDecodeError):
                    pass
                fname = "menu-%s-%d.xlsx" % (time.strftime("%Y%m%d-%H%M%S"), int(time.time() * 1000) % 1000)
                path = os.path.join(restaurant_dir(rid), fname)
                with open(path, "wb") as f:
                    f.write(data)
                rep = menu_check.check_menu(path)
                mid = store.add_menu(rid, fname, original, rep["dishes"], rep["ok"], rep, user["id"])
                log("Меню загружено: ресторан", rid, original, "блюд", rep["dishes"], "ok" if rep["ok"] else "ОШИБКИ")
                return self.send(HTTPStatus.OK, {"id": mid, "report": rep})
        if parts == ["wines"]:
            return self.api_wines(method, rid)
        if parts and parts[0].isdigit():
            m = store.menu(rid, int(parts[0]))
            need(m, "Нет такого меню.", HTTPStatus.NOT_FOUND)
            path = os.path.join(restaurant_dir(rid), m["file"])
            if parts[1:] == ["activate"] and method == "POST":
                need(m["ok"], "В меню есть ошибки: такое меню включить нельзя.")
                store.activate_menu(rid, m["id"])
                log("Меню включено: ресторан", rid, m["original_name"])
                return self.send(HTTPStatus.OK, {"ok": True})
            if parts[1:] == ["ask"] and method == "POST":
                need(m["ok"], "В меню есть ошибки.")
                question = text_field(self.json_body(), "question", 300, required=True)
                return self.send(HTTPStatus.OK, menu_check.ask_file(path, question))
            if parts[1:] == ["file"] and method == "GET":
                with open(path, "rb") as f:
                    data = f.read()
                return self.send(HTTPStatus.OK, data,
                                 "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                 [("Content-Disposition", "attachment; filename=\"menu-%d.xlsx\"" % m["id"])])
        raise ApiError(HTTPStatus.NOT_FOUND, "Нет такого действия.")


    def api_wines(self, method, rid):
        """Истории о винах включённого меню: GET — список (исходная история, своя, что сверить);
        POST {name, text} — своя история ресторана (пустой текст — вернуть исходную). Катя берёт её через 5 с."""
        need(wine_stories, "Истории о винах ещё не установлены на сервере.", HTTPStatus.NOT_FOUND)
        active = next((m for m in store.menus(rid) if m["active"]), None)
        need(active, "Сначала включите меню.")
        dishes = menu_check.load_menu(os.path.join(restaurant_dir(rid), store.menu(rid, active["id"])["file"]))
        own = os.path.join(restaurant_dir(rid), wine_stories.OWN_NAME)
        if method == "GET":
            return self.send(HTTPStatus.OK, {"wines": wine_stories.table(dishes, own)})
        if method == "POST":
            body = self.json_body()
            name = text_field(body, "name", 200, required=True)
            text = text_field(body, "text", wine_stories.MAX_TEXT)
            need(any(d.name == name and d.category == "Вино" for d in dishes), "Такого вина нет в меню.")
            need(not re.search(r"\d+\s*(руб|₽)", text), "Цену в историю не пишите: Катя называет её, только если гость спросит.")
            wine_stories.save_own(own, name, text)
            log("История вина:", "ресторан", rid, name, "своя" if text else "исходная")
            return self.send(HTTPStatus.OK, {"wines": wine_stories.table(dishes, own)})
        raise ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "Нет такого действия.")

    def api_iiko(self, method, user, rid, parts):
        """Связь с кассой iiko. Из iiko только читаем; меняется лишь база кабинета (связь, столы, официанты)."""
        client = iiko_client()
        r = store.restaurant(rid)
        if not parts and method == "GET":
            out = {"configured": bool(client), "org_id": r["iiko_org_id"], "org_name": r["iiko_org_name"],
                   "can_link": bool(user["is_super"]), "orgs": []}
            if client and user["is_super"]:
                try:
                    out["orgs"] = client.organizations()
                except iiko.IikoError as e:
                    out["error"] = str(e)
            return self.send(HTTPStatus.OK, out)
        need(client, "Ключи iiko на сервере не настроены.")
        if parts == ["link"] and method == "POST":
            # ключ iiko на сервере один на всех, поэтому связывать рестораны может только администратор сервиса
            need(user["is_super"], "Связать ресторан с iiko может только администратор сервиса.", HTTPStatus.FORBIDDEN)
            org_id = text_field(self.json_body(), "org_id", 100)
            name = ""
            if org_id:
                org = next((o for o in self.iiko_call(client.organizations) if o["id"] == org_id), None)
                need(org, "Ключ iiko не видит такого ресторана.")
                name = org["name"]
            store.set_iiko_org(rid, org_id, name)
            log("iiko: ресторан", rid, "связан с", name or "(никем)")
            return self.send(HTTPStatus.OK, {"ok": True})
        need(r["iiko_org_id"], "Ресторан ещё не связан с iiko.")
        org_id = r["iiko_org_id"]
        if parts == ["tables"] and method == "GET":
            cab = store.tables(rid)
            have = {t["number"] for t in cab}
            sections = self.iiko_call(client.sections, org_id)
            labels = set()
            for s in sections:
                for t in s["tables"]:
                    t["label"] = iiko_table_label(s["name"], t["number"])
                    t["in_cabinet"] = t["label"] in have
                    labels.add(t["label"])
            extra = [t["number"] for t in cab if t["number"] not in labels]
            return self.send(HTTPStatus.OK, {"sections": sections, "only_cabinet": extra})
        if parts == ["tables", "import"] and method == "POST":
            rows, skipped = [], []
            for s in self.iiko_call(client.sections, org_id):
                for t in s["tables"]:
                    if not t["number"]:
                        skipped.append("%s: стол без номера" % s["name"])
                        continue
                    rows.append({"id": t["id"], "number": iiko_table_label(s["name"], t["number"]),
                                 "zone": iiko_hall(s["name"])[:50], "seats": min(t["seats"], 100)})
            need(len(store.tables(rid)) + len(rows) <= 500, "Слишком много столов.")
            added, linked = store.import_iiko_tables(rid, rows)
            log("iiko: столы ресторана", rid, "добавлено", added, "связано", linked)
            return self.send(HTTPStatus.OK, {"added": added, "linked": linked, "skipped": skipped})
        if parts == ["menu"] and method == "GET":
            return self.send(HTTPStatus.OK, self.iiko_menu_compare(client, rid, org_id))
        if parts == ["waiters"] and method == "GET":
            people = self.iiko_call(client.employees, org_id)
            cab = store.waiters(rid)
            linked = {w["iiko_id"] for w in cab if w["iiko_id"]}
            names = {w["name"].strip().lower() for w in cab}
            for p in people:
                p["in_cabinet"] = p["id"] in linked or p["name"].strip().lower() in names
                p["waiter"] = "официант" in p["role"].lower()     # отметить по умолчанию
            ids = {p["id"] for p in people}
            gone = [w["name"] for w in cab if w["iiko_id"] and w["iiko_id"] not in ids and w["active"]]
            return self.send(HTTPStatus.OK, {"people": people, "gone": gone})
        if parts == ["waiters", "import"] and method == "POST":
            body = self.json_body()
            want = body.get("ids")
            need(isinstance(want, list) and all(isinstance(x, str) for x in want), "Не выбраны сотрудники.")
            people = self.iiko_call(client.employees, org_id)
            ids = {p["id"] for p in people}
            pick = [{"id": p["id"], "name": p["name"][:60]} for p in people if p["id"] in set(want)]
            have = {w["iiko_id"] for w in store.waiters(rid)}
            need(len(store.waiters(rid)) + sum(p["id"] not in have for p in pick) <= 300, "Слишком много официантов.")
            # пустой ответ iiko — скорее сбой, чем все уволены: тогда никого не выключаем
            gone = [w["iiko_id"] for w in store.waiters(rid) if w["iiko_id"] and w["iiko_id"] not in ids] if ids else []
            added, linked, off = store.import_iiko_waiters(rid, pick, gone)
            log("iiko: официанты ресторана", rid, "добавлено", len(added), "связано", linked, "выключено", off)
            return self.send(HTTPStatus.OK, {"added": added, "linked": linked, "off": off})
        raise ApiError(HTTPStatus.NOT_FOUND, "Нет такого действия.")

    def iiko_call(self, fn, *args):
        try:
            return fn(*args)
        except iiko.IikoError as e:
            raise ApiError(HTTPStatus.BAD_GATEWAY, str(e))

    def iiko_menu_compare(self, client, rid, org_id):
        """Сравнение меню iiko с включённым меню Кати и стоп-лист iiko. Ничего не меняет."""
        source, dishes = self.iiko_call(client.menu, org_id)
        stop = self.iiko_call(client.stop_list, org_id)
        by_id = {d["id"]: d for d in dishes}
        katya = []
        active = [m for m in store.menus(rid) if m["active"]]
        if active:
            m = store.menu(rid, active[0]["id"])
            katya = [{"name": d.name, "price": d.price}
                     for d in menu_check.load_menu(os.path.join(restaurant_dir(rid), m["file"]))]
        ik = {norm_name(d["name"]): d for d in dishes}
        kt = {norm_name(d["name"]): d for d in katya}
        price_diff = []
        for k in sorted(set(ik) & set(kt)):
            pi, pk = ik[k]["price"], kt[k]["price"]
            if pi is not None and pk and abs(float(pi) - float(pk)) >= 1:
                price_diff.append({"name": kt[k]["name"], "iiko": pi, "katya": pk})
        limit = 300
        return {
            "source": source, "iiko_count": len(dishes), "katya_count": len(katya), "has_katya_menu": bool(active),
            "matched": len(set(ik) & set(kt)),
            "only_iiko": [ik[k] for k in sorted(set(ik) - set(kt))][:limit],
            "only_katya": [kt[k] for k in sorted(set(kt) - set(ik))][:limit],
            "price_diff": price_diff[:limit],
            # позиции стоп-листа, которых нет в меню (ингредиенты, напитки), только считаем
            "stop": sorted(({"name": by_id[p]["name"], "balance": b} for p, b in stop.items() if p in by_id),
                           key=lambda x: x["name"])[:limit],
            "stop_other": sum(1 for p in stop if p not in by_id),
        }


def make_server(host=HOST, port=PORT, data=None):
    global store, DATA
    if data:
        DATA = data
    store = Store(os.path.join(DATA, "cabinet.db"))
    return ThreadingHTTPServer((host, port), Handler)


def main(argv):
    global store
    if len(argv) >= 2 and argv[0] == "invite-super":
        email = norm_email(argv[1])
        if not EMAIL_RE.match(email):
            sys.exit("Укажите почту:  python3 cabinet.py invite-super почта@пример.ру")
        store = Store(os.path.join(DATA, "cabinet.db"))
        token = store.create_invite(email, "super")
        base = PUBLIC_URL or "http://%s:%d" % (HOST, PORT)
        print("Ссылка-приглашение администратора сервиса (действует 7 дней, одна на почту):")
        print("%s%s/#invite=%s" % (base, PREFIX, token))
        return
    if argv:
        sys.exit(__doc__)
    srv = make_server()
    log("Кабинет ресторанов: http://%s:%d%s/  база %s" % (HOST, PORT, PREFIX, store.path))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main(sys.argv[1:])

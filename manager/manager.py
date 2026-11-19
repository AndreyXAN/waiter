"""
Кабинет управляющего: отчёты ресторана из iiko — сводка, удаления, «Контроль»; результаты игры-тренажёра
официантов (вкладка «Игра», база игры quiz/ — только чтение). Только для управляющего
и владельца: отдельный сайт со своим входом, не связан ни с кабинетом ресторана, ни с приложением официанта.

Это отдельная служба (waiter-manager) рядом с сервером Кати и кабинетом. Работает за тем же Caddy по адресу
https://сервер/manager/ . Данные iiko только читает (reports.py).

Запуск:
    python3 manager.py                        сервер (по умолчанию 127.0.0.1:8780)
    python3 manager.py invite ПОЧТА [ИМЯ]     ссылка-приглашение (одноразовая, 7 дней): по ней задают пароль
    python3 manager.py users                  кто имеет доступ
    python3 manager.py remove ПОЧТА           убрать доступ (и выйти на всех устройствах)

Настройки через переменные окружения:
    MANAGER_HOST, MANAGER_PORT  адрес и порт, по умолчанию 127.0.0.1 и 8780
    MANAGER_DATA                папка базы и сохранённых дней iiko, по умолчанию ./manager_data
    PUBLIC_URL                  внешний адрес (https://...), для ссылок-приглашений
    IIKO_SERVER_*               сервер iiko ресторана, см. reports.py
    QUIZ_DIR, QUIZ_DB           папка и база игры-тренажёра, по умолчанию ../quiz и ../quiz/quiz_data/quiz.db
    QUIZ_URL, QUIZ_INTERNAL_TOKEN  служба игры на этой машине и общий секрет: приглашения официантов в игру
"""
import datetime
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import urllib.error
import urllib.request
from urllib.parse import parse_qs, urlparse

import reports

HERE = os.path.dirname(os.path.abspath(__file__))
HOST = os.environ.get("MANAGER_HOST", "127.0.0.1")
PORT = int(os.environ.get("MANAGER_PORT", "8780"))
DATA = os.environ.get("MANAGER_DATA", os.path.join(HERE, "manager_data"))
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")
PREFIX = "/manager"
COOKIE = "mgr_session"
SESSION_DAYS = 30
INVITE_DAYS = 7
MAX_JSON = 16 * 1024
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
LOGIN_FAILS = {}            # ip или почта -> [время неудачных попыток]
LOGIN_LIMIT = (10, 900)     # не больше 10 неудачных попыток за 15 минут
QUIZ_DIR = os.environ.get("QUIZ_DIR", os.path.join(HERE, "..", "quiz"))
QUIZ_DB = os.environ.get("QUIZ_DB", os.path.join(QUIZ_DIR, "quiz_data", "quiz.db"))
QUIZ_URL = os.environ.get("QUIZ_URL", "http://127.0.0.1:8800").rstrip("/")
QUIZ_TOKEN = os.environ.get("QUIZ_INTERNAL_TOKEN", "")
# кабинет ресторана (экран «Доступ» у администратора сервиса) управляет входом сюда: только с этой машины, с общим секретом
# из /etc/waiter/access-internal.env (его создаёт и подключает службам waiter-deploy.sh, setup_access)
ACCESS_TOKEN = os.environ.get("ACCESS_INTERNAL_TOKEN", "")
REFRESH_GAP = 60            # «Обновить данные» не чаще раза в минуту: каждый поход в iiko занимает лицензию

db = None
IIKO = None                 # сервер iiko (только чтение); из окружения, проверка подставляет свой
last_refresh = [0.0]


def log(*args):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *args, flush=True)


def sha(s):
    return hashlib.sha256(s.encode()).hexdigest()


def hash_password(pw):
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return "scrypt$%s$%s" % (salt.hex(), h.hex())


def check_password(pw, stored):
    try:
        kind, salt, h = stored.split("$")
        got = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1, dklen=32)
    except (ValueError, AttributeError):
        return False
    return kind == "scrypt" and hmac.compare_digest(got.hex(), h)


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, email TEXT NOT NULL UNIQUE, name TEXT NOT NULL DEFAULT '',
                                  pw_hash TEXT NOT NULL, created INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS invites (token_hash TEXT PRIMARY KEY, email TEXT NOT NULL, name TEXT NOT NULL DEFAULT '',
                                    expires INTEGER NOT NULL, used INTEGER);
CREATE TABLE IF NOT EXISTS sessions (token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL, expires INTEGER NOT NULL);
"""


class Db:
    def __init__(self, path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.path = path
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        with self.lock:
            self.conn.executescript(SCHEMA)
            self.conn.commit()

    def run(self, sql, *args):
        with self.lock:
            cur = self.conn.execute(sql, args)
            self.conn.commit()
            return cur

    def one(self, sql, *args):
        with self.lock:
            r = self.conn.execute(sql, args).fetchone()
        return dict(r) if r else None

    def all(self, sql, *args):
        with self.lock:
            return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def invite(self, email, name=""):
        token = secrets.token_urlsafe(24)
        self.run("UPDATE invites SET used = ? WHERE email = ? AND used IS NULL", int(time.time()), email)
        self.run("INSERT INTO invites (token_hash, email, name, expires) VALUES (?, ?, ?, ?)",
                 sha(token), email, name, int(time.time()) + INVITE_DAYS * 86400)
        return token

    def invite_by_token(self, token):
        return self.one("SELECT * FROM invites WHERE token_hash = ? AND used IS NULL AND expires > ?",
                        sha(token or ""), int(time.time()))

    def accept(self, token, name, password):
        inv = self.invite_by_token(token)
        if not inv:
            return None
        self.run("UPDATE invites SET used = ? WHERE token_hash = ?", int(time.time()), sha(token))
        h = hash_password(password)
        if self.one("SELECT 1 FROM users WHERE email = ?", inv["email"]):
            self.run("UPDATE users SET pw_hash = ?, name = ? WHERE email = ?", h, name, inv["email"])
        else:
            self.run("INSERT INTO users (email, name, pw_hash, created) VALUES (?, ?, ?, ?)",
                     inv["email"], name, h, int(time.time()))
        return self.one("SELECT * FROM users WHERE email = ?", inv["email"])

    def login(self, email, password):
        u = self.one("SELECT * FROM users WHERE email = ?", email)
        return u if u and check_password(password, u["pw_hash"]) else None

    def new_session(self, uid):
        token = secrets.token_urlsafe(32)
        self.run("DELETE FROM sessions WHERE expires < ?", int(time.time()))
        self.run("INSERT INTO sessions (token_hash, user_id, expires) VALUES (?, ?, ?)",
                 sha(token), uid, int(time.time()) + SESSION_DAYS * 86400)
        return token

    def session_user(self, token):
        if not token:
            return None
        return self.one("SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id "
                        "WHERE s.token_hash = ? AND s.expires > ?", sha(token), int(time.time()))

    def end_session(self, token):
        self.run("DELETE FROM sessions WHERE token_hash = ?", sha(token or ""))

    def remove(self, email):
        u = self.one("SELECT id FROM users WHERE email = ?", email)
        if u:
            self.run("DELETE FROM sessions WHERE user_id = ?", u["id"])
            self.run("DELETE FROM users WHERE id = ?", u["id"])
        self.run("UPDATE invites SET used = ? WHERE email = ? AND used IS NULL", int(time.time()), email)
        return bool(u)


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def need(cond, message, status=HTTPStatus.BAD_REQUEST):
    if not cond:
        raise ApiError(status, message)


def password_of(body):
    """Пароль без пробелов по краям: клавиатура телефона и автозаполнение добавляют пробел в конце,
    а под точками его не видно. Так же и при задании пароля, поэтому вход совпадает."""
    return str(body.get("password") or "").strip()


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


def iiko_reports():
    global IIKO
    if IIKO is None:
        IIKO = reports.from_env() or False
    return reports.Reports(IIKO, os.path.join(DATA, "iiko-days")) if IIKO else None


class Handler(BaseHTTPRequestHandler):
    server_version = "manager"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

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

    def session_cookie(self, token, max_age):
        c = "%s=%s; Path=%s; HttpOnly; SameSite=Strict; Max-Age=%d" % (COOKIE, token, PREFIX, max_age)
        return c + "; Secure" if self.headers.get("X-Forwarded-Proto", "") == "https" else c

    def session_token(self):
        c = SimpleCookie()
        try:
            c.load(self.headers.get("Cookie", ""))
        except Exception:
            return ""
        return c[COOKIE].value if COOKIE in c else ""

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    def json_body(self):
        if not self.raw:
            return {}
        try:
            body = json.loads(self.raw)
        except ValueError:
            raise ApiError(HTTPStatus.BAD_REQUEST, "Неверный запрос.")
        need(isinstance(body, dict), "Неверный запрос.")
        return body

    def dispatch(self, method):
        url = urlparse(self.path)
        path = url.path
        self.raw = b""
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_JSON:
                self.close_connection = True
                raise ApiError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Слишком большой запрос.")
            self.raw = self.rfile.read(n) if n > 0 else b""
            if method == "GET" and path in (PREFIX, PREFIX + "/", PREFIX + "/index.html"):
                if path == PREFIX:
                    return self.send(HTTPStatus.MOVED_PERMANENTLY, "", "text/plain", [("Location", PREFIX + "/")])
                with open(os.path.join(HERE, "manager.html"), "rb") as f:
                    return self.send(HTTPStatus.OK, f.read(), "text/html; charset=utf-8")
            if method == "GET" and path == PREFIX + "/health":
                return self.send(HTTPStatus.OK, {"ok": True})
            if path.startswith(PREFIX + "/internal/"):
                return self.internal(method, path[len(PREFIX + "/internal/"):].strip("/"))
            need(path.startswith(PREFIX + "/api/"), "Нет такой страницы.", HTTPStatus.NOT_FOUND)
            if method != "GET":
                # защита от подделки запросов с чужих сайтов: такой заголовок чужая страница поставить не может
                need(self.headers.get("X-Manager") == "1", "Запрос отклонён.", HTTPStatus.FORBIDDEN)
            self.query = parse_qs(url.query)
            return self.api(method, path[len(PREFIX + "/api/"):].strip("/"))
        except ApiError as e:
            return self.send(e.status, {"error": e.message})
        except Exception as e:     # ошибка в программе: в журнал подробно, пользователю коротко
            log("ОШИБКА", method, path, repr(e))
            import traceback
            traceback.print_exc()
            return self.send(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Ошибка на сервере. Попробуйте ещё раз."})

    def internal(self, method, what):
        """Для кабинета ресторана (экран «Доступ»): кто входит сюда, приглашения, новая ссылка входа, убрать доступ.
        Только прямо с этой машины (не через Caddy) и только с общим секретом ACCESS_INTERNAL_TOKEN."""
        need(ACCESS_TOKEN and not self.headers.get("X-Forwarded-For") and self.client_address[0] == "127.0.0.1"
             and hmac.compare_digest(self.headers.get("X-Access-Internal", ""), ACCESS_TOKEN),
             "Нет такой страницы.", HTTPStatus.NOT_FOUND)
        if what == "users" and method == "GET":
            users = db.all("SELECT u.id, u.email, u.name, u.created, (SELECT MAX(expires) FROM sessions s WHERE s.user_id = u.id) "
                           "AS last FROM users u ORDER BY u.id")
            known = {u["email"] for u in users}
            return self.send(HTTPStatus.OK, {
                "users": [{"email": u["email"], "name": u["name"], "created": u["created"], "owner": False,
                           "seen": u["last"] - SESSION_DAYS * 86400 if u["last"] else None} for u in users],
                "invites": [{"email": i["email"], "name": i["name"], "expires": i["expires"], "user": i["email"] in known}
                            for i in db.all("SELECT email, name, MAX(expires) AS expires FROM invites WHERE used IS NULL "
                                            "AND expires > ? GROUP BY email ORDER BY email", int(time.time()))]})
        body = self.json_body() if method == "POST" else {}
        email = str(body.get("email") or "").strip().lower()[:200]
        by = str(body.get("by") or "")[:200]
        if what == "invite" and method == "POST":
            need(EMAIL_RE.match(email), "Укажите почту.")
            base = str(body.get("base") or "")      # адрес, по которому открыт кабинет ресторана, если PUBLIC_URL не задан
            base = base if re.fullmatch(r"https?://[A-Za-z0-9.\-:]{1,200}", base) else "http://%s:%d" % (HOST, PORT)
            token = db.invite(email, str(body.get("name") or "").strip()[:100])
            log("Ссылка входа из кабинета ресторана: %s (выдал %s)" % (email, by))
            return self.send(HTTPStatus.OK, {"link": "%s%s/#invite=%s" % ((PUBLIC_URL or base).rstrip("/"), PREFIX, token),
                                             "days": INVITE_DAYS})
        if what == "cancel" and method == "POST":      # отменить неиспользованные ссылки входа, сам доступ не трогая
            db.run("UPDATE invites SET used = ? WHERE email = ? AND used IS NULL", int(time.time()), email)
            log("Ссылки входа отменены из кабинета ресторана: %s (%s)" % (email, by))
            return self.send(HTTPStatus.OK, {"ok": True})
        if what == "remove" and method == "POST":
            gone = db.remove(email)
            log("Доступ убран из кабинета ресторана: %s (убрал %s)" % (email, by))
            return self.send(HTTPStatus.OK, {"ok": True, "user": gone})
        raise ApiError(HTTPStatus.NOT_FOUND, "Нет такого действия.")

    def api(self, method, what):
        if what == "login" and method == "POST":
            return self.api_login()
        if what == "logout" and method == "POST":
            db.end_session(self.session_token())
            return self.send(HTTPStatus.OK, {"ok": True}, headers=[("Set-Cookie", self.session_cookie("", 0))])
        if what == "invite" and method == "GET":
            inv = db.invite_by_token((self.query.get("token") or [""])[0])
            need(inv, "Приглашение не найдено или уже использовано. Попросите новое.", HTTPStatus.NOT_FOUND)
            return self.send(HTTPStatus.OK, {"email": inv["email"], "name": inv["name"]})
        if what == "invite/accept" and method == "POST":
            return self.api_accept()
        user = db.session_user(self.session_token())
        need(user, "Войдите в кабинет.", HTTPStatus.UNAUTHORIZED)
        if what == "me" and method == "GET":
            return self.send(HTTPStatus.OK, {"name": user["name"], "email": user["email"], "iiko": bool(iiko_reports())})
        if what == "report" and method == "GET":
            return self.api_report()
        if what == "quiz" and method == "GET":
            return self.api_quiz()
        if what == "quiz/staff" and method == "GET":
            return self.send(HTTPStatus.OK, quiz_call("staff" + ("?refresh=1" if (self.query.get("refresh") or [""])[0] == "1" else "")))
        if what in ("quiz/invite", "quiz/remove") and method == "POST":
            iid = str(self.json_body().get("id") or "")[:100]
            need(iid, "Не выбран сотрудник.")
            res = quiz_call(what.split("/")[1], {"id": iid})
            log("Игра: %s %s (%s)" % ("приглашение" if what == "quiz/invite" else "убран игрок", iid, user["email"]))
            return self.send(HTTPStatus.OK, res)
        if what == "quiz/gold" and method == "GET":
            return self.send(HTTPStatus.OK, quiz_call("gold"))
        if what in ("quiz/gold/add", "quiz/gold/skip", "quiz/gold/remove") and method == "POST":
            body = self.json_body()
            try:
                args = {k: int(body.get(k)) for k in (("id",) if what.endswith("remove") else ("game_id", "n"))}
            except (TypeError, ValueError):
                raise ApiError(HTTPStatus.BAD_REQUEST, "Не выбран ответ.")
            if what.endswith("add"):
                args["text"] = str(body.get("text") or "")[:2000]
            res = quiz_call(what[len("quiz/"):], args)
            log("Игра: образец для Кати %s %s (%s)" % (what.rsplit("/", 1)[1], args.get("id") or
                                                       "%s/%s" % (args["game_id"], args["n"]), user["email"]))
            return self.send(HTTPStatus.OK, res)
        raise ApiError(HTTPStatus.NOT_FOUND, "Нет такого действия.")

    def api_login(self):
        body = self.json_body()
        email = str(body.get("email") or "").strip().lower()[:200]
        keys = ["ip:" + self.client_ip(), "email:" + email]
        need(not rate_limited(keys), "Слишком много попыток. Подождите 15 минут.", HTTPStatus.TOO_MANY_REQUESTS)
        u = db.login(email, password_of(body))
        if not u:
            note_fail(keys)
            log("Вход: неверная почта или пароль", email, self.client_ip())
            raise ApiError(HTTPStatus.UNAUTHORIZED, "Неверная почта или пароль.")
        log("Вход:", email)
        return self.send(HTTPStatus.OK, {"ok": True},
                         headers=[("Set-Cookie", self.session_cookie(db.new_session(u["id"]), SESSION_DAYS * 86400))])

    def api_accept(self):
        body = self.json_body()
        keys = ["ip:" + self.client_ip()]
        need(not rate_limited(keys), "Слишком много попыток. Подождите 15 минут.", HTTPStatus.TOO_MANY_REQUESTS)
        password = password_of(body)
        name = str(body.get("name") or "").strip()[:100]
        need(name, "Укажите имя.")
        need(len(password) >= 10, "Пароль: не меньше 10 символов.")
        u = db.accept(str(body.get("token") or ""), name, password)
        if not u:
            note_fail(keys)
            raise ApiError(HTTPStatus.NOT_FOUND, "Приглашение не найдено или уже использовано. Попросите новое.")
        log("Приглашение принято:", u["email"])
        return self.send(HTTPStatus.OK, {"ok": True},
                         headers=[("Set-Cookie", self.session_cookie(db.new_session(u["id"]), SESSION_DAYS * 86400))])

    def api_report(self):
        rep = iiko_reports()
        need(rep, "Связь с iiko на сервере не настроена.")
        try:
            d_from, d_to = (datetime.date.fromisoformat((self.query.get(k) or [""])[0]) for k in ("from", "to"))
        except ValueError:
            raise ApiError(HTTPStatus.BAD_REQUEST, "Укажите период: from и to в виде ГГГГ-ММ-ДД.")
        need(abs((d_to - d_from).days) < reports.MAX_DAYS, "Слишком длинный период: не больше %d дней." % reports.MAX_DAYS)
        refresh = (self.query.get("refresh") or [""])[0] == "1"
        if refresh:
            wait = int(REFRESH_GAP - (time.time() - last_refresh[0]))
            need(wait <= 0, "Данные только что обновлялись. Повторите через %d с." % max(wait, 1),
                 HTTPStatus.TOO_MANY_REQUESTS)
            last_refresh[0] = time.time()
        try:
            return self.send(HTTPStatus.OK, rep.report(d_from, d_to, refresh=refresh))
        except reports.ReportsError as e:
            log("Отчёты iiko:", e)
            raise ApiError(HTTPStatus.BAD_GATEWAY, str(e))

    def api_quiz(self):
        """Игра-тренажёр: таблица месяца и законченные игры (?month=ГГГГ-ММ) или разбор одной игры (?game=id)."""
        if QUIZ_DIR not in sys.path:
            sys.path.insert(0, QUIZ_DIR)
        try:
            import rating
        except ImportError:
            rating = None
        need(rating and os.path.exists(QUIZ_DB), "Игра-тренажёр ещё не установлена или в неё ещё никто не играл.",
             HTTPStatus.NOT_FOUND)
        con = rating.connect_ro(QUIZ_DB)
        try:
            gid = (self.query.get("game") or [""])[0]
            if gid:
                g = rating.game(con, int(gid)) if gid.isdigit() else None
                need(g and g["status"] == "done", "Игра не найдена.", HTTPStatus.NOT_FOUND)
                return self.send(HTTPStatus.OK, g)
            month = (self.query.get("month") or [""])[0] or time.strftime("%Y-%m")
            need(re.match(r"^\d{4}-\d{2}$", month), "Неверный месяц.")
            months = sorted(set(rating.months(con)) | {time.strftime("%Y-%m")}, reverse=True)
            return self.send(HTTPStatus.OK, {"month": month, "months": months, "table": rating.table(con, month),
                                             "games": rating.games(con, month)})
        except sqlite3.Error as e:
            log("База игры:", e)
            raise ApiError(HTTPStatus.SERVICE_UNAVAILABLE, "База игры сейчас не читается. Повторите через минуту.")
        finally:
            con.close()


def quiz_call(what, body=None):
    """Запрос к службе игры на этой машине (приглашения): ответ или ApiError с её текстом."""
    need(QUIZ_TOKEN, "Приглашения в игру не настроены: запустите установку игры ещё раз (quiz/deploy/install.sh).",
         HTTPStatus.SERVICE_UNAVAILABLE)
    req = urllib.request.Request(QUIZ_URL + "/quiz/internal/" + what, method="POST" if body is not None else "GET",
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"X-Quiz-Internal": QUIZ_TOKEN, "X-Quiz": "1", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("error")
        except ValueError:
            msg = ""
        raise ApiError(e.code if e.code in (400, 404, 502) else HTTPStatus.BAD_GATEWAY, msg or "Игра ответила ошибкой %d." % e.code)
    except (OSError, ValueError) as e:
        log("Игра не отвечает:", e)
        raise ApiError(HTTPStatus.BAD_GATEWAY, "Служба игры не отвечает. Повторите через минуту.")


def make_server(host=HOST, port=PORT, data=None):
    global db, DATA
    if data:
        DATA = data
    db = Db(os.path.join(DATA, "manager.db"))
    return ThreadingHTTPServer((host, port), Handler)


def main(argv):
    global db
    if argv and argv[0] in ("invite", "users", "remove"):
        db = Db(os.path.join(DATA, "manager.db"))
        if argv[0] == "users":
            for u in db.all("SELECT email, name, created FROM users ORDER BY id"):
                print(u["email"], "·", u["name"], "·", time.strftime("%d.%m.%Y", time.localtime(u["created"])))
            return
        email = (argv[1] if len(argv) > 1 else "").strip().lower()
        if not EMAIL_RE.match(email):
            sys.exit("Укажите почту:  python3 manager.py %s почта@пример.ру" % argv[0])
        if argv[0] == "remove":
            print("Доступ убран." if db.remove(email) else "Такого пользователя нет (приглашения отменены).")
            return
        token = db.invite(email, " ".join(argv[2:])[:100])
        print("Ссылка-приглашение в кабинет управляющего (одноразовая, действует %d дней):" % INVITE_DAYS)
        print("%s%s/#invite=%s" % (PUBLIC_URL or "http://%s:%d" % (HOST, PORT), PREFIX, token))
        return
    if argv:
        sys.exit(__doc__)
    srv = make_server()
    log("Кабинет управляющего: http://%s:%d%s/  база %s" % (HOST, PORT, PREFIX, db.path))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main(sys.argv[1:])

"""
Кабинет шеф-повара: остатки склада кухни из iiko, вопросы голосом («что по рыбе?», «сколько сёмги?»),
движения товара («когда последний приход филе?»), разбор «почему минус» и закупка по поставщикам.
Отдельный сайт со своим входом по приглашению, не связан ни с кабинетом управляющего, ни с приложением официанта.

Это отдельная служба (waiter-chef) рядом с сервером Кати. Работает за тем же Caddy по адресу https://сервер/chef/ .
iiko только читает (stock.py). ИИ лишь понимает вопрос (brain.py); количество в ответе — всегда из iiko.
Разметка товаров по видам (рыба, мясо…) хранится только здесь, в базе кабинета; в iiko ничего не пишется.

Запуск:
    python3 chef.py                        сервер (по умолчанию 127.0.0.1:8790)
    python3 chef.py invite ПОЧТА [ИМЯ]     ссылка-приглашение (одноразовая, 7 дней): по ней задают пароль
    python3 chef.py users                  кто имеет доступ
    python3 chef.py remove ПОЧТА           убрать доступ (и выйти на всех устройствах)

Настройки через переменные окружения:
    CHEF_HOST, CHEF_PORT   адрес и порт, по умолчанию 127.0.0.1 и 8790
    CHEF_DATA              папка базы, по умолчанию ./chef_data
    PUBLIC_URL             внешний адрес (https://...), для ссылок-приглашений
    IIKO_SERVER_*          сервер iiko ресторана, см. stock.py
    YC_*, GIGACHAT_*       ИИ и распознавание речи, см. brain.py и speech.py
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
from urllib.parse import parse_qs, urlparse

import brain
import speech
import stock

HERE = os.path.dirname(os.path.abspath(__file__))
HOST = os.environ.get("CHEF_HOST", "127.0.0.1")
PORT = int(os.environ.get("CHEF_PORT", "8790"))
DATA = os.environ.get("CHEF_DATA", os.path.join(HERE, "chef_data"))
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")
PREFIX = "/chef"
COOKIE = "chef_session"
SESSION_DAYS = 90             # телефон на кухне: входить заново раз в три месяца
INVITE_DAYS = 7
MAX_JSON = 16 * 1024
RATE = 16000                  # звук с телефона: PCM 16 бит моно 16 кГц
MAX_AUDIO = RATE * 2 * speech.MAX_SECONDS
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
LOGIN_FAILS = {}            # ip или почта -> [время неудачных попыток]
LOGIN_LIMIT = (10, 900)     # не больше 10 неудачных попыток за 15 минут
REFRESH_GAP = 60            # «Обновить» не чаще раза в минуту: каждый поход в iiko занимает лицензию
MAX_PRODUCTS = 4            # движения и разбор — не больше 4 товаров за раз, иначе просим уточнить

db = None
CACHE = None                # остатки iiko (только чтение); из окружения, проверка подставляет свой
BRAIN = None
RECOGNIZE = speech.recognize
last_refresh = [0.0]
classifying = threading.Lock()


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
CREATE TABLE IF NOT EXISTS kinds (product_id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL,
                                  by_chef INTEGER NOT NULL DEFAULT 0, updated INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS asks (id INTEGER PRIMARY KEY, ts INTEGER NOT NULL, user_id INTEGER, question TEXT NOT NULL,
                                 voice INTEGER NOT NULL DEFAULT 0, model TEXT NOT NULL DEFAULT '', found INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS purchases (user_id INTEGER PRIMARY KEY, ts INTEGER NOT NULL, data TEXT NOT NULL);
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

    # ---- виды товаров (разметка: ИИ один раз, шеф может поправить)
    def kinds(self):
        return {r["product_id"]: r["kind"] for r in self.all("SELECT product_id, kind FROM kinds")}

    def set_kind(self, pid, name, kind, by_chef):
        if not by_chef and self.one("SELECT 1 FROM kinds WHERE product_id = ? AND by_chef = 1", pid):
            return            # поправку шефа ИИ не перетирает
        self.run("INSERT INTO kinds (product_id, name, kind, by_chef, updated) VALUES (?, ?, ?, ?, ?) "
                 "ON CONFLICT(product_id) DO UPDATE SET name = excluded.name, kind = excluded.kind, "
                 "by_chef = excluded.by_chef, updated = excluded.updated", pid, name, kind, int(by_chef), int(time.time()))

    # ---- закупка: последняя на экране шефа, её можно править
    def purchase(self, uid):
        r = self.one("SELECT data FROM purchases WHERE user_id = ?", uid)
        return json.loads(r["data"]) if r else None

    def save_purchase(self, uid, data):
        self.run("INSERT INTO purchases (user_id, ts, data) VALUES (?, ?, ?) ON CONFLICT(user_id) DO UPDATE SET "
                 "ts = excluded.ts, data = excluded.data", uid, int(time.time()), json.dumps(data, ensure_ascii=False))


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def need(cond, message, status=HTTPStatus.BAD_REQUEST):
    if not cond:
        raise ApiError(status, message)


def password_of(body):
    """Пароль без пробелов по краям: клавиатура телефона и автозаполнение добавляют пробел в конце."""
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


def cache():
    global CACHE
    if CACHE is None:
        srv = stock.from_env()
        CACHE = stock.Cache(srv) if srv else False
    return CACHE or None


def ai():
    global BRAIN
    if BRAIN is None:
        BRAIN = brain.Brain(brain.load_models(), log=log)
    return BRAIN


def classify_new(items):
    """Новые товары без вида раскладывает ИИ, в фоне и по одному заходу за раз."""
    known = db.kinds()
    new = [i for i in items if i["id"] not in known]
    if not new or not ai().models or not classifying.acquire(blocking=False):
        return None

    def work():
        try:
            got = ai().classify([i["name"] for i in new])
            by_name = {i["name"]: i for i in new}
            for name, kind in got.items():
                db.set_kind(by_name[name]["id"], name, kind, False)
            log("Разметка: %d из %d новых товаров" % (len(got), len(new)))
        except Exception as e:
            log("ОШИБКА разметки:", repr(e))
        finally:
            classifying.release()

    t = threading.Thread(target=work, daemon=True)
    t.start()
    return t


def stock_now(refresh=False):
    c = cache()
    need(c, "Связь с iiko на сервере не настроена.")
    try:
        data = c.get(refresh)
    except stock.StockError as e:
        log("Остатки iiko:", e)
        raise ApiError(HTTPStatus.BAD_GATEWAY, str(e))
    classify_new(data["items"])
    return data


def from_iiko(fn, *args):
    """Запрос движений в iiko: её ошибка — понятный текст шефу."""
    try:
        return fn(*args)
    except stock.StockError as e:
        log("Движения iiko:", e)
        raise ApiError(HTTPStatus.BAD_GATEWAY, str(e))


def product_answer(picked, days, want_why, data):
    """Движения товаров и, если просят, разбор «почему не хватает»; один поход в iiko на всех."""
    rows, inventories = from_iiko(cache().moves, [i["raw"] for i in picked])
    today = datetime.date.today()
    out = []
    for item in picked:
        rs = stock.clean(rows, item["raw"])
        rep = stock.report(item, rs, days, today)
        if want_why and item["amount"] <= 0:
            rep["why"] = stock.why(item, rs, data["items"], inventories, today)
        out.append(rep)
    return {"type": "why" if want_why else "moves", "reports": out, "days": days, "updated": data["updated"]}


def new_purchase(query, data, draft=None, supplier=None):
    cover, window = query.get("cover") or stock.COVER, query.get("window") or stock.WINDOW
    rows = from_iiko(cache().purchase_rows)
    today = datetime.date.today()
    p = stock.purchase(data["items"], rows, cover, window, query.get("since_last"), today)
    return stock.purchase_merge(draft, p, supplier) if draft and draft.get("made") == today.isoformat() else p


def purchase_view(p):
    """Закупка для экрана: без служебной карты поставщиков."""
    return dict({k: v for k, v in p.items() if k != "suppliers"}, vendors=stock.vendors(p),
                fresh=p.get("made") == datetime.date.today().isoformat())


def order_amount(body):
    qty = body.get("qty")
    need(isinstance(qty, (int, float)) and not isinstance(qty, bool) and 0 <= qty <= 100000, "Неверное количество.")
    return float(qty)


class Handler(BaseHTTPRequestHandler):
    server_version = "chef"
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
            limit = MAX_AUDIO if path == PREFIX + "/api/ask-voice" else MAX_JSON
            if n > limit:
                self.close_connection = True
                raise ApiError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                               "Слишком длинная запись: не больше %d секунд." % speech.MAX_SECONDS
                               if limit == MAX_AUDIO else "Слишком большой запрос.")
            self.raw = self.rfile.read(n) if n > 0 else b""
            if method == "GET" and path in (PREFIX, PREFIX + "/", PREFIX + "/index.html"):
                if path == PREFIX:
                    return self.send(HTTPStatus.MOVED_PERMANENTLY, "", "text/plain", [("Location", PREFIX + "/")])
                with open(os.path.join(HERE, "chef.html"), "rb") as f:
                    return self.send(HTTPStatus.OK, f.read(), "text/html; charset=utf-8")
            if method == "GET" and path == PREFIX + "/manifest.json":
                return self.send(HTTPStatus.OK, MANIFEST, "application/manifest+json")
            if method == "GET" and path == PREFIX + "/icon.svg":
                return self.send(HTTPStatus.OK, ICON, "image/svg+xml", [("Cache-Control", "max-age=86400")])
            if method == "GET" and path == PREFIX + "/health":
                return self.send(HTTPStatus.OK, {"ok": True})
            need(path.startswith(PREFIX + "/api/"), "Нет такой страницы.", HTTPStatus.NOT_FOUND)
            if method != "GET":
                # защита от подделки запросов с чужих сайтов: такой заголовок чужая страница поставить не может
                need(self.headers.get("X-Chef") == "1", "Запрос отклонён.", HTTPStatus.FORBIDDEN)
            self.query = parse_qs(url.query)
            return self.api(method, path[len(PREFIX + "/api/"):].strip("/"))
        except ApiError as e:
            return self.send(e.status, {"error": e.message})
        except Exception as e:     # ошибка в программе: в журнал подробно, пользователю коротко
            log("ОШИБКА", method, path, repr(e))
            import traceback
            traceback.print_exc()
            return self.send(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Ошибка на сервере. Попробуйте ещё раз."})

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
        self.user = db.session_user(self.session_token())
        need(self.user, "Войдите в кабинет.", HTTPStatus.UNAUTHORIZED)
        if what == "me" and method == "GET":
            return self.send(HTTPStatus.OK, {"name": self.user["name"], "email": self.user["email"],
                                             "iiko": bool(cache()), "voice": speech.enabled(), "kinds": brain.KINDS})
        if what == "stock" and method == "GET":
            return self.api_stock()
        if what == "ask" and method == "POST":
            q = str(self.json_body().get("question") or "").strip()[:300]
            need(q, "Задайте вопрос.")
            return self.send(HTTPStatus.OK, self.ask(q, voice=False))
        if what == "ask-voice" and method == "POST":
            return self.api_voice()
        if what == "kind" and method == "POST":
            return self.api_kind()
        if what == "moves" and method == "GET":
            return self.api_moves()
        if what == "purchase" and method == "GET":
            p = db.purchase(self.user["id"])
            return self.send(HTTPStatus.OK, {"purchase": purchase_view(p) if p else None})
        if what == "purchase/item" and method == "POST":
            return self.api_purchase_item()
        if what == "purchase/add" and method == "POST":
            return self.api_purchase_add()
        if what == "purchase/new" and method == "POST":
            return self.api_purchase_new()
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

    def api_stock(self):
        refresh = (self.query.get("refresh") or [""])[0] == "1"
        if refresh:
            wait = int(REFRESH_GAP - (time.time() - last_refresh[0]))
            need(wait <= 0, "Остатки только что обновлялись. Повторите через %d с." % max(wait, 1),
                 HTTPStatus.TOO_MANY_REQUESTS)
            last_refresh[0] = time.time()
        data = stock_now(refresh)
        kinds = db.kinds()
        return self.send(HTTPStatus.OK, {"store": data["store"], "updated": data["updated"],
                                         "idle": data.get("idle", 0), "idle_days": stock.IDLE_DAYS,
                                         "items": [dict(i, kind=kinds.get(i["id"], "")) for i in data["items"]]})

    def ask(self, question, voice):
        data = stock_now()
        names = [i["name"] for i in data["items"]]
        draft = db.purchase(self.user["id"])
        query = ai().understand(question, names, bool(draft))
        res = self.act(question, query, data, draft)
        res.update(question=question, model=query.get("model", ""), updated=data["updated"])
        db.run("INSERT INTO asks (ts, user_id, question, voice, model, found) VALUES (?, ?, ?, ?, ?, ?)",
               int(time.time()), self.user["id"], question, int(voice), res["model"], res["count"])
        log("Вопрос шефа: %r -> %d товаров (%s)" % (question, res["count"], res["model"] or "без ИИ"))
        return res

    def act(self, question, query, data, draft):
        """Что просит шеф: остатки (как раньше), движение товара, разбор минуса, закупка или её правка."""
        act = query.get("action")
        by_name = {i["name"]: i for i in data["items"]}
        if act in ("движение", "почему"):
            picked = [by_name[n] for n in query["names"] if n in by_name]
            if not picked:
                note = ("Нет на складе кухни: %s." % ", ".join(query["missing"]) if query["missing"] else
                        "Назовите товар, например: «почему минус по филе куриному?»" if act == "почему" else
                        "Назовите товар, например: «филе куриное, когда последний приход?»")
                return {"type": "note", "note": note, "count": 0}
            if len(picked) > MAX_PRODUCTS:
                return {"type": "choose", "action": act, "options": [i["name"] for i in picked[:12]], "count": 0,
                        "note": "Нашлось %d товаров. Какой именно?" % len(picked)}
            res = product_answer(picked, query.get("days") or stock.MOVE_DAYS, act == "почему", data)
            res.update(missing=query["missing"], count=len(picked))
            return res
        if act == "закупка":
            p = new_purchase(query, data, draft)
            db.save_purchase(self.user["id"], p)
            return {"type": "purchase", "purchase": purchase_view(p), "count": sum(len(g["items"]) for g in p["groups"])}
        if act == "правка":
            if not draft:
                return {"type": "note", "note": "Закупки на экране нет. Скажите: «давай напишем закупку».", "count": 0}
            missing = stock.purchase_edit(draft, data["items"], query["removes"], query["sets"])
            db.save_purchase(self.user["id"], draft)
            return {"type": "purchase", "purchase": purchase_view(draft), "missing": missing + query["missing"],
                    "count": sum(len(g["items"]) for g in draft["groups"])}
        return dict(brain.answer(question, query, data["items"], db.kinds()), type="stock")

    def api_moves(self):
        """Движения одного товара по нажатию в списке (без ИИ): ?id=&days=30&why=1."""
        pid = (self.query.get("id") or [""])[0]
        data = stock_now()
        item = next((i for i in data["items"] if i["id"] == pid), None)
        need(item, "Такого товара на складе нет.", HTTPStatus.NOT_FOUND)
        days = (self.query.get("days") or [""])[0]
        need(not days or (days.isdigit() and 1 <= int(days) <= stock.HISTORY_DAYS), "Неверный срок.")
        res = product_answer([item], int(days) if days else stock.MOVE_DAYS, (self.query.get("why") or [""])[0] == "1", data)
        return self.send(HTTPStatus.OK, dict(res, question=item["name"], missing=[], model=""))

    def api_purchase_item(self):
        """Шеф поправил строку закупки руками: новое количество или 0 — убрать."""
        body = self.json_body()
        p = db.purchase(self.user["id"])
        need(p, "Закупки нет.", HTTPStatus.NOT_FOUND)
        need(stock.purchase_set(p, str(body.get("id") or ""), order_amount(body)), "Такой строки в закупке нет.", HTTPStatus.NOT_FOUND)
        db.save_purchase(self.user["id"], p)
        return self.send(HTTPStatus.OK, {"purchase": purchase_view(p)})

    def api_purchase_add(self):
        """Шеф сам добавил позицию к выбранному поставщику."""
        body = self.json_body()
        p = db.purchase(self.user["id"])
        need(p, "Закупки нет.", HTTPStatus.NOT_FOUND)
        supplier, name = str(body.get("supplier") or ""), str(body.get("name") or "").strip()[:100]
        need(supplier in stock.vendors(p), "Такого поставщика нет.")
        need(name, "Напишите, что добавить.")
        qty = order_amount(body)
        need(qty > 0, "Укажите количество.")
        stock.purchase_add(p, stock_now()["items"], supplier, name, qty, str(body.get("unit") or "").strip()[:10] or "кг")
        db.save_purchase(self.user["id"], p)
        return self.send(HTTPStatus.OK, {"purchase": purchase_view(p)})

    def api_purchase_new(self):
        """Экран «Закупка»: посчитать заново, всё или только одного поставщика, на сколько дней скажет шеф."""
        body = self.json_body()
        draft = db.purchase(self.user["id"])
        supplier = str(body.get("supplier") or "")
        need(not supplier or (draft and supplier in stock.vendors(draft)), "Такого поставщика нет.")
        p = new_purchase({"cover": brain.days_value(body.get("cover"), 60)}, stock_now(), draft, supplier or None)
        db.save_purchase(self.user["id"], p)
        return self.send(HTTPStatus.OK, {"purchase": purchase_view(p)})

    def api_voice(self):
        need(speech.enabled(), "Распознавание речи на сервере не настроено. Напишите вопрос текстом.")
        need(len(self.raw) >= RATE * 2 // 4, "Запись слишком короткая. Нажмите и скажите вопрос.")
        try:
            heard = RECOGNIZE(self.raw[:len(self.raw) // 2 * 2], RATE)
        except speech.SpeechError as e:
            log("Распознавание:", e)
            raise ApiError(HTTPStatus.BAD_GATEWAY, str(e))
        need(heard, "Не расслышал. Повторите вопрос чуть громче или напишите его.", HTTPStatus.UNPROCESSABLE_ENTITY)
        res = self.ask(heard[:300], voice=True)
        return self.send(HTTPStatus.OK, dict(res, heard=heard))

    def api_kind(self):
        body = self.json_body()
        pid, kind = str(body.get("id") or ""), str(body.get("kind") or "")
        need(kind in brain.KINDS, "Такого вида нет.")
        item = next((i for i in stock_now()["items"] if i["id"] == pid), None)
        need(item, "Такого товара на складе нет.", HTTPStatus.NOT_FOUND)
        db.set_kind(pid, item["name"], kind, True)
        log("Шеф поправил вид: %s -> %s" % (item["name"], kind))
        return self.send(HTTPStatus.OK, {"ok": True})


ICON = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 96 96"><rect width="96" height="96" rx="22" fill="#1e1b22"/>
<circle cx="48" cy="48" r="10" fill="#e9a85c"/><circle cx="48" cy="48" r="19" fill="none" stroke="#e9a85c" stroke-width="1.8" opacity=".6"/><circle cx="48" cy="48" r="29" fill="none" stroke="#e9a85c" stroke-width="1.2" opacity=".3"/>
<circle cx="74" cy="74" r="15" fill="#28242d" stroke="#e9a85c" stroke-width="1.2"/><path transform="translate(59.6 60.5) scale(.3)" d="M30 52c-6 0-11-5-11-11s5-11 11-11c2-7 9-12 18-12s16 5 18 12c6 0 11 5 11 11s-5 11-11 11v18H30z" fill="#f6efe5"/></svg>"""
MANIFEST = json.dumps({"name": "Кабинет шефа", "short_name": "Шеф", "start_url": PREFIX + "/", "scope": PREFIX + "/",
                       "display": "standalone", "background_color": "#f6efe5", "theme_color": "#1e1b22",
                       "icons": [{"src": PREFIX + "/icon.svg", "sizes": "any", "type": "image/svg+xml"}]},
                      ensure_ascii=False)


def make_server(host=HOST, port=PORT, data=None):
    global db, DATA
    if data:
        DATA = data
    db = Db(os.path.join(DATA, "chef.db"))
    return ThreadingHTTPServer((host, port), Handler)


def main(argv):
    global db
    if argv and argv[0] in ("invite", "users", "remove"):
        db = Db(os.path.join(DATA, "chef.db"))
        if argv[0] == "users":
            for u in db.all("SELECT email, name, created FROM users ORDER BY id"):
                print(u["email"], "·", u["name"], "·", time.strftime("%d.%m.%Y", time.localtime(u["created"])))
            return
        email = (argv[1] if len(argv) > 1 else "").strip().lower()
        if not EMAIL_RE.match(email):
            sys.exit("Укажите почту:  python3 chef.py %s почта@пример.ру" % argv[0])
        if argv[0] == "remove":
            print("Доступ убран." if db.remove(email) else "Такого пользователя нет (приглашения отменены).")
            return
        token = db.invite(email, " ".join(argv[2:])[:100])
        print("Ссылка-приглашение в кабинет шефа (одноразовая, действует %d дней):" % INVITE_DAYS)
        print("%s%s/#invite=%s" % (PUBLIC_URL or "http://%s:%d" % (HOST, PORT), PREFIX, token))
        return
    if argv:
        sys.exit(__doc__)
    srv = make_server()
    log("Кабинет шефа: http://%s:%d%s/  база %s; ИИ: %s" % (HOST, PORT, PREFIX, db.path,
                                                          ", ".join(m[0] for m in ai().models) or "нет ключей"))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main(sys.argv[1:])

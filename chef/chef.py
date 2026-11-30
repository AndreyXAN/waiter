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
    CHEF_ROLE              bar — тот же кабинет для старшего бармена: склад бара, адрес /bar/, порт 8791 (см. stock.PROFILES).
                           Служба waiter-bar ставится автообновлением рядом с waiter-chef, код общий (/opt/waiter/chef).
    PUBLIC_URL             внешний адрес (https://...), для ссылок-приглашений
    IIKO_SERVER_*          сервер iiko ресторана, см. stock.py
    YC_*, GIGACHAT_*       ИИ и распознавание речи, см. brain.py и speech.py
"""
import base64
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
import urllib.error
import urllib.request
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import brain
import speech
import stock

try:
    import invoice          # приём накладных по фото; файл новый — на первой выкатке его может ещё не быть
except ImportError:
    invoice = None

HERE = os.path.dirname(os.path.abspath(__file__))
ROLE, ROLE_P = stock.ROLE, stock.PROFILE        # кабинет шефа или старшего бармена: один код, разный склад и адрес
HOST = os.environ.get("CHEF_HOST", "127.0.0.1")
PORT = int(os.environ.get("CHEF_PORT", str(ROLE_P["port"])))
DATA = os.environ.get("CHEF_DATA", os.path.join(HERE, ROLE + "_data"))
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")
PREFIX = ROLE_P["prefix"]
TITLE = ROLE_P["title"]
COOKIE = ROLE + "_session"
# бармен впервые входит почтой и паролем владельца кабинета шефа (у Андрея нет доступа к серверу для приглашения):
# пока в кабинете бара никого нет, его база кабинета шефа читается (только чтение) для этого одного входа
CHEF_DB = os.environ.get("CHEF_OWNER_DB", "/var/lib/waiter/chef/chef.db")
# кабинет ресторана (экран «Доступ» у администратора сервиса) управляет входом сюда: только с этой машины, с общим секретом
# из /etc/waiter/access-internal.env (его создаёт и подключает службам waiter-deploy.sh, setup_access)
ACCESS_TOKEN = os.environ.get("ACCESS_INTERNAL_TOKEN", "")
SESSION_DAYS = 90             # телефон на кухне: входить заново раз в три месяца
INVITE_DAYS = 7
MAX_JSON = 16 * 1024
RATE = 16000                  # звук с телефона: PCM 16 бит моно 16 кГц
MAX_AUDIO = RATE * 2 * speech.MAX_SECONDS
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
LOGIN_FAILS = {}            # ip или почта -> [время неудачных попыток]
LOGIN_LIMIT = (10, 900)     # не больше 10 неудачных попыток за 15 минут
REFRESH_GAP = 60            # «Обновить» не чаще раза в минуту: каждый поход в iiko занимает лицензию
READ_STALE = 600            # чтение накладной дольше 10 минут — служба перезапускалась, можно читать заново
MAX_PRODUCTS = 4            # движения и разбор — не больше 4 товаров за раз, иначе просим уточнить

db = None
CACHE = None                # остатки iiko (только чтение); из окружения, проверка подставляет свой
BRAIN = None
READER = None               # чтение накладных по фото (invoice.Reader); проверка подставляет свой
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
CREATE TABLE IF NOT EXISTS invoices (id INTEGER PRIMARY KEY, ts INTEGER NOT NULL, user_id INTEGER NOT NULL, state TEXT NOT NULL,
                                     supplier TEXT NOT NULL DEFAULT '', number TEXT NOT NULL DEFAULT '',
                                     doc_date TEXT NOT NULL DEFAULT '', total REAL NOT NULL DEFAULT 0,
                                     pages INTEGER NOT NULL DEFAULT 0, data TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS inv_links (supplier TEXT NOT NULL, item TEXT NOT NULL, product_id TEXT NOT NULL,
                                      factor REAL NOT NULL DEFAULT 1, updated INTEGER NOT NULL, PRIMARY KEY (supplier, item));
CREATE TABLE IF NOT EXISTS inv_shares (token TEXT PRIMARY KEY, invoice_id INTEGER NOT NULL UNIQUE, created INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS inv_vendors (supplier TEXT PRIMARY KEY, vendor TEXT NOT NULL, updated INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS places (product_id TEXT PRIMARY KEY, place TEXT NOT NULL, updated INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS counts (id INTEGER PRIMARY KEY, ts INTEGER NOT NULL, user_id INTEGER NOT NULL, week TEXT NOT NULL,
                                   weekday INTEGER NOT NULL, state TEXT NOT NULL, data TEXT NOT NULL, UNIQUE (week, weekday));
CREATE TABLE IF NOT EXISTS push_subs (endpoint TEXT PRIMARY KEY, p256dh TEXT NOT NULL, auth TEXT NOT NULL,
                                      user_id INTEGER NOT NULL, added INTEGER NOT NULL);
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

    # ---- накладные по фото: сама накладная, связки «товар поставщика -> товар iiko», «поставщик на бумаге -> в iiko»
    def invoice(self, iid):
        r = self.one("SELECT * FROM invoices WHERE id = ?", iid)
        if r:
            r["data"] = json.loads(r["data"])
        return r

    def new_invoice(self, uid):
        return self.run("INSERT INTO invoices (ts, user_id, state) VALUES (?, ?, 'new')", int(time.time()), uid).lastrowid

    def save_invoice(self, iid, data, **cols):
        sets = "".join(", %s = ?" % k for k in cols)
        self.run("UPDATE invoices SET data = ?%s WHERE id = ?" % sets, json.dumps(data, ensure_ascii=False), *cols.values(), iid)

    def links(self):
        return {(r["supplier"], r["item"]): r for r in self.all("SELECT * FROM inv_links")}

    def vendor_links(self):
        return {r["supplier"]: r["vendor"] for r in self.all("SELECT supplier, vendor FROM inv_vendors")}

    def learn(self, supplier, vendor, rows):
        now = int(time.time())
        self.run("INSERT INTO inv_vendors (supplier, vendor, updated) VALUES (?, ?, ?) ON CONFLICT(supplier) DO UPDATE SET "
                 "vendor = excluded.vendor, updated = excluded.updated", supplier, vendor, now)
        for item, pid, factor in rows:
            self.run("INSERT INTO inv_links (supplier, item, product_id, factor, updated) VALUES (?, ?, ?, ?, ?) "
                     "ON CONFLICT(supplier, item) DO UPDATE SET product_id = excluded.product_id, factor = excluded.factor, "
                     "updated = excluded.updated", supplier, item, pid, factor, now)

    # ---- пересчёт склада: места хранения, план по дням, сами пересчёты
    def places(self):
        return {r["product_id"]: r["place"] for r in self.all("SELECT product_id, place FROM places")}

    def set_place(self, pid, place):
        if not place:
            return self.run("DELETE FROM places WHERE product_id = ?", pid)
        self.run("INSERT INTO places (product_id, place, updated) VALUES (?, ?, ?) ON CONFLICT(product_id) DO UPDATE SET "
                 "place = excluded.place, updated = excluded.updated", pid, place, int(time.time()))

    def setting(self, key, default=None):
        r = self.one("SELECT value FROM settings WHERE key = ?", key)
        return json.loads(r["value"]) if r else default

    def set_setting(self, key, value):
        self.run("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                 key, json.dumps(value, ensure_ascii=False))

    def count(self, cid):
        r = self.one("SELECT * FROM counts WHERE id = ?", cid)
        if r:
            r["data"] = json.loads(r["data"])
        return r

    def save_count(self, cid, data, state=None):
        self.run("UPDATE counts SET data = ?%s WHERE id = ?" % (", state = ?" if state else ""),
                 json.dumps(data, ensure_ascii=False), *([state] if state else []), cid)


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
        if srv and db is not None and db.setting("store"):
            srv.store, srv.chosen = db.setting("store"), True      # склад выбрал владелец кабинета
        CACHE = stock.Cache(srv) if srv else False
    return CACHE or None


def ai():
    global BRAIN
    if BRAIN is None:
        BRAIN = brain.Brain(brain.load_models(), log=log)
    return BRAIN


def reader():
    global READER
    if READER is None:
        READER = invoice.Reader(ai().models, log=log)
    return READER


WRITE_OPENER = None                # проверка подставляет сюда свой «сервер iiko»
SENDING = threading.Lock()        # в iiko уходит одна накладная за раз: двойное нажатие не создаст две


def account_path():
    return os.path.join(DATA, "iiko-invoice.json")


def account():
    """Учётка iiko для накладных: строки IIKO_INVOICE_LOGIN/PASSWORD или то, что владелец ввёл на экране. Не api_reports."""
    login, pw = (os.environ.get("IIKO_INVOICE_LOGIN") or "").strip(), os.environ.get("IIKO_INVOICE_PASSWORD") or ""
    for path in ([] if login else [account_path()] + ([shared_account_path()] if ROLE != "chef" else [])):
        try:
            with open(path, encoding="utf-8") as f:
                saved = json.load(f)
            login, pw = saved.get("login") or "", saved.get("password") or ""
        except (OSError, ValueError):
            continue
        if login and pw:
            break
    return (login, pw) if login and pw else None


def shared_account_path():
    """Кабинет бармена берёт ту же учётку iiko для накладных, что задана в кабинете шефа (своя — важнее)."""
    return os.path.join(os.path.dirname(CHEF_DB), "iiko-invoice.json")


def writer(acc=None):
    """Тот, кто пишет накладные в iiko; None — учётки нет, в iiko ничего не уходит."""
    acc = acc or account()
    url = (os.environ.get("IIKO_SERVER_URL") or "").strip()
    return invoice.Writer(url, acc[0], acc[1], opener=WRITE_OPENER, log=log) if acc and url and invoice else None


def first_from_chef(email, password):
    """Кабинет бармена пуст: впускаем владельца кабинета шефа его почтой и паролем — он станет владельцем и здесь
    и пригласит бармена с экрана «Доступ». Его база только читается; как только в кабинете кто-то есть, это не работает."""
    if ROLE == "chef" or db.one("SELECT 1 FROM users") or not os.path.isfile(CHEF_DB):
        return None
    try:
        conn = sqlite3.connect("file:%s?mode=ro" % CHEF_DB, uri=True)
        try:
            row = conn.execute("SELECT email, name, pw_hash FROM users ORDER BY id LIMIT 1").fetchone()
        finally:
            conn.close()
    except sqlite3.Error as e:
        log("Первый вход: база кабинета шефа не читается:", e)
        return None
    if not row or row[0] != email or not check_password(password, row[2]):
        return None
    db.run("INSERT OR IGNORE INTO users (email, name, pw_hash, created) VALUES (?, ?, ?, ?)", row[0], row[1], row[2], int(time.time()))
    log("Первый вход: владелец кабинета шефа стал владельцем кабинета", row[0])
    return db.one("SELECT * FROM users WHERE email = ?", email)


def access_list(d, session_days):
    """Кто входит в кабинет и кто ещё не принял приглашение: для экрана «Доступ» кабинета ресторана. Без паролей и ссылок."""
    first = d.all("SELECT MIN(id) AS id FROM users")[0]["id"]
    users = d.all("SELECT u.id, u.email, u.name, u.created, (SELECT MAX(expires) FROM sessions s WHERE s.user_id = u.id) AS last "
                  "FROM users u ORDER BY u.id")
    out = [{"email": u["email"], "name": u["name"], "created": u["created"], "owner": u["id"] == first,
            "seen": u["last"] - session_days * 86400 if u["last"] else None} for u in users]
    known = {u["email"] for u in users}
    invites = [{"email": i["email"], "name": i["name"], "expires": i["expires"], "user": i["email"] in known}
               for i in d.all("SELECT email, name, MAX(expires) AS expires FROM invites WHERE used IS NULL AND expires > ? "
                              "GROUP BY email ORDER BY email", int(time.time()))]
    return {"users": out, "invites": invites}


def is_owner(user):
    """Владелец кабинета — тот, кто вошёл в него первым. Только он задаёт учётку iiko для накладных."""
    first = db.all("SELECT MIN(id) AS id FROM users")[0]["id"]
    return bool(user) and user["id"] == first


def share_link(iid, base=""):
    """Секретная ссылка на листы накладной для бухгалтера (решение Андрея 17.11.2026): открывается без входа, идёт в примечание iiko."""
    row = db.all("SELECT token FROM inv_shares WHERE invoice_id = ?", iid)
    token = row[0]["token"] if row else secrets.token_urlsafe(18)
    if not row:
        db.run("INSERT INTO inv_shares (token, invoice_id, created) VALUES (?, ?, ?)", token, iid, int(time.time()))
    return "%s%s/p/%s" % ((PUBLIC_URL or base).rstrip("/"), PREFIX, token)


def shared_invoice(token):
    row = db.all("SELECT invoice_id FROM inv_shares WHERE token = ?", token) if re.fullmatch(r"[\w-]{20,40}", token or "") else []
    inv = db.invoice(row[0]["invoice_id"]) if row else None
    need(inv, "Нет такой страницы.", HTTPStatus.NOT_FOUND)
    return inv


def push_iiko(iid, who, again=False, base=""):
    """Готовая накладная -> iiko, без проведения. Итог (номер или причина отказа) остаётся при накладной."""
    with SENDING:
        inv = db.invoice(iid)
        done = inv["data"].get("iiko_doc") or {}
        need(inv["state"] == "ready", "Сначала проверьте накладную и нажмите «Передать».", HTTPStatus.CONFLICT)
        need(not done.get("ok"), "Эта накладная уже в iiko: № %s." % done.get("number", ""), HTTPStatus.CONFLICT)
        need(not done.get("unclear") or again, "Прошлая отправка осталась без ответа. Сначала посмотрите в iikoOffice, нет ли там этой накладной.", HTTPStatus.CONFLICT)
        w = writer()
        need(w, "Учётка iiko для накладных не задана: в iiko ничего не отправлено.", HTTPStatus.CONFLICT)
        view = invoice_view(inv)
        need(not view["blockers"], "Пока нельзя: %s." % "; ".join(view["blockers"]))
        try:
            c = cache()
            store_id = (c.get().get("store_id") if c else "") or ""
        except stock.StockError:
            store_id = ""
        need(store_id, "Склад в iiko не найден: накладная не отправлена.", HTTPStatus.CONFLICT)
        doc = dict(invoice.for_iiko(view, view["store"]), store_id=store_id, doc_number="ФОТО-%d" % iid,
                   comment="Накладная по фото %d, внёс %s. Фото: %s" % (iid, who, share_link(iid, base)))
        try:
            number = w.send(doc)
            result = {"ok": True, "number": number, "ts": int(time.time()), "by": who}
            log("Накладная %d создана в iiko без проведения: № %s" % (iid, number))
        except invoice.IikoRefused as e:
            result = {"ok": False, "error": str(e), "unclear": e.unclear, "ts": int(time.time())}
            log("Накладная %d в iiko не ушла: %s" % (iid, e))
        db.save_invoice(iid, dict(inv["data"], iiko_doc=result))
        return result


def photo_path(iid, n, copy="orig"):
    """Фото листа: orig — как снял шеф (хранится для истории), read — уменьшенная копия для распознавания."""
    return os.path.join(DATA, "invoices", str(int(iid)), "%d.%s" % (int(n), "read" if copy == "read" else "jpg"))


def invoice_ctx():
    """Что нужно из iiko для накладной (только чтение): номенклатура, склад, прошлые приходы с ценами."""
    c = cache()
    if not c:
        return [], {}, "", "Связь с iiko на сервере не настроена: товары и прошлые цены не подставятся."
    try:
        data = c.get()
        return data.get("catalog") or [], invoice.price_history(c.price_rows(invoice.PRICE_LOOK)), data["store"], ""
    except stock.StockError as e:
        log("Накладная, iiko:", e)
        return [], {}, "", "iiko сейчас не отвечает: товары и прошлые цены не подставились. %s" % e


def invoice_view(inv):
    catalog, hist, store, note = invoice_ctx()
    view = invoice.screen(inv["data"], catalog, db.links(), db.vendor_links(), hist)
    if note:
        view["warns"].insert(0, note)
    view["store"] = store
    return view


def invoice_out(inv):
    """Накладная для экрана. Пока в iiko не пишем: у готовой показываем, что именно уйдёт."""
    d = inv["data"]
    stale = inv["state"] == "reading" and time.time() - d.get("started", 0) > READ_STALE
    out = {"id": inv["id"], "ts": inv["ts"], "state": "error" if stale else inv["state"], "pages": inv["pages"],
           "progress": d.get("progress", ""), "via": d.get("via", ""), "sheets": d.get("sheets") or [],
           "error": "Чтение прервалось. Нажмите «Прочитать ещё раз»." if stale else d.get("error", "")}
    if inv["state"] in ("draft", "ready"):
        out["view"] = invoice_view(inv)
        out["rise_red"] = invoice.RISE_RED
        if inv["state"] == "ready":
            out["iiko"] = invoice.for_iiko(out["view"], out["view"]["store"])
            out["sent"] = d.get("sent")
            out["iiko_doc"] = d.get("iiko_doc")
            out["iiko_on"] = bool(writer())
    return out


def read_invoice(iid):
    """Чтение листов в фоне: телефон тем временем спрашивает, как дела."""
    inv = db.invoice(iid)
    data = inv["data"]
    try:
        sheets, via, problems, info, hint = [], [], [], [], None
        for n in range(1, inv["pages"] + 1):
            data["progress"] = "Читаю лист %d из %d…" % (n, inv["pages"])
            db.save_invoice(iid, data)
            path = photo_path(iid, n, "read")
            with open(path if os.path.exists(path) else photo_path(iid, n), "rb") as f:
                image = f.read()
            try:
                sheet, how = reader().read_page(image, hint)
                sheets.append(sheet)
                via.append(how)
                info.append({"n": n, "rows": len(sheet["rows"]), "kind": invoice.KIND_NAMES.get(sheet["kind"], ""),
                             "number": sheet["number"], "how": how,
                             "sum": round(sum(r["gross"] or 0 for r in sheet["rows"]), 2)})
            except invoice.ReadError as e:
                problems.append("Лист %d: %s" % (n, e))
                info.append({"n": n, "error": str(e)[:300]})
            finally:           # что вернули распознавание и модель — рядом с фото, чтобы разобрать сбой чтения
                hint = getattr(reader(), "hint", None) or hint      # колонки таблицы — для следующего листа без шапки
                trace = getattr(reader(), "trace", None)
                if trace:
                    with open(photo_path(iid, n) + ".txt", "w", encoding="utf-8") as f:
                        f.write("\n\n".join(trace))
        doc = invoice.merge(sheets)
        if not doc:
            data.update(error=" ".join(problems) or "На фото не нашлось документа с товарами. Снимите лист целиком и ровнее.")
            db.save_invoice(iid, data, state="error")
            return
        doc["warns"] = problems + doc["warns"]
        data.update(doc=doc, edits={}, via="; ".join(sorted(set(via))), sheets=info, error="", progress="")
        db.save_invoice(iid, data, state="draft", supplier=doc["supplier"], number=doc["number"], doc_date=doc["date"],
                        total=round(sum(r["gross"] or 0 for r in doc["rows"]), 2))
        log("Накладная %d прочитана: %d строк, %s" % (iid, len(doc["rows"]), data["via"]))
    except Exception as e:
        log("ОШИБКА чтения накладной %d:" % iid, repr(e))
        import traceback
        traceback.print_exc()
        data.update(error="Ошибка на сервере при чтении. Попробуйте ещё раз.")
        db.save_invoice(iid, data, state="error")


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
    today = stock.venue_today()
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
    today = stock.venue_today()
    p = stock.purchase(data["items"], rows, cover, window, query.get("since_last"), today)
    return stock.purchase_merge(draft, p, supplier) if draft and draft.get("made") == today.isoformat() else p


def purchase_view(p):
    """Закупка для экрана: без служебной карты поставщиков."""
    return dict({k: v for k, v in p.items() if k != "suppliers"}, vendors=stock.vendors(p),
                fresh=p.get("made") == stock.venue_today().isoformat())


# ---------------------------------------------------------------- пересчёт склада раз в неделю (просьба Андрея 18.11.2026)
# Список товаров и дни — план (settings «count_plan»); пересчёт одного дня — строка counts. Итог уходит в iiko актом
# инвентаризации БЕЗ проведения той же учёткой, что и накладные (решение Андрея 18.11.2026); проводит бухгалтер.
REMIND_HOUR = 10             # утреннее напоминание в день пересчёта (время ресторана)
LATE_HOUR = 17               # вечером ещё раз, если пересчёт за сегодня не отправлен
MAX_PLACE = 40
COUNTING = threading.Lock()  # в iiko уходит один акт за раз


def week_of(d):
    return (d - datetime.timedelta(days=d.weekday())).isoformat()


def plan_build(days, top, hour):
    """Новый список пересчёта: самые ходовые товары за полгода (iiko, только чтение), поровну по дням."""
    data = stock_now()
    rows = from_iiko(cache().count_rows)
    picked, skipped, stats = stock.count_pick(data["items"], rows, top)
    plan = {"made": stock.venue_today().isoformat(), "days": sorted(set(days)), "top": top, "hour": hour,
            "items": picked, "skipped": skipped, "stats": stats}
    plan["lists"] = {str(d): v for d, v in stock.count_split(picked, plan["days"], db.places(), db.kinds()).items()}
    db.set_setting("count_plan", plan)
    log("Пересчёт: план на %s, %d товаров (заготовок без своего остатка пропущено: %d)"
        % (", ".join(stock.WD_SHORT[d] for d in plan["days"]), len(picked), skipped))
    return plan


def plan_resplit(plan):
    """Тот же список, разложенный заново: шеф расставил места хранения."""
    plan["lists"] = {str(d): v for d, v in stock.count_split(plan["items"], plan["days"], db.places(), db.kinds()).items()}
    db.set_setting("count_plan", plan)
    return plan


def plan_view(plan):
    if not plan:
        return None
    places, today = db.places(), stock.venue_today()
    by = {x["id"]: x for x in plan["items"]}
    week = week_of(today)
    done = {r["weekday"]: r for r in db.all("SELECT id, weekday, state FROM counts WHERE week = ?", week)}
    days = []
    for d in plan["days"]:
        xs = [dict(by[i], place=places.get(i, "")) for i in plan["lists"].get(str(d), []) if i in by]
        c = done.get(d)
        days.append({"weekday": d, "name": stock.WEEKDAYS[d], "short": stock.WD_SHORT[d], "items": xs,
                     "places": list(dict.fromkeys(x["place"] or stock.NO_PLACE for x in xs)),
                     "today": d == today.weekday(), "count": c and {"id": c["id"], "state": c["state"]}})
    return {"made": plan["made"], "days": days, "top": plan["top"], "count": len(plan["items"]), "hour": plan["hour"], "skipped": plan.get("skipped", 0),
            "stats": plan.get("stats"), "weekly_days": stock.COUNT_WEEKLY,
            "chosen": plan["days"], "places": sorted(set(places.values()), key=stock.norm)}


def count_view(c):
    """Пересчёт для экрана. Учётный остаток iiko и разница — только у того, что шеф уже посчитал (считаем «вслепую»)."""
    try:
        book = {i["id"]: i["amount"] for i in stock_now()["items"]}
    except ApiError:
        book = {}
    items = []
    for x in c["data"]["items"]:
        y = dict(x)
        if x.get("qty") is not None and x["id"] in book:
            y["book"] = book[x["id"]]
            y["diff"] = stock.count_diff(book[x["id"]], x["qty"])
        items.append(y)
    d = c["data"]
    return {"id": c["id"], "state": c["state"], "weekday": c["weekday"], "name": stock.WEEKDAYS[c["weekday"]], "week": c["week"],
            "items": items, "done": sum(1 for x in items if x.get("qty") is not None), "iiko_doc": d.get("iiko_doc"),
            "account": bool(writer()) if invoice else False}


def count_open(weekday, uid):
    """Пересчёт этой недели для дня weekday: уже начатый или новый по плану."""
    plan = db.setting("count_plan")
    need(plan and weekday in plan["days"], "Такого дня в плане пересчёта нет.", HTTPStatus.NOT_FOUND)
    week = week_of(stock.venue_today())
    r = db.one("SELECT id FROM counts WHERE week = ? AND weekday = ?", week, weekday)
    if r:
        return db.count(r["id"])
    places, by = db.places(), {x["id"]: x for x in plan["items"]}
    items = [{"id": i, "name": by[i]["name"], "unit": by[i]["unit"], "prepared": by[i].get("prepared", False),
              "place": places.get(i, ""), "qty": None} for i in plan["lists"].get(str(weekday), []) if i in by]
    try:
        cid = db.run("INSERT INTO counts (ts, user_id, week, weekday, state, data) VALUES (?, ?, ?, ?, 'draft', ?)",
                     int(time.time()), uid, week, weekday, json.dumps({"items": items}, ensure_ascii=False)).lastrowid
    except sqlite3.IntegrityError:          # двое открыли одновременно
        cid = db.one("SELECT id FROM counts WHERE week = ? AND weekday = ?", week, weekday)["id"]
    return db.count(cid)


def count_send(cid, who, again=False):
    """Пересчёт -> акт инвентаризации в iiko без проведения. Итог (номер или причина) остаётся при пересчёте."""
    with COUNTING:
        c = db.count(cid)
        need(c, "Такого пересчёта нет.", HTTPStatus.NOT_FOUND)
        done = c["data"].get("iiko_doc") or {}
        need(not done.get("ok"), "Этот пересчёт уже в iiko: № %s." % done.get("number", ""), HTTPStatus.CONFLICT)
        need(not done.get("unclear") or again, "Прошлая отправка осталась без ответа. Сначала посмотрите в iikoOffice, "
             "нет ли там этого акта.", HTTPStatus.CONFLICT)
        counted = [x for x in c["data"]["items"] if x.get("qty") is not None]
        need(counted, "Ничего не посчитано.")
        w = writer() if invoice else None
        need(w, "Учётка iiko для накладных и актов не задана: в iiko ничего не отправлено.", HTTPStatus.CONFLICT)
        data = stock_now()
        need(data.get("store_id"), "Склад в iiko не найден: акт не отправлен.", HTTPStatus.CONFLICT)
        now = stock.venue_now()
        doc = {"doc_number": "ПЕР-%d" % cid, "when": now.strftime("%Y-%m-%dT%H:%M:%S"), "store_id": data["store_id"],
               "comment": "Пересчёт из %s (%s), считал %s. Неполная инвентаризация: %d товаров."
                          % (ROLE_P["of"], stock.WEEKDAYS[c["weekday"]], who, len(counted)),
               "items": [{"product_id": x["id"], "amount": x["qty"], "comment": x.get("place") or ""} for x in counted]}
        try:
            number = w.send_inventory(doc)
            result = {"ok": True, "number": number, "ts": int(time.time()), "by": who}
            log("Пересчёт %d: акт инвентаризации в iiko без проведения, № %s" % (cid, number))
        except invoice.IikoRefused as e:
            result = {"ok": False, "error": str(e), "unclear": e.unclear, "ts": int(time.time())}
            log("Пересчёт %d в iiko не ушёл: %s" % (cid, e))
        db.save_count(cid, dict(c["data"], iiko_doc=result), "sent" if result["ok"] else None)
        return result


# ---------------------------------------------------------------- push-напоминания шефу (Web Push, как у приложения официанта)
# Ключ VAPID создаётся сам (CHEF_DATA/vapid.json, 600) и наружу не уходит; подписки — в базе кабинета.
# На iPhone push приходят, только если кабинет добавлен на экран «Домой» (iOS 16.4+).
def b64u(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64u_dec(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class Push:
    def __init__(self, keyfile, opener=None):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        self.ec, self.ser = ec, serialization
        self.opener = opener or urllib.request.urlopen
        try:
            with open(keyfile, encoding="utf-8") as f:
                self.key = serialization.load_pem_private_key(json.load(f)["private_pem"].encode(), None)
        except (OSError, ValueError, KeyError):
            self.key = ec.generate_private_key(ec.SECP256R1())
            pem = self.key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                         serialization.NoEncryption()).decode()
            fd = os.open(keyfile, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"private_pem": pem}, f)
            log("Push: создан ключ VAPID", keyfile)
        self.public = b64u(self.key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint))
        self.subject = PUBLIC_URL or "mailto:chef@example.com"

    def valid(self, sub):
        if not isinstance(sub, dict):
            return None
        ep, keys = str(sub.get("endpoint") or ""), sub.get("keys") or {}
        if not (ep.startswith("https://") and len(ep) < 1000 and isinstance(keys, dict)):
            return None
        p256dh, auth = str(keys.get("p256dh") or ""), str(keys.get("auth") or "")
        try:
            if len(b64u_dec(auth)) != 16:
                return None
            self.ec.EllipticCurvePublicKey.from_encoded_point(self.ec.SECP256R1(), b64u_dec(p256dh))
        except (ValueError, TypeError):
            return None
        return ep, p256dh, auth

    def encrypt(self, p256dh, auth, payload):
        """RFC 8291: тело запроса aes128gcm для подписки браузера."""
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF
        ec, ser = self.ec, self.ser
        ua_public, auth = b64u_dec(p256dh), b64u_dec(auth)
        local = ec.generate_private_key(ec.SECP256R1())
        as_public = local.public_key().public_bytes(ser.Encoding.X962, ser.PublicFormat.UncompressedPoint)
        shared = local.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public))

        def hkdf(salt, ikm, info, n):
            return HKDF(algorithm=hashes.SHA256(), length=n, salt=salt, info=info).derive(ikm)
        ikm = hkdf(auth, shared, b"WebPush: info\x00" + ua_public + as_public, 32)
        salt = os.urandom(16)
        cek = hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
        nonce = hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
        body = AESGCM(cek).encrypt(nonce, payload + b"\x02", None)
        return salt + (4096).to_bytes(4, "big") + bytes([len(as_public)]) + as_public + body

    def vapid(self, endpoint):
        """RFC 8292: подпись сервера для службы push."""
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
        u = urlparse(endpoint)
        head = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
        claims = b64u(json.dumps({"aud": "%s://%s" % (u.scheme, u.netloc), "exp": int(time.time()) + 12 * 3600,
                                  "sub": self.subject}, separators=(",", ":")).encode())
        r, s_ = decode_dss_signature(self.key.sign(("%s.%s" % (head, claims)).encode(), self.ec.ECDSA(hashes.SHA256())))
        return "vapid t=%s.%s.%s, k=%s" % (head, claims, b64u(r.to_bytes(32, "big") + s_.to_bytes(32, "big")), self.public)

    def send_one(self, sub, payload):
        """Код ответа службы push (201 — принято), 0 — нет связи."""
        req = urllib.request.Request(sub["endpoint"], data=self.encrypt(sub["p256dh"], sub["auth"], payload), method="POST",
                                     headers={"Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream",
                                              "TTL": "43200", "Urgency": "normal", "Authorization": self.vapid(sub["endpoint"])})
        try:
            with self.opener(req, timeout=10) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code
        except (OSError, ValueError):
            return 0

    def notify(self, title, body, url=PREFIX + "/#count", tag="count"):
        """Всем подписанным телефонам кабинета. Отписавшиеся (404/410) убираются. Возвращает, скольким ушло."""
        subs = db.all("SELECT * FROM push_subs")
        payload = json.dumps({"title": title, "body": body, "url": url, "tag": tag}, ensure_ascii=False).encode()
        ok = 0
        for s in subs:
            code = self.send_one(s, payload)
            if code in (404, 410):
                db.run("DELETE FROM push_subs WHERE endpoint = ?", s["endpoint"])
            ok += 200 <= code < 300
        log("Push шефу: «%s» — доставлено %d из %d" % (title, ok, len(subs)))
        return ok


PUSH = None
PUSH_OPENER = None           # проверка подставляет свою «службу push»


def push():
    global PUSH
    if PUSH is None:
        try:
            PUSH = Push(os.path.join(DATA, "vapid.json"), opener=PUSH_OPENER)
        except ImportError:
            log("Push: нет библиотеки cryptography — напоминания выключены")
            PUSH = False
    return PUSH or None


def remind_tick(now=None):
    """Раз в несколько минут: в день пересчёта утром напомнить, вечером — ещё раз, если не отправлен. Что отправили — список."""
    now = now or stock.venue_now()
    plan = db.setting("count_plan")
    p = push()
    if not plan or not p or now.weekday() not in plan["days"]:
        return []
    items = plan["lists"].get(str(now.weekday()), [])
    if not items:
        return []
    day, sent = now.date().isoformat(), []
    places = db.places()
    where = list(dict.fromkeys(places.get(i) or "" for i in items))
    where = [w for w in where if w]
    if now.hour >= plan.get("hour", REMIND_HOUR) and not db.setting("remind:%s:1" % day):
        db.set_setting("remind:%s:1" % day, int(time.time()))
        p.notify("Сегодня пересчёт: %d позиций" % len(items),
                 ("Места: %s. " % ", ".join(where) if where else "") + "Откройте %s → «Пересчёт»." % TITLE.lower())
        sent.append("утро")
    if now.hour >= LATE_HOUR and not db.setting("remind:%s:2" % day):
        c = db.one("SELECT state FROM counts WHERE week = ? AND weekday = ?", week_of(now.date()), now.weekday())
        if not c or c["state"] != "sent":
            db.set_setting("remind:%s:2" % day, int(time.time()))
            p.notify("Пересчёт за сегодня не отправлен", "%d позиций ждут. Это 10–15 минут." % len(items))
            sent.append("вечер")
    return sent


def reminders():
    while True:
        try:
            remind_tick()
        except Exception as e:          # напоминание не должно ронять кабинет
            log("Напоминание о пересчёте:", repr(e))
        time.sleep(300)


SW_JS = r"""self.addEventListener("push", e => {
  let d = {};
  try { d = e.data.json(); } catch (x) {}
  e.waitUntil(self.registration.showNotification(d.title || "Кабинет шефа",
    { body: d.body || "", tag: d.tag || "chef", icon: "/chef/icon.svg", data: { url: d.url || "/chef/" } }));
});
self.addEventListener("notificationclick", e => {
  e.notification.close();
  const url = (e.notification.data && e.notification.data.url) || "/chef/";
  e.waitUntil(clients.matchAll({ type: "window", includeUncontrolled: true }).then(ws => {
    for (const w of ws) if (w.url.includes("/chef/")) { w.focus(); return w.navigate ? w.navigate(url) : null; }
    return clients.openWindow(url);
  }));
});
""".replace("/chef/", PREFIX + "/").replace('"Кабинет шефа"', json.dumps(TITLE, ensure_ascii=False)).replace('"chef"', json.dumps(ROLE))

# Кабинет бармена — та же страница chef.html, другие слова и адрес. Каждая замена обязана сработать (проверяет check_chef.py):
# правка страницы, сломавшая замену, не выкатится молча с «кухней» у бармена.
PAGE_SUBS = {"chef": [], "bar": [
    ("/chef/", "/bar/"), ("Кабинет шефа", "Кабинет бармена"), ("кабинет шефа", "кабинет бармена"),
    ("Склад кухни", "Склад бара"), ("складе кухни", "складе бара"), ("товары кухни", "товары бара"),
    ("решает шеф.", "решает бармен."),
    ('["Что по рыбе?", "Что заканчивается?", "Что в минусе?", "Филе куриное: когда последний приход?",',
     '["Что по виски?", "Что заканчивается?", "Что в минусе?", "Апероль: когда последний приход?",'),
    ("«сколько сёмги?», «когда пришло филе?», «почему минус по луку?»",
     "«сколько джина?», «когда пришёл апероль?», «почему минус по лайму?»"),
]}
PAGE = []


def page():
    """chef.html для своей роли (один раз за запуск)."""
    if not PAGE:
        with open(os.path.join(HERE, "chef.html"), encoding="utf-8") as f:
            html = f.read()
        for a, b in PAGE_SUBS[ROLE]:
            if a not in html:
                log("Страница: замена не сработала: %r" % a)
            html = html.replace(a, b)
        PAGE.append(html.encode("utf-8"))
    return PAGE[0]


def order_amount(body):
    qty = body.get("qty")
    need(isinstance(qty, (int, float)) and not isinstance(qty, bool) and 0 <= qty <= 100000, "Неверное количество.")
    return float(qty)


class Handler(BaseHTTPRequestHandler):
    server_version = "chef"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def base_url(self):
        """Адрес кабинета, каким его видит человек: для ссылки на фото в примечании iiko."""
        host = (self.headers.get("X-Forwarded-Host") or self.headers.get("Host") or "").strip()
        return "https://" + host if re.fullmatch(r"[A-Za-z0-9.\-:]{1,200}", host) else ""

    def shared(self, parts):
        """Листы накладной по секретной ссылке, без входа: только фото и шапка, ничего менять нельзя."""
        inv = shared_invoice(parts[0])
        if len(parts) == 2:
            need(parts[1].isdigit() and 1 <= int(parts[1]) <= inv["pages"], "Нет такой страницы.", HTTPStatus.NOT_FOUND)
            with open(photo_path(inv["id"], parts[1]), "rb") as f:
                image = f.read()
            ext = "png" if invoice.mime_of(image) == "PNG" else "jpg"
            heads = [("Cache-Control", "private, max-age=86400")]
            if "dl=1" in (self.path.split("?", 1) + [""])[1]:      # кнопка «Скачать все листы»: сохранить файлом
                heads.append(("Content-Disposition", 'attachment; filename="nakladnaya-%d-list-%s.%s"' % (inv["id"], parts[1], ext)))
            return self.send(HTTPStatus.OK, image, "image/png" if ext == "png" else "image/jpeg", heads)
        need(len(parts) == 1, "Нет такой страницы.", HTTPStatus.NOT_FOUND)
        esc = lambda v: str(v or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
        d = inv["doc_date"]
        title = "%s, № %s от %s" % (inv["supplier"] or "Поставщик не указан", inv["number"] or "без номера",
                                    "%s.%s.%s" % (d[8:10], d[5:7], d[:4]) if len(d) >= 10 else "без даты")
        imgs = "".join('<a href="%s/%d"><img src="%s/%d" alt="Лист %d"></a>' % (parts[0], n, parts[0], n, n) for n in range(1, inv["pages"] + 1))
        page = ('<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
                '<meta name="robots" content="noindex,nofollow"><title>Накладная по фото</title><link rel="stylesheet" href="/brand/brand.css">'
                '<style>:root{--bg:#F6EFE5;--text:#1E1B22;--accent:#E9A85C}@media(prefers-color-scheme:dark){:root{--bg:#1E1B22;--text:#F6EFE5}}'
                'body{margin:0;padding:16px;background:var(--bg);color:var(--text);font-family:Jost,system-ui,sans-serif}'
                'h1{font-family:Forum,serif;font-weight:400;font-size:22px;margin:12px 0}img{display:block;max-width:100%%;margin:0 0 12px;border-radius:10px}'
                '.dl{display:inline-block;margin:0 0 16px;padding:12px 18px;border-radius:12px;background:var(--accent);color:#1E1B22;'
                'text-decoration:none;font-weight:500}'
                '</style><div class="brand-hd"><span class="brand"></span><span class="sub">Накладная по фото</span></div>'
                '<h1>%s</h1><a class="dl" id="dl" href="#">Скачать все листы (%d)</a>'
                '<p>Нажмите на лист, чтобы открыть его крупно.</p>%s'
                '<script>document.getElementById("dl").onclick=function(e){e.preventDefault();'   # каждый лист отдельным файлом, по очереди
                'for(var n=1;n<=%d;n++)(function(n){setTimeout(function(){var a=document.createElement("a");'
                'a.href="%s/"+n+"?dl=1";a.download="";document.body.appendChild(a);a.click();a.remove();},(n-1)*700);})(n);};'
                '</script></html>' % (esc(title), inv["pages"], imgs, inv["pages"], parts[0]))
        return self.send(HTTPStatus.OK, page, "text/html; charset=utf-8")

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
            photo = invoice is not None and path == PREFIX + "/api/invoice/page"
            limit = MAX_AUDIO if path == PREFIX + "/api/ask-voice" else invoice.MAX_PHOTO if photo else MAX_JSON
            if n > limit:
                self.close_connection = True
                raise ApiError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                               "Слишком длинная запись: не больше %d секунд." % speech.MAX_SECONDS
                               if limit == MAX_AUDIO else "Фото слишком большое." if photo else "Слишком большой запрос.")
            self.raw = self.rfile.read(n) if n > 0 else b""
            if method == "GET" and path in (PREFIX, PREFIX + "/", PREFIX + "/index.html"):
                if path == PREFIX:
                    return self.send(HTTPStatus.MOVED_PERMANENTLY, "", "text/plain", [("Location", PREFIX + "/")])
                return self.send(HTTPStatus.OK, page(), "text/html; charset=utf-8")
            if method == "GET" and path == PREFIX + "/manifest.json":
                return self.send(HTTPStatus.OK, MANIFEST, "application/manifest+json")
            if method == "GET" and path == PREFIX + "/icon.svg":
                return self.send(HTTPStatus.OK, ICON, "image/svg+xml", [("Cache-Control", "max-age=86400")])
            if method == "GET" and path == PREFIX + "/sw.js":         # служба для push-напоминаний
                return self.send(HTTPStatus.OK, SW_JS, "application/javascript; charset=utf-8")
            if method == "GET" and path == PREFIX + "/health":
                return self.send(HTTPStatus.OK, {"ok": True})
            if method == "GET" and path.startswith(PREFIX + "/p/") and invoice is not None:
                return self.shared(path[len(PREFIX + "/p/"):].strip("/").split("/"))
            if path.startswith(PREFIX + "/internal/"):
                return self.internal(method, path[len(PREFIX + "/internal/"):].strip("/"))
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

    def internal(self, method, what):
        """Для кабинета ресторана (экран «Доступ»): кто входит сюда, приглашения, новая ссылка входа, убрать доступ.
        Только прямо с этой машины (не через Caddy) и только с общим секретом ACCESS_INTERNAL_TOKEN."""
        need(ACCESS_TOKEN and not self.headers.get("X-Forwarded-For") and self.client_address[0] == "127.0.0.1"
             and hmac.compare_digest(self.headers.get("X-Access-Internal", ""), ACCESS_TOKEN),
             "Нет такой страницы.", HTTPStatus.NOT_FOUND)
        if what == "users" and method == "GET":
            return self.send(HTTPStatus.OK, access_list(db, SESSION_DAYS))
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
            u = db.one("SELECT id FROM users WHERE email = ?", email)
            need(not (u and is_owner(u)), "Это владелец кабинета: его доступ не убирается. Забыл пароль — «Новая ссылка входа».")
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
        self.user = db.session_user(self.session_token())
        need(self.user, "Войдите в кабинет.", HTTPStatus.UNAUTHORIZED)
        if what == "me" and method == "GET":
            return self.send(HTTPStatus.OK, {"name": self.user["name"], "email": self.user["email"],
                                             "iiko": bool(cache()), "voice": speech.enabled(), "kinds": brain.KINDS,
                                             "invoices": invoice is not None, "owner": is_owner(self.user),
                                             "role": ROLE, "title": TITLE,
                                             "vapid": push().public if push() else ""})
        if what == "stock" and method == "GET":
            return self.api_stock()
        if what.startswith("users") or what.startswith("store"):
            need(is_owner(self.user), "Это может только владелец кабинета.", HTTPStatus.FORBIDDEN)
            return self.api_owner(method, what)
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
        if what == "count" or what.startswith("count/") or what.startswith("push/"):
            return self.api_count(method, what)
        if invoice is not None and (what == "invoices" or what.startswith("invoice")):
            return self.api_invoice(method, what)
        raise ApiError(HTTPStatus.NOT_FOUND, "Нет такого действия.")

    # ---------------------------------------------------------------- пересчёт склада и напоминания
    def api_count(self, method, what):
        body = self.json_body() if method == "POST" else {}
        q = lambda k: (self.query.get(k) or [""])[0]         # noqa: E731
        if what == "count" and method == "GET":
            plan = db.setting("count_plan")
            hist = db.all("SELECT id, ts, week, weekday, state FROM counts ORDER BY id DESC LIMIT 20")
            for h in hist:
                h["name"] = stock.WEEKDAYS[h["weekday"]]
            return self.send(HTTPStatus.OK, {"plan": plan_view(plan), "history": hist, "weekdays": stock.WEEKDAYS,
                                             "top": stock.COUNT_TOP, "default_days": stock.COUNT_DAYS, "hour": REMIND_HOUR,
                                             "account": bool(invoice and writer())})
        if what == "count/plan" and method == "POST":
            days, top, hour = body.get("days"), body.get("top", stock.COUNT_TOP), body.get("hour", REMIND_HOUR)
            need(isinstance(days, list) and 1 <= len(days) <= 7 and all(isinstance(d, int) and 0 <= d <= 6 for d in days),
                 "Выберите дни пересчёта.")
            need(isinstance(top, int) and (top == 0 or 5 <= top <= 150), "Сколько товаров: от 5 до 150 или авто.")
            need(isinstance(hour, int) and 6 <= hour <= 22, "Час напоминания: от 6 до 22.")
            return self.send(HTTPStatus.OK, {"plan": plan_view(plan_build(days, top, hour))})
        plan = db.setting("count_plan")
        if what == "count/place" and method == "POST":
            pid, place = str(body.get("id") or ""), re.sub(r"\s+", " ", str(body.get("place") or "")).strip()[:MAX_PLACE]
            need(plan and any(x["id"] == pid for x in plan["items"]), "Такого товара в пересчёте нет.", HTTPStatus.NOT_FOUND)
            db.set_place(pid, place)
            for c in db.all("SELECT id FROM counts WHERE state = 'draft'"):       # в начатом пересчёте место тоже обновим
                cc = db.count(c["id"])
                for x in cc["data"]["items"]:
                    if x["id"] == pid:
                        x["place"] = place
                db.save_count(cc["id"], cc["data"])
            return self.send(HTTPStatus.OK, {"ok": True})
        if what == "count/resplit" and method == "POST":
            need(plan, "Плана пересчёта ещё нет.", HTTPStatus.NOT_FOUND)
            return self.send(HTTPStatus.OK, {"plan": plan_view(plan_resplit(plan))})
        if what == "count/open" and method == "POST":
            wd = body.get("weekday")
            need(isinstance(wd, int), "Выберите день.")
            return self.send(HTTPStatus.OK, count_view(count_open(wd, self.user["id"])))
        if what == "count/get" and method == "GET":
            c = db.count(int(q("id"))) if q("id").isdigit() else None
            need(c, "Такого пересчёта нет.", HTTPStatus.NOT_FOUND)
            return self.send(HTTPStatus.OK, count_view(c))
        if what == "count/item" and method == "POST":
            c = db.count(body.get("count")) if isinstance(body.get("count"), int) else None
            need(c, "Такого пересчёта нет.", HTTPStatus.NOT_FOUND)
            need(c["state"] == "draft", "Пересчёт уже в iiko: менять нельзя.", HTTPStatus.CONFLICT)
            qty = body.get("qty")
            need(qty is None or (isinstance(qty, (int, float)) and not isinstance(qty, bool) and 0 <= qty <= 100000),
                 "Неверное количество.")
            x = next((x for x in c["data"]["items"] if x["id"] == str(body.get("id") or "")), None)
            need(x, "Такого товара в пересчёте нет.", HTTPStatus.NOT_FOUND)
            x["qty"] = None if qty is None else round(float(qty), 3)
            db.save_count(c["id"], c["data"])
            return self.send(HTTPStatus.OK, count_view(db.count(c["id"])))
        if what == "count/send" and method == "POST":
            need(isinstance(body.get("count"), int), "Такого пересчёта нет.", HTTPStatus.NOT_FOUND)
            res = count_send(body["count"], self.user["name"] or self.user["email"], again=bool(body.get("again")))
            return self.send(HTTPStatus.OK, dict(count_view(db.count(body["count"])), result=res))
        if what == "push/subscribe" and method == "POST":
            p = push()
            need(p, "Напоминания на сервере выключены.", HTTPStatus.CONFLICT)
            got = p.valid(body.get("sub"))
            need(got, "Телефон не дал подписку на уведомления.")
            db.run("INSERT INTO push_subs (endpoint, p256dh, auth, user_id, added) VALUES (?, ?, ?, ?, ?) ON CONFLICT(endpoint) "
                   "DO UPDATE SET p256dh = excluded.p256dh, auth = excluded.auth, user_id = excluded.user_id",
                   *got, self.user["id"], int(time.time()))
            log("Push: подписка шефа", self.user["email"])
            return self.send(HTTPStatus.OK, {"ok": True})
        if what == "push/unsubscribe" and method == "POST":
            db.run("DELETE FROM push_subs WHERE endpoint = ? AND user_id = ?", str(body.get("endpoint") or ""), self.user["id"])
            return self.send(HTTPStatus.OK, {"ok": True})
        if what == "push/test" and method == "POST":
            p = push()
            need(p, "Напоминания на сервере выключены.", HTTPStatus.CONFLICT)
            n = p.notify("Проверка напоминаний", "Так будет приходить напоминание о пересчёте.", tag="test")
            need(n, "Ни один телефон не принял уведомление. Включите напоминания ещё раз.", HTTPStatus.BAD_GATEWAY)
            return self.send(HTTPStatus.OK, {"sent": n})
        raise ApiError(HTTPStatus.NOT_FOUND, "Нет такого действия.")

    # ---------------------------------------------------------------- накладные по фото
    def the_invoice(self, iid, *states):
        inv = db.invoice(int(iid)) if str(iid).isdigit() else None
        need(inv, "Такой накладной нет.", HTTPStatus.NOT_FOUND)
        need(not states or inv["state"] in states, "С этой накладной так уже нельзя.", HTTPStatus.CONFLICT)
        return inv

    def api_invoice(self, method, what):
        q = lambda k: (self.query.get(k) or [""])[0]         # noqa: E731
        if what == "invoices" and method == "GET":
            # история по датам: один день (from) или несколько (from..to); подходит и дата документа, и день, когда сняли
            day = lambda v: v if re.fullmatch(r"\d{4}-\d{2}-\d{2}", v or "") else ""
            a, b = day(q("from")), day(q("to"))
            a, b = (a or b), (b or a)
            if a > b:
                a, b = b, a
            shift = int((stock.venue_now() - datetime.datetime.utcnow()).total_seconds() / 60 + 0.5) * 60     # время ресторана
            rows = db.all("SELECT id, ts, state, supplier, number, doc_date, total, pages, date(ts + ?, 'unixepoch') AS shot "
                          "FROM invoices WHERE state != 'new' AND (? = '' OR doc_date BETWEEN ? AND ? "
                          "OR date(ts + ?, 'unixepoch') BETWEEN ? AND ?) ORDER BY id DESC LIMIT 500", shift, a, a, b, shift, a, b)
            return self.send(HTTPStatus.OK, {"invoices": rows, "from": a, "to": b, "today": stock.venue_now().date().isoformat()})
        if what == "invoice" and method == "GET":
            return self.send(HTTPStatus.OK, invoice_out(self.the_invoice(q("id"))))
        if what == "invoice/catalog" and method == "GET":
            return self.send(HTTPStatus.OK, {"catalog": [{"name": p["name"], "unit": p["unit"]} for p in invoice_ctx()[0]]})
        if what == "invoice/trace" and method == "GET":       # что прочитало распознавание и что ответили модели
            inv = self.the_invoice(q("id"))
            parts = []
            for n in range(1, inv["pages"] + 1):
                try:
                    with open(photo_path(inv["id"], n) + ".txt", encoding="utf-8") as f:
                        blocks = re.split(r"(?m)^(?=(?:ОТВЕТ|ТЕКСТ|ПОВОРОТ) )", f.read())
                except OSError:
                    continue
                blocks = sorted((b.strip() for b in blocks if b.strip()), key=lambda b: not b.startswith("ОТВЕТ"))   # ответы моделей — первыми
                parts.append("ЛИСТ %d\n%s" % (n, "\n\n".join(b[:6000] for b in blocks)))
            return self.send(HTTPStatus.OK, {"text": "\n\n".join(parts)[:40000]})
        if what == "invoice/photo" and method == "GET":
            inv = self.the_invoice(q("id"))
            need(q("n").isdigit() and 1 <= int(q("n")) <= inv["pages"], "Такого листа нет.", HTTPStatus.NOT_FOUND)
            with open(photo_path(inv["id"], q("n")), "rb") as f:
                image = f.read()
            return self.send(HTTPStatus.OK, image, "image/png" if invoice.mime_of(image) == "PNG" else "image/jpeg",
                             [("Cache-Control", "private, max-age=86400")])
        need(method == "POST", "Нет такого действия.", HTTPStatus.NOT_FOUND)
        if what == "invoice/new":
            return self.send(HTTPStatus.OK, {"id": db.new_invoice(self.user["id"])})
        if what == "invoice/page":
            return self.api_invoice_page(q("id"), q("n"), q("copy"))
        body = self.json_body()
        if what == "invoice/read":
            inv = self.the_invoice(body.get("id"))
            stale = inv["state"] == "reading" and time.time() - inv["data"].get("started", 0) > READ_STALE
            need(inv["state"] in ("new", "error", "draft") or stale, "Эта накладная уже готова: верните её на правку.", HTTPStatus.CONFLICT)
            need(inv["pages"] > 0, "Сначала сфотографируйте хотя бы один лист.")
            need(reader().enabled(), "Чтение накладных на сервере не настроено: нет ключей ИИ.")
            db.save_invoice(inv["id"], dict(inv["data"], started=time.time(), progress="Читаю…", error=""), state="reading")
            threading.Thread(target=read_invoice, args=(inv["id"],), daemon=True).start()
            return self.send(HTTPStatus.OK, {"ok": True})
        if what == "invoice/edit":
            return self.api_invoice_edit(body)
        if what == "invoice/send":
            inv = self.the_invoice(body.get("id"), "draft")
            view = invoice_view(inv)
            need(not view["blockers"], "Пока нельзя: %s." % "; ".join(view["blockers"]))
            db.learn(invoice.supplier_key(view["inn"], view["supplier_doc"]), view["supplier"],
                     invoice.learned(dict(view, rows=[r for r in view["rows"] if r["how"] != "guess"])))
            data = dict(inv["data"], sent={"ts": int(time.time()), "by": self.user["name"] or self.user["email"]})
            db.save_invoice(inv["id"], data, state="ready", supplier=view["supplier"], number=view["number"],
                            doc_date=view["date"], total=view["total"])
            log("Накладная %d готова: %s № %s, %d строк" % (inv["id"], view["supplier"], view["number"], len(view["rows"])))
            if writer():                  # учётка задана: сразу создаём приходную в iiko, без проведения
                try:
                    push_iiko(inv["id"], self.user["name"] or self.user["email"], base=self.base_url())
                except ApiError as e:
                    db.save_invoice(inv["id"], dict(data, iiko_doc={"ok": False, "error": e.message, "unclear": False, "ts": int(time.time())}))
            return self.send(HTTPStatus.OK, invoice_out(db.invoice(inv["id"])))
        if what == "invoice/iiko":        # повторная отправка готовой накладной (не ушла или готова до появления учётки)
            inv = self.the_invoice(body.get("id"), "ready")
            push_iiko(inv["id"], self.user["name"] or self.user["email"], again=bool(body.get("again")), base=self.base_url())
            return self.send(HTTPStatus.OK, invoice_out(db.invoice(inv["id"])))
        if what == "invoice/account":     # учётка iiko для накладных: задаёт только владелец кабинета
            need(is_owner(self.user), "Нет такого действия.", HTTPStatus.NOT_FOUND)
            login, pw = str(body.get("login") or "").strip()[:80], password_of(body)[:200]
            if body.get("off"):
                try:
                    os.remove(account_path())
                except OSError:
                    pass
                log("Учётка iiko для накладных убрана")
                return self.send(HTTPStatus.OK, {"set": bool(account()), "login": (account() or ("",))[0]})
            if "check" in body:
                acc = account()
                return self.send(HTTPStatus.OK, {"set": bool(acc), "login": acc[0] if acc else ""})
            need(login and pw, "Введите логин и пароль сотрудника iiko.")
            reports = {(os.environ.get("IIKO_SERVER_LOGIN") or "").strip().lower(), (cache().server.login if cache() else "").lower()}
            need(login.lower() not in reports, "Это учётка для отчётов. Нужна отдельная, только с правом создавать приходные накладные.")
            w = writer((login, pw))
            need(w, "Адрес сервера iiko на сервере не настроен.", HTTPStatus.CONFLICT)
            try:
                w.check()
            except invoice.IikoRefused as e:
                raise ApiError(HTTPStatus.BAD_REQUEST, "Не сохранено. %s" % e)
            os.makedirs(DATA, exist_ok=True)
            fd = os.open(account_path(), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"login": login, "password": pw}, f)
            log("Учётка iiko для накладных задана: %s" % login)
            return self.send(HTTPStatus.OK, {"set": True, "login": login})
        if what == "invoice/reopen":
            inv = self.the_invoice(body.get("id"), "ready")
            done = inv["data"].get("iiko_doc") or {}
            need(not (done.get("ok") or done.get("unclear")), "Накладная уже ушла в iiko: правьте её в iikoOffice.", HTTPStatus.CONFLICT)
            db.save_invoice(inv["id"], inv["data"], state="draft")
            return self.send(HTTPStatus.OK, invoice_out(db.invoice(inv["id"])))
        if what == "invoice/delete":
            inv = self.the_invoice(body.get("id"), "new", "error", "draft")
            db.run("DELETE FROM invoices WHERE id = ?", inv["id"])
            import shutil
            shutil.rmtree(os.path.dirname(photo_path(inv["id"], 1)), ignore_errors=True)
            return self.send(HTTPStatus.OK, {"ok": True})
        raise ApiError(HTTPStatus.NOT_FOUND, "Нет такого действия.")

    def api_invoice_page(self, iid, n, copy):
        """Фото одного листа: сначала как снято (хранится), затем уменьшенная копия для распознавания."""
        inv = self.the_invoice(iid, "new", "error", "draft")
        need(n.isdigit() and 1 <= int(n) <= invoice.MAX_PAGES, "Не больше %d листов в одной накладной." % invoice.MAX_PAGES)
        need(int(n) <= inv["pages"] + 1, "Листы добавляются по порядку.")
        kind = invoice.mime_of(self.raw)
        need(kind in ("JPEG", "PNG") if copy == "read" else len(self.raw) > 1000, "Это не фото. Снимите лист камерой телефона.")
        path = photo_path(inv["id"], n, copy)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(self.raw)
        if copy != "read" and int(n) > inv["pages"]:
            db.save_invoice(inv["id"], inv["data"], pages=int(n))
        return self.send(HTTPStatus.OK, {"ok": True, "pages": max(inv["pages"], int(n) if copy != "read" else 0)})

    def api_invoice_edit(self, body):
        """Правки шефа: поставщик, номер, дата, строка (товар iiko, сколько пришло, сколько это в iiko, сумма) или новая строка."""
        inv = self.the_invoice(body.get("id"), "draft")
        data = inv["data"]
        edits = data.setdefault("edits", {})
        amount = lambda v: v if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 10000000 else None   # noqa: E731
        if "supplier" in body:
            edits["supplier"] = str(body["supplier"] or "").strip()[:200]
        if "number" in body:
            edits["number"] = str(body["number"] or "").strip()[:40]
        if "date" in body:
            d = invoice.iso_date(str(body["date"] or "")[:20])
            need(d, "Дата: день, месяц, год.")
            edits["date"] = d
        if "total" in body:                       # итог с листа: шеф вписал или поправил прочитанный
            t = body["total"]
            need(t is None or t == "" or amount(t) is not None, "Итог на листе: число.")
            if t is None or t == "":
                edits.pop("total", None)
            else:
                edits["total"] = round(float(t), 2)
            edits.pop("total_ok", None)
        if "total_ok" in body:                    # шеф сверил с бумагой: сумма строк верная, хотя с итогом не сходится
            edits["total_ok"] = bool(body["total_ok"])
        if isinstance(body.get("add"), dict):
            a = body["add"]
            name, qty, gross = str(a.get("name") or "").strip()[:200], amount(a.get("qty")), amount(a.get("gross"))
            need(name and qty and gross is not None, "Новая строка: название, количество и сумма.")
            data["doc"]["rows"].append({"n": "", "code": "", "name": name, "qty": qty, "unit": invoice.unit_of(str(a.get("unit") or "")[:10]),
                                        "price": None, "net": None, "gross": round(gross, 2), "note": "", "flags": []})
        if isinstance(body.get("row"), dict):
            r = body["row"]
            view = invoice_view(inv)
            cur = next((x for x in view["rows"] if x["i"] == r.get("i")), None)
            need(cur, "Такой строки нет.", HTTPStatus.NOT_FOUND)
            e = edits.setdefault("rows", {}).setdefault(str(cur["i"]), {})
            differs = lambda a, b: a is None or b is None or abs(a - b) > 0.0005      # noqa: E731
            if "product" in r and stock.norm(str(r["product"])) != stock.norm(cur["product"]):
                catalog = invoice_ctx()[0]
                name = stock.norm(str(r["product"]))
                prod = next((p for p in catalog if stock.norm(p["name"]) == name), None)
                need(prod or not name, "Такого товара в iiko нет. Выберите из списка.")
                e["product_id"] = prod["id"] if prod else ""
                e.pop("factor", None)
                cur = dict(cur, factor=None)
            qty = cur["qty"]
            if "qty" in r:
                need(amount(r["qty"]), "Количество: число больше нуля.")
                if differs(r["qty"], cur["qty"]):
                    e["qty"] = qty = float(r["qty"])
            if "gross" in r:
                need(amount(r["gross"]) is not None, "Сумма: число.")
                if differs(r["gross"], cur["gross"]):
                    e["gross"] = round(float(r["gross"]), 2)
            if "iiko_qty" in r and qty and cur["factor"] is not None:     # товар сменили — пересчёт подберётся заново
                need(amount(r["iiko_qty"]), "Количество в iiko: число больше нуля.")
                if differs(r["iiko_qty"], round(qty * cur["factor"], 3)):
                    e["factor"] = float(r["iiko_qty"]) / qty
            if "skip" in r:
                e["skip"] = bool(r["skip"])
            if r.get("ok"):
                e["ok"] = True                 # шеф открыл строку и подтвердил: вопросов к ней больше нет
                if "product_id" not in e and cur["product_id"]:
                    e["product_id"] = cur["product_id"]
        db.save_invoice(inv["id"], data)
        inv = db.invoice(inv["id"])
        view = invoice_view(inv)
        db.save_invoice(inv["id"], inv["data"], supplier=view["supplier"] or view["supplier_doc"], number=view["number"],
                        doc_date=view["date"], total=view["total"])
        return self.send(HTTPStatus.OK, invoice_out(db.invoice(inv["id"])))

    def api_owner(self, method, what):
        """Экран владельца «Доступ»: кто входит в кабинет, приглашения; склад iiko, если сам не нашёлся."""
        if what == "users" and method == "GET":
            return self.send(HTTPStatus.OK, {"users": [dict(u, me=u["id"] == self.user["id"]) for u in
                                                       db.all("SELECT id, email, name, created FROM users ORDER BY id")]})
        body = self.json_body() if method == "POST" else {}
        if what == "users/invite" and method == "POST":
            email, name = str(body.get("email") or "").strip().lower()[:200], str(body.get("name") or "").strip()[:100]
            need(EMAIL_RE.match(email), "Укажите почту.")
            token = db.invite(email, name)
            log("Приглашение в кабинет: %s (выдал %s)" % (email, self.user["email"]))
            return self.send(HTTPStatus.OK, {"link": "%s%s/#invite=%s" % ((PUBLIC_URL or self.base_url()).rstrip("/"), PREFIX, token),
                                             "days": INVITE_DAYS})
        if what == "users/remove" and method == "POST":
            email = str(body.get("email") or "").strip().lower()
            need(email != self.user["email"], "Себя убрать нельзя.")
            need(db.remove(email), "Такого пользователя нет.", HTTPStatus.NOT_FOUND)
            log("Доступ убран: %s (убрал %s)" % (email, self.user["email"]))
            return self.send(HTTPStatus.OK, {"ok": True})
        if what == "stores" and method == "GET":
            c = cache()
            need(c, "Связь с iiko на сервере не настроена.")
            try:
                names = c.server.stores()
            except stock.StockError as e:
                raise ApiError(HTTPStatus.BAD_GATEWAY, str(e))
            return self.send(HTTPStatus.OK, {"stores": names, "current": c.server.store, "chosen": bool(db.setting("store"))})
        if what == "store" and method == "POST":
            global CACHE
            name = str(body.get("name") or "").strip()[:200]
            if name:
                db.set_setting("store", name)
            else:
                db.run("DELETE FROM settings WHERE key = 'store'")
            CACHE = None                       # следующий запрос остатков — уже с этим складом
            log("Склад кабинета: %s (выбрал %s)" % (name or "по умолчанию", self.user["email"]))
            return self.send(HTTPStatus.OK, {"ok": True, "store": name})
        raise ApiError(HTTPStatus.NOT_FOUND, "Нет такого действия.")

    def api_login(self):
        body = self.json_body()
        email = str(body.get("email") or "").strip().lower()[:200]
        keys = ["ip:" + self.client_ip(), "email:" + email]
        need(not rate_limited(keys), "Слишком много попыток. Подождите 15 минут.", HTTPStatus.TOO_MANY_REQUESTS)
        u = db.login(email, password_of(body)) or first_from_chef(email, password_of(body))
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
                note = ("Нет на складе %s: %s." % (ROLE_P["area"], ", ".join(query["missing"])) if query["missing"] else
                        "Назовите товар, например: «почему минус по %s?»" % ("лайму" if ROLE == "bar" else "филе куриному")
                        if act == "почему" else
                        "Назовите товар, например: «%s, когда последний приход?»" % ("апероль" if ROLE == "bar" else "филе куриное"))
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
MANIFEST = json.dumps({"name": TITLE, "short_name": ROLE_P["short"], "start_url": PREFIX + "/", "scope": PREFIX + "/",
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
        print("Ссылка-приглашение: %s (одноразовая, действует %d дней):" % (TITLE.lower(), INVITE_DAYS))
        print("%s%s/#invite=%s" % (PUBLIC_URL or "http://%s:%d" % (HOST, PORT), PREFIX, token))
        return
    if argv:
        sys.exit(__doc__)
    srv = make_server()
    threading.Thread(target=reminders, daemon=True).start()
    log(TITLE + ": http://%s:%d%s/  база %s; ИИ: %s" % (HOST, PORT, PREFIX, db.path,
                                                          ", ".join(m[0] for m in ai().models) or "нет ключей"))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main(sys.argv[1:])

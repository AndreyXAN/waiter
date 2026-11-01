"""
База кабинета ресторанов (SQLite, один файл cabinet.db).

Что хранится: пользователи кабинета (владельцы и администраторы ресторанов, суперадминистратор),
рестораны и их настройки, приглашения, столы, официанты, загруженные меню.
Пароли хранятся только как scrypt, ключи плат, коды официантов, приглашения и сессии — только как sha256:
по базе их не восстановить, показываются один раз при создании.
Позже (этап 2) сервер Кати будет читать эту же базу: ключ платы → ресторан и стол, код официанта → ресторан.
"""
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL DEFAULT '',
    pw_hash TEXT NOT NULL,
    is_super INTEGER NOT NULL DEFAULT 0,
    created INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS restaurants (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    address TEXT NOT NULL DEFAULT '',
    hours TEXT NOT NULL DEFAULT '',
    assistant TEXT NOT NULL DEFAULT 'Катя',
    greeting TEXT NOT NULL DEFAULT '',
    voice TEXT NOT NULL DEFAULT 'alena',
    created INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS members (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    restaurant_id INTEGER NOT NULL REFERENCES restaurants(id) ON DELETE CASCADE,
    role TEXT NOT NULL,                       -- owner | admin
    PRIMARY KEY (user_id, restaurant_id)
);
CREATE TABLE IF NOT EXISTS invites (
    id INTEGER PRIMARY KEY,
    token_hash TEXT NOT NULL UNIQUE,
    email TEXT NOT NULL,
    restaurant_id INTEGER REFERENCES restaurants(id) ON DELETE CASCADE,   -- NULL: приглашение суперадминистратора
    role TEXT NOT NULL,                       -- super | owner | admin
    created_by INTEGER,
    created INTEGER NOT NULL,
    expires INTEGER NOT NULL,
    used INTEGER
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created INTEGER NOT NULL,
    expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS tables (
    id INTEGER PRIMARY KEY,
    restaurant_id INTEGER NOT NULL REFERENCES restaurants(id) ON DELETE CASCADE,
    number TEXT NOT NULL,
    zone TEXT NOT NULL DEFAULT '',
    seats INTEGER NOT NULL DEFAULT 0,
    device_key_hash TEXT UNIQUE,
    device_key_hint TEXT NOT NULL DEFAULT '',
    created INTEGER NOT NULL,
    UNIQUE (restaurant_id, number)
);
CREATE TABLE IF NOT EXISTS waiters (
    id INTEGER PRIMARY KEY,
    restaurant_id INTEGER NOT NULL REFERENCES restaurants(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    phone TEXT NOT NULL DEFAULT '',
    code_hash TEXT UNIQUE,
    code_hint TEXT NOT NULL DEFAULT '',
    pin_hash TEXT,
    active INTEGER NOT NULL DEFAULT 1,
    created INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS waiter_tables (
    waiter_id INTEGER NOT NULL REFERENCES waiters(id) ON DELETE CASCADE,
    table_id INTEGER NOT NULL REFERENCES tables(id) ON DELETE CASCADE,
    PRIMARY KEY (waiter_id, table_id)
);
CREATE TABLE IF NOT EXISTS menus (
    id INTEGER PRIMARY KEY,
    restaurant_id INTEGER NOT NULL REFERENCES restaurants(id) ON DELETE CASCADE,
    file TEXT NOT NULL,                       -- имя файла в папке ресторана
    original_name TEXT NOT NULL DEFAULT '',
    dishes INTEGER NOT NULL DEFAULT 0,
    ok INTEGER NOT NULL DEFAULT 0,            -- 1: проверка без ошибок, меню можно включить
    report TEXT NOT NULL DEFAULT '{}',        -- итог проверки (json)
    uploaded_by INTEGER,
    uploaded INTEGER NOT NULL,
    active INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS dish_media (       -- фото и видео блюд для страницы стола (QR на светильнике)
    id INTEGER PRIMARY KEY,
    restaurant_id INTEGER NOT NULL REFERENCES restaurants(id) ON DELETE CASCADE,
    dish_key TEXT NOT NULL,                   -- название блюда без регистра и знаков (media_key): переживает новое меню
    dish_name TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL,                       -- photo | video
    file TEXT NOT NULL DEFAULT '',            -- имя файла в папке media ресторана; '' — фото из iiko убрали вручную
    source TEXT NOT NULL DEFAULT 'upload',    -- upload (загрузили в кабинете) | iiko (скачано из меню iiko)
    source_url TEXT NOT NULL DEFAULT '',
    created INTEGER NOT NULL,
    UNIQUE (restaurant_id, dish_key, kind)
);
CREATE TABLE IF NOT EXISTS lamp_tickets (     -- одноразовые билеты привязки светильника к столу
    ticket_hash TEXT PRIMARY KEY,
    restaurant_id INTEGER NOT NULL REFERENCES restaurants(id) ON DELETE CASCADE,
    table_id INTEGER NOT NULL REFERENCES tables(id) ON DELETE CASCADE,
    expires INTEGER NOT NULL
);
"""

INVITE_DAYS = 7
LAMP_TICKET_S = 20 * 60     # билет привязки светильника живёт 20 минут
SESSION_DAYS = 30
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"    # без 0/O и 1/I: код диктуют голосом и вводят на часах


def now():
    return int(time.time())


def sha(token):
    return hashlib.sha256(token.encode()).hexdigest()


def hash_password(pw):
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return "scrypt$%s$%s" % (salt.hex(), h.hex())


def check_password(pw, stored):
    try:
        kind, salt, h = stored.split("$")
    except ValueError:
        return False
    if kind != "scrypt":
        return False
    got = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1, dklen=32)
    return hmac.compare_digest(got.hex(), h)


def new_device_key():
    return "tbl_" + secrets.token_urlsafe(18)


def new_waiter_code():
    c = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
    return c[:4] + "-" + c[4:]


def pin_hash(rid, pin):
    """PIN часов (5 цифр) уникален внутри ресторана; хранится только sha256 вместе с номером ресторана."""
    return sha("pin:%s:%s" % (rid, pin))


def new_pin():
    """Случайный PIN из 5 цифр, но не 11111, не 12345 и подобные: их пробуют первыми."""
    while True:
        p = "".join(secrets.choice("0123456789") for _ in range(5))
        steps = {int(b) - int(a) for a, b in zip(p, p[1:])}
        if len(set(p)) > 2 and steps not in ({1}, {-1}):
            return p


def natural_key(s):
    """Для сортировки: числа внутри строки сравниваются как числа (2 < 10)."""
    import re
    return [(0, int(x), "") if x.isdigit() else (1, 0, x.lower()) for x in re.split(r"(\d+)", s) if x]


def norm_code(code):
    """«abcd efgh», «ABCD-EFGH» → «ABCD-EFGH»: так код и хранится."""
    c = "".join(ch for ch in code.upper() if ch.isalnum())
    return c[:4] + "-" + c[4:] if len(c) == 8 else c


def norm_email(email):
    return (email or "").strip().lower()


class Store:
    def __init__(self, path):
        self.path = path
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.execute("PRAGMA journal_mode = WAL")    # Катя сможет читать базу, пока кабинет пишет
        self.db.executescript(SCHEMA)
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(waiters)")}
        if "pin_hash" not in cols:      # база создана до PIN-кодов часов
            self.db.execute("ALTER TABLE waiters ADD COLUMN pin_hash TEXT")
        if "iiko_id" not in cols:       # база создана до переноса официантов из iiko
            self.db.execute("ALTER TABLE waiters ADD COLUMN iiko_id TEXT NOT NULL DEFAULT ''")
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(restaurants)")}
        if "iiko_org_id" not in cols:   # база создана до связи с iiko
            self.db.execute("ALTER TABLE restaurants ADD COLUMN iiko_org_id TEXT NOT NULL DEFAULT ''")
            self.db.execute("ALTER TABLE restaurants ADD COLUMN iiko_org_name TEXT NOT NULL DEFAULT ''")
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(tables)")}
        if "iiko_id" not in cols:
            self.db.execute("ALTER TABLE tables ADD COLUMN iiko_id TEXT NOT NULL DEFAULT ''")
        if "lamp" not in cols:          # база создана до привязки светильников с телефона
            self.db.execute("ALTER TABLE tables ADD COLUMN lamp TEXT NOT NULL DEFAULT ''")
            self.db.execute("ALTER TABLE tables ADD COLUMN lamp_at INTEGER NOT NULL DEFAULT 0")
        if "guest_code" not in cols:    # база создана до QR-кода стола для гостей
            self.db.execute("ALTER TABLE tables ADD COLUMN guest_code TEXT NOT NULL DEFAULT ''")
        self.db.execute("CREATE UNIQUE INDEX IF NOT EXISTS tables_guest_code ON tables(guest_code) WHERE guest_code != ''")
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(restaurants)")}
        if "wifi_ssid" not in cols:     # Wi-Fi ресторана: его получает светильник при привязке
            self.db.execute("ALTER TABLE restaurants ADD COLUMN wifi_ssid TEXT NOT NULL DEFAULT ''")
            self.db.execute("ALTER TABLE restaurants ADD COLUMN wifi_pass TEXT NOT NULL DEFAULT ''")

    # ---------------------------------------------------------------- общее

    def q(self, sql, *args):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def one(self, sql, *args):
        rows = self.q(sql, *args)
        return rows[0] if rows else None

    def run(self, sql, *args):
        with self.lock:
            return self.db.execute(sql, args).lastrowid

    def tx(self):
        """with store.tx(): несколько изменений сразу (всё или ничего)."""
        store = self

        class Tx:
            def __enter__(self):
                store.lock.acquire()
                store.db.execute("BEGIN IMMEDIATE")

            def __exit__(self, exc_type, exc, tb):
                try:
                    store.db.execute("ROLLBACK" if exc_type else "COMMIT")
                finally:
                    store.lock.release()
        return Tx()

    # ---------------------------------------------------------------- пользователи и сессии

    def user_by_email(self, email):
        return self.one("SELECT * FROM users WHERE email = ?", norm_email(email))

    def user(self, uid):
        return self.one("SELECT * FROM users WHERE id = ?", uid)

    def login(self, email, password):
        u = self.user_by_email(email)
        if not u:
            check_password(password, hash_password("x"))     # время ответа одинаковое: не выдаём, есть ли почта
            return None
        return u if check_password(password, u["pw_hash"]) else None

    def new_session(self, uid):
        token = secrets.token_urlsafe(32)
        self.run("DELETE FROM sessions WHERE expires < ?", now())
        self.run("INSERT INTO sessions (token_hash, user_id, created, expires) VALUES (?, ?, ?, ?)",
                 sha(token), uid, now(), now() + SESSION_DAYS * 86400)
        return token

    def session_user(self, token):
        if not token:
            return None
        return self.one("SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id "
                        "WHERE s.token_hash = ? AND s.expires > ?", sha(token), now())

    def end_session(self, token):
        self.run("DELETE FROM sessions WHERE token_hash = ?", sha(token or ""))

    # ---------------------------------------------------------------- приглашения

    def create_invite(self, email, role, restaurant_id=None, created_by=None):
        token = secrets.token_urlsafe(24)
        email = norm_email(email)
        # прежнее неиспользованное приглашение того же человека в тот же ресторан больше не действует
        self.run("DELETE FROM invites WHERE email = ? AND restaurant_id IS ? AND used IS NULL", email, restaurant_id)
        self.run("INSERT INTO invites (token_hash, email, restaurant_id, role, created_by, created, expires) "
                 "VALUES (?, ?, ?, ?, ?, ?, ?)", sha(token), email, restaurant_id, role, created_by,
                 now(), now() + INVITE_DAYS * 86400)
        return token

    def invite(self, token):
        return self.one("SELECT i.*, r.name AS restaurant_name FROM invites i "
                        "LEFT JOIN restaurants r ON r.id = i.restaurant_id "
                        "WHERE i.token_hash = ? AND i.used IS NULL AND i.expires > ?", sha(token or ""), now())

    def accept_invite(self, token, name, password):
        """Возвращает пользователя или None. Новый пользователь задаёт имя и пароль; уже зарегистрированный
        входит своим паролем (проверка пароля — до вызова, см. cabinet.py)."""
        with self.tx():
            inv = self.invite(token)
            if not inv:
                return None
            u = self.user_by_email(inv["email"])
            if not u:
                uid = self.run("INSERT INTO users (email, name, pw_hash, is_super, created) VALUES (?, ?, ?, 0, ?)",
                               inv["email"], name.strip(), hash_password(password), now())
            else:
                uid = u["id"]
            if inv["role"] == "super":
                self.run("UPDATE users SET is_super = 1 WHERE id = ?", uid)
            elif inv["restaurant_id"]:
                cur = self.one("SELECT role FROM members WHERE user_id = ? AND restaurant_id = ?",
                               uid, inv["restaurant_id"])
                role = "owner" if inv["role"] == "owner" or (cur and cur["role"] == "owner") else "admin"
                self.run("INSERT OR REPLACE INTO members (user_id, restaurant_id, role) VALUES (?, ?, ?)",
                         uid, inv["restaurant_id"], role)
            self.run("UPDATE invites SET used = ? WHERE id = ?", now(), inv["id"])
            return self.user(uid)

    def pending_invites(self, rid):
        return self.q("SELECT id, email, role, created, expires FROM invites "
                      "WHERE restaurant_id = ? AND used IS NULL AND expires > ? ORDER BY created", rid, now())

    # ---------------------------------------------------------------- рестораны

    def role_in(self, user, rid):
        """owner | admin | super | None"""
        m = self.one("SELECT role FROM members WHERE user_id = ? AND restaurant_id = ?", user["id"], rid)
        if m:
            return m["role"]
        return "super" if user["is_super"] else None

    def restaurants_for(self, user):
        if user["is_super"]:
            return self.q("SELECT r.*, (SELECT role FROM members m WHERE m.restaurant_id = r.id AND m.user_id = ?) "
                          "AS role FROM restaurants r ORDER BY r.name", user["id"])
        return self.q("SELECT r.*, m.role FROM restaurants r JOIN members m ON m.restaurant_id = r.id "
                      "WHERE m.user_id = ? ORDER BY r.name", user["id"])

    def restaurant(self, rid):
        return self.one("SELECT * FROM restaurants WHERE id = ?", rid)

    def create_restaurant(self, name):
        return self.run("INSERT INTO restaurants (name, created) VALUES (?, ?)", name.strip(), now())

    def update_restaurant(self, rid, fields):
        allowed = ("name", "address", "hours", "assistant", "greeting", "voice", "wifi_ssid", "wifi_pass")
        sets = [(k, str(v).strip()) for k, v in fields.items() if k in allowed]
        if sets:
            self.run("UPDATE restaurants SET %s WHERE id = ?" % ", ".join(k + " = ?" for k, _ in sets),
                     *[v for _, v in sets], rid)

    def set_iiko_org(self, rid, org_id, org_name):
        """Какой ресторан в iiko соответствует ресторану кабинета ('' — не связан)."""
        self.run("UPDATE restaurants SET iiko_org_id = ?, iiko_org_name = ? WHERE id = ?", org_id, org_name, rid)

    def members(self, rid):
        return self.q("SELECT u.id, u.email, u.name, m.role FROM members m JOIN users u ON u.id = m.user_id "
                      "WHERE m.restaurant_id = ? ORDER BY m.role DESC, u.name", rid)

    def remove_member(self, rid, uid):
        with self.tx():
            m = self.one("SELECT role FROM members WHERE user_id = ? AND restaurant_id = ?", uid, rid)
            if not m:
                return "not_found"
            if m["role"] == "owner" and \
                    self.one("SELECT COUNT(*) AS n FROM members WHERE restaurant_id = ? AND role = 'owner'", rid)["n"] <= 1:
                return "last_owner"
            self.run("DELETE FROM members WHERE user_id = ? AND restaurant_id = ?", uid, rid)
            return "ok"

    # ---------------------------------------------------------------- столы

    def tables(self, rid):
        rows = self.q("SELECT id, number, zone, seats, device_key_hint, device_key_hash IS NOT NULL AS has_key, "
                      "lamp, lamp_at, guest_code != '' AS has_qr "
                      "FROM tables WHERE restaurant_id = ?", rid)
        rows.sort(key=lambda t: natural_key(t["number"]))     # «Италия 2» раньше «Италия 10»
        return rows

    def table(self, rid, tid):
        return self.one("SELECT * FROM tables WHERE id = ? AND restaurant_id = ?", tid, rid)

    def guest_code(self, rid, tid):
        """Код стола в QR-коде для гостей (https://сервер/m/КОД). Создаётся один раз: напечатанный QR не устаревает.
        Код случайный (не номер стола), поэтому чужой стол по нему не угадать."""
        for _ in range(5):
            t = self.table(rid, tid)
            if not t or t["guest_code"]:
                return t["guest_code"] if t else ""
            try:
                self.run("UPDATE tables SET guest_code = ? WHERE id = ? AND restaurant_id = ? AND guest_code = ''",
                         secrets.token_urlsafe(6), tid, rid)
            except sqlite3.IntegrityError:      # такой код уже есть у другого стола: берём другой
                continue
        return (self.table(rid, tid) or {}).get("guest_code", "")

    # ---------------------------------------------------------------- фото и видео блюд

    def media(self, rid):
        return self.q("SELECT * FROM dish_media WHERE restaurant_id = ? ORDER BY dish_key, kind", rid)

    def set_media(self, rid, key, name, kind, file, source="upload", url=""):
        """Фото или видео блюда (одно каждого вида). Возвращает имя прежнего файла, чтобы его удалить."""
        with self.tx():
            old = self.one("SELECT file FROM dish_media WHERE restaurant_id = ? AND dish_key = ? AND kind = ?", rid, key, kind)
            self.run("INSERT INTO dish_media (restaurant_id, dish_key, dish_name, kind, file, source, source_url, created) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (restaurant_id, dish_key, kind) DO UPDATE SET "
                     "dish_name = excluded.dish_name, file = excluded.file, source = excluded.source, "
                     "source_url = excluded.source_url, created = excluded.created",
                     rid, key, name, kind, file, source, url, now())
        return old["file"] if old and old["file"] != file else ""

    def delete_media(self, rid, mid):
        """Убрать фото или видео. Фото из iiko не удаляется из базы, а помечается пустым: иначе оно скачается снова."""
        with self.tx():
            m = self.one("SELECT * FROM dish_media WHERE id = ? AND restaurant_id = ?", mid, rid)
            if not m:
                return None
            if m["source"] == "iiko" or m["source"] == "removed":
                self.run("UPDATE dish_media SET file = '', source = 'removed' WHERE id = ?", mid)
            else:
                self.run("DELETE FROM dish_media WHERE id = ?", mid)
        return m

    def add_table(self, rid, number, zone="", seats=0):
        return self.run("INSERT INTO tables (restaurant_id, number, zone, seats, created) VALUES (?, ?, ?, ?, ?)",
                        rid, number, zone, seats, now())

    def set_table_count(self, rid, count):
        """Количество столов: добавляет недостающие номера 1..count. Лишние не удаляет (там могут быть платы)."""
        have = {t["number"] for t in self.tables(rid)}
        added = 0
        with self.tx():
            for n in range(1, count + 1):
                if str(n) not in have:
                    self.add_table(rid, str(n))
                    added += 1
        return added

    def import_iiko_tables(self, rid, iiko_tables):
        """Столы из iiko ([{"id", "number", "zone", "seats"}]) в кабинет: недостающие номера добавляет,
        у существующих запоминает id стола в iiko (и зал, если он не заполнен). Ничего не удаляет."""
        rows = self.q("SELECT id, number, zone, iiko_id FROM tables WHERE restaurant_id = ?", rid)
        have = {t["number"]: t for t in rows}
        by_iiko = {t["iiko_id"]: t for t in rows if t["iiko_id"]}
        added = linked = 0
        with self.tx():
            for t in iiko_tables:
                cur = by_iiko.get(t["id"]) or have.get(t["number"])
                if cur is not None and cur["number"] != t["number"] and t["number"] not in have:
                    # стол уже связан с iiko, но там его зал переименовали: имя берём из iiko
                    self.run("UPDATE tables SET number = ? WHERE id = ?", t["number"], cur["id"])
                    have[t["number"]] = cur
                if cur is None:
                    tid = self.add_table(rid, t["number"], t["zone"], t["seats"])
                    self.run("UPDATE tables SET iiko_id = ? WHERE id = ?", t["id"], tid)
                    have[t["number"]] = {"id": tid}
                    added += 1
                else:
                    self.run("UPDATE tables SET iiko_id = ?, zone = CASE WHEN zone = '' THEN ? ELSE zone END "
                             "WHERE id = ?", t["id"], t["zone"], cur["id"])
                    linked += 1
        return added, linked

    def update_table(self, rid, tid, number, zone, seats):
        self.run("UPDATE tables SET number = ?, zone = ?, seats = ? WHERE id = ? AND restaurant_id = ?",
                 number, zone, seats, tid, rid)

    def delete_table(self, rid, tid):
        self.run("DELETE FROM tables WHERE id = ? AND restaurant_id = ?", tid, rid)

    def new_table_key(self, rid, tid):
        key = new_device_key()
        self.run("UPDATE tables SET device_key_hash = ?, device_key_hint = ?, lamp = '', lamp_at = 0 "
                 "WHERE id = ? AND restaurant_id = ?", sha(key), key[-4:], tid, rid)
        return key

    # ---------------------------------------------------------------- светильники

    def new_lamp_ticket(self, rid, tid):
        """Билет привязки: приложение кабинета передаёт его светильнику вместе с Wi-Fi, светильник меняет его
        на ключ стола (claim_lamp). Одноразовый, живёт LAMP_TICKET_S. Буквы без 0/O и 1/I."""
        ticket = "".join(secrets.choice(CODE_ALPHABET) for _ in range(10))
        with self.tx():
            self.run("DELETE FROM lamp_tickets WHERE expires < ?", now())
            self.run("INSERT INTO lamp_tickets (ticket_hash, restaurant_id, table_id, expires) VALUES (?, ?, ?, ?)",
                     sha(ticket), rid, tid, now() + LAMP_TICKET_S)
        return ticket

    def claim_lamp(self, ticket, lamp):
        """Светильник предъявил билет: стол получает новый ключ (старый перестаёт работать), билет гасится.
        Возвращает {"key", "number", "restaurant_id", "restaurant"} или None."""
        with self.tx():
            t = self.one("SELECT k.restaurant_id, k.table_id, t.number, r.name AS restaurant FROM lamp_tickets k "
                         "JOIN tables t ON t.id = k.table_id JOIN restaurants r ON r.id = k.restaurant_id "
                         "WHERE k.ticket_hash = ? AND k.expires >= ?", sha(ticket or ""), now())
            if not t:
                return None
            self.run("DELETE FROM lamp_tickets WHERE ticket_hash = ?", sha(ticket))
            # этот светильник мог стоять на другом столе: там он больше не числится
            self.run("UPDATE tables SET device_key_hash = NULL, device_key_hint = '', lamp = '', lamp_at = 0 "
                     "WHERE restaurant_id = ? AND lamp = ? AND id != ?", t["restaurant_id"], lamp, t["table_id"])
            key = self.new_table_key(t["restaurant_id"], t["table_id"])
            self.run("UPDATE tables SET lamp = ?, lamp_at = ? WHERE id = ?", lamp, now(), t["table_id"])
        return {"key": key, "number": t["number"], "restaurant_id": t["restaurant_id"], "restaurant": t["restaurant"]}

    def unpair_lamp(self, rid, tid):
        """Отвязать светильник: его ключ перестаёт работать, светильник снова ждёт привязки."""
        self.run("UPDATE tables SET device_key_hash = NULL, device_key_hint = '', lamp = '', lamp_at = 0 "
                 "WHERE id = ? AND restaurant_id = ?", tid, rid)

    def table_by_device_key(self, key):
        """Для сервера Кати (этап 2): ключ платы → ресторан и стол."""
        return self.one("SELECT restaurant_id, number FROM tables WHERE device_key_hash = ?", sha(key or ""))

    # ---------------------------------------------------------------- официанты

    def waiters(self, rid):
        rows = self.q("SELECT id, name, phone, code_hint, active, pin_hash IS NOT NULL AS has_pin, iiko_id "
                      "FROM waiters WHERE restaurant_id = ? ORDER BY name", rid)
        links = self.q("SELECT wt.waiter_id, wt.table_id FROM waiter_tables wt JOIN waiters w ON w.id = wt.waiter_id "
                       "WHERE w.restaurant_id = ?", rid)
        for w in rows:
            w["table_ids"] = [x["table_id"] for x in links if x["waiter_id"] == w["id"]]
        return rows

    def waiter(self, rid, wid):
        return self.one("SELECT * FROM waiters WHERE id = ? AND restaurant_id = ?", wid, rid)

    def _set_waiter_tables(self, rid, wid, table_ids):
        own = {t["id"] for t in self.tables(rid)}
        self.run("DELETE FROM waiter_tables WHERE waiter_id = ?", wid)
        for tid in table_ids:
            if tid in own:
                self.run("INSERT OR IGNORE INTO waiter_tables (waiter_id, table_id) VALUES (?, ?)", wid, tid)

    def add_waiter(self, rid, name, phone="", table_ids=()):
        code = new_waiter_code()
        with self.tx():
            wid = self.run("INSERT INTO waiters (restaurant_id, name, phone, code_hash, code_hint, created) "
                           "VALUES (?, ?, ?, ?, ?, ?)", rid, name, phone, sha(code), code[-2:], now())
            self._set_waiter_tables(rid, wid, table_ids)
        return wid, code

    def import_iiko_waiters(self, rid, people, gone=()):
        """Официанты из iiko ([{"id", "name"}]) в кабинет. Связанного (по id iiko, иначе по имени) переименовывает
        как в iiko; недостающего добавляет с новым кодом первого входа. Тех, кого в iiko больше нет среди работающих
        (gone: id iiko), выключает. Ничего не удаляет. Возвращает (новые [{"name", "code"}], связано, выключено)."""
        rows = self.q("SELECT id, name, iiko_id FROM waiters WHERE restaurant_id = ?", rid)
        by_iiko = {w["iiko_id"]: w for w in rows if w["iiko_id"]}
        by_name = {}
        for w in rows:
            if not w["iiko_id"]:
                by_name.setdefault(w["name"].strip().lower(), w)
        added, linked, off = [], 0, 0
        with self.tx():
            for p in people:
                cur = by_iiko.get(p["id"]) or by_name.pop(p["name"].strip().lower(), None)
                if cur is None:
                    code = new_waiter_code()
                    self.run("INSERT INTO waiters (restaurant_id, name, code_hash, code_hint, created, iiko_id) "
                             "VALUES (?, ?, ?, ?, ?, ?)", rid, p["name"], sha(code), code[-2:], now(), p["id"])
                    added.append({"name": p["name"], "code": code})
                else:
                    self.run("UPDATE waiters SET iiko_id = ?, name = ? WHERE id = ?", p["id"], p["name"], cur["id"])
                    linked += 1
            for iid in gone:
                w = by_iiko.get(iid)
                if w:
                    off += self.db.execute("UPDATE waiters SET active = 0 WHERE id = ? AND active = 1", (w["id"],)).rowcount
        return added, linked, off

    def update_waiter(self, rid, wid, name, phone, active, table_ids):
        with self.tx():
            self.run("UPDATE waiters SET name = ?, phone = ?, active = ? WHERE id = ? AND restaurant_id = ?",
                     name, phone, 1 if active else 0, wid, rid)
            self._set_waiter_tables(rid, wid, table_ids)

    def delete_waiter(self, rid, wid):
        self.run("DELETE FROM waiters WHERE id = ? AND restaurant_id = ?", wid, rid)

    def new_waiter_code(self, rid, wid):
        code = new_waiter_code()
        self.run("UPDATE waiters SET code_hash = ?, code_hint = ? WHERE id = ? AND restaurant_id = ?",
                 sha(code), code[-2:], wid, rid)
        return code

    def new_waiter_pin(self, rid, wid):
        """Новый PIN для входа на часах; старый перестаёт действовать. Показывается один раз."""
        with self.tx():
            taken = {r["pin_hash"] for r in self.q("SELECT pin_hash FROM waiters WHERE restaurant_id = ? AND id != ?",
                                                    rid, wid)}
            pin = new_pin()
            while pin_hash(rid, pin) in taken:
                pin = new_pin()
            self.run("UPDATE waiters SET pin_hash = ? WHERE id = ? AND restaurant_id = ?", pin_hash(rid, pin), wid, rid)
        return pin

    def waiter_by_pin(self, rid, pin):
        """Для сервера Кати: PIN на часах ресторана → официант."""
        return self.one("SELECT id, restaurant_id, name FROM waiters WHERE restaurant_id = ? AND pin_hash = ? AND active = 1",
                        rid, pin_hash(rid, str(pin or "")))

    def waiter_by_code(self, code):
        """Для сервера Кати, часов и приложения официанта (этапы 2–3): код → официант и ресторан."""
        return self.one("SELECT id, restaurant_id, name FROM waiters WHERE code_hash = ? AND active = 1",
                        sha(norm_code(code or "")))

    # ---------------------------------------------------------------- меню

    def add_menu(self, rid, file, original_name, dishes, ok, report, uid):
        return self.run("INSERT INTO menus (restaurant_id, file, original_name, dishes, ok, report, uploaded_by, uploaded) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rid, file, original_name, dishes, 1 if ok else 0,
                        json.dumps(report, ensure_ascii=False), uid, now())

    def menus(self, rid):
        rows = self.q("SELECT m.id, m.original_name, m.dishes, m.ok, m.report, m.uploaded, m.active, u.name AS by_name "
                      "FROM menus m LEFT JOIN users u ON u.id = m.uploaded_by WHERE m.restaurant_id = ? "
                      "ORDER BY m.uploaded DESC, m.id DESC LIMIT 20", rid)
        for m in rows:
            m["report"] = json.loads(m["report"] or "{}")
        return rows

    def menu(self, rid, mid):
        return self.one("SELECT * FROM menus WHERE id = ? AND restaurant_id = ?", mid, rid)

    def activate_menu(self, rid, mid):
        with self.tx():
            self.run("UPDATE menus SET active = 0 WHERE restaurant_id = ?", rid)
            self.run("UPDATE menus SET active = 1 WHERE id = ? AND restaurant_id = ?", mid, rid)

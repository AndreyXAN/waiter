"""
Игра-тренажёр для официантов: ИИ голосом задаёт 10 вопросов по карточкам меню, официант отвечает голосом,
после десятого вопроса — общий разбор (что верно, что упущено, как ответить профессионально, пример, балл).
Рейтинг по месяцам: каждый месяц новая таблица, прошлые хранятся. Рейтинг видят все официанты (решение
Андрея 03.11.2026) и управляющий в своём кабинете (/manager/, вкладка «Игра»).

Это отдельная служба (waiter-quiz) рядом с сервером Кати, за тем же Caddy: https://сервер/quiz/ .
Приложение ставится на телефон (PWA). Официант получает ссылку-приглашение на свой телефон, задаёт ПИН,
и дальше перед каждой игрой вводит ПИН: так понятно, кто отвечает (строгая защита не нужна).
Список официантов — из iiko (cabinet/iiko.py, только чтение). Факты — только из карточек меню (game.py).
Лучшие ответы официантов управляющий отбирает в образцы для Кати (вкладка «Игра» → «Образцы для Кати»):
они пишутся в QUIZ_DATA/gold.json, Катя (server/llm.py GoldExamples) перенимает из них тон и подачу.

Запуск:
    python3 quiz.py                         сервер (по умолчанию 127.0.0.1:8800)
    python3 quiz.py staff                   сотрудники из iiko с номерами (кто уже играет — отмечен)
    python3 quiz.py invite НОМЕР|ИМЯ ...    ссылка-приглашение (одноразовая, 7 дней) для каждого
    python3 quiz.py players                 кто играет
    python3 quiz.py remove ИМЯ              убрать игрока (его результаты остаются в истории)

Настройки через переменные окружения:
    QUIZ_HOST, QUIZ_PORT   адрес и порт, по умолчанию 127.0.0.1 и 8800
    QUIZ_DATA              папка базы и озвученных вопросов, по умолчанию ./quiz_data
    PUBLIC_URL             внешний адрес (https://...), для ссылок-приглашений
    CABINET_DIR            папка кабинета ресторанов (iiko.py), по умолчанию ../cabinet
    IIKO_API_LOGIN, IIKO_APP_ID, IIKO_CLIENT_SECRET   ключи iikoCloud (/etc/waiter/iiko.env), см. cabinet/iiko.py
    YC_*, GIGACHAT_*, QUIZ_MODELS, CABINET_DB, MENU_FILE   речь, ИИ и меню, см. speech.py и game.py
"""
import collections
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

import game
import rating
import speech

HERE = os.path.dirname(os.path.abspath(__file__))
HOST = os.environ.get("QUIZ_HOST", "127.0.0.1")
PORT = int(os.environ.get("QUIZ_PORT", "8800"))
DATA = os.environ.get("QUIZ_DATA", os.path.join(HERE, "quiz_data"))
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")
PREFIX = "/quiz"
COOKIE = "quiz_device"
DEVICE_DAYS = 400             # телефон официанта помнит его больше года; ПИН — перед каждой игрой
INVITE_DAYS = 7
GAME_HOURS = 3                # незаконченная игра старше трёх часов не продолжается
MAX_JSON = 16 * 1024
RATE = 16000                  # звук с телефона: PCM 16 бит моно 16 кГц
MAX_AUDIO = RATE * 2 * speech.MAX_SECONDS
PIN_RE = re.compile(r"^\d{4,6}$")
PIN_FAILS = {}                # игрок или ip -> [время неудачных попыток]
PIN_LIMIT = (8, 900)          # не больше 8 неверных ПИН за 15 минут

db = None
GRADER = None
RECOGNIZE = speech.recognize
SYNTHESIZE = speech.synthesize
STAFF = None                  # сотрудники iiko; проверка подставляет свой список
STAFF_CACHE = {"at": 0, "list": []}
INTERNAL_TOKEN = os.environ.get("QUIZ_INTERNAL_TOKEN", "")   # кабинет управляющего: приглашения (только с этой машины)
DISHES = {"at": 0, "path": "", "mtime": 0, "list": []}
work = threading.Event()      # разбудить разбор ответов
GOLD_MIN = 8                  # ответ с баллом от 8 из 10 — кандидат в образцы для Кати
GOLD_MAX = 600                # самый длинный образец (знаков)
GOLD_KINDS = ("composition", "weight", "price", "cooking", "story", "pairing")   # без аллергенов


def log(*args):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *args, flush=True)


def sha(s):
    return hashlib.sha256(s.encode()).hexdigest()


def hash_pin(pin):
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pin.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return "scrypt$%s$%s" % (salt.hex(), h.hex())


def check_pin(pin, stored):
    try:
        kind, salt, h = stored.split("$")
        got = hashlib.scrypt(pin.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1, dklen=32)
    except (ValueError, AttributeError):
        return False
    return kind == "scrypt" and hmac.compare_digest(got.hex(), h)


SCHEMA = """
CREATE TABLE IF NOT EXISTS players (id INTEGER PRIMARY KEY, iiko_id TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
                                    pin_hash TEXT, active INTEGER NOT NULL DEFAULT 1, created INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS invites (token_hash TEXT PRIMARY KEY, player_id INTEGER NOT NULL, expires INTEGER NOT NULL,
                                    used INTEGER);
CREATE TABLE IF NOT EXISTS devices (token_hash TEXT PRIMARY KEY, player_id INTEGER NOT NULL, created INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS games (id INTEGER PRIMARY KEY, player_id INTEGER NOT NULL,
                                  status TEXT NOT NULL,          -- active, grading, done, abandoned
                                  month TEXT NOT NULL DEFAULT '', started INTEGER NOT NULL, finished INTEGER,
                                  score INTEGER, model TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS answers (game_id INTEGER NOT NULL, n INTEGER NOT NULL, kind TEXT NOT NULL, dish TEXT NOT NULL,
                                    question TEXT NOT NULL, card TEXT NOT NULL, keys TEXT NOT NULL, example TEXT NOT NULL,
                                    heard TEXT, voice INTEGER NOT NULL DEFAULT 0, graded INTEGER NOT NULL DEFAULT 0,
                                    score INTEGER, review TEXT, PRIMARY KEY (game_id, n));
CREATE INDEX IF NOT EXISTS games_month ON games (status, month);
-- образцы для Кати: ответ официанта попадает сюда только после «В эталон» управляющего (status gold);
-- skip — управляющий решил, что ответ не подходит (больше не предлагается)
CREATE TABLE IF NOT EXISTS gold (id INTEGER PRIMARY KEY, game_id INTEGER NOT NULL, n INTEGER NOT NULL,
                                 kind TEXT NOT NULL, dish TEXT NOT NULL, question TEXT NOT NULL, text TEXT NOT NULL,
                                 status TEXT NOT NULL, created INTEGER NOT NULL, UNIQUE (game_id, n));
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

    def read(self, fn, *args):
        """Рейтинг и разборы (rating.py) под общим замком."""
        with self.lock:
            return fn(self.conn, *args)

    # ---- игроки и приглашения
    def player_for(self, iiko_id, name):
        p = self.one("SELECT * FROM players WHERE iiko_id = ?", iiko_id)
        if p:
            self.run("UPDATE players SET name = ?, active = 1 WHERE id = ?", name, p["id"])
            return p["id"]
        return self.run("INSERT INTO players (iiko_id, name, created) VALUES (?, ?, ?)",
                        iiko_id, name, int(time.time())).lastrowid

    def invite(self, player_id):
        token = secrets.token_urlsafe(18)
        self.run("UPDATE invites SET used = ? WHERE player_id = ? AND used IS NULL", int(time.time()), player_id)
        self.run("INSERT INTO invites (token_hash, player_id, expires) VALUES (?, ?, ?)",
                 sha(token), player_id, int(time.time()) + INVITE_DAYS * 86400)
        return token

    def invite_by_token(self, token):
        return self.one("SELECT i.*, p.name FROM invites i JOIN players p ON p.id = i.player_id "
                        "WHERE i.token_hash = ? AND i.used IS NULL AND i.expires > ? AND p.active = 1",
                        sha(token or ""), int(time.time()))

    def accept(self, token, pin):
        inv = self.invite_by_token(token)
        if not inv:
            return None
        self.run("UPDATE invites SET used = ? WHERE token_hash = ?", int(time.time()), sha(token))
        self.run("UPDATE players SET pin_hash = ? WHERE id = ?", hash_pin(pin), inv["player_id"])
        return inv["player_id"]

    def new_device(self, player_id):
        token = secrets.token_urlsafe(32)
        self.run("INSERT INTO devices (token_hash, player_id, created) VALUES (?, ?, ?)",
                 sha(token), player_id, int(time.time()))
        return token

    def device_player(self, token):
        if not token:
            return None
        return self.one("SELECT p.* FROM devices d JOIN players p ON p.id = d.player_id "
                        "WHERE d.token_hash = ? AND p.active = 1", sha(token))

    def remove(self, player_id):
        self.run("UPDATE players SET active = 0, pin_hash = NULL WHERE id = ?", player_id)
        self.run("DELETE FROM devices WHERE player_id = ?", player_id)
        self.run("UPDATE invites SET used = ? WHERE player_id = ? AND used IS NULL", int(time.time()), player_id)

    # ---- игра
    def new_game(self, player_id, questions):
        with self.lock:
            c = self.conn
            c.execute("UPDATE games SET status = 'abandoned' WHERE player_id = ? AND status = 'active'", (player_id,))
            gid = c.execute("INSERT INTO games (player_id, status, started) VALUES (?, 'active', ?)",
                            (player_id, int(time.time()))).lastrowid
            for n, q in enumerate(questions, 1):
                c.execute("INSERT INTO answers (game_id, n, kind, dish, question, card, keys, example) "
                          "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (gid, n, q["kind"], q["dish"], q["text"], q["card"],
                                                              json.dumps(q["keys"], ensure_ascii=False), q["example"]))
            c.commit()
        return gid

    def active_game(self, player_id):
        g = self.one("SELECT * FROM games WHERE player_id = ? AND status = 'active' ORDER BY id DESC LIMIT 1", player_id)
        if g and time.time() - g["started"] > GAME_HOURS * 3600:
            self.run("UPDATE games SET status = 'abandoned' WHERE id = ?", g["id"])
            return None
        return g

    def questions(self, gid):
        return self.all("SELECT n, kind, dish, question, heard, voice FROM answers WHERE game_id = ? ORDER BY n", gid)

    def finalize(self, gid):
        """Все ответы разобраны — игра в рейтинге: сумма баллов (до 100), месяц по времени окончания."""
        with self.lock:
            c = self.conn
            g = c.execute("SELECT status FROM games WHERE id = ?", (gid,)).fetchone()
            left = c.execute("SELECT COUNT(*) FROM answers WHERE game_id = ? AND graded = 0", (gid,)).fetchone()[0]
            if not g or g["status"] != "grading" or left:
                return False
            rows = c.execute("SELECT score, review FROM answers WHERE game_id = ?", (gid,)).fetchall()
            models = collections.Counter(json.loads(r["review"] or "{}").get("model") or "без ИИ" for r in rows)
            now = int(time.time())
            c.execute("UPDATE games SET status = 'done', finished = ?, month = ?, score = ?, model = ? WHERE id = ?",
                      (now, time.strftime("%Y-%m", time.localtime(now)), sum(r["score"] or 0 for r in rows),
                       models.most_common(1)[0][0], gid))
            c.commit()
        return True

    # ---- образцы для Кати (эталоны)
    def gold_candidates(self, limit=50):
        """Хорошие ответы, которые управляющий ещё не смотрел: балл от GOLD_MIN, числа совпадают с карточкой,
        не про аллергены (о них Катя не говорит)."""
        rows = self.all("SELECT a.game_id, a.n, a.kind, a.dish, a.question, a.card, a.heard, a.score, p.name, "
                        "g.finished FROM answers a JOIN games g ON g.id = a.game_id JOIN players p ON p.id = g.player_id "
                        "LEFT JOIN gold x ON x.game_id = a.game_id AND x.n = a.n WHERE g.status = 'done' "
                        "AND a.score >= ? AND a.heard IS NOT NULL AND a.heard != '' AND x.id IS NULL "
                        "ORDER BY a.score DESC, g.finished DESC LIMIT ?", GOLD_MIN, limit * 3)
        out = [r for r in rows if r["kind"] in GOLD_KINDS and game.numbers_ok(r["heard"], r["card"])]
        for r in out:
            del r["card"]
        return out[:limit]

    def gold_list(self):
        return self.all("SELECT id, game_id, n, kind, dish, question, text, created FROM gold "
                        "WHERE status = 'gold' ORDER BY dish, created DESC")

    def gold_mark(self, game_id, n, status, text=""):
        """Ответ из законченной игры — в эталоны (status gold, текст можно поправить) или «не подходит»."""
        a = self.one("SELECT a.kind, a.dish, a.question, a.card, a.heard FROM answers a JOIN games g ON g.id = a.game_id "
                     "WHERE a.game_id = ? AND a.n = ? AND g.status = 'done'", game_id, n)
        if not a:
            return "Такого ответа нет."
        if status == "gold":
            if a["kind"] not in GOLD_KINDS:
                return "Ответы про аллергены Кате не подходят: об аллергенах она не говорит."
            text = " ".join((text or a["heard"] or "").split())
            if not 10 <= len(text) <= GOLD_MAX:
                return "Текст образца — от 10 до %d знаков." % GOLD_MAX
            if not game.numbers_ok(text, a["card"]):
                return "В тексте есть числа, которых нет в карточке блюда. Исправьте цену или вес."
        self.run("INSERT INTO gold (game_id, n, kind, dish, question, text, status, created) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                 "ON CONFLICT (game_id, n) DO UPDATE SET text = excluded.text, status = excluded.status, "
                 "created = excluded.created", game_id, n, a["kind"], a["dish"], a["question"],
                 text if status == "gold" else "", status, int(time.time()))
        write_gold()
        return ""

    def gold_remove(self, gid):
        cur = self.run("UPDATE gold SET status = 'skip' WHERE id = ? AND status = 'gold'", gid)
        write_gold()
        return cur.rowcount > 0


def write_gold():
    """Эталоны — в файл для Кати (server/llm.py GoldExamples читает его заново, когда он меняется)."""
    items = [{"dish": g["dish"], "kind": g["kind"], "question": g["question"], "text": g["text"], "at": g["created"]}
             for g in db.gold_list()]
    path = os.path.join(DATA, "gold.json")
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump({"updated": int(time.time()), "items": items}, f, ensure_ascii=False, indent=1)
    os.chmod(path + ".tmp", 0o640)
    os.replace(path + ".tmp", path)


# ---------------------------------------------------------------- меню, ИИ, разбор

def dishes():
    """Блюда меню (перечитываются, если в кабинете включили другое меню или файл поменялся)."""
    if time.time() - DISHES["at"] > 30:
        path = game.menu_path()
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            mtime = 0
        if path != DISHES["path"] or mtime != DISHES["mtime"]:
            DISHES.update(list=game.load_dishes(path), path=path, mtime=mtime)
            log("Меню: %s, %d блюд" % (path, len(DISHES["list"])))
        DISHES["at"] = time.time()
    return DISHES["list"]


def grader():
    global GRADER
    if GRADER is None:
        GRADER = game.Grader(game.load_models(), log=log)
    return GRADER


def grade_next():
    """Разобрать один ответ (ответы разбираются, пока официант слушает следующий вопрос). False — нечего."""
    a = db.one("SELECT a.* FROM answers a JOIN games g ON g.id = a.game_id WHERE g.status IN ('active', 'grading') "
               "AND a.heard IS NOT NULL AND a.graded = 0 ORDER BY g.status = 'grading' DESC, g.id, a.n LIMIT 1")
    if not a:
        return False
    q = {"kind": a["kind"], "text": a["question"], "card": a["card"], "keys": json.loads(a["keys"]),
         "example": a["example"]}
    try:
        r = grader().grade(q, a["heard"])
    except Exception as e:             # ошибка в программе: разбор без ИИ, чтобы игра не зависла
        log("ОШИБКА разбора:", repr(e))
        r = game.plain_review(q, a["heard"])
    # официант мог перезаписать ответ, пока шёл разбор: тогда этот разбор не годится
    db.run("UPDATE answers SET graded = 1, score = ?, review = ? WHERE game_id = ? AND n = ? AND heard = ?",
           game.score_of(r), json.dumps(r, ensure_ascii=False), a["game_id"], a["n"], a["heard"])
    if db.finalize(a["game_id"]):
        g = db.one("SELECT player_id, score FROM games WHERE id = ?", a["game_id"])
        log("Игра %d закончена: игрок %d, %d из 100" % (a["game_id"], g["player_id"], g["score"]))
    return True


def worker():
    while True:
        try:
            while grade_next():
                pass
        except Exception as e:
            log("ОШИБКА разбора:", repr(e))
        work.wait(30)
        work.clear()


# ---------------------------------------------------------------- iiko (только чтение)

class StaffError(Exception):
    """Список сотрудников из iiko не получить; текст можно показать управляющему."""


def staff(refresh=False):
    """Работающие сотрудники ресторана из iiko: [{"id", "name", "role"}]. Запоминается на 10 минут."""
    if STAFF is not None:
        return STAFF
    if refresh or time.time() - STAFF_CACHE["at"] > 600:
        try:
            STAFF_CACHE.update(list=iiko_staff(), at=time.time())
        except StaffError:
            raise
        except Exception as e:          # iiko не ответила
            raise StaffError("iiko не ответила: %s" % e)
    return STAFF_CACHE["list"]


def iiko_staff():
    folder = os.environ.get("CABINET_DIR") or os.path.join(HERE, "..", "cabinet")
    if folder not in sys.path:
        sys.path.insert(0, folder)
    import iiko
    client = iiko.from_env()
    if not client:
        raise StaffError("Нет ключей iiko (IIKO_API_LOGIN в /etc/waiter/iiko.env).")
    org = ""
    cab = os.environ.get("CABINET_DB") or "/var/lib/waiter/cabinet/cabinet.db"
    if os.path.exists(cab):
        try:
            con = rating.connect_ro(cab)
            rid = os.environ.get("QUIZ_RESTAURANT_ID") or con.execute("SELECT MIN(id) FROM restaurants").fetchone()[0]
            row = con.execute("SELECT iiko_org_id FROM restaurants WHERE id = ?", (rid,)).fetchone()
            org = row[0] if row else ""
            con.close()
        except sqlite3.Error:
            pass
    if not org:
        orgs = client.organizations()
        if len(orgs) != 1:
            raise StaffError("Ключ iiko видит %d ресторанов, а ресторан в кабинете не связан с iiko." % len(orgs))
        org = orgs[0]["id"]
    return client.employees(org)


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def need(cond, message, status=HTTPStatus.BAD_REQUEST):
    if not cond:
        raise ApiError(status, message)


def limited(keys):
    t = time.time()
    for k in keys:
        PIN_FAILS[k] = [x for x in PIN_FAILS.get(k, []) if t - x < PIN_LIMIT[1]]
        if len(PIN_FAILS[k]) >= PIN_LIMIT[0]:
            return True
    return False


def note_fail(keys):
    for k in keys:
        PIN_FAILS.setdefault(k, []).append(time.time())


def month_now():
    return time.strftime("%Y-%m")


class Handler(BaseHTTPRequestHandler):
    server_version = "quiz"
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

    def device_cookie(self, token, max_age):
        c = "%s=%s; Path=%s; HttpOnly; SameSite=Strict; Max-Age=%d" % (COOKIE, token, PREFIX, max_age)
        return c + "; Secure" if self.headers.get("X-Forwarded-Proto", "") == "https" else c

    def device_token(self):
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
            limit = MAX_AUDIO if path == PREFIX + "/api/game/answer" else MAX_JSON
            if n > limit:
                self.close_connection = True
                raise ApiError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                               "Слишком длинный ответ: не больше %d секунд." % speech.MAX_SECONDS
                               if limit == MAX_AUDIO else "Слишком большой запрос.")
            self.raw = self.rfile.read(n) if n > 0 else b""
            if method == "GET" and path in (PREFIX, PREFIX + "/", PREFIX + "/index.html"):
                if path == PREFIX:
                    return self.send(HTTPStatus.MOVED_PERMANENTLY, "", "text/plain", [("Location", PREFIX + "/")])
                with open(os.path.join(HERE, "quiz.html"), "rb") as f:
                    return self.send(HTTPStatus.OK, f.read(), "text/html; charset=utf-8")
            if method == "GET" and path == PREFIX + "/manifest.json":
                return self.send(HTTPStatus.OK, MANIFEST, "application/manifest+json")
            if method == "GET" and path == PREFIX + "/icon.svg":
                return self.send(HTTPStatus.OK, ICON, "image/svg+xml", [("Cache-Control", "max-age=86400")])
            if method == "GET" and path == PREFIX + "/health":
                return self.send(HTTPStatus.OK, {"ok": True})
            if path.startswith(PREFIX + "/internal/"):
                return self.internal(method, path[len(PREFIX + "/internal/"):].strip("/"))
            need(path.startswith(PREFIX + "/api/"), "Нет такой страницы.", HTTPStatus.NOT_FOUND)
            if method != "GET":
                # защита от подделки запросов с чужих сайтов: такой заголовок чужая страница поставить не может
                need(self.headers.get("X-Quiz") == "1", "Запрос отклонён.", HTTPStatus.FORBIDDEN)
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
        """Для кабинета управляющего: сотрудники iiko, приглашения и образцы ответов для Кати. Только прямо с этой машины (не через Caddy)
        и только с общим секретом из /etc/waiter/quiz-internal.env."""
        need(INTERNAL_TOKEN and not self.headers.get("X-Forwarded-For") and self.client_address[0] == "127.0.0.1"
             and hmac.compare_digest(self.headers.get("X-Quiz-Internal", ""), INTERNAL_TOKEN),
             "Нет такой страницы.", HTTPStatus.NOT_FOUND)
        if what == "staff" and method == "GET":
            try:
                people = staff(refresh=(parse_qs(urlparse(self.path).query).get("refresh") or [""])[0] == "1")
            except StaffError as e:
                raise ApiError(HTTPStatus.BAD_GATEWAY, str(e))
            players = {p["iiko_id"]: p for p in db.all("SELECT * FROM players WHERE active = 1")}
            out = []
            for p in people:
                pl = players.get(p["id"])
                out.append({"id": p["id"], "name": p["name"], "role": p.get("role") or "",
                            "state": "" if not pl else "playing" if pl["pin_hash"] else "invited"})
            return self.send(HTTPStatus.OK, {"staff": out})
        if what == "invite" and method == "POST":
            iid = str(self.json_body().get("id") or "")
            try:
                p = next((x for x in staff() if x["id"] == iid), None)
            except StaffError as e:
                raise ApiError(HTTPStatus.BAD_GATEWAY, str(e))
            need(p, "Такого сотрудника в iiko нет.", HTTPStatus.NOT_FOUND)
            log("Приглашение из кабинета управляющего:", p["name"])
            return self.send(HTTPStatus.OK, {"name": p["name"], "link": invite_link(p)})
        if what == "remove" and method == "POST":
            pl = db.one("SELECT * FROM players WHERE iiko_id = ? AND active = 1", str(self.json_body().get("id") or ""))
            need(pl, "Этот сотрудник не играет.", HTTPStatus.NOT_FOUND)
            db.remove(pl["id"])
            log("Игрок убран из кабинета управляющего:", pl["name"])
            return self.send(HTTPStatus.OK, {"ok": True})
        if what == "gold" and method == "GET":
            return self.send(HTTPStatus.OK, {"candidates": db.gold_candidates(), "gold": db.gold_list(),
                                             "min": GOLD_MIN, "max": GOLD_MAX})
        if what in ("gold/add", "gold/skip") and method == "POST":
            body = self.json_body()
            try:
                gid, n = int(body.get("game_id")), int(body.get("n"))
            except (TypeError, ValueError):
                raise ApiError(HTTPStatus.BAD_REQUEST, "Не указан ответ.")
            err = db.gold_mark(gid, n, "gold" if what == "gold/add" else "skip", str(body.get("text") or ""))
            need(not err, err)
            log("Образец для Кати:", "добавлен" if what == "gold/add" else "не подходит", gid, n)
            return self.send(HTTPStatus.OK, {"ok": True})
        if what == "gold/remove" and method == "POST":
            try:
                ok = db.gold_remove(int(self.json_body().get("id")))
            except (TypeError, ValueError):
                ok = False
            need(ok, "Такого образца нет.", HTTPStatus.NOT_FOUND)
            return self.send(HTTPStatus.OK, {"ok": True})
        raise ApiError(HTTPStatus.NOT_FOUND, "Нет такого действия.")

    def arg(self, name):
        return (self.query.get(name) or [""])[0]

    def api(self, method, what):
        if what == "invite" and method == "GET":
            inv = db.invite_by_token(self.arg("token"))
            need(inv, "Приглашение не найдено или уже использовано. Попросите у управляющего новое.", HTTPStatus.NOT_FOUND)
            return self.send(HTTPStatus.OK, {"name": inv["name"]})
        if what == "invite/accept" and method == "POST":
            return self.api_accept()
        self.player = db.device_player(self.device_token())
        need(self.player, "Этот телефон не привязан к игроку. Откройте ссылку-приглашение от управляющего.",
             HTTPStatus.UNAUTHORIZED)
        if what == "logout" and method == "POST":
            db.run("DELETE FROM devices WHERE token_hash = ?", sha(self.device_token()))
            return self.send(HTTPStatus.OK, {"ok": True}, headers=[("Set-Cookie", self.device_cookie("", 0))])
        if what == "me" and method == "GET":
            g = db.active_game(self.player["id"])
            return self.send(HTTPStatus.OK, {"name": self.player["name"], "voice": speech.enabled(),
                                             "game": g["id"] if g else None})
        if what == "game/start" and method == "POST":
            return self.api_start()
        if what == "game" and method == "GET":
            return self.api_game()
        if what == "game/audio" and method == "GET":
            return self.api_audio()
        if what == "game/answer" and method == "POST":
            return self.api_answer()
        if what == "game/finish" and method == "POST":
            return self.api_finish()
        if what == "rating" and method == "GET":
            month = self.arg("month") or month_now()
            need(re.match(r"^\d{4}-\d{2}$", month), "Неверный месяц.")
            months = db.read(rating.months)
            return self.send(HTTPStatus.OK, {"month": month, "months": sorted(set(months) | {month_now()}, reverse=True),
                                             "table": db.read(rating.table, month), "me": self.player["id"]})
        if what == "history" and method == "GET":
            return self.send(HTTPStatus.OK, {"games": db.read(rating.games, None, self.player["id"], 100)})
        raise ApiError(HTTPStatus.NOT_FOUND, "Нет такого действия.")

    def api_accept(self):
        body = self.json_body()
        keys = ["ip:" + self.client_ip()]
        need(not limited(keys), "Слишком много попыток. Подождите 15 минут.", HTTPStatus.TOO_MANY_REQUESTS)
        pin = str(body.get("pin") or "").strip()
        need(PIN_RE.match(pin), "ПИН — от 4 до 6 цифр.")
        pid = db.accept(str(body.get("token") or ""), pin)
        if not pid:
            note_fail(keys)
            raise ApiError(HTTPStatus.NOT_FOUND, "Приглашение не найдено или уже использовано. Попросите у управляющего новое.")
        log("Приглашение принято: игрок", pid)
        return self.send(HTTPStatus.OK, {"ok": True},
                         headers=[("Set-Cookie", self.device_cookie(db.new_device(pid), DEVICE_DAYS * 86400))])

    def own_game(self, active=True):
        try:
            gid = int(self.arg("id") or self.json_body().get("id") or 0)
        except (TypeError, ValueError):
            gid = 0
        g = db.one("SELECT * FROM games WHERE id = ? AND player_id = ?", gid, self.player["id"])
        need(g, "Игра не найдена.", HTTPStatus.NOT_FOUND)
        if active:
            need(g["status"] == "active" and time.time() - g["started"] <= GAME_HOURS * 3600,
                 "Эта игра уже закончена. Начните новую.", HTTPStatus.CONFLICT)
        return g

    def api_start(self):
        pid = self.player["id"]
        keys = ["player:%d" % pid]
        need(not limited(keys), "Слишком много неверных ПИН. Подождите 15 минут.", HTTPStatus.TOO_MANY_REQUESTS)
        pin = str(self.json_body().get("pin") or "").strip()
        if not self.player["pin_hash"] or not check_pin(pin, self.player["pin_hash"]):
            note_fail(keys)
            raise ApiError(HTTPStatus.FORBIDDEN, "Неверный ПИН.")
        menu = dishes()
        need(menu, "Меню не загружено. Сообщите управляющему.", HTTPStatus.SERVICE_UNAVAILABLE)
        qs = game.pick_questions(menu)
        need(len(qs) == game.QUESTIONS, "В меню мало данных для игры. Сообщите управляющему.", HTTPStatus.SERVICE_UNAVAILABLE)
        gid = db.new_game(pid, qs)
        log("Игра %d: начал игрок %d (%s)" % (gid, pid, self.player["name"]))
        return self.send(HTTPStatus.OK, self.game_state(gid))

    def game_state(self, gid):
        qs = db.questions(gid)
        return {"id": gid, "questions": [{"n": q["n"], "kind": game.KINDS.get(q["kind"], ""), "text": q["question"],
                                          "answered": q["heard"] is not None, "heard": q["heard"] or ""} for q in qs]}

    def api_game(self):
        g = self.own_game(active=False)
        if g["status"] == "active":
            return self.send(HTTPStatus.OK, dict(self.game_state(g["id"]), status="active"))
        if g["status"] == "grading":
            left = db.one("SELECT COUNT(*) AS c FROM answers WHERE game_id = ? AND graded = 0", g["id"])["c"]
            return self.send(HTTPStatus.OK, {"id": g["id"], "status": "grading", "left": left})
        return self.send(HTTPStatus.OK, db.read(rating.game, g["id"]))

    def api_audio(self):
        g = self.own_game()
        try:
            n = int(self.arg("n"))
        except ValueError:
            n = 0
        q = db.one("SELECT question FROM answers WHERE game_id = ? AND n = ?", g["id"], n)
        need(q, "Нет такого вопроса.", HTTPStatus.NOT_FOUND)
        need(speech.enabled(), "Озвучка на сервере не настроена.", HTTPStatus.SERVICE_UNAVAILABLE)
        try:
            wav = SYNTHESIZE("Вопрос %d. %s" % (n, q["question"]), os.path.join(DATA, "tts"))
        except speech.SpeechError as e:
            log("Озвучка:", e)
            raise ApiError(HTTPStatus.BAD_GATEWAY, str(e))
        return self.send(HTTPStatus.OK, wav, "audio/wav")

    def api_answer(self):
        g = self.own_game()
        try:
            n = int(self.arg("n"))
        except ValueError:
            n = 0
        need(db.one("SELECT 1 AS x FROM answers WHERE game_id = ? AND n = ?", g["id"], n), "Нет такого вопроса.",
             HTTPStatus.NOT_FOUND)
        if (self.headers.get("Content-Type") or "").startswith("application/json"):
            heard, voice = str(self.json_body().get("text") or "").strip()[:1500], 0      # текстом или «Не знаю»
        else:
            need(speech.enabled(), "Распознавание речи на сервере не настроено. Ответьте текстом.")
            need(len(self.raw) >= RATE * 2 // 4, "Запись слишком короткая. Нажмите и ответьте ещё раз.")
            try:
                heard = RECOGNIZE(self.raw[:len(self.raw) // 2 * 2], RATE)
            except speech.SpeechError as e:
                log("Распознавание:", e)
                raise ApiError(HTTPStatus.BAD_GATEWAY, str(e))
            need(heard, "Не расслышал. Ответьте ещё раз чуть громче или напишите ответ.", HTTPStatus.UNPROCESSABLE_ENTITY)
            heard, voice = heard[:1500], 1
        db.run("UPDATE answers SET heard = ?, voice = ?, graded = 0, score = NULL, review = NULL WHERE game_id = ? AND n = ?",
               heard, voice, g["id"], n)
        work.set()
        return self.send(HTTPStatus.OK, {"n": n, "heard": heard})

    def api_finish(self):
        g = self.own_game()
        left = db.one("SELECT COUNT(*) AS c FROM answers WHERE game_id = ? AND heard IS NULL", g["id"])["c"]
        need(not left, "Ответьте на все вопросы: осталось %d." % left)
        db.run("UPDATE games SET status = 'grading' WHERE id = ? AND status = 'active'", g["id"])
        db.finalize(g["id"])           # всё уже разобрано, пока официант отвечал
        work.set()
        return self.send(HTTPStatus.OK, {"id": g["id"]})


ICON = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 96 96"><rect width="96" height="96" rx="22" fill="#1e1b22"/>
<circle cx="48" cy="48" r="10" fill="#e9a85c"/><circle cx="48" cy="48" r="19" fill="none" stroke="#e9a85c" stroke-width="1.8" opacity=".6"/><circle cx="48" cy="48" r="29" fill="none" stroke="#e9a85c" stroke-width="1.2" opacity=".3"/>
<circle cx="74" cy="74" r="15" fill="#28242d" stroke="#e9a85c" stroke-width="1.2"/><path transform="translate(60.6 60.2) scale(.28)" d="M48 16l9 19 21 3-15 14 4 21-19-10-19 10 4-21-15-14 21-3z" fill="#e9a85c"/></svg>"""
MANIFEST = json.dumps({"name": "Тренажёр официанта", "short_name": "Тренажёр", "start_url": PREFIX + "/",
                       "scope": PREFIX + "/", "display": "standalone", "background_color": "#1e1b22",
                       "theme_color": "#1e1b22",
                       "icons": [{"src": PREFIX + "/icon.svg", "sizes": "any", "type": "image/svg+xml"}]},
                      ensure_ascii=False)


def make_server(host=HOST, port=PORT, data=None, start_worker=True):
    global db, DATA
    if data:
        DATA = data
    db = Db(os.path.join(DATA, "quiz.db"))
    write_gold()
    if start_worker:
        threading.Thread(target=worker, daemon=True).start()
    return ThreadingHTTPServer((host, port), Handler)


def invite_link(person):
    """Новая ссылка-приглашение сотруднику iiko (прежняя перестаёт действовать)."""
    token = db.invite(db.player_for(person["id"], person["name"]))
    return "%s%s/#invite=%s" % (PUBLIC_URL or "http://%s:%d" % (HOST, PORT), PREFIX, token)


def find_people(people, args):
    """Сотрудники по номерам из «staff» или по части имени; непонятное — ошибка с подсказкой."""
    out = []
    for a in args:
        if a.isdigit() and 1 <= int(a) <= len(people):
            out.append(people[int(a) - 1])
            continue
        hit = [p for p in people if a.lower().replace("ё", "е") in p["name"].lower().replace("ё", "е")]
        if len(hit) != 1:
            sys.exit("«%s»: %s. Посмотрите номера:  python3 quiz.py staff" % (a, "не найден" if not hit else
                                                                             "подходят %d сотрудников" % len(hit)))
        out.append(hit[0])
    return out


def main(argv):
    global db
    if argv and argv[0] in ("staff", "invite", "players", "remove"):
        db = Db(os.path.join(DATA, "quiz.db"))
        if argv[0] == "players":
            for p in db.all("SELECT * FROM players WHERE active = 1 ORDER BY name"):
                print(p["name"], "·", "ПИН задан" if p["pin_hash"] else "приглашение не принято")
            return
        if argv[0] == "remove":
            name = " ".join(argv[1:]).strip().lower().replace("ё", "е")
            hit = [p for p in db.all("SELECT * FROM players WHERE active = 1")
                   if name and name in p["name"].lower().replace("ё", "е")]
            if len(hit) != 1:
                sys.exit("Укажите имя игрока точнее (подходят: %d). Список:  python3 quiz.py players" % len(hit))
            db.remove(hit[0]["id"])
            print("Игрок убран:", hit[0]["name"], "(результаты остаются в рейтинге прошлых месяцев).")
            return
        try:
            people = staff()
        except StaffError as e:
            sys.exit(str(e))
        if argv[0] == "staff":
            playing = {p["iiko_id"] for p in db.all("SELECT iiko_id FROM players WHERE active = 1")}
            for i, p in enumerate(people, 1):
                print("%3d. %s%s%s" % (i, p["name"], " — " + p["role"] if p.get("role") else "",
                                       "  [играет]" if p["id"] in playing else ""))
            return
        if len(argv) < 2:
            sys.exit("Укажите номер или имя:  python3 quiz.py invite 12   (номера — python3 quiz.py staff)")
        print("Ссылки-приглашения в игру (каждая одноразовая, действует %d дней). Отправьте каждому на телефон:"
              % INVITE_DAYS)
        for p in find_people(people, argv[1:]):
            print("%s: %s" % (p["name"], invite_link(p)))
        return
    if argv:
        sys.exit(__doc__)
    srv = make_server()
    log("Тренажёр официантов: http://%s:%d%s/  база %s; ИИ: %s; меню: %d блюд" % (
        HOST, PORT, PREFIX, db.path, ", ".join(m[0] for m in grader().models) or "нет ключей (разбор без ИИ)",
        len(dishes())))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main(sys.argv[1:])

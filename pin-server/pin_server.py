#!/usr/bin/env python3
"""
Сервер Пина — «память» часов-диктофона.

Телефон распознаёт речь сам и присылает сюда ТОЛЬКО ТЕКСТ (звук сюда не приходит и не хранится).
Сервер:
  1. хранит все фразы и жесты (SQLite, /var/lib/pin/pin.db);
  2. в фоне разбирает новые фразы порциями: дела по папкам (напоминания, покупки, задачи, заметки,
     договорённости, люди) и карточки разговоров (о чём, с кем, что упоминалось — телефоны, адреса, суммы);
  3. ищет в памяти: по словам (с формами и ошибками распознавания — триграммы) и вопросом обычными словами
     (Alice AI строит план поиска, читает найденные куски, отвечает со ссылками на время).
Содержимое разговоров в журнал НЕ пишется — только счётчики и время ответа.

Настройки (служба читает /etc/waiter/env Кати и свой /etc/pin/env):
    YC_API_KEY, YC_FOLDER_ID   ключ и каталог Yandex Cloud (роль ai.languageModels.user)
    PIN_TOKEN                  пароль телефона (Authorization: Bearer ...)
    PIN_MODEL                  модель, по умолчанию aliceai-llm
    PIN_PORT                   порт, по умолчанию 8810 (наружу — через Caddy, https)
    PIN_DB                     база, по умолчанию /var/lib/pin/pin.db
    PIN_TZ_MIN                 смещение времени владельца от UTC в минутах, по умолчанию 180 (Москва)

Запросы (все, кроме /health, — с паролем):
    GET  /health
    POST /ingest   {"phrases":[{"t":мс,"text":...}], "gestures":[{"t":мс,"type":...}], "tz_offset_min":180}
    GET  /items?since=мс          дела, изменённые после since (и удалённые — с "deleted": true)
    POST /items/update {"id":..., "done":bool | "folder":... | "deleted":true}
    GET  /search?q=слова&days=N   фразы со словами (+ соседние), новые сверху
    POST /ask      {"question": "..."} -> {"answer", "sources":[{"t","text"}]}
    GET  /stats
    POST /analyze  старый разбор без хранения (для телефона версии 0.3)
"""

import datetime
import hmac
import json
import math
import os
import re
import sqlite3
import struct
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

API_KEY = os.environ.get("YC_API_KEY", "")
FOLDER = os.environ.get("YC_FOLDER_ID", "")
TOKEN = os.environ.get("PIN_TOKEN", "")
MODEL = os.environ.get("PIN_MODEL", "aliceai-llm")
PORT = int(os.environ.get("PIN_PORT", "8810"))
DB_PATH = os.environ.get("PIN_DB", "/var/lib/pin/pin.db")
TZ_MIN = int(os.environ.get("PIN_TZ_MIN", "180"))
CHAT_URL = "https://ai.api.cloud.yandex.net/v1/chat/completions"
EMB_URL = "https://llm.api.cloud.yandex.net/foundationModels/v1/textEmbedding"
FOLDERS = ["reminders", "shopping", "events", "tasks", "notes", "agreements", "people"]

BATCH = 150                # фраз в одном разборе
QUIET_MS = 2 * 60_000      # разбираем, когда новых фраз нет 2 минуты (жест «важное» ждёт речь после себя)
CONV_GAP_MS = 3 * 60_000   # пауза длиннее — новый разговор

DAYS = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]


def log(msg):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


def local(ms, off=None):
    return datetime.datetime.utcfromtimestamp(ms / 1000) + datetime.timedelta(minutes=TZ_MIN if off is None else off)


def now_ms():
    return int(time.time() * 1000)


# ======================================================================== база

class DB:
    def __init__(self, path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.c = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.c.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        self.c.execute("PRAGMA journal_mode=WAL")
        self.c.executescript("""
            CREATE TABLE IF NOT EXISTS phrases (id INTEGER PRIMARY KEY, t INTEGER UNIQUE, text TEXT, conv INTEGER);
            CREATE INDEX IF NOT EXISTS phrases_t ON phrases(t);
            CREATE TABLE IF NOT EXISTS gestures (t INTEGER PRIMARY KEY, type TEXT);
            CREATE TABLE IF NOT EXISTS items (id TEXT PRIMARY KEY, folder TEXT, text TEXT, due TEXT, t INTEGER,
                star INTEGER, done INTEGER DEFAULT 0, deleted INTEGER DEFAULT 0, changed INTEGER);
            CREATE INDEX IF NOT EXISTS items_changed ON items(changed);
            CREATE TABLE IF NOT EXISTS convs (id INTEGER PRIMARY KEY, start INTEGER, end INTEGER, title TEXT,
                summary TEXT, people TEXT, facts TEXT, emb BLOB, done INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS state (k TEXT PRIMARY KEY, v TEXT);
            CREATE TABLE IF NOT EXISTS answers (t INTEGER PRIMARY KEY, question TEXT, answer TEXT, kind TEXT, changed INTEGER);
        """)
        try:                                       # 0.3: кто говорил — me (владелец) / other (собеседник) / ""
            self.c.execute("ALTER TABLE phrases ADD COLUMN who TEXT DEFAULT ''")
        except sqlite3.OperationalError:
            pass
        self.fts = True
        try:
            self.c.execute("CREATE VIRTUAL TABLE IF NOT EXISTS phrases_fts USING fts5(text, content='phrases', "
                           "content_rowid='id', tokenize='trigram')")
            self.c.executescript("""
                CREATE TRIGGER IF NOT EXISTS phrases_ai AFTER INSERT ON phrases BEGIN
                  INSERT INTO phrases_fts(rowid, text) VALUES (new.id, new.text); END;
                CREATE TRIGGER IF NOT EXISTS phrases_ad AFTER DELETE ON phrases BEGIN
                  INSERT INTO phrases_fts(phrases_fts, rowid, text) VALUES ('delete', old.id, old.text); END;
            """)
        except sqlite3.OperationalError as e:
            self.fts = False
            log(f"нет поиска FTS5-trigram ({e}) — ищу медленнее, через LIKE")

    def q(self, sql, args=()):
        with self.lock:
            return self.c.execute(sql, args).fetchall()

    def x(self, sql, args=()):
        with self.lock:
            return self.c.execute(sql, args)

    def get(self, k, default=""):
        r = self.q("SELECT v FROM state WHERE k=?", (k,))
        return r[0]["v"] if r else default

    def put(self, k, v):
        self.x("INSERT INTO state(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, str(v)))


db = None   # создаётся в main()


# ======================================================================== модели Yandex

def chat(system, user, max_tokens=2000, temperature=0.1, timeout=90):
    body = json.dumps({
        "model": f"gpt://{FOLDER}/{MODEL}",
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "max_tokens": max_tokens, "temperature": temperature,
    }).encode("utf-8")
    req = urllib.request.Request(CHAT_URL, data=body, method="POST", headers={
        "Content-Type": "application/json", "Authorization": f"Api-Key {API_KEY}",
        "OpenAI-Project": FOLDER, "x-data-logging-enabled": "false",   # Яндекс не сохраняет запросы
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return (data["choices"][0]["message"].get("content") or "").strip()


def embed(text, kind="doc"):
    """Смысловой отпечаток текста (вектор). kind: doc — то, что ищем; query — вопрос. None при ошибке."""
    body = json.dumps({"modelUri": f"emb://{FOLDER}/text-search-{kind}/latest", "text": text[:6000]}).encode()
    req = urllib.request.Request(EMB_URL, data=body, method="POST", headers={
        "Content-Type": "application/json", "Authorization": f"Api-Key {API_KEY}",
        "x-folder-id": FOLDER, "x-data-logging-enabled": "false"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            v = json.loads(resp.read().decode("utf-8")).get("embedding")
        return [float(x) for x in v] if v else None
    except Exception as e:
        log(f"отпечаток: ошибка {type(e).__name__}")
        return None


def pack(v):
    return struct.pack(f"{len(v)}f", *v) if v else None


def unpack(b):
    return list(struct.unpack(f"{len(b) // 4}f", b)) if b else None


def cosine(a, b):
    if not a or not b or len(a) != len(b):
        return 0.0
    d = sum(x * y for x, y in zip(a, b))
    n = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return d / n if n else 0.0


def json_from(text, key):
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0)).get(key)
    except Exception:
        return None


# ======================================================================== разбор: дела по папкам

ITEMS_SYSTEM = """Ты — личный секретарь. Тебе дают расшифровку того, что слышали часы владельца.
Расшифровка автоматическая: в ней бывают ошибки, обрывки, чужие разговоры, телевизор, радио.
Найди в НОВЫХ фразах то, что владельцу важно не забыть, и разложи по папкам:
- reminders — напоминание с конкретным временем или днём («завтра в девять позвонить в банк», «в пятницу забрать посылку»). Поле due обязательно.
- shopping — что купить. Каждый товар — отдельным пунктом, коротко: «маргарин», «хлеб», «батарейки AA».
- events — событие в календаре: встреча, визит, поездка, мероприятие. text — «Название — место» (место, если сказано),
  due — начало (обязательно). «В пятницу в 15:00 нотариус на Ленина» → events «Нотариус — ул. Ленина», due пятница 15:00.
- tasks — дело без конкретного времени («починить кран», «отправить договор»).
- notes — мысль, идея, знание, рекомендация, факт, который стоит запомнить («идея: сделать скидку постоянным гостям»,
  «код от домофона 4512»). В конце text — 1–3 тега через #: «… #ремонт #машина».
- agreements — договорённость: кто, что, кому обещал («Сергей пришлёт счёт до пятницы», «я обещал перезвонить Ане»). Пиши, кто обещал.
- people — человек: имя, кто он, телефон («Николай — сантехник, 8-916-123-45-67»). Номера пиши цифрами.
Правила:
- Бери только то, что действительно сказано. Ничего не придумывай. Пустые разговоры, шутки, телевизор — пропускай.
- «Я:» — говорит владелец, «Собеседник:» — другой человек рядом с ним. Обещания владельца («я перезвоню») и
  обещания ему («Собеседник: пришлю счёт») различай: кто обещал — тот и пишется в договорённости.
- Просьбы к владельцу от других людей («Андрей, пришли договор») — тоже его дела (tasks или agreements).
- Метка «★ ЖЕСТ важное» значит: владелец специально отметил этот момент. Найди, что было важным рядом с ней
  (сначала ±1 минута, затем до 3 минут до и 2 минут после) и обязательно оформи это пунктом со star=true.
- Пиши коротко, по-русски, в повелительной или назывной форме, как в списке дел.
- Не повторяй то, что уже есть в списке УЖЕ НАЙДЕНО.
- due — дата и время в формате ГГГГ-ММ-ДДTЧЧ:ММ по местному времени владельца; «завтра», «в пятницу», «через час»
  считай от времени фразы. Если время не названо, а день назван — 09:00 этого дня.
- t — время фразы, из которой взят пункт (число из квадратных скобок).
Ответ — ТОЛЬКО JSON без пояснений: {"items":[{"folder":"...","text":"...","due":null,"t":0,"star":false}]}
Если ничего нет: {"items":[]}"""


def line(t, text, off=None, who=""):
    d = local(t, off)
    w = {"me": "Я: ", "other": "Собеседник: "}.get(who or "", "")
    return f"[{t}] {d.strftime('%Y-%m-%d %H:%M:%S')} {DAYS[d.weekday()]} {w}{text}"


def L(r):
    """Строка расшифровки из записи базы (с меткой, кто говорил, если она есть)."""
    return line(r["t"], r["text"], None, r["who"] if "who" in r.keys() else "")


def items_prompt(phrases, context, gestures, existing, off=None):
    lines = []
    if context:
        lines.append("РАНЕЕ (только для понимания, отсюда пункты не брать):")
        lines += [line(p["t"], p["text"], off, p.get("who", "")) for p in context]
        lines.append("")
    marks = [(g["t"], "★ ЖЕСТ важное" if g.get("type") != "question" else "❓ ЖЕСТ вопрос", "") for g in gestures]
    lines.append("НОВЫЕ ФРАЗЫ:")
    lines += [line(t, txt, off, w) for t, txt, w in sorted([(p["t"], p["text"], p.get("who", "")) for p in phrases] + marks)]
    if existing:
        lines += ["", "УЖЕ НАЙДЕНО (не повторять):"] + [f"- {e['folder']}: {e['text']}" for e in existing[-80:]]
    return "\n".join(lines)


def parse_items(text, phrases):
    items = json_from(text, "items") or []
    known = [p["t"] for p in phrases]
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        folder = str(it.get("folder", "")).strip()
        txt = str(it.get("text", "")).strip()
        if folder not in FOLDERS or not txt:
            continue
        due = it.get("due")
        if due and not re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", str(due)):
            due = None
        try:
            t = int(it.get("t") or 0)
        except Exception:
            t = 0
        if known and t not in known:            # модель ошиблась со временем — ближайшая фраза
            t = min(known, key=lambda k: abs(k - t)) if t else known[0]
        out.append({"folder": folder, "text": txt[:300], "due": due, "t": t, "star": bool(it.get("star"))})
    return out


def analyze_batch(rows):
    """Разобрать порцию фраз (из базы) в дела. Возвращает число новых дел."""
    first, last = rows[0]["t"], rows[-1]["t"]
    phrases = [{"t": r["t"], "text": r["text"], "who": (r["who"] if "who" in r.keys() else "") or ""} for r in rows]
    context = [dict(r) for r in db.q("SELECT t, text, who FROM phrases WHERE t<? AND t>=? ORDER BY t", (first, first - 3 * 60_000))]
    gestures = [dict(r) for r in db.q("SELECT t, type FROM gestures WHERE t BETWEEN ? AND ?", (first - 60_000, last))]
    day0 = int((local(first).replace(hour=0, minute=0, second=0, microsecond=0)
                - datetime.timedelta(minutes=TZ_MIN) - datetime.datetime(1970, 1, 1)).total_seconds() * 1000)
    existing = [dict(r) for r in db.q("SELECT folder, text FROM items WHERE t>=? AND deleted=0", (day0,))]
    out = chat(ITEMS_SYSTEM, items_prompt(phrases, context, gestures, existing))
    seen = {(e["folder"], e["text"].lower()) for e in existing}
    n = 0
    for it in parse_items(out, phrases):
        if (it["folder"], it["text"].lower()) in seen:
            continue
        seen.add((it["folder"], it["text"].lower()))
        db.x("INSERT INTO items(id,folder,text,due,t,star,changed) VALUES(?,?,?,?,?,?,?)",
             (uuid.uuid4().hex[:10], it["folder"], it["text"], it["due"], it["t"], int(it["star"]), now_ms()))
        n += 1
    return n


# ======================================================================== разговоры и карточки

CARD_SYSTEM = """Тебе дают расшифровку одного разговора (или отрезка дня), который слышали часы владельца.
Расшифровка автоматическая, с ошибками. Составь карточку для будущего поиска в памяти.
Ответ — ТОЛЬКО JSON:
{"card":{"title":"коротко, 3–7 слов, о чём",
 "summary":"2–4 предложения: о чём говорили, что решили",
 "people":["имена и кто это, как звучали: «Сергей (поставщик)»"],
 "facts":["всё конкретное, что может понадобиться вспомнить: телефоны цифрами, адреса, суммы, даты, названия, коды, марки"]}}
Если это шум, телевизор или ничего осмысленного — {"card":{"title":"шум","summary":"","people":[],"facts":[]}}"""


def split_convs():
    """Фразы без разговора — по разговорам (пауза > 3 мин — новый). Последний открытый не закрываем."""
    rows = db.q("SELECT id, t FROM phrases WHERE conv IS NULL ORDER BY t")
    if not rows:
        return
    last = db.q("SELECT id, end FROM convs ORDER BY end DESC LIMIT 1")
    cur = last[0]["id"] if last and rows[0]["t"] - last[0]["end"] <= CONV_GAP_MS and not db.q(
        "SELECT 1 FROM convs WHERE id=? AND done=1", (last[0]["id"],)) else None
    prev_t = last[0]["end"] if cur else None
    for r in rows:
        if cur is None or r["t"] - prev_t > CONV_GAP_MS:
            cur = db.x("INSERT INTO convs(start,end) VALUES(?,?)", (r["t"], r["t"])).lastrowid
        db.x("UPDATE phrases SET conv=? WHERE id=?", (cur, r["id"]))
        db.x("UPDATE convs SET end=? WHERE id=?", (r["t"], cur))
        prev_t = r["t"]


def make_cards():
    """Карточки закрытых разговоров (после последней фразы прошло > 3 мин). Длинные — кусками по 300 фраз."""
    for c in db.q("SELECT id, start, end FROM convs WHERE done=0 AND end < ? ORDER BY start LIMIT 5",
                  (now_ms() - CONV_GAP_MS,)):
        rows = db.q("SELECT t, text, who FROM phrases WHERE conv=? ORDER BY t", (c["id"],))
        text = "\n".join(L(r) for r in rows[:300])
        try:
            card = json_from(chat(CARD_SYSTEM, text, max_tokens=900), "card") or {}
        except Exception as e:
            log(f"карточка: ошибка модели {type(e).__name__}")
            return
        title = str(card.get("title", ""))[:120]
        summary = str(card.get("summary", ""))[:1500]
        people = json.dumps(card.get("people") or [], ensure_ascii=False)
        facts = json.dumps(card.get("facts") or [], ensure_ascii=False)
        vec = embed(f"{title}. {summary} {' '.join(card.get('people') or [])} {' '.join(card.get('facts') or [])}") \
            if summary else None
        db.x("UPDATE convs SET title=?, summary=?, people=?, facts=?, emb=?, done=1 WHERE id=?",
             (title, summary, people, facts, pack(vec), c["id"]))
        log(f"карточка разговора: фраз {len(rows)}, отпечаток {'есть' if vec else 'нет'}")


# ======================================================================== фоновая работа

def worker():
    while True:
        try:
            if API_KEY and FOLDER:
                handle_questions()                         # жест «вопрос» — первым: человек ждёт ответа
                split_convs()
                last = int(db.get("analyzed", "0"))
                rows = db.q("SELECT t, text, who FROM phrases WHERE t>? ORDER BY t LIMIT ?", (last, BATCH))
                newest = db.q("SELECT max(t) m FROM phrases")[0]["m"] or 0
                if rows and (len(rows) >= BATCH or now_ms() - newest > QUIET_MS):
                    t0 = time.time()
                    n = analyze_batch(rows)
                    db.put("analyzed", rows[-1]["t"])
                    log(f"разбор: фраз {len(rows)}, новых дел {n}, {int((time.time() - t0) * 1000)} мс")
                    continue                                   # есть ещё — сразу дальше
                make_cards()
        except urllib.error.HTTPError as e:
            log(f"фон: модель ответила HTTP {e.code}")
            time.sleep(60)
        except Exception as e:
            log(f"фон: ошибка {type(e).__name__}: {str(e)[:120]}")
            time.sleep(60)
        time.sleep(5)


# ======================================================================== поиск

def fts_query(words):
    parts = []
    for w in words:
        w = re.sub(r'["\s]+', " ", w).strip()
        if len(w) >= 3:
            parts.append('"' + w.replace('"', "") + '"')
    return " OR ".join(parts)


def stems(words):
    """Слово → его «корень» для поиска форм: «Николаю» → «Никола». Триграммам хватает 3+ букв."""
    out = []
    for w in words:
        w = w.strip().lower()
        if len(w) > 5:
            w = re.sub(r"(ами|ями|ого|его|ому|ему|ыми|ими|ая|яя|ое|ее|ой|ей|ую|юю|ом|ем|ам|ям|ах|ях|ы|и|а|я|у|ю|е|о|й|ь)$", "", w)
        if len(w) >= 3:
            out.append(w)
    return out


def search_phrases(words, t_from=0, t_to=None, limit=60):
    t_to = t_to or now_ms() + 86_400_000
    words = stems(words)
    if not words:
        return []
    if db.fts:
        q = fts_query(words)
        rows = db.q("SELECT p.t, p.text, p.conv FROM phrases_fts f JOIN phrases p ON p.id=f.rowid "
                    "WHERE phrases_fts MATCH ? AND p.t BETWEEN ? AND ? ORDER BY p.t DESC LIMIT ?",
                    (q, t_from, t_to, limit))
    else:
        cond = " OR ".join(["lower(text) LIKE ?"] * len(words))
        rows = db.q(f"SELECT t, text, conv FROM phrases WHERE ({cond}) AND t BETWEEN ? AND ? ORDER BY t DESC LIMIT ?",
                    [f"%{w}%" for w in words] + [t_from, t_to, limit])
    return [dict(r) for r in rows]


def around(t, before=4, after=6):
    a = db.q("SELECT t, text, who FROM phrases WHERE t<=? ORDER BY t DESC LIMIT ?", (t, before + 1))
    b = db.q("SELECT t, text, who FROM phrases WHERE t>? ORDER BY t LIMIT ?", (t, after))
    return [dict(r) for r in reversed(a)] + [dict(r) for r in b]


PLAN_SYSTEM = """Ты превращаешь вопрос владельца о его прошлых разговорах в план поиска по архиву расшифровок.
Ответ — ТОЛЬКО JSON: {"plan":{"from":"ГГГГ-ММ-ДД или null","to":"ГГГГ-ММ-ДД или null",
"words":["слова и их варианты для поиска: имена (и уменьшительные: Николай, Коля), предметы, места"],
"what":"что именно нужно найти, одной фразой"}}
Даты считай от ТЕКУЩЕЙ ДАТЫ. «неделю назад» — окно ±3 дня вокруг той даты; «на прошлой неделе» — вся та неделя;
если время не названо — from и to null. Слов 2–8, без общих слов вроде «разговор», «сказал», «номер»."""

ANSWER_SYSTEM = """Ты — память владельца. Отвечай на его вопрос ТОЛЬКО по найденным кускам его разговоров ниже
(автоматическая расшифровка, бывают ошибки распознавания). Числа и телефоны пиши цифрами.
Если ответа в кусках нет — answer ровно «В вашей экзопамяти за этот период нет информации.», sources пустой.
Ответ — ТОЛЬКО JSON: {"answer":"точный и прямой ответ, 1–2 предложения","details":"суть разговора или факта, 1–2 предложения",
"people":"участники (имена или «вы и собеседник»)","sources":[t, ...]}
где sources — числа из квадратных скобок тех фраз, на которых основан ответ (1–5 штук)."""

NO_INFO = "В вашей экзопамяти за этот период нет информации."


def format_answer(res, src):
    """Ответ — Детали — Источник (📅 дата, время | 👤 участники | ⚡ был ли жест «важное» рядом)."""
    ans = str(res.get("answer") or "").strip() or NO_INFO
    if not src or ans.startswith("В вашей экзопамяти"):
        return NO_INFO if not src else ans
    t = src[0]["t"]
    d = local(t)
    gesture = bool(db.q("SELECT 1 FROM gestures WHERE type='important' AND t BETWEEN ? AND ?",
                        (min(s["t"] for s in src) - 180_000, max(s["t"] for s in src) + 120_000)))
    parts = [f"Ответ: {ans}"]
    if res.get("details"):
        parts.append(f"Детали: {res['details']}")
    parts.append(f"Источник: 📅 {d.strftime('%d.%m.%Y %H:%M')} | 👤 {res.get('people') or '—'} | "
                 f"⚡ Приоритет: {'Да' if gesture else 'Нет'}")
    return "\n".join(parts)


def day_ms(s, end=False):
    try:
        d = datetime.datetime.strptime(s, "%Y-%m-%d") + (datetime.timedelta(days=1) if end else datetime.timedelta())
        return int((d - datetime.timedelta(minutes=TZ_MIN) - datetime.datetime(1970, 1, 1)).total_seconds() * 1000)
    except Exception:
        return None


def ask(question):
    t0 = time.time()
    today = local(now_ms())
    plan = json_from(chat(PLAN_SYSTEM, f"ТЕКУЩАЯ ДАТА: {today.strftime('%Y-%m-%d')} ({DAYS[today.weekday()]})\n"
                                       f"ВОПРОС: {question}", max_tokens=400), "plan") or {}
    words = [str(w) for w in (plan.get("words") or []) if str(w).strip()][:10]
    t_from = day_ms(plan.get("from") or "") or 0
    t_to = day_ms(plan.get("to") or "", end=True) or now_ms() + 86_400_000

    # 1) по словам — фразы и их соседи; 2) по смыслу — карточки разговоров
    hits = search_phrases(words, t_from, t_to, 40) or search_phrases(words, 0, None, 40)
    chunks, used = [], set()
    for h in hits[:12]:
        if h["t"] in used:
            continue
        ctx = around(h["t"])
        used.update(p["t"] for p in ctx)
        chunks.append(ctx)
    qv = embed(question, "query")
    cards = []
    if qv:
        rows = db.q("SELECT id, start, title, summary, people, facts, emb FROM convs WHERE done=1 AND emb IS NOT NULL "
                    "AND end>=? AND start<=?", (t_from, t_to))
        scored = sorted(((cosine(qv, unpack(r["emb"])), r) for r in rows), key=lambda x: -x[0])[:5]
        cards = [r for s, r in scored if s > 0.3]
    parts = [f"ВОПРОС: {question}", f"ТЕКУЩАЯ ДАТА: {today.strftime('%Y-%m-%d')}", ""]
    for r in cards:
        parts.append(f"КАРТОЧКА РАЗГОВОРА [{r['start']}] {local(r['start']).strftime('%Y-%m-%d %H:%M')}: "
                     f"{r['title']}. {r['summary']} Люди: {r['people']}. Факты: {r['facts']}")
        for p in db.q("SELECT t, text, who FROM phrases WHERE conv=? ORDER BY t LIMIT 60", (r["id"],)):
            if p["t"] not in used:
                parts.append(L(p))
                used.add(p["t"])
        parts.append("")
    for ctx in chunks:
        parts.append("КУСОК:")
        parts += [line(p["t"], p["text"], None, p.get("who", "")) for p in ctx]
        parts.append("")
    if not cards and not chunks:
        return {"answer": NO_INFO, "sources": [], "plan": plan,
                "ms": int((time.time() - t0) * 1000)}
    out = chat(ANSWER_SYSTEM, "\n".join(parts)[:24000], max_tokens=700)
    m = re.search(r"\{.*\}", out or "", re.S)
    res = {}
    try:
        res = json.loads(m.group(0)) if m else {}
    except Exception:
        res = {"answer": out}
    src = []
    for t in (res.get("sources") or [])[:5]:
        try:
            r = db.q("SELECT t, text FROM phrases WHERE t=?", (int(t),))
            if r:
                src.append(dict(r[0]))
        except Exception:
            pass
    return {"answer": format_answer(res, src)[:2000], "sources": src, "plan": plan,
            "ms": int((time.time() - t0) * 1000)}


# ======================================================================== умный дом «Дом с Алисой»

IOT_TOKEN = os.environ.get("YANDEX_IOT_TOKEN", "")
IOT_URL = "https://api.iot.yandex.net/v1.0"
_home_cache = {"at": 0, "info": None}


def iot(method, path, body=None):
    req = urllib.request.Request(IOT_URL + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {IOT_TOKEN}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def home_info(fresh=False):
    """Устройства, комнаты и сценарии (кэш на 5 минут — список меняется редко)."""
    if fresh or not _home_cache["info"] or time.time() - _home_cache["at"] > 300:
        _home_cache["info"] = iot("GET", "/user/info")
        _home_cache["at"] = time.time()
    return _home_cache["info"]


def home_list(info):
    """Короткий список для модели: id | имя | комната | тип | что умеет (и текущее состояние)."""
    rooms = {r["id"]: r.get("name", "") for r in info.get("rooms") or []}
    out = []
    for d in info.get("devices") or []:
        caps = []
        for c in d.get("capabilities") or []:
            t = c.get("type", "").replace("devices.capabilities.", "")
            st = c.get("state") or {}
            par = c.get("parameters") or {}
            inst = st.get("instance") or par.get("instance") or ""
            extra = ""
            if par.get("range"):
                extra = f" {par['range'].get('min')}..{par['range'].get('max')}"
            if par.get("modes"):
                extra = " " + ",".join(m.get("value", "") for m in par["modes"])
            caps.append(f"{t}:{inst}{extra}={st.get('value')}")
        names = [d.get("name", "")] + (d.get("aliases") or [])
        out.append(f"{d['id']} | {' / '.join(n for n in names if n)} | {rooms.get(d.get('room'), '')} | "
                   f"{d.get('type', '').replace('devices.types.', '')} | {'; '.join(caps)}")
    for s in info.get("scenarios") or []:
        out.append(f"СЦЕНАРИЙ {s['id']} | {s.get('name', '')}")
    return "\n".join(out)


HOME_SYSTEM = """Ты управляешь умным домом владельца («Дом с Алисой»). Тебе дают список устройств и сценариев и фразу владельца.
Если это команда дому — выбери устройства и действия. Если это не команда дому — верни {"home":null}.
Ответ — ТОЛЬКО JSON:
{"home":{"actions":[{"device":"id","type":"on_off|range|color_setting|mode|toggle","instance":"on|brightness|temperature|volume|channel|...","value":значение,"relative":false}],
 "scenario":"id сценария или null",
 "say":"коротко, что сделано, по-русски: «Включил свет в спальне»",
 "confirm":false}}
Правила: используй только id из списка. «включи/выключи» — on_off:on true/false. «сделай теплее на 2» — range temperature value 2 relative true.
Если команда неясна или устройства нет — actions пустые и в say объясни, чего не нашёл.
Поле confirm не нужно — сервер сам спросит подтверждение для опасных устройств."""


_pending = {"at": 0}     # команда, ждущая голосового «да» (минуту)


def home_confirm():
    """«Пин, да» — выполнить последнюю команду, ждущую подтверждения. None — ждущей нет."""
    if time.time() - _pending.get("at", 0) > 60:
        return None
    acts, scen, say = _pending.get("acts") or {}, _pending.get("scenario"), _pending.get("say")
    _pending["at"] = 0
    if acts:
        iot("POST", "/devices/actions", {"devices": [{"id": k, "actions": v} for k, v in acts.items()]})
    if scen:
        iot("POST", f"/scenarios/{scen}/actions", {})
    return {"say": say, "done": True}


YES = re.compile(r"^\s*(да|да да|подтверждаю|подтверди|выполняй|давай|делай|ага|конечно)\b", re.I)


def home_command(text, confirmed=False):
    """Фраза → действия в «Доме с Алисой». Возвращает {"say", "done", "confirm"} или None, если это не команда дому."""
    if not IOT_TOKEN:
        return {"say": "Умный дом не подключён: нет токена Яндекса на сервере.", "done": False}
    info = home_info()
    plan = json_from(chat(HOME_SYSTEM, f"УСТРОЙСТВА:\n{home_list(info)}\n\nФРАЗА: {text}", max_tokens=600), "home")
    if plan is None:
        return None
    ids = {d["id"] for d in info.get("devices") or []}
    acts = {}
    for a in plan.get("actions") or []:
        if a.get("device") not in ids or not a.get("type"):
            continue
        st = {"instance": a.get("instance") or "on", "value": a.get("value")}
        if a.get("relative"):
            st["relative"] = True
        acts.setdefault(a["device"], []).append({"type": "devices.capabilities." + a["type"], "state": st})
    # подтверждений нет: у владельца нет устройств, требующих защиты (решение 05.12.2026) — всё выполняется сразу
    did = False
    if acts:
        r = iot("POST", "/devices/actions", {"devices": [{"id": k, "actions": v} for k, v in acts.items()]})
        bad = [c for d in r.get("devices") or [] for c in d.get("capabilities") or []
               if (c.get("state") or {}).get("action_result", {}).get("status") == "ERROR"]
        did = not bad
        if bad:
            return {"say": "Яндекс не смог выполнить команду: устройство недоступно.", "done": False}
    if plan.get("scenario"):
        iot("POST", f"/scenarios/{plan['scenario']}/actions", {})
        did = True
    return {"say": str(plan.get("say") or ("Готово" if did else "Не понял, какое устройство")), "done": did}


# ---------- жест «вопрос»: сказанное после него — команда дому или вопрос; ответ — в /answers ----------

ROUTER_SYSTEM = """Определи, что это за фраза владельца голосовому помощнику на часах.
Ответ — ТОЛЬКО JSON: {"kind":"home|memory|weather|chat|noise","city":"город или null","day":"today|tomorrow"}
home — команда умному дому (включи, выключи, сделай теплее…);
memory — про его собственные дела, записи, разговоры, покупки, планы, людей («что мне купить», «что я обещал», «телефон Николая»);
weather — погода (city — если назван);
chat — любой другой вопрос, который требует ответа;
noise — обрывок, не вопрос и не команда («два», «ладно», «сейчас не могу»)."""

WEATHER_CITY = os.environ.get("PIN_CITY", "Луганск")


def weather(city, day="today"):
    """Погода из Open-Meteo (бесплатно, без ключа): город → координаты → прогноз."""
    q = urllib.parse.urlencode({"name": city or WEATHER_CITY, "count": 1, "language": "ru"})
    with urllib.request.urlopen("https://geocoding-api.open-meteo.com/v1/search?" + q, timeout=10) as r:
        g = (json.loads(r.read()).get("results") or [None])[0]
    if not g:
        return f"Не нашёл город {city}."
    q = urllib.parse.urlencode({"latitude": g["latitude"], "longitude": g["longitude"], "timezone": "auto",
                                "current": "temperature_2m,weather_code,wind_speed_10m",
                                "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code",
                                "forecast_days": 2})
    with urllib.request.urlopen("https://api.open-meteo.com/v1/forecast?" + q, timeout=10) as r:
        w = json.loads(r.read())
    codes = {0: "ясно", 1: "в основном ясно", 2: "переменная облачность", 3: "пасмурно", 45: "туман", 48: "туман",
             51: "морось", 53: "морось", 55: "морось", 61: "небольшой дождь", 63: "дождь", 65: "сильный дождь",
             71: "небольшой снег", 73: "снег", 75: "сильный снег", 77: "снежная крупа", 80: "ливень", 81: "ливень",
             82: "сильный ливень", 85: "снегопад", 86: "сильный снегопад", 95: "гроза", 96: "гроза с градом", 99: "гроза с градом"}
    d = w["daily"]; i = 1 if day == "tomorrow" else 0
    lo, hi = round(d["temperature_2m_min"][i]), round(d["temperature_2m_max"][i])
    rain = d["precipitation_probability_max"][i]
    what = codes.get(d["weather_code"][i], "")
    if i == 0:
        c = w["current"]
        return (f"В городе {g['name']} сейчас {round(c['temperature_2m'])} градусов, {codes.get(c['weather_code'], '')}. "
                f"Днём от {lo} до {hi}, вероятность осадков {rain} процентов.")
    return f"Завтра в городе {g['name']} от {lo} до {hi} градусов, {what}, вероятность осадков {rain} процентов."


def memory_voice(question):
    """Вопрос про свои дела и записи — короткий ответ для голоса: по папкам и по памяти разговоров."""
    since = now_ms() - 3 * 86_400_000
    items = db.q("SELECT folder, text, due FROM items WHERE deleted=0 AND done=0 AND t>? ORDER BY t", (since,))
    lst = "\n".join(f"- {r['folder']}: {r['text']}" + (f" (срок {r['due']})" if r["due"] else "") for r in items[-60:])
    res = ask(question)
    src = res.get("answer", "")
    return chat("Ты — память владельца на его часах. Ответь коротко для озвучки (1–3 предложения, без списков и символов), "
                "только по данным ниже. Если данных нет — так и скажи.",
                f"ВОПРОС: {question}\n\nТЕКУЩИЕ ДЕЛА И СПИСКИ (папки: shopping — покупки, reminders — напоминания, "
                f"events — события, tasks — задачи, agreements — договорённости, people — люди, notes — заметки):\n"
                f"{lst or '(пусто)'}\n\nНАЙДЕНО В ЗАПИСЯХ РАЗГОВОРОВ:\n{src}", max_tokens=300, temperature=0.2)


QA_SYSTEM = """Ты — голосовой помощник на часах владельца. Ответь на его вопрос коротко, для озвучки: 1–3 предложения,
без списков и символов. Если вопрос о его прошлых разговорах — скажи, что нужно спросить через «Память»."""


def handle_questions():
    """Жесты «вопрос», после которых прошло 20 с: фразы владельца рядом — команда дому или вопрос."""
    for g in db.q("SELECT t FROM gestures WHERE type='question' AND t>? AND t<? AND t NOT IN (SELECT t FROM answers)",
                  (now_ms() - 3600_000, now_ms() - 20_000)):
        # окно: 10 с до и 20 с после жеста, но не заходя за соседние жесты «вопрос»
        prev = db.q("SELECT max(t) m FROM gestures WHERE type='question' AND t<?", (g["t"],))[0]["m"] or 0
        nxt = db.q("SELECT min(t) m FROM gestures WHERE type='question' AND t>?", (g["t"],))[0]["m"] or 1 << 62
        lo, hi = max(g["t"] - 10_000, prev + 1), min(g["t"] + 20_000, nxt - 1)
        rows = db.q("SELECT t, text, who FROM phrases WHERE t BETWEEN ? AND ? ORDER BY t", (lo, hi))
        after = [r for r in rows if r["t"] >= g["t"] - 1_000]          # сказал после жеста — это и есть вопрос
        rows = after or rows
        mine = [r["text"] for r in rows if r["who"] in ("me", "")] or [r["text"] for r in rows]
        text = " ".join(mine).strip()
        if not text:
            # речь ещё не дошла с телефона — ждём до 3 минут
            if now_ms() - g["t"] < 180_000:
                continue
            db.x("INSERT INTO answers(t,question,answer,kind,changed) VALUES(?,?,?,?,?)",
                 (g["t"], "", "Не расслышал вопрос после жеста.", "none", now_ms()))
            continue
        kind, ans = "answer", ""
        try:
            h = home_command(text) if IOT_TOKEN else None
            if h is not None:
                kind, ans = "home", h["say"]
            else:
                ans = chat(QA_SYSTEM, text, max_tokens=300, temperature=0.3)
        except Exception as e:
            ans = f"Не получилось: {type(e).__name__}"
        db.x("INSERT INTO answers(t,question,answer,kind,changed) VALUES(?,?,?,?,?)",
             (g["t"], text[:500], ans[:1000], kind, now_ms()))
        log(f"жест-вопрос: {kind}")


# ======================================================================== HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "pin/0.2"

    def log_message(self, fmt, *args):
        pass

    def reply(self, code, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def authed(self):
        if TOKEN and hmac.compare_digest(self.headers.get("Authorization", ""), f"Bearer {TOKEN}"):
            return True
        self.reply(401, {"error": "bad token"})
        return False

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > 5_000_000:
            raise ValueError("size")
        return json.loads(self.rfile.read(n).decode("utf-8"))

    def route(self):
        p = urllib.parse.urlparse(self.path)
        return p.path.rstrip("/").split("/")[-1] if p.path.rstrip("/") else "", urllib.parse.parse_qs(p.query)

    def do_GET(self):
        name, qs = self.route()
        if name == "health":
            return self.reply(200, {"ok": True, "model": MODEL, "llm": bool(API_KEY and FOLDER), "fts": db.fts,
                                    "home": bool(IOT_TOKEN)})
        if not self.authed():
            return
        if name == "items":
            since = int((qs.get("since") or ["0"])[0])
            rows = db.q("SELECT * FROM items WHERE changed>? ORDER BY changed", (since,))
            return self.reply(200, {"items": [dict(r, star=bool(r["star"]), done=bool(r["done"]), deleted=bool(r["deleted"]))
                                              for r in rows], "now": now_ms()})
        if name == "search":
            q = (qs.get("q") or [""])[0]
            days = int((qs.get("days") or ["3650"])[0])
            hits = search_phrases(re.findall(r"\w+", q), now_ms() - days * 86_400_000, None, 50)
            return self.reply(200, {"hits": hits})
        if name == "answers":
            since = int((qs.get("since") or ["0"])[0])
            rows = db.q("SELECT * FROM answers WHERE changed>? ORDER BY changed", (since,))
            return self.reply(200, {"answers": [dict(r) for r in rows], "now": now_ms()})
        if name == "devices":
            if not IOT_TOKEN:
                return self.reply(200, {"devices": [], "error": "нет токена умного дома"})
            try:
                info = home_info(fresh=True)
            except urllib.error.HTTPError as e:
                return self.reply(502, {"error": f"Яндекс умный дом: HTTP {e.code}"})
            rooms = {r["id"]: r.get("name", "") for r in info.get("rooms") or []}
            return self.reply(200, {"devices": [{"name": d.get("name"), "room": rooms.get(d.get("room"), ""),
                                                 "type": d.get("type", "").replace("devices.types.", "")}
                                                for d in info.get("devices") or []],
                                    "scenarios": [s.get("name") for s in info.get("scenarios") or []]})
        if name == "stats":
            r = db.q("SELECT (SELECT count(*) FROM phrases) phrases, (SELECT count(*) FROM convs) convs, "
                     "(SELECT count(*) FROM items WHERE deleted=0) items, (SELECT min(t) FROM phrases) first")
            return self.reply(200, dict(r[0], analyzed=int(db.get("analyzed", "0"))))
        self.reply(404, {"error": "not found"})

    def do_POST(self):
        name, _ = self.route()
        if not self.authed():
            return
        try:
            req = self.body()
        except Exception:
            return self.reply(400, {"error": "bad body"})
        try:
            if name == "ingest":
                n = 0
                for p in req.get("phrases") or []:
                    txt = str(p.get("text", "")).strip()
                    who = p.get("who") if p.get("who") in ("me", "other") else ""
                    if txt and db.x("INSERT OR IGNORE INTO phrases(t,text,who) VALUES(?,?,?)",
                                    (int(p["t"]), txt[:2000], who)).rowcount:
                        n += 1
                for g in req.get("gestures") or []:
                    db.x("INSERT OR IGNORE INTO gestures(t,type) VALUES(?,?)", (int(g["t"]), str(g.get("type", ""))))
                log(f"ingest: фраз {n}, жестов {len(req.get('gestures') or [])}")
                return self.reply(200, {"stored": n})
            if name == "update":
                sets, args = [], []
                for k in ("done", "deleted"):
                    if k in req:
                        sets.append(f"{k}=?"); args.append(int(bool(req[k])))
                if req.get("folder") in FOLDERS:
                    sets.append("folder=?"); args.append(req["folder"])
                if not sets:
                    return self.reply(400, {"error": "nothing to change"})
                db.x(f"UPDATE items SET {', '.join(sets)}, changed=? WHERE id=?", args + [now_ms(), str(req.get("id"))])
                return self.reply(200, {"ok": True})
            if name == "ask":
                q = str(req.get("question", "")).strip()[:500]
                if not q:
                    return self.reply(400, {"error": "empty"})
                res = ask(q)
                log(f"ask: источников {len(res['sources'])}, {res['ms']} мс")
                return self.reply(200, res)
            if name == "ask-now":                         # быстрая дорожка жеста «вопрос»: сразу, без ожидания
                text = str(req.get("text", "")).strip()[:500]
                t = int(req.get("t") or now_ms())
                if not text:
                    return self.reply(400, {"error": "empty"})
                t0 = time.time()
                route = {}
                try:
                    m = re.search(r"\{.*\}", chat(ROUTER_SYSTEM, text, max_tokens=80, temperature=0) or "", re.S)
                    route = json.loads(m.group(0)) if m else {}
                except Exception:
                    route = {}
                kind = route.get("kind") or "chat"
                if kind == "noise":
                    log("ask-now: обрывок — молчим")
                    return self.reply(200, {"answer": "", "kind": "noise"})
                ans = ""
                if kind == "home" and IOT_TOKEN:
                    h = home_command(text)
                    ans = h["say"] if h else ""
                elif kind == "weather":
                    try:
                        ans = weather(route.get("city"), route.get("day") or "today")
                    except Exception:
                        ans = "Не получилось узнать погоду."
                elif kind == "memory":
                    ans = memory_voice(text)
                if not ans:
                    kind, ans = "chat", chat(QA_SYSTEM, text, max_tokens=300, temperature=0.3)
                # запись — чтобы медленная дорожка этот жест не разбирала второй раз
                db.x("INSERT OR REPLACE INTO answers(t,question,answer,kind,changed) VALUES(?,?,?,?,?)",
                     (t, text, ans[:1000], "fast", now_ms()))
                log(f"ask-now: {kind}, {int((time.time() - t0) * 1000)} мс")
                return self.reply(200, {"answer": ans, "kind": kind})
            if name == "home":                            # команда дому текстом (из приложения)
                text = str(req.get("text", "")).strip()[:300]
                if not text:
                    return self.reply(400, {"error": "empty"})
                res = home_command(text, bool(req.get("confirmed"))) or \
                    {"say": "Это не похоже на команду дому.", "done": False}
                log(f"home: выполнено {res.get('done')}")
                return self.reply(200, res)
            if name == "analyze":                         # старый телефон (0.3): разбор без хранения
                phrases = req.get("phrases") or []
                if not phrases:
                    return self.reply(200, {"items": []})
                out = chat(ITEMS_SYSTEM, items_prompt(phrases[:BATCH], req.get("context") or [], req.get("gestures") or [],
                                                      req.get("existing") or [], int(req.get("tz_offset_min", TZ_MIN))))
                return self.reply(200, {"items": parse_items(out, phrases[:BATCH])})
        except urllib.error.HTTPError as e:
            log(f"{name}: модель ответила HTTP {e.code}")
            return self.reply(502, {"error": f"model HTTP {e.code}"})
        except Exception as e:
            log(f"{name}: ошибка {type(e).__name__}")
            return self.reply(500, {"error": type(e).__name__})
        self.reply(404, {"error": "not found"})


def main():
    global db
    db = DB(DB_PATH)
    if not TOKEN:
        log("Нет PIN_TOKEN — сервер не примет ни одного запроса. Задайте его в /etc/pin/env.")
    if not (API_KEY and FOLDER):
        log("Нет YC_API_KEY / YC_FOLDER_ID — разбор и вопросы работать не будут.")
    threading.Thread(target=worker, daemon=True).start()
    log(f"Пин-сервер 0.2: порт {PORT}, модель {MODEL}, база {DB_PATH}, поиск {'FTS5' if db.fts else 'LIKE'}")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()


if __name__ == "__main__":
    sys.exit(main())

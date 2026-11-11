"""
Отзывы гостей: хранение, ежедневный разбор и отчёт собственнику.

Как это работает:
  1. save_feedback(стол, текст, откуда) пишет отзыв в /var/lib/waiter/feedback/ГГГГ-ММ-ДД.jsonl.
     Хранится только текст и номер стола. Телефоны, почта и «меня зовут ...» заменяются на [скрыто].
  2. Каждое утро (REPORT_HOUR по времени ресторана, по умолчанию 9:00) сервер разбирает отзывы
     за прошедший рабочий день: хороший/плохой/смешанный, о чём (кухня, официант, скорость, атмосфера,
     цены, помощник), какие блюда хвалят и ругают. Если включена языковая модель, тон и темы определяет она
     и пишет «главное за день»; без неё работают правила по словам.
  3. Отчёт открывается по ссылке https://сервер/report?key=REPORT_TOKEN (можно &day=ГГГГ-ММ-ДД или &days=7)
     и каждое утро уходит письмом на REPORT_EMAIL (и в Telegram, если задан TELEGRAM_BOT_TOKEN).
     Проверить отправку сейчас: https://сервер/report?key=REPORT_TOKEN&send=1

Рабочий день: отзыв, оставленный до DAY_START_HOUR (по умолчанию 6:00), относится к предыдущему дню,
чтобы ночные гости не попадали в «завтра». Столы «тест-…» в отчёт не идут.

Настройки (переменные окружения, /etc/waiter/env):
    REPORT_TOKEN        ключ к странице отчёта для собственника (не даёт доступа к журналу разговоров)
    REPORT_EMAIL        кому слать отчёт письмом (несколько адресов через запятую)
    SMTP_USER           ящик-отправитель (например, отдельный ящик на Яндексе)
    SMTP_PASSWORD       пароль приложения этого ящика (Яндекс ID → Безопасность → Пароли приложений → Почта)
    SMTP_HOST, SMTP_PORT  по умолчанию smtp.yandex.ru и 465 (для Mail.ru: smtp.mail.ru 465, для Gmail: smtp.gmail.com 465)
    TELEGRAM_BOT_TOKEN  (необязательно) ключ бота от @BotFather
    TELEGRAM_CHAT_ID    кому слать (числовой id; несколько через запятую). Можно не задавать: собственник
                        подписывается сам, прислав боту ключ отчёта REPORT_TOKEN
    REPORT_HOUR         во сколько слать отчёт, по умолчанию 9
    DAY_START_HOUR      с какого часа начинается рабочий день, по умолчанию 6
    FEEDBACK_DAYS       сколько дней хранить отзывы и отчёты, по умолчанию 400
    PUBLIC_URL          адрес сервера для ссылки в Telegram
"""

import asyncio
import datetime
import hmac
import html
import json
import os
import re
import smtplib
import ssl
import urllib.parse
import urllib.request

DATA_DIR = os.path.dirname(os.path.abspath(os.environ.get("SESSIONS_FILE", "table_sessions.json")))
FEEDBACK_DIR = os.environ.get("FEEDBACK_DIR", os.path.join(DATA_DIR, "feedback"))
REPORT_DIR = os.path.join(FEEDBACK_DIR, "reports")
DIALOG_DIR = os.path.join(DATA_DIR, "dialogs")
FEEDBACK_DAYS = int(os.environ.get("FEEDBACK_DAYS", "400"))
REPORT_HOUR = int(os.environ.get("REPORT_HOUR", "9"))
DAY_START_HOUR = int(os.environ.get("DAY_START_HOUR", "6"))
REPORT_TOKEN = os.environ.get("REPORT_TOKEN", "")
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")
REPORT_EMAIL = os.environ.get("REPORT_EMAIL", "")       # кому слать отчёт (несколько через запятую)
SMTP_HOST = os.environ.get("SMTP_HOST", "smtp.yandex.ru")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "465"))
SMTP_USER = os.environ.get("SMTP_USER", "")             # ящик-отправитель, например waiter.report@yandex.ru
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")     # пароль приложения (не обычный пароль от почты)
MAX_TEXT = 600          # длиннее отзыв обрезаем: это уже не отзыв, а пересказ разговора

TOPICS = {
    "kitchen": "Кухня и блюда",
    "waiter": "Официант и персонал",
    "speed": "Скорость подачи",
    "atmosphere": "Атмосфера и чистота",
    "price": "Цены",
    "assistant": "Помощник у стола",
}
TONES = {"pos": "хорошо", "neg": "плохо", "mixed": "есть и плюсы, и минусы", "neutral": "без оценки"}

# начала слов; проверяются по началу каждого слова отзыва
TOPIC_WORDS = {
    "kitchen": ("вкус", "блюд", "еда", "еду", "еды", "кухн", "повар", "шеф", "порци", "соус", "мяс", "суп", "салат",
                "десерт", "горяч", "холодн", "остыл", "пересол", "недосол", "солен", "пресн", "жестк", "сыр", "пережар",
                "подгор", "свеж", "напит", "вино", "кофе", "чай", "коктейл", "пиво", "хлеб", "стейк", "рыб"),
    "waiter": ("официант", "персонал", "обслуж", "девушк", "парен", "администратор", "менеджер", "хам", "груб",
               "вежлив", "внимател", "улыб", "приветлив", "молодц", "сотрудник"),
    "speed": ("долг", "быстр", "медлен", "ждал", "ждат", "ожидан", "минут", "час", "забыл", "задерж", "сразу", "оператив"),
    "atmosphere": ("атмосфер", "уют", "интерьер", "музык", "громк", "шум", "чист", "грязн", "туалет", "душн", "холодно",
                   "жарк", "свет", "зал", "посуд", "скатерт", "запах", "красив"),
    "price": ("цен", "дорог", "дешев", "сто", "чек", "счет", "рубл", "деньг"),
    "assistant": ("помощн", "кат", "светильник", "робот", "устройств", "колонк", "микрофон", "голос", "бот"),
}
POS_WORDS = ("вкусн", "отличн", "прекрасн", "понрав", "нравит", "спасиб", "супер", "класс", "хорош", "замечат",
             "восхит", "рекоменд", "любим", "идеальн", "шикарн", "молодц", "приятн", "уютн", "благодар", "великолеп",
             "чудесн", "обалден", "достойн", "вежлив", "внимател", "быстр", "свеж", "красив", "лучш", "доволь",
             "топ", "огонь", "бомб", "пятерк", "приветлив")
NEG_WORDS = ("невкусн", "холодн", "остыл", "долг", "ждал", "пересол", "недосол", "грязн", "хам", "груб", "плох",
             "ужасн", "отврат", "дорог", "медлен", "забыл", "жестк", "пресн", "подгор", "пережар", "громк", "шумн",
             "душн", "разочар", "кошмар", "невнимател", "обман", "испорч", "несвеж", "жирн", "мало", "худш",
             "недовол", "грустн", "тухл", "кисл", "сырое", "сырой", "сырая", "так себе", "не очень", "двойк")
NEGATIONS = ("не", "ни", "нет", "без")

_PII = [
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "[скрыто]"),                                   # почта
    (re.compile(r"(?<!\d)(?:\+?\d[\s\-()]*){10,12}(?!\d)"), "[скрыто]"),                      # телефон
    (re.compile(r"(?i)\b(меня\s+зовут|моё\s+имя|мое\s+имя|моя\s+фамилия)\s+[а-яё]+"), r"\1 [имя]"),  # «меня зовут Ольга»
    (re.compile(r"(?i)\b(карт[аы]\D{0,10})\d[\d\s]{11,22}\d"), r"\1[скрыто]"),               # номер карты
]


# ---------- время ресторана ----------

def venue_tz():
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(os.environ.get("VENUE_TZ", "Europe/Moscow"))
    except Exception:
        return datetime.timezone(datetime.timedelta(hours=3))


def venue_now():
    return datetime.datetime.now(venue_tz())


def work_day(dt=None):
    """Рабочий день ресторана для момента dt: до DAY_START_HOUR утра ещё идёт вчерашний день."""
    dt = dt or venue_now()
    return (dt - datetime.timedelta(hours=DAY_START_HOUR)).strftime("%Y-%m-%d")


def shift_day(day, delta):
    return (datetime.date.fromisoformat(day) + datetime.timedelta(days=delta)).isoformat()


# ---------- хранение ----------

def clean_text(text):
    """Убирает из отзыва то, по чему можно узнать человека: телефон, почту, имя, номер карты."""
    t = " ".join(str(text or "").split())[:MAX_TEXT]
    for rx, repl in _PII:
        t = rx.sub(repl, t)
    return t


def is_test_table(table):
    return str(table).lower().startswith(("тест", "test"))


def save_feedback(table, text, source="", rating=None, now=None):
    """Сохраняет отзыв гостя. source: after_bill / after_waiter / spontaneous / ... (откуда пришёл отзыв).
    rating: оценка 1-5, если гость её назвал. Возвращает сохранённую запись или None."""
    text = clean_text(text)
    if not text:
        return None
    now = now or venue_now()
    rec = {"ts": now.isoformat(timespec="seconds"), "table": str(table), "text": text}
    if source:
        rec["source"] = source
    if rating is None:
        rating = find_rating(text)
    if rating:
        rec["rating"] = rating
    day = work_day(now)
    try:
        os.makedirs(FEEDBACK_DIR, exist_ok=True)
        with open(os.path.join(FEEDBACK_DIR, day + ".jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError as err:
        print("Не удалось сохранить отзыв:", err, flush=True)
        return None
    return rec


def load_feedback(day, with_tests=False):
    rows = []
    try:
        with open(os.path.join(FEEDBACK_DIR, day + ".jsonl"), encoding="utf-8") as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if rec.get("text") and (with_tests or not is_test_table(rec.get("table", ""))):
                    rows.append(rec)
    except OSError:
        pass
    return rows


def cleanup(today=None):
    """Удаляет отзывы и отчёты старше FEEDBACK_DAYS дней."""
    if FEEDBACK_DAYS <= 0:
        return
    old = shift_day(today or work_day(), -FEEDBACK_DAYS)
    for folder in (FEEDBACK_DIR, REPORT_DIR):
        try:
            for name in os.listdir(folder):
                if name[:10] < old and name[:4].isdigit():
                    os.remove(os.path.join(folder, name))
        except OSError:
            pass


# ---------- разбор одного отзыва правилами ----------

NUM_WORDS = {"один": 1, "единиц": 1, "кол": 1, "два": 2, "двойк": 2, "три": 3, "тройк": 3, "троечк": 3,
             "четыре": 4, "четверк": 4, "четверочк": 4, "пять": 5, "пятерк": 5, "пятерочк": 5}


def words(text):
    return re.findall(r"[a-zа-я0-9]+", text.lower().replace("ё", "е"))


def find_rating(text):
    """«ставлю пятёрку», «на 4 из 5», «оценка 5»: оценка 1-5, иначе None."""
    t = text.lower().replace("ё", "е")
    m = re.search(r"\b([1-5])\s*(?:из\s*5|/\s*5|балл|звезд)", t) or \
        re.search(r"(?:оценк\w*|став\w*|на)\s+([1-5])\b", t)
    if m:
        return int(m.group(1))
    for w in words(t):
        for stem, n in NUM_WORDS.items():
            if len(stem) > 4 and w.startswith(stem):
                return n
    return None


def _hits(ws, text, stems):
    """Слова отзыва, начинающиеся с одного из stems; для «не вкусно» отмечает отрицание."""
    out = []
    for i, w in enumerate(ws):
        for s in stems:
            if " " in s:
                continue
            if w.startswith(s):
                neg = i > 0 and ws[i - 1] in NEGATIONS
                out.append((s, neg))
                break
    for s in stems:
        if " " in s and s in text:
            out.append((s, False))
    return out


CLAUSE_SPLIT = re.compile(r"[.!?;,]+|\s(?:но|а|зато|однако|только|хотя)\s")


def _tone(pos, neg):
    return "mixed" if pos and neg else "pos" if pos else "neg" if neg else "neutral"


def _score(text):
    """Сколько в куске текста похвалы и жалоб."""
    t = " " + text.lower().replace("ё", "е") + " "
    ws = words(t)
    pos = neg = 0
    for _, n in _hits(ws, t, POS_WORDS):
        if n:
            neg += 1          # «не вкусно», «не понравилось»
        else:
            pos += 1
    for s, n in _hits(ws, t, NEG_WORDS):
        if not n:
            neg += 1          # «не долго», «не дорого»: просто не жалоба
    # «невкусно» само содержит «вкусн»: не считаем его похвалой
    pos -= sum(1 for w in ws if w.startswith(("невкусн", "невнимател", "неприятн", "нехорош")))
    return max(pos, 0), neg, [k for k, stems in TOPIC_WORDS.items() if any(w.startswith(stems) for w in ws)]


def rule_analyze(text, dish_names=()):
    """Тон, темы и блюда по словам. Нужна, когда языковой модели нет или она ошиблась.
    Тон каждой темы считается по своей части фразы: «официант молодец, но музыка громкая» —
    официанта хвалят, на атмосферу жалуются."""
    pos = neg = 0
    topics = {}
    for part in CLAUSE_SPLIT.split(" " + text + " "):
        p, n, tps = _score(part)
        pos, neg = pos + p, neg + n
        for k in tps:
            old = topics.get(k, "neutral")
            topics[k] = _tone((p or old in ("pos", "mixed")), (n or old in ("neg", "mixed")))
    rating = find_rating(text)
    if rating:
        pos += rating >= 4
        neg += rating <= 2
    tone = _tone(pos, neg)
    dishes = find_dishes(text, dish_names)
    if dishes and "kitchen" not in topics:
        topics["kitchen"] = "neutral"
    # тема без оценки в своей части фразы получает общий тон отзыва («особенно борщ»)
    topics = {k: (tone if v == "neutral" else v) for k, v in topics.items()}
    return {"tone": tone, "topics": topics, "dishes": dishes}


def _stem(w):
    return w[:max(5, len(w) - 2)]


def find_dishes(text, dish_names):
    """Блюда из меню, названные в отзыве. Хватает первого слова названия, если оно есть только у одного блюда
    («тартар»), иначе нужны два первых («стейк мачете»)."""
    ws = words(text.replace("-", ""))
    keys = {n: [w for w in words(n.replace("-", "")) if len(w) >= 4][:2] for n in dish_names}
    firsts = {}
    for k in keys.values():
        if k:
            firsts[_stem(k[0])] = firsts.get(_stem(k[0]), 0) + 1
    found = []
    for name, key in keys.items():
        if not key:
            continue
        need = key[:1] if firsts[_stem(key[0])] == 1 else key
        if all(any(w.startswith(_stem(k)) for w in ws) for k in need):
            found.append(name)
    return found


# ---------- разбор языковой моделью ----------

LLM_SYSTEM = """Ты аналитик ресторана. Тебе дают пронумерованные отзывы гостей. Для каждого определи:
tone: pos (доволен), neg (недоволен), mixed (есть и похвала, и жалоба), neutral (нет оценки);
topics: о чём отзыв и с каким тоном именно об этом, ключи из списка kitchen (еда, напитки), waiter (официант, персонал), speed (скорость, ожидание), atmosphere (атмосфера, чистота, музыка, интерьер), price (цены), assistant (голосовой помощник у стола);
dishes: блюда из списка МЕНЮ, которые гость упомянул (точные названия из меню, иначе пусто).
Выведи только JSON-массив без пояснений: [{"n":1,"tone":"mixed","topics":{"waiter":"pos","atmosphere":"neg"},"dishes":[]}, ...]"""

SUMMARY_SYSTEM = """Ты помогаешь собственнику ресторана. По отзывам гостей за день напиши «Главное за день»: 2-3 коротких предложения по-русски, без вступлений и списков.
Сначала что гостям понравилось, потом на что жаловались и одно конкретное действие, что стоит проверить или исправить.
Опирайся только на отзывы, ничего не придумывай. Если отзывов мало, так и скажи."""


def _parse_llm_json(text):
    if not text:
        return None
    m = re.search(r"\[.*\]", text, re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return None
    return data if isinstance(data, list) else None


async def llm_analyze(llm, texts, dish_names, log=print):
    """Возвращает {номер: разбор} для отзывов, которые модель разобрала правильно (остальные: правила)."""
    out = {}
    menu = set(dish_names)
    for start in range(0, len(texts), 20):
        part = texts[start:start + 20]
        user = "МЕНЮ: " + "; ".join(dish_names) + "\n\nОТЗЫВЫ:\n" + \
            "\n".join(f"{start + i + 1}. {t}" for i, t in enumerate(part))
        data = _parse_llm_json(await llm.complete(LLM_SYSTEM, user, max_tokens=60 * len(part) + 50,
                                                  temperature=0.0, log=log))
        for item in data or []:
            try:
                n = int(item.get("n"))
            except (TypeError, ValueError, AttributeError):
                continue
            tone = item.get("tone")
            raw = item.get("topics") or {}
            if isinstance(raw, list):
                raw = {t: tone for t in raw if isinstance(t, str)}
            topics = {t: v for t, v in raw.items() if t in TOPICS and v in TONES} if isinstance(raw, dict) else {}
            dishes = [d for d in item.get("dishes") or [] if d in menu]
            if start < n <= start + len(part) and tone in TONES:
                out[n - 1] = {"tone": tone, "topics": topics, "dishes": dishes}
    return out


# ---------- отчёт ----------

def dialog_activity(day):
    """Сколько было разговоров у столов за рабочий день (по журналу разговоров): столы, вопросы, вызовы официанта."""
    start = datetime.datetime.fromisoformat(day).replace(hour=DAY_START_HOUR, tzinfo=venue_tz())
    end = start + datetime.timedelta(days=1)
    tables, questions, waiter, bills = set(), 0, 0, 0
    for d in (shift_day(day, -1), day, shift_day(day, 1)):
        try:
            f = open(os.path.join(DIALOG_DIR, d + ".jsonl"), encoding="utf-8")
        except OSError:
            continue
        with f:
            for line in f:
                try:
                    r = json.loads(line)
                    # журнал пишется по часам сервера (в облаке UTC): переводим во время ресторана
                    t = datetime.datetime.fromisoformat(f"{d}T{r['time']}").astimezone(venue_tz())
                except (ValueError, KeyError, TypeError):
                    continue
                table = str(r.get("table", ""))
                if not (start <= t < end) or is_test_table(table) or r.get("kind") != "reply":
                    continue
                tables.add(table)
                questions += 1
                intent = r.get("intent") or ""
                waiter += intent == "call_waiter"
                bills += intent.startswith("bill")
    return {"tables": len(tables), "questions": questions, "waiter_calls": waiter, "bills": bills}


async def build_report(day, dish_names=(), llm=None, log=print, save=True):
    """Разбирает отзывы за рабочий день и сохраняет отчёт reports/ГГГГ-ММ-ДД.json."""
    rows = load_feedback(day)
    texts = [r["text"] for r in rows]
    by_llm = {}
    if llm and texts:
        by_llm = await llm_analyze(llm, texts, list(dish_names), log=log)
    items = []
    for i, r in enumerate(rows):
        a = by_llm.get(i) or rule_analyze(r["text"], dish_names)
        items.append({"time": r["ts"][11:16], "table": r.get("table", ""), "text": r["text"],
                      "rating": r.get("rating"), "source": r.get("source", ""),
                      "via": "llm" if i in by_llm else "rules", **a})
    rep = summarize(day, items)
    rep["activity"] = dialog_activity(day)
    rep["summary"] = ""
    if llm and items:
        quotes = "\n".join(f"- [{TONES[x['tone']]}] {x['text']}" for x in items[:60])
        s = await llm.complete(SUMMARY_SYSTEM, f"Отзывов: {len(items)}\n{quotes}", max_tokens=200,
                               temperature=0.2, log=log)
        rep["summary"] = (s or "").strip()[:700]
    if not rep["summary"]:
        rep["summary"] = rule_summary(rep)
    rep["generated"] = venue_now().isoformat(timespec="minutes")
    if save:
        try:
            os.makedirs(REPORT_DIR, exist_ok=True)
            with open(os.path.join(REPORT_DIR, day + ".json"), "w", encoding="utf-8") as f:
                json.dump(rep, f, ensure_ascii=False, indent=1)
        except OSError as err:
            log("Не удалось сохранить отчёт по отзывам:", err)
    return rep


def summarize(day, items):
    tones = {k: 0 for k in TONES}
    topics = {k: {"pos": 0, "neg": 0} for k in TOPICS}
    dishes = {}
    ratings = [x["rating"] for x in items if x.get("rating")]
    for x in items:
        tones[x["tone"]] += 1
        for t, v in x["topics"].items():
            topics[t]["pos"] += v in ("pos", "mixed")
            topics[t]["neg"] += v in ("neg", "mixed")
        dish_tone = x["topics"].get("kitchen", x["tone"])     # «тартар пресный, официант молодец»: тартар ругают
        for d in x["dishes"]:
            dishes.setdefault(d, {"pos": 0, "neg": 0})
            dishes[d]["pos"] += dish_tone in ("pos", "mixed")
            dishes[d]["neg"] += dish_tone in ("neg", "mixed")
    return {"day": day, "total": len(items), "tones": tones,
            "rating": round(sum(ratings) / len(ratings), 1) if ratings else None, "ratings": len(ratings),
            "topics": topics, "dishes": dishes, "items": items}


def rule_summary(rep):
    if not rep["total"]:
        return "Отзывов за день не было."
    t = rep["tones"]
    parts = [f"Отзывов: {rep['total']}, довольны {t['pos']}, недовольны {t['neg']}"
             + (f", смешанных {t['mixed']}" if t["mixed"] else "") + "."]
    bad = sorted(((v["neg"], k) for k, v in rep["topics"].items() if v["neg"]), reverse=True)
    if bad:
        parts.append("Больше всего жалоб: " + ", ".join(TOPICS[k].lower() for _, k in bad[:2]) + ".")
    good = sorted(((v["pos"], k) for k, v in rep["topics"].items() if v["pos"]), reverse=True)
    if good:
        parts.append("Хвалят: " + ", ".join(TOPICS[k].lower() for _, k in good[:2]) + ".")
    return " ".join(parts)


def load_report(day):
    try:
        with open(os.path.join(REPORT_DIR, day + ".json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def merge_reports(reps):
    """Сводка за несколько дней (для недели): складывает готовые отчёты."""
    items = []
    act = {"tables": 0, "questions": 0, "waiter_calls": 0, "bills": 0}
    for r in reps:
        items += [dict(x, time=r["day"][5:] + " " + x["time"]) for x in r.get("items", [])]
        for k in act:
            act[k] += (r.get("activity") or {}).get(k, 0)
    days = [r["day"] for r in reps]
    rep = summarize(f"{days[0]} — {days[-1]}" if days else "", items)
    rep["activity"] = act
    rep["summary"] = rule_summary(rep)
    rep["daily"] = [{"day": r["day"], "total": r["total"], "pos": r["tones"]["pos"], "neg": r["tones"]["neg"]}
                    for r in reps]
    return rep


# ---------- страница и Telegram ----------

def percent(a, b):
    return f"{round(100 * a / b)}%" if b else "—"


BRAND_NAME = ""        # имя бренда в шапке отчёта; задаёт server.py (одна настройка BRAND_NAME)


def render_html(rep, title="Отзывы гостей"):
    e = html.escape
    t = rep["tones"]
    n = rep["total"]
    act = rep.get("activity") or {}
    color = {"pos": "#557060", "neg": "#b3261e", "mixed": "#c98a3f", "neutral": "#a79f95"}
    rows = []
    for k, name in TOPICS.items():
        v = rep["topics"][k]
        if v["pos"] or v["neg"]:
            rows.append(f"<tr><td>{e(name)}</td><td class=p>{v['pos']}</td><td class=n>{v['neg']}</td></tr>")
    dish_rows = [f"<tr><td>{e(d)}</td><td class=p>{v['pos']}</td><td class=n>{v['neg']}</td></tr>"
                 for d, v in sorted(rep["dishes"].items(), key=lambda kv: -(kv[1]['pos'] + kv[1]['neg']))]
    quotes = []
    for x in sorted(rep["items"], key=lambda x: {"neg": 0, "mixed": 1, "pos": 2, "neutral": 3}[x["tone"]]):
        tags = ", ".join(TOPICS[k].lower() for k in x["topics"])
        meta = f"{e(x['time'])} · стол {e(str(x['table']))}" + (f" · {e(tags)}" if tags else "") + \
            (f" · оценка {x['rating']}" if x.get("rating") else "")
        quotes.append(f"<li style='border-color:{color[x['tone']]}'><div>{e(x['text'])}</div>"
                      f"<small>{TONES[x['tone']]} · {meta}</small></li>")
    daily = ""
    if rep.get("daily"):
        daily = "<h2>По дням</h2><table><tr><th>День</th><th>Отзывов</th><th>Довольны</th><th>Недовольны</th></tr>" + \
            "".join(f"<tr><td>{d['day']}</td><td>{d['total']}</td><td class=p>{d['pos']}</td><td class=n>{d['neg']}</td></tr>"
                    for d in rep["daily"]) + "</table>"
    brand = f"<p class=bn><i></i>{e(BRAND_NAME)}</p>" if BRAND_NAME else ""
    rating = f"<div class=k><b>{rep['rating']}</b>средняя оценка ({rep['ratings']})</div>" if rep.get("rating") else ""
    return f"""<!doctype html><html lang=ru><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1"><title>{e(title)}</title>
<style>
html{{background:#f6efe5}}
body{{font:16px/1.45 Jost,system-ui,sans-serif;margin:0 auto;max-width:760px;padding:16px;color:#1e1b22;background:#f6efe5}}
.bn{{font:13px/1 Forum,Georgia,serif;letter-spacing:.2em;text-transform:uppercase;margin:0 0 14px;padding-bottom:12px;border-bottom:1px solid #e9a85c}}
.bn i{{display:inline-block;width:9px;height:9px;border-radius:50%;background:#e9a85c;margin-right:9px;box-shadow:0 0 0 4px rgba(233,168,92,.25)}}
h1{{font:400 26px/1.15 Forum,Georgia,serif;letter-spacing:.02em;margin:0 0 4px}} h2{{font:400 20px/1.2 Forum,Georgia,serif;margin:24px 0 8px}} .sub{{color:#6f675f;margin:0 0 16px}}
.sum{{background:#fffaf2;border:1px solid #e3d8c8;border-radius:12px;padding:12px 14px}}
.kpi{{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:8px;margin:16px 0}}
.k{{background:#fffaf2;border:1px solid #e3d8c8;border-radius:12px;padding:10px}} .k b{{display:block;font:400 28px/1.2 Forum,Georgia,serif}}
table{{border-collapse:collapse;width:100%}} td,th{{padding:6px 8px;border-bottom:1px solid #e3d8c8;text-align:left}}
td.p,td.n{{text-align:right;width:70px}} .p{{color:#557060}} .n{{color:#b3261e}}
ul{{list-style:none;padding:0}} li{{border-left:4px solid;padding:6px 10px;margin:8px 0;background:#fffaf2;border-radius:0 8px 8px 0}}
small{{color:#6f675f}} a{{color:#96591a}}
@media (prefers-color-scheme:dark){{html,body{{background:#1e1b22;color:#f6efe5}} .sum,.k,li{{background:#28242d}}
.sum,.k,td,th{{border-color:#3a3541}} small,.sub{{color:#a79f95}} a{{color:#e9a85c}} .p{{color:#8fa592}} .n{{color:#f2867d}}}}
</style><link rel=stylesheet href="/brand/brand.css"></head><body>
{brand}<h1>{e(title)}</h1><p class=sub>{e(rep['day'])} · отчёт собран {e(rep.get('generated', '')[:16].replace('T', ' '))}</p>
<div class=sum>{e(rep['summary'])}</div>
<div class=kpi><div class=k><b>{n}</b>отзывов</div><div class=k><b class=p>{percent(t['pos'], n)}</b>довольны</div>
<div class=k><b class=n>{percent(t['neg'], n)}</b>недовольны</div>{rating}
<div class=k><b>{act.get('tables', 0)}</b>столов говорили с помощником</div></div>
{daily}
{"<h2>О чём говорят</h2><table><tr><th>Тема</th><th>Хвалят</th><th>Жалобы</th></tr>" + "".join(rows) + "</table>" if rows else ""}
{"<h2>Блюда в отзывах</h2><table><tr><th>Блюдо</th><th>Хвалят</th><th>Жалобы</th></tr>" + "".join(dish_rows) + "</table>" if dish_rows else ""}
<h2>Отзывы (сначала жалобы)</h2><ul>{"".join(quotes) or "<li style='border-color:#e3d8c8'>Отзывов нет</li>"}</ul>
<p class=sub>Помощник: вопросов {act.get('questions', 0)}, вызовов официанта {act.get('waiter_calls', 0)}, просьб о счёте {act.get('bills', 0)}.
Имена, телефоны и почта гостей в отчёт не попадают.</p>
</body></html>"""


def telegram_text(rep, link=""):
    t = rep["tones"]
    n = rep["total"]
    d = datetime.date.fromisoformat(rep["day"]).strftime("%d.%m")
    lines = [f"Отзывы гостей за {d}"]
    if n:
        lines.append(f"Всего {n}: довольны {t['pos']}, недовольны {t['neg']}"
                     + (f", смешанных {t['mixed']}" if t["mixed"] else "")
                     + (f". Средняя оценка {rep['rating']}" if rep.get("rating") else "") + ".")
    lines.append("")
    lines.append(rep["summary"])
    bad = [x for x in rep["items"] if x["tone"] in ("neg", "mixed")][:3]
    if bad:
        lines.append("")
        lines.append("Жалобы:")
        lines += [f"• стол {x['table']}: {x['text'][:160]}" for x in bad]
    act = rep.get("activity") or {}
    if act.get("tables"):
        lines.append("")
        lines.append(f"С помощником говорили за {act['tables']} столами, вызовов официанта {act['waiter_calls']}.")
    if link:
        lines.append("")
        lines.append(f"Полный отчёт: {link}")
    return "\n".join(lines)[:4000]


def report_link(day):
    if not (PUBLIC_URL and REPORT_TOKEN):
        return ""
    return f"{PUBLIC_URL}/report?" + urllib.parse.urlencode({"key": REPORT_TOKEN, "day": day})


CHATS_FILE = os.path.join(FEEDBACK_DIR, "telegram_chats.json")


def tg_call(method, **params):
    body = urllib.parse.urlencode(params).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/{method}", data=body)
    with urllib.request.urlopen(req, timeout=int(params.get("timeout", 0)) + 20) as resp:
        return json.loads(resp.read().decode())


def tg_chats():
    """Кому слать: TELEGRAM_CHAT_ID из настроек плюс те, кто подписался, прислав боту ключ отчёта."""
    chats = [c.strip() for c in TELEGRAM_CHAT_ID.split(",") if c.strip()]
    try:
        with open(CHATS_FILE, encoding="utf-8") as f:
            chats += [str(c) for c in json.load(f) if str(c) not in chats]
    except (OSError, ValueError):
        pass
    return chats


def _save_chats(chats):
    os.makedirs(FEEDBACK_DIR, exist_ok=True)
    with open(CHATS_FILE, "w", encoding="utf-8") as f:
        json.dump(chats, f)


def send_telegram_sync(text):
    """Шлёт текст всем получателям. Возвращает число успешных отправок."""
    ok = 0
    for chat in tg_chats():
        ok += tg_call("sendMessage", chat_id=chat, text=text, disable_web_page_preview="true").get("ok") is True
    return ok


def tg_enabled():
    return bool(TELEGRAM_BOT_TOKEN)


def email_enabled():
    return bool(REPORT_EMAIL and SMTP_USER and SMTP_PASSWORD)


def email_subject(rep):
    d = datetime.date.fromisoformat(rep["day"]).strftime("%d.%m")
    t = rep["tones"]
    if not rep["total"]:
        return f"Отзывы гостей за {d}: отзывов не было"
    return f"Отзывы гостей за {d}: {rep['total']}, довольны {t['pos']}, недовольны {t['neg']}"


def send_email_sync(rep):
    """Письмо: короткая сводка текстом и полный отчёт (та же страница, что по ссылке). Возвращает число адресов."""
    from email.message import EmailMessage
    from email.utils import formataddr, make_msgid
    to = [a.strip() for a in REPORT_EMAIL.split(",") if a.strip()]
    link = report_link(rep["day"])
    msg = EmailMessage()
    msg["Subject"] = email_subject(rep)
    msg["From"] = formataddr((BRAND_NAME or "Помощник официанта", SMTP_USER))
    msg["To"] = ", ".join(to)
    msg["Message-ID"] = make_msgid()
    msg.set_content(telegram_text(rep, link))
    page = render_html(rep)
    if link:
        page = page.replace("<div class=sum>", f"<p><a href=\"{html.escape(link)}\">Открыть отчёт в браузере</a> "
                                               "(там же отчёт за неделю: допишите &amp;days=7)</p><div class=sum>", 1)
    msg.add_alternative(page, subtype="html")
    ctx = ssl.create_default_context()
    if SMTP_PORT == 465:
        smtp = smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=30, context=ctx)
    else:
        smtp = smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=30)
        smtp.starttls(context=ctx)
    with smtp:
        smtp.login(SMTP_USER, SMTP_PASSWORD)
        smtp.send_message(msg, to_addrs=to)
    return len(to)


LAST_ERROR = [""]


def explain_smtp_error(err):
    """Понятное объяснение ошибки почты (без пароля): показывается на /report?send=1 и в журнале сервера."""
    text = str(err).replace(SMTP_PASSWORD, "***") if SMTP_PASSWORD else str(err)
    if isinstance(err, smtplib.SMTPAuthenticationError):
        hint = ("почта не приняла логин или пароль. Нужен пароль приложения (Яндекс ID → Безопасность → "
                "Пароли приложений → Почта), а в настройках почты: Все настройки → Почтовые программы → "
                "разрешить доступ с помощью паролей приложений")
    elif isinstance(err, smtplib.SMTPRecipientsRefused):
        hint = "почта не приняла адрес получателя: проверьте REPORT_EMAIL"
    elif isinstance(err, smtplib.SMTPSenderRefused):
        hint = "почта не приняла отправителя: SMTP_USER должен быть полным адресом этого же ящика"
    elif isinstance(err, (TimeoutError, OSError)):
        hint = f"сервер не смог подключиться к {SMTP_HOST}:{SMTP_PORT}"
    else:
        hint = "ошибка почты"
    return f"{hint} ({type(err).__name__}: {text[:300]})"


def delivery_enabled():
    return email_enabled() or (tg_enabled() and bool(tg_chats()))


async def send_report(rep, log=print):
    """Отправляет отчёт всеми включёнными способами. True, если хоть один сработал."""
    ok = False
    if email_enabled():
        try:
            n = await asyncio.to_thread(send_email_sync, rep)
            log(f"Отчёт по отзывам за {rep['day']} отправлен на почту ({n} адр.)")
            ok = True
        except Exception as err:
            # пароль в лог не пишем
            LAST_ERROR[0] = explain_smtp_error(err)
            log("Не удалось отправить отчёт на почту:", LAST_ERROR[0])
    if tg_enabled() and tg_chats():
        try:
            n = await asyncio.to_thread(send_telegram_sync, telegram_text(rep, report_link(rep["day"])))
            log(f"Отчёт по отзывам за {rep['day']} отправлен в Telegram ({n} получ.)")
            ok = ok or n > 0
        except Exception as err:
            # ключ бота в лог не пишем: он есть в адресе запроса
            log("Не удалось отправить отчёт в Telegram:", str(err).replace(TELEGRAM_BOT_TOKEN, "***"))
    return ok


async def telegram_loop(get_dish_names, get_llm, log=print):
    """Слушает бота. Собственник подписывается, прислав боту ключ отчёта (REPORT_TOKEN): так чужой человек,
    нашедший бота, отчёты не получит. Команды: «отчёт» (вчерашний сейчас), «стоп» (отписаться)."""
    offset = 0
    while tg_enabled():
        try:
            data = await asyncio.to_thread(tg_call, "getUpdates", offset=offset, timeout=50)
            for upd in data.get("result", []):
                offset = upd["update_id"] + 1
                msg = upd.get("message") or {}
                chat = str((msg.get("chat") or {}).get("id", ""))
                text = (msg.get("text") or "").strip()
                if not chat or not text:
                    continue
                chats = tg_chats()
                low = text.lower()
                answer = ""
                if REPORT_TOKEN and REPORT_TOKEN in text:
                    if chat not in chats:
                        _save_chats([c for c in chats if c not in TELEGRAM_CHAT_ID.split(",")] + [chat])
                        log(f"Telegram: подписан новый получатель отчёта ({chat})")
                    answer = (f"Готово! Каждое утро в {REPORT_HOUR}:00 сюда будет приходить отчёт по отзывам гостей "
                              "за прошедший день. Напишите «отчёт», чтобы получить вчерашний сейчас, «стоп» — отписаться.")
                elif chat not in chats:
                    answer = "Это бот отчётов ресторана. Чтобы подписаться, пришлите ключ отчёта (его даст администратор)."
                elif low.startswith(("/stop", "стоп")):
                    _save_chats([c for c in chats if c != chat and c not in TELEGRAM_CHAT_ID.split(",")])
                    answer = "Отписала. Чтобы снова получать отчёты, пришлите ключ ещё раз."
                elif "отч" in low or low.startswith("/report"):
                    day = shift_day(work_day(), -1)
                    rep = load_report(day) or await build_report(day, get_dish_names(), get_llm(), log=log)
                    answer = telegram_text(rep, report_link(day))
                else:
                    answer = "Напишите «отчёт», чтобы получить отчёт за вчера, или «стоп», чтобы отписаться."
                await asyncio.to_thread(tg_call, "sendMessage", chat_id=chat, text=answer,
                                        disable_web_page_preview="true")
        except Exception as err:
            log("Telegram-бот:", str(err).replace(TELEGRAM_BOT_TOKEN, "***"))
            await asyncio.sleep(60)


async def daily_loop(get_dish_names, get_llm, log=print):
    """Каждое утро в REPORT_HOUR собирает отчёт за вчерашний рабочий день и шлёт его на почту (и в Telegram,
    если он настроен). Если сервер был выключен или почта не ответила, повторяет каждые 5 минут в тот же день."""
    while True:
        try:
            now = venue_now()
            day = shift_day(work_day(now), -1)
            mark = os.path.join(REPORT_DIR, day + ".sent")
            if now.hour >= REPORT_HOUR and not os.path.exists(mark):
                rep = await build_report(day, get_dish_names(), get_llm(), log=log)
                if rep["total"] or rep["activity"]["tables"]:
                    sent = await send_report(rep, log=log)
                else:
                    sent = True       # выходной: ни отзывов, ни гостей, слать нечего
                if sent or not delivery_enabled():
                    os.makedirs(REPORT_DIR, exist_ok=True)
                    open(mark, "w").close()
                cleanup()
        except Exception as err:
            log("Ошибка ежедневного отчёта по отзывам:", err)
        await asyncio.sleep(300)


def check_key(path, headers, *other_tokens):
    q = urllib.parse.parse_qs(urllib.parse.urlparse(path).query)
    key = (q.get("key") or [""])[0] or headers.get("X-Logs-Key", "") or \
        headers.get("Authorization", "").removeprefix("Bearer ").strip()
    return any(tok and hmac.compare_digest(key.encode(), tok.encode()) for tok in (REPORT_TOKEN,) + other_tokens)


async def report_response(path, headers, dish_names=(), llm=None, logs_token="", log=print):
    """GET /report?key=КЛЮЧ[&day=ГГГГ-ММ-ДД | &days=7][&format=json][&refresh=1].
    Без day: вчерашний рабочий день. Сегодняшний день собирается на лету (предварительный)."""
    if not check_key(path, headers, logs_token):
        return 403, "text/plain; charset=utf-8", b"forbidden"
    q = urllib.parse.parse_qs(urllib.parse.urlparse(path).query)
    today = work_day()
    try:
        days = max(1, min(int((q.get("days") or ["1"])[0]), 92))
    except ValueError:
        days = 1
    day = (q.get("day") or [""])[0]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day or ""):
        day = shift_day(today, -1) if days == 1 else today
    refresh = (q.get("refresh") or [""])[0] == "1"
    reps = []
    for i in range(days - 1, -1, -1):
        d = shift_day(day, -i)
        rep = None if (refresh or d >= today) else load_report(d)
        if rep is None:
            # сегодняшний и пересобранный вручную разбираем без модели: быстро и бесплатно
            rep = await build_report(d, dish_names, llm if refresh else None, log=log, save=d < today)
        reps.append(rep)
    if days == 1:
        rep = reps[0]
        title = "Отзывы гостей" + (" (день ещё идёт)" if day >= today else "")
    else:
        rep = merge_reports(reps)
        title = f"Отзывы гостей за {days} дн."
    if (q.get("send") or [""])[0] == "1" and days == 1:
        # проверка доставки: /report?key=...&send=1 отправляет этот отчёт сейчас
        if not delivery_enabled():
            return 200, "text/plain; charset=utf-8", "Отправка не настроена: нужны REPORT_EMAIL, SMTP_USER, SMTP_PASSWORD".encode()
        LAST_ERROR[0] = ""
        ok = await send_report(rep, log=log)
        text = f"Отправлено на {REPORT_EMAIL}" if ok else "Не отправилось: " + (LAST_ERROR[0] or "подробности в журнале сервера")
        return 200, "text/plain; charset=utf-8", text.encode()
    if (q.get("format") or [""])[0] == "json":
        return 200, "application/json; charset=utf-8", json.dumps(rep, ensure_ascii=False).encode()
    return 200, "text/html; charset=utf-8", render_html(rep, title).encode()

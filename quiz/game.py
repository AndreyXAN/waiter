"""
Игра-тренажёр: вопросы по карточкам меню и разбор ответов официанта.

Факты — только из карточек меню ИИ-официанта (тот же файл, что у Кати: включённое меню ресторана в кабинете,
иначе server/menu.xlsx). Вопрос и «карточка» (выписка фактов для этого вопроса) строятся здесь, программой.
Модель (llm.py: GigaChat / YandexGPT) лишь сравнивает ответ с карточкой и пишет разбор; числа в её тексте
сверяются с карточкой, придуманное заменяется образцом, собранным программой. Модели не ответили — разбор
делает программа по ключевым словам карточки (проще, но без выдумок).

Настройки:
    QUIZ_MODELS        по умолчанию «giga:GigaChat-3-Ultra,yandex:yandexgpt-5.1» (как у кабинета шефа: тест 03.11.2026)
    YC_API_KEY, YC_FOLDER_ID, GIGACHAT_AUTH_KEY, GIGACHAT_SCOPE   ключи моделей (из /etc/waiter/env)
    WAITER_SERVER_DIR  папка сервера Кати (llm.py, menu_logic.py), по умолчанию ../server
    CABINET_DB         база кабинета ресторанов (какое меню включено), по умолчанию /var/lib/waiter/cabinet/cabinet.db
    QUIZ_RESTAURANT_ID ресторан кабинета; по умолчанию первый (как «старый» ресторан у Кати)
    MENU_FILE          запасное меню, если в кабинете меню не включено; по умолчанию WAITER_SERVER_DIR/menu.xlsx
"""
import json
import os
import random
import re
import sqlite3
import sys
import threading

QUESTIONS = 10
TIMEOUT = 60
KINDS = {"composition": "Состав", "weight": "Вес", "price": "Цена", "allergens": "Аллергены",
         "cooking": "Приготовление", "story": "История", "pairing": "Что предложить", "allergy": "Гость с аллергией"}
# баллы за ответ: точность фактов, полнота, умение предложить и продать, вежливость — всего 10
CRITERIA = (("accuracy", "точность", 4), ("completeness", "полнота", 3), ("selling", "продажа", 2),
            ("politeness", "вежливость", 1))
NOT_FOOD = {"вино", "соусы"}           # вместе с напитками: о составе и аллергии спрашиваем только про еду
ACC = {"рыба": "рыбу", "соя": "сою", "горчица": "горчицу", "ракообразные": "ракообразных", "моллюски": "моллюсков"}
GEN = {"молоко": "молока", "глютен": "глютена", "сульфиты": "сульфитов", "рыба": "рыбы", "яйца": "яиц",
       "ракообразные": "ракообразных", "соя": "сои", "орехи": "орехов", "кунжут": "кунжута", "моллюски": "моллюсков",
       "горчица": "горчицы", "арахис": "арахиса"}

GRADE_SYSTEM = (
    "Ты — опытный наставник официантов ресторана. Официант тренируется: гость (ты) задаёт вопрос по меню, "
    "официант отвечает голосом. Ответ распознан автоматически: не придирайся к опечаткам и созвучным словам.\n"
    "Сравни ответ официанта с КАРТОЧКОЙ МЕНЮ. Все факты (состав, вес, цена, аллергены, приготовление, история, вино, "
    "названия блюд) — ТОЛЬКО из карточки. Ничего не придумывай и не добавляй фактов, которых в карточке нет. "
    "Если официант назвал то, чего нет в карточке, или неверную цифру — это ошибка.\n"
    "Оцени:\n"
    "- точность 0–4: нет ли неверных фактов (4 — всё названное верно; 0 — ответа по сути нет или всё неверно);\n"
    "- полнота 0–3: названо ли главное из карточки;\n"
    "- продажа 0–2: предложил ли что-то к блюду, сумел ли заинтересовать гостя;\n"
    "- вежливость 0–1: говорил ли с гостем вежливо и профессионально.\n"
    "Ответь только JSON без пояснений:\n"
    '{"верно": "...", "упущено": "...", "совет": "...", "пример": "...", '
    '"точность": 0, "полнота": 0, "продажа": 0, "вежливость": 0}\n'
    "- «верно»: что сказано правильно, кратко (пусто, если ничего);\n"
    "- «упущено»: что пропущено или перепутано — с правильными данными из карточки;\n"
    "- «совет»: как ответить профессиональнее, 1–2 предложения;\n"
    "- «пример»: образцовый ответ гостю от лица официанта, 2–4 предложения, только по фактам карточки.")


# ---------------------------------------------------------------- меню

def server_dir(env=None):
    env = os.environ if env is None else env
    folder = env.get("WAITER_SERVER_DIR") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server")
    if folder not in sys.path:
        sys.path.insert(0, folder)
    return folder


def menu_path(env=None):
    """Файл меню: включённое в кабинете меню ресторана, иначе запасное (MENU_FILE)."""
    env = os.environ if env is None else env
    folder = server_dir(env)
    db = env.get("CABINET_DB") or "/var/lib/waiter/cabinet/cabinet.db"
    rid = env.get("QUIZ_RESTAURANT_ID") or ""
    if os.path.exists(db):
        try:
            con = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=2)
            try:
                if not rid.isdigit():
                    rid = str(con.execute("SELECT MIN(id) FROM restaurants").fetchone()[0] or "")
                row = con.execute("SELECT file FROM menus WHERE restaurant_id = ? AND active = 1 AND ok = 1",
                                  (rid,)).fetchone() if rid else None
            finally:
                con.close()
            if row:
                path = os.path.join(os.path.dirname(db), "restaurants", rid, row[0])
                if os.path.exists(path):
                    return path
        except sqlite3.Error:
            pass
    return env.get("MENU_FILE") or os.path.join(folder, "menu.xlsx")


def load_dishes(path=None, env=None):
    server_dir(env)
    from menu_logic import Assistant, load_menu
    dishes = [d for d in load_menu(path or menu_path(env)) if d.available and d.name]
    helper = Assistant(dishes)
    for d in dishes:
        d.food = not helper.is_drink(d) and d.category.strip().lower() not in NOT_FOOD
    return dishes


# ---------------------------------------------------------------- вопросы

def rub(n):
    from menu_logic import rub as words
    return words(n)


def dish_card(d):
    lines = ["Блюдо: «%s» (раздел «%s»)%s" % (d.name, d.category, ", хит продаж" if d.hit else "")]
    if d.composition:
        lines.append("Состав: " + d.composition)
    if d.volume:
        lines.append("Вес / объём: " + d.volume)
    if d.price:
        lines.append("Цена: %s%s%s" % (rub(d.price), " за " + d.price_per if d.price_per else "",
                                        ". " + d.price_note if d.price_note else ""))
    if not d.allergens_known:
        lines.append("Аллергены: состав уточнять у кухни" + (" (известно: %s)" % ", ".join(d.allergens) if d.allergens else ""))
    else:
        lines.append("Аллергены: " + (", ".join(d.allergens) if d.allergens else "не указаны"))
    if d.cooking:
        lines.append("Приготовление: " + d.cooking)
    if d.story:
        lines.append("История: " + d.story)
    if d.wine:
        lines.append("Вино к блюду: «%s»%s" % (d.wine, " — " + d.wine_why if d.wine_why else ""))
    return "\n".join(lines)


def first_names(names, n=3):
    names = ["«%s»" % x for x in names[:n]]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " и " + names[-1] if names else ""


def offers(d, dishes, rnd):
    """Что можно предложить к блюду — только блюда меню: вино из карточки, хиты и десерты, напитки."""
    others = [x for x in dishes if x.category != d.category and x.name != d.wine]
    rnd.shuffle(others)
    others.sort(key=lambda x: not x.hit)
    return ([d.wine] if d.wine else []) + [x.name for x in others[:24]]


def make_question(kind, d, dishes, rnd, allergen=""):
    """{"kind", "dish", "text", "card", "keys", "example"}: text — вопрос вслух, card — факты для разбора,
    keys — что должно прозвучать (для разбора без ИИ), example — образцовый ответ программы."""
    n = d.name
    card = dish_card(d)
    keys, example = [], ""
    if kind == "composition":
        text = "Гость спрашивает: из чего готовят «%s»?" % n
        keys = [x.strip() for x in re.split(r"[,;]", d.composition) if x.strip()][:6]
        example = "«%s» — это %s.%s Очень рекомендую!" % (n, d.composition.rstrip("."),
                                                          " Порция — %s." % d.volume if d.volume else "")
    elif kind == "weight":
        text = "Какая порция у «%s»: какой вес или объём?" % n
        keys = [d.volume]
        example = "Порция «%s» — %s, стоит %s." % (n, d.volume, rub(d.price)) if d.price else "Порция «%s» — %s." % (n, d.volume)
    elif kind == "price":
        text = "Сколько стоит «%s»?" % n
        keys = [str(d.price)]
        example = "«%s» стоит %s%s.%s%s" % (n, rub(d.price), " за " + d.price_per if d.price_per else "",
                                            " " + d.price_note if d.price_note else "",
                                            " Порция — %s." % d.volume if d.volume and not d.price_per else "")
    elif kind == "allergens":
        text = "Какие аллергены есть в «%s»?" % n
        keys = list(d.allergens) or ["нет"]
        example = ("В «%s» есть %s. Если у вас аллергия, подскажу блюдо без этих продуктов." % (n, ", ".join(d.allergens))
                   if d.allergens else "В «%s» аллергены по нашей карточке не указаны. При аллергии я уточню у кухни." % n)
    elif kind == "cooking":
        text = "Как готовят «%s»? Расскажите гостю." % n
        keys = words(d.cooking)[:5]
        example = d.cooking
    elif kind == "story":
        text = "Расскажите гостю историю блюда «%s»." % n
        keys = words(d.story)[:5]
        example = d.story
    elif kind == "pairing":
        text = "Гость заказал «%s». Что вы предложите к этому блюду?" % n
        menu = offers(d, dishes, rnd)
        card += "\nМожно предложить из меню: " + ", ".join("«%s»" % x for x in menu)
        keys = menu
        example = ("К «%s» рекомендую вино «%s»%s." % (n, d.wine, " — " + d.wine_why[0].lower() + d.wine_why[1:]
                                                         if d.wine_why else "")
                   if d.wine else "К «%s» могу предложить %s." % (n, first_names(menu[:2], 2)))
    elif kind == "allergy":
        cat = [x for x in dishes if x.category == d.category and x.food]
        safe = [x.name for x in cat if x.allergens_known and allergen not in x.allergens]
        bad = [x.name for x in cat if allergen in x.allergens]
        unknown = [x.name for x in cat if not x.allergens_known and allergen not in x.allergens]
        text = "У гостя аллергия на %s. Что вы посоветуете ему из раздела «%s»?" % (ACC.get(allergen, allergen), d.category)
        card = ("Гость с аллергией на %s. Раздел меню «%s».\nБез %s: %s\nСодержат %s: %s%s" % (
            ACC.get(allergen, allergen), d.category, GEN.get(allergen, allergen),
            "; ".join("«%s» (%s)" % (x.name, x.composition) for x in cat if x.name in safe),
            allergen, ", ".join("«%s»" % x for x in bad),
            "\nСостав не уточнён, советовать нельзя: " + ", ".join("«%s»" % x for x in unknown) if unknown else ""))
        keys = safe
        example = "Без %s в разделе «%s» могу предложить %s. А вот %s содержат %s — их не советую." % (
            GEN.get(allergen, allergen), d.category, first_names(safe), first_names(bad, 2), allergen)
    else:
        raise ValueError(kind)
    return {"kind": kind, "dish": n, "text": text, "card": card, "keys": [k for k in keys if k], "example": example}


def words(text):
    """Значимые слова текста (для разбора без ИИ)."""
    return [w for w in re.findall(r"[а-яёa-z0-9]+", (text or "").lower()) if len(w) > 5]


def able(kind, d):
    if kind == "composition":
        return d.food and bool(d.composition)
    if kind == "allergens":
        return d.food and d.allergens_known
    if kind == "pairing":
        return d.food
    if kind == "weight":
        return bool(d.volume)
    if kind == "price":
        return d.price > 0
    if kind == "cooking":
        return bool(d.cooking)
    if kind == "story":
        return d.food and bool(d.story)
    return False


def allergy_choices(dishes):
    """[(блюдо раздела, аллерген)]: раздел еды, где есть блюда и с этим аллергеном, и точно без него."""
    out = []
    cats = {}
    for d in dishes:
        if d.food:
            cats.setdefault(d.category, []).append(d)
    for cat in cats.values():
        for a in sorted({a for d in cat for a in d.allergens}):
            if any(a in d.allergens for d in cat) and any(d.allergens_known and a not in d.allergens for d in cat):
                out.append((cat[0], a))
    return out


def pick_questions(dishes, n=QUESTIONS, rnd=None):
    """n вопросов: каждый вид хотя бы раз (если по меню можно), блюда не повторяются."""
    rnd = rnd or random.Random()
    allergy = allergy_choices(dishes)
    kinds = [k for k in KINDS if k == "allergy" and allergy or k != "allergy" and any(able(k, d) for d in dishes)]
    plan = list(kinds)
    extra = [k for k in ("composition", "pairing", "allergens", "price", "story", "weight") if k in kinds]
    while len(plan) < n and extra:
        plan.append(rnd.choice(extra))
    rnd.shuffle(plan)
    used, out = set(), []
    for kind in plan[:n]:
        if kind == "allergy":
            free = [c for c in allergy if c[0].category not in used]
            if not free:
                continue
            d, a = rnd.choice(free)
            used.add(d.category)
            out.append(make_question(kind, d, dishes, rnd, a))
            continue
        pool = [d for d in dishes if able(kind, d) and d.name not in used]
        if not pool:
            continue
        d = rnd.choice(pool)
        used.add(d.name)
        out.append(make_question(kind, d, dishes, rnd))
    return out


# ---------------------------------------------------------------- разбор

def load_models(env=None):
    """[(название, клиент, модель)] из окружения; пустой список, если ключей нет."""
    env = os.environ if env is None else env
    server_dir(env)
    try:
        from llm import YandexLLM, GigaChatLLM
    except ImportError:
        return []
    yc = gc = None
    out = []
    for part in (env.get("QUIZ_MODELS") or "giga:GigaChat-3-Ultra,yandex:yandexgpt-5.1").split(","):
        who, _, model = part.strip().partition(":")
        if who == "yandex" and env.get("YC_API_KEY") and env.get("YC_FOLDER_ID"):
            yc = yc or YandexLLM(env["YC_API_KEY"], env["YC_FOLDER_ID"])
            out.append(("YandexGPT " + model, yc, model))
        elif who == "giga" and env.get("GIGACHAT_AUTH_KEY"):
            gc = gc or GigaChatLLM(env["GIGACHAT_AUTH_KEY"], env.get("GIGACHAT_SCOPE") or "GIGACHAT_API_PERS")
            out.append((model, gc, model))
    return out


def json_of(text):
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    m = re.search(r"\{.*\}", text, re.S)
    try:
        res = json.loads(m.group(0)) if m else None
    except ValueError:
        return None
    return res if isinstance(res, dict) else None


def norm(s):
    return " ".join(re.findall(r"[а-яa-z0-9]+", (s or "").lower().replace("ё", "е")))


def mentioned(key, heard):
    """Прозвучал ли пункт карточки в ответе: все значимые слова пункта (по основе) или его числа."""
    h = norm(heard)
    nums = re.findall(r"\d+", key)
    if nums:
        return all(re.search(r"\b%s\b" % x, h) for x in nums)
    ws = [w for w in norm(key).split() if len(w) > 2] or norm(key).split()
    return bool(ws) and all(w[:max(4, len(w) - 2)] in h for w in ws)


def numbers_ok(text, *sources):
    """Все числа больше 10 в тексте модели есть в карточке (или в ответе официанта)."""
    have = set(re.findall(r"\d+", " ".join(sources)))
    return all(int(x) <= 10 or x in have for x in re.findall(r"\d+", (text or "").replace(" ", "")))


POLITE = re.compile(r"пожалуйста|рекоменду|совету|могу предложить|предлага|с удовольствием|прекрасн|обязательно попробуйте|подскаж")
SELL = re.compile(r"рекоменду|совету|предлож|попробуйте|к нему|к этому|дополн|отлично подойд|хорошо подойд|возьм")


def plain_review(q, heard):
    """Разбор без модели: по ключевым словам карточки. Факты — только из карточки."""
    keys = q["keys"]
    if q["kind"] in ("pairing", "allergy"):
        hit = [k for k in keys if mentioned(k, heard)]
        frac = 1.0 if hit else 0.0
        missed = [] if hit else keys[:3]
    else:
        hit = [k for k in keys if mentioned(k, heard)]
        missed = [k for k in keys if k not in hit]
        frac = len(hit) / len(keys) if keys else 0.0
    h = norm(heard)
    sc = {"accuracy": round(4 * min(1.0, frac * 1.5)) if heard else 0, "completeness": round(3 * frac),
          "selling": (2 if SELL.search(h) else 0) if heard else 0, "politeness": 1 if POLITE.search(h) else 0}
    return dict(sc, good=("Назвали: " + ", ".join(hit[:6]) + ".") if hit else "",
                missed=("Не прозвучало: " + ", ".join(missed[:6]) + ".") if missed else "",
                advice="Отвечайте гостю полным предложением, называйте факты из карточки и сразу предлагайте, "
                       "что взять к блюду.",
                example=q["example"], model="")


class Grader:
    def __init__(self, models, log=print):
        self.models = models               # [(название, клиент, модель)]
        self.log = log
        self.lock = threading.Lock()       # бесплатный GigaChat принимает один запрос за раз

    def grade(self, q, heard):
        """Разбор одного ответа: {"accuracy", "completeness", "selling", "politeness", "good", "missed",
        "advice", "example", "model"}."""
        heard = (heard or "").strip()
        if not heard:
            r = plain_review(q, "")
            r.update(missed="Ответа не было. По карточке: " + "; ".join(q["keys"][:6]) + "." if q["keys"] else "Ответа не было.",
                     advice="Если не помните точно, не молчите: скажите гостю, что уточните у кухни, и вернитесь с ответом.")
            return r
        user = "ВОПРОС ГОСТЯ: %s\n\nКАРТОЧКА МЕНЮ:\n%s\n\nОТВЕТ ОФИЦИАНТА: «%s»" % (q["text"], q["card"], heard)

        def check(out):
            res = json_of(out)
            if res is None:
                return None
            sc = {}
            for key, ru, top in CRITERIA:
                try:
                    sc[key] = max(0, min(top, int(round(float(res.get(ru))))))
                except (TypeError, ValueError):
                    return None
            fields = {k: str(res.get(ru) or "").strip()[:1200] for k, ru in
                      (("good", "верно"), ("missed", "упущено"), ("advice", "совет"), ("example", "пример"))}
            src = (q["card"], q["text"], heard)
            if not fields["example"] or not numbers_ok(fields["example"], *src):
                fields["example"] = q["example"]          # придуманные цифры не показываем
            for k in ("good", "missed", "advice"):
                if not numbers_ok(fields[k], *src):
                    fields[k] = plain_review(q, heard)[k]
            return dict(sc, **fields)

        for title, llm, model in self.models:
            try:
                with self.lock:
                    out = llm._call_sync(GRADE_SYSTEM, user, 900, 0.2, model=model, timeout=TIMEOUT)
            except Exception as e:
                self.log("ИИ %s не ответил: %s" % (title, str(e)[:200]))
                continue
            res = check(out)
            if res is not None:
                res["model"] = title
                return res
            self.log("ИИ %s ответил непонятно: %r" % (title, (out or "")[:200]))
        return plain_review(q, heard)


def score_of(r):
    return sum(int(r.get(k) or 0) for k, _, _ in CRITERIA)

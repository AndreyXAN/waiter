"""
ИИ кабинета шефа — «переводчик», а не источник цифр. Две задачи:
  1. understand(): вопрос шефа («что по рыбе?», «сколько сёмги») -> запрос программе: виды, товары, фильтр.
     Названия товаров модель обязана брать из списка; всё, чего в списке нет, отбрасывается.
     Цифры остатков в ответ кладёт программа из iiko, модель их не видит и не пишет.
  2. classify(): разложить товары склада по видам (рыба, мясо, птица…). Делается один раз для нового товара,
     хранится в базе кабинета; шеф может поправить вид вручную.

Модели — те же, что у Кати (llm.py из папки сервера Кати): по очереди, первая ответившая побеждает.
По тесту 03.11.2026 (18 вопросов шефа, 305 товаров кухни): GigaChat 3 Ultra 18/18, YandexGPT 5.1 Pro 16/18.

Настройки:
    CHEF_MODELS   по умолчанию «giga:GigaChat-3-Ultra,yandex:yandexgpt-5.1»
    YC_API_KEY, YC_FOLDER_ID            YandexGPT (Yandex AI Studio)
    GIGACHAT_AUTH_KEY, GIGACHAT_SCOPE   GigaChat
    WAITER_SERVER_DIR                   папка сервера Кати (llm.py), по умолчанию ../server
"""
import json
import os
import re
import sys
import threading

from stock import norm

KINDS = ["рыба", "морепродукты", "мясо", "птица", "колбасы и копчёности", "сыры", "молочное и яйца",
         "овощи и зелень", "фрукты и ягоды", "грибы", "крупы, мука, макароны", "масла и жиры",
         "соусы и консервы", "специи и приправы", "кондитерское и сладкое", "хлеб и выпечка",
         "азиатские продукты", "заморозка и полуфабрикаты", "напитки", "прочее"]
FILTERS = ("все", "мало", "минус")
TIMEOUT = 20
BATCH = 60                     # товаров в одном запросе разметки

CLASSIFY_SYSTEM = ("Ты помогаешь шеф-повару ресторана разложить товары склада кухни по видам продуктов.\n"
                   "Виды: " + "; ".join(KINDS) + ".\n"
                   "Для каждого товара из списка напиши строку «номер: вид». Вид — строго одно слово/фраза из списка видов. "
                   "Сырую рыбу (лосось, судак, дорадо, тунец, угорь, кижуч) — «рыба», даже замороженную. "
                   "Креветки, кальмар, краб, икра, мидии — «морепродукты». Курица, индейка, утка — «птица». "
                   "Говядина, свинина, баранина, фарш, рёбра — «мясо». Никаких пояснений, только строки.")

QUERY_SYSTEM = ("Ты помощник шеф-повара. Шеф голосом спрашивает об остатках на складе кухни. "
                "Твоя задача — превратить вопрос в запрос для программы. Цифры ты НЕ называешь: их возьмёт программа.\n"
                "Виды продуктов: " + "; ".join(KINDS) + ".\n"
                "Ответь только JSON без пояснений:\n"
                '{"виды": [...], "товары": [...], "фильтр": "все"|"мало"|"минус", "не_найдено": [...], "непонятно": false}\n'
                "- «товары»: точные названия из СПИСКА ТОВАРОВ (копируй символ в символ), если шеф спрашивает о конкретных продуктах. "
                "Учитывай синонимы: сёмга = лосось, картошка = картофель, курица = куриное.\n"
                "- «виды»: если шеф спрашивает о группе («что по рыбе», «остатки мяса»).\n"
                "- «не_найдено»: продукты, о которых спросили, но их нет в списке. Не подставляй похожее.\n"
                "- «фильтр»: «мало» — если спрашивают, чего мало/что заканчивается/что заказать; «минус» — что в минусе; иначе «все».\n"
                "- «непонятно»: true, если вопрос не про остатки склада.")


def load_models(env=None):
    """[(название, клиент, модель)] из окружения; пустой список, если ключей нет."""
    env = os.environ if env is None else env
    folder = env.get("WAITER_SERVER_DIR") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server")
    if folder not in sys.path:
        sys.path.insert(0, folder)
    try:
        from llm import YandexLLM, GigaChatLLM
    except ImportError:
        return []
    yc = gc = None
    out = []
    for part in (env.get("CHEF_MODELS") or "giga:GigaChat-3-Ultra,yandex:yandexgpt-5.1").split(","):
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


def strings(v):
    return [str(x).strip() for x in v if str(x).strip()] if isinstance(v, list) else []


def stem(word):
    """Грубая основа слова для поиска без ИИ: «сёмги» -> «семг», «креветки» -> «кревет»."""
    w = norm(word)
    return w[:max(4, len(w) - 2)] if len(w) > 4 else w


SYNONYMS = {"семг": "лосос", "картош": "картоф", "куриц": "кур", "куроч": "кур"}
STOP = {"сколько", "осталось", "остатки", "остаток", "есть", "ещё", "еще", "какие", "какой", "какая", "нас",
        "что", "там", "слушай", "складе", "кухне", "осталась", "остался", "остались", "много", "мало"}


class Brain:
    def __init__(self, models, log=print):
        self.models = models               # [(название, клиент, модель)]
        self.log = log
        self.lock = threading.Lock()       # бесплатный GigaChat принимает один запрос за раз

    def complete(self, system, user, max_tokens, check):
        """Ответ первой модели, прошедший check(); (результат, название модели) или (None, "")."""
        for title, llm, model in self.models:
            try:
                with self.lock:
                    out = llm._call_sync(system, user, max_tokens, 0.0, model=model, timeout=TIMEOUT)
            except Exception as e:
                self.log("ИИ %s не ответил: %s" % (title, str(e)[:200]))
                continue
            res = check(out)
            if res is not None:
                return res, title
            self.log("ИИ %s ответил непонятно: %r" % (title, (out or "")[:200]))
        return None, ""

    # ---------------------------------------------------------------- вопрос шефа
    def understand(self, question, names):
        """Запрос программе: {"kinds", "names", "filter", "missing", "unclear", "model"}."""
        by_norm = {norm(n): n for n in names}

        def check(out):
            res = json_of(out)
            if res is None:
                return None
            found, missing = [], strings(res.get("не_найдено"))
            for t in strings(res.get("товары")):
                n = by_norm.get(norm(t))
                if n:
                    found.append(n)
                elif t not in missing:          # модель придумала название: не подставляем похожее
                    missing.append(t)
            flt = str(res.get("фильтр") or "все").strip().lower()
            return {"kinds": [k for k in strings(res.get("виды")) if k in KINDS], "names": list(dict.fromkeys(found)),
                    "filter": flt if flt in FILTERS else "все", "missing": missing,
                    "unclear": res.get("непонятно") is True}

        user = "СПИСОК ТОВАРОВ:\n" + "\n".join(names) + "\n\nВОПРОС ШЕФА: " + question
        res, model = self.complete(QUERY_SYSTEM, user, 400, check)
        if res is None:
            res, model = self.guess(question, names), ""
        res["model"] = model
        return res

    def guess(self, question, names):
        """Без ИИ (модели не ответили): ищем слова вопроса в названиях товаров."""
        q = norm(question)
        flt = "минус" if "минус" in q else "мало" if re.search(r"\bмало\b|заканчива|кончает|закончи|заказать", q) else "все"
        kinds = [k for k in KINDS if any(len(w) > 3 and stem(w) in q for w in k.replace(",", " ").split())]
        found = []
        for w in re.findall(r"[а-яa-z]+", q):
            if w in STOP or len(w) < 3:
                continue
            s = next((v for k, v in SYNONYMS.items() if w.startswith(k)), stem(w))
            found += [n for n in names if s in norm(n)]
        return {"kinds": kinds, "names": list(dict.fromkeys(found))[:30], "filter": flt, "missing": [],
                "unclear": not (kinds or found or flt != "все")}

    # ---------------------------------------------------------------- разметка
    def classify(self, names):
        """{название: вид} для тех товаров, что модель разложила; остальные остаются без вида."""
        out = {}
        for i in range(0, len(names), BATCH):
            part = names[i:i + BATCH]

            def check(text, part=part):
                got = {}
                for line in re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).splitlines():
                    m = re.match(r"\s*(\d+)[.:)]\s*(?:[^:]*:\s*)?(.+?)\s*$", line)
                    if m and 0 < int(m.group(1)) <= len(part):
                        kind = KIND_BY_NORM.get(norm(m.group(2).strip().strip("«».")))
                        if kind:
                            got[part[int(m.group(1)) - 1]] = kind
                return got or None

            user = "\n".join("%d. %s" % (j + 1, n) for j, n in enumerate(part))
            res, _ = self.complete(CLASSIFY_SYSTEM, user, 1500, check)
            out.update(res or {})
        return out


# модели пишут «молочные и яйца», «сыр», «колбаса и копчёности»: приводим к своим видам
KIND_BY_NORM = {norm(k): k for k in KINDS}
KIND_BY_NORM.update({"сыр": "сыры", "молочные и яйца": "молочное и яйца", "молочное": "молочное и яйца",
                     "колбаса и копчености": "колбасы и копчёности", "овощи": "овощи и зелень",
                     "фрукты": "фрукты и ягоды", "морепродукт": "морепродукты", "специи": "специи и приправы",
                     "соусы": "соусы и консервы", "крупы": "крупы, мука, макароны"})


def answer(question, query, items, kinds):
    """Ответ шефу: группы по видам с остатками из iiko. items — товары склада, kinds — {id: вид}."""
    by_name = {i["name"]: i for i in items}
    picked = [by_name[n] for n in query["names"] if n in by_name]
    if query["kinds"]:
        picked += [i for i in items if kinds.get(i["id"]) in query["kinds"] and i not in picked]
    if not picked and not query["names"] and not query["kinds"] and query["filter"] != "все":
        picked = list(items)                      # «что в минусе?», «что заканчивается?» — по всему складу
    minus = 0
    if query["filter"] == "минус":
        picked = [i for i in picked if i["state"] in ("minus", "zero")]
    elif query["filter"] == "мало":
        # «заканчивается» — хватит меньше чем на 3 дня или уже нет; минус в учёте — отдельный вопрос:
        # сколько на полке на самом деле, iiko не знает
        minus = sum(1 for i in picked if i["state"] == "minus")
        picked = [i for i in picked if i["state"] in ("low", "zero")]
    groups = {}
    for i in picked:
        groups.setdefault(kinds.get(i["id"]) or "без вида", []).append(i)
    order = {k: n for n, k in enumerate(KINDS + ["без вида"])}
    out = [{"kind": k, "items": sorted(v, key=lambda i: norm(i["name"]))}
           for k, v in sorted(groups.items(), key=lambda kv: order.get(kv[0], 99))]
    if query["unclear"] and not picked:
        note = "Я отвечаю только про остатки склада кухни. Спросите, например: «что по рыбе?» или «сколько осталось сливок?»"
    elif not picked:
        note = "Ничего не нашлось." if not query["missing"] else ""
    else:
        note = ""
    if minus:
        note = (note + " " if note else "") + "Ещё %d в минусе по учёту iiko — спросите «что в минусе?»." % minus
    return {"question": question, "groups": out, "missing": query["missing"], "filter": query["filter"],
            "note": note, "count": len(picked), "model": query.get("model", "")}

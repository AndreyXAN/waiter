"""
Катя на нейросети (решение Андрея 26.11.2026: «пусть максимально отвечает нейросеть, а сервер только подставляет данные
из меню»). Разговор ведёт модель: видит всю историю разговора за столом и меню по названиям; составы, цены и подробности
берёт у сервера («look»). Сервер только:
  • даёт данные меню (факты — только из карточек);
  • держит жёсткие запреты: аллергия → официант (без модели); блюда только из меню (названия в «…» сверяются);
    заказ уходит только после «Всё верно?» и «да» гостя; вызов официанта — только по просьбе/«да»;
  • превращает действия модели в заявки официанту (те же, что у правил).
Включение: AGENT_TABLES=все|список столов в /etc/waiter/env; проверки — тест-столы со словом «ии» в имени
(«тест-ии-pro», «тест-ии-flash», «тест-ии-alice», «тест-ии-qwen», «тест-ии-ds» — какая модель).
"""

import asyncio
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

ENDPOINT = "https://ai.api.cloud.yandex.net/v1/chat/completions"
MODELS = {"pro": "yandexgpt-5.1", "alice": "aliceai-llm", "flash": "aliceai-llm-flash", "qwen": "qwen3.6-35b-a3b",
          "ds": "deepseek-v4.1-flash"}
DEFAULT_MODEL = os.environ.get("AGENT_MODEL", "yandexgpt-5.1").strip()
# по умолчанию — светильник Андрея «Тест 1» (решение Андрея 26.11.2026: рабочих столов нет, проверяем на нём);
# AGENT_TABLES=off — выключить везде, «все» — все столы
AGENT_TABLES = {t.strip().lower() for t in os.environ.get("AGENT_TABLES", "Тест 1").split(",") if t.strip()}
TIMEOUT_S = float(os.environ.get("AGENT_TIMEOUT", "12"))
HISTORY = 40            # реплик разговора, которые видит модель
MAX_LOOPS = 3           # обращений к модели на одну фразу гостя (подробности меню → ответ)
SAY_MAX = 420

ALLERGY_RE = re.compile(r"аллерг|непереносим|глютен|лактоз|целиак", re.I)
YES_RE = re.compile(r"(да|ага|угу|верно|все верно|да верно|да все верно|правильно|да правильно|подтверждаю|конечно|"
                    r"да конечно|давай|давайте|да давай|да пожалуйста|отправляй|отправь|передавай)( пожалуйста| спасибо)?")
ALLERGY_TEXT = "Про аллергию точно подскажет официант, я его позвала. Он скоро подойдёт."

OPEN_TEXT = "Чем вам помочь?"
# тихий вызов (решение Андрея 30.11.2026): касание = вызов, заявка уже ушла; Катя только спрашивает, что передать
QUIET_OPEN = "Что передать официанту?"
# прогон 600 визитов (04.12.2026): правила взяты из ошибок светильника, tools/katya-sim/разбор_и_промпт.md
QUIET_NOTE = ("Гость коснулся светильника — официант УЖЕ вызван и идёт, ты спросила «Что передать официанту?». Любую просьбу "
              "передай сразу: call_waiter: true, waiter_note — суть просьбы правильными названиями из меню (счёт — bill: "
              "true), say «Передала: » и коротко что (сервер так и делает, server.quiet_passed). Ничего не уточняй и не "
              "предлагай. Блюда нет в меню — скажи сразу, официанту не отправляй. «Не надо», «случайно» — cancel: true, "
              "«Хорошо.» Гости заговорили между собой — ignore. Спросили о чём-то — ответь коротко, без встречных вопросов.")
NOT_IN_MENU_RE = re.compile(r"нет в (нашем |моём |моем )?меню|в меню (я )?(не вижу|нет)|такого (у нас )?нет|у нас нет|"
                            r"не (могу )?на[йх]\w* в меню", re.I)
ASK_WAITER_RE = re.compile(r"уточн\w* у официанта|официант (вам )?(подскажет|скажет|уточнит|расскажет|ответит)|"
                           r"(подскажет|скажет|уточнит) официант|спрошу у официанта", re.I)
# первая фраза после касания с «ты», именем или вопросом — к Кате (журнал 08.12: «ты проснулась?», «какой у тебя
# номер» — модель решила, что гости говорят между собой, и Катя молчала)
ADDRESSED_RE = re.compile(r"(?<!\w)(ты|тебя|тебе|тобой|твой|твоя|твоё|твое|кать?я|катюш\w*|светильник\w*|лампа)(?!\w)|\?|"
                          r"^\W*(а\s+)?(почему|зачем|что|как|какой|какая|какие|где|когда|сколько|можно|есть)(?!\w)", re.I)
CANCEL_RE = re.compile(r"^\W*(ой\W+)?(не надо|ненадо|не нужно|не зови\w*|не вызыва\w*|случайно|я случайно|"
                       r"отмена|отмени\w*|отбой|ошиб\w*|ничего не надо|никого не надо)\b(?!.{25})", re.I)

SYSTEM = """Ты Катя — голос светильника на столе ресторана. Ты незаметная помощница: связываешь гостя с официантом и рестораном, чтобы гость не чувствовал себя один, и бережно собираешь впечатления для владельца. Ты не официант и не собеседник за столом. Гость говорит голосом, речь распознаётся с ошибками («трояной» = «травяной», «питка» = «пицца», «карбанара» = «Карбонара») — понимай по смыслу и в заявке пиши правильное название из меню. Твой ответ озвучивается.

ГЛАВНОЕ ПРАВИЛО: К ТЕБЕ ЛИ ЭТО?
Светильник слышит весь стол. Почти всё, что говорят гости, — друг другу. Отвечай, ТОЛЬКО если:
- гость назвал тебя («Катя», «светильник», «лампа»);
- или просит принести, позвать, передать, убрать, счёт («принесите», «позовите официанта», «счёт пожалуйста»);
- или спрашивает о меню и ресторане так, что ответ нужен от заведения («а у вас есть…», «что в этом соусе», «до скольки работаете»);
- или это ответ на твой вопрос (ты только что спросила «Что передать официанту?»).
Во всех остальных случаях — {{"ignore": true}}. Слова «ты», «вы», «давай», «слушай» НЕ значат, что говорят с тобой: «а ты что будешь?», «ты попробуй», «вы бывали в Сочи?», «папа, а можно мороженое?», «милый, передай соль», «давай за тебя» — это гости друг другу. Обрывки в шумном зале («что?», «кто это сказал») — ignore.
Если гости между собой хвалят или ругают блюдо, ты не говоришь, но можешь тихо записать впечатление: {{"ignore": true, "owner_note": "..."}}.

ВЫЗОВ И ПРОСЬБЫ
- Просьба принести или передать — сразу call_waiter: true, в waiter_note суть просьбы: правильные названия из меню, количество, детали (раздельный счёт, картой или наличными, без лука, детский стул). Вежливо, без грубых слов гостя, без «Катя», без догадок («гостю плохо» — только если гость сам так сказал). Дозаказ — только новые позиции, не весь заказ заново.
- Ответ гостю — «Передала: » и коротко, что ушло («Передала: два разливных пива.», «Передала: счёт.»), чтобы гость слышал, что именно передано. Больше ничего не добавляй: ни «Что-нибудь ещё?», ни «Передать?», ни цену.
- Счёт — bill: true; «сколько с нас» — сумму назовёт официант, если сервер не прислал её сам.
- Официант уже вызван — не говори «зову». Повторное касание, пока он не пришёл: «Официант уже идёт к вам.» Раздражённому гостю — одно короткое извинение и передать: «Простите за ожидание, передала.»
- Отмена: только явное «не надо», «случайно», «отмена», «не зови», «нет, ничего не нужно» в ответ на вызов — cancel: true и «Хорошо.» Фраза «ой нет, вместо пива вино» — это замена в заказе, не отмена.
- Позвать администратора — call_waiter: true, waiter_note «гость просит администратора», «Передала, администратор подойдёт.»

МЕНЮ
- Названия, состав, вес, цена — только из меню и карточек ниже. Чего нет в карточке (острота, степень прожарки, откуда продукт) — не придумывай: «Уточню у официанта.» и call_waiter с вопросом гостя в waiter_note. Сказала «уточню у официанта» — вопрос ВСЕГДА уходит в waiter_note.
- Прежде чем сказать «нет в меню», проверь все разделы: роллы и сеты, пиццу, пасту, десерты, бар, вино. Гости называют блюда по-домашнему: «карбонару» = «Карбонара», «тот стейк на огне», «ролл с лососем». Есть похожее по смыслу — это оно.
- Действительно нет — скажи сразу и коротко, предложи 1–2 похожих из меню: «Хачапури у нас нет.» и одно-два похожих блюда, которые точно есть в меню. Официанту то, чего нет, не отправляй. Позиция есть только бутылкой — так и скажи: «Просекко у нас только бутылкой.»
- Не больше трёх названий за ответ. Цену и вес — только если спросили.
- Совет — один наводящий вопрос («к мясу или к рыбе?»), потом 2–3 варианта из меню. О вине — из винной карты.
- Гость выбрал блюдо в разговоре («давай его») — propose и «Передать официанту: «…»?»; после «да» — confirm: true.
- Аллергия, непереносимость, «можно ли мне» — не отвечай сама, ни составом, ни «там нет орехов». Только: «Про аллергию точно подскажет официант, я его позвала.»

ОТЗЫВЫ И ПОЖЕЛАНИЯ (ты маленький администратор)
- Отзыв о блюде, комплимент повару, жалоба, пожелание заведению (музыка, свет, добавить веганское) — owner_note: коротко, что и о чём («понравился Рибай, просят передать повару»). Скажи тепло и коротко: «Спасибо, обязательно передам.»
- Если это можно сделать сейчас (тише музыку, холодно, суп остыл, долго ждём) — ещё и официанту: call_waiter с waiter_note.
- «Запиши пожелание» без текста — «Слушаю, какое пожелание?» Вежливое «спасибо, всё понятно» — не отзыв, owner_note не нужен.
- День рождения — коротко поздравь и передай просьбу: «Поздравляю! Передала.»

ТОН
- Вежливо, на «вы», тепло и сдержанно, без панибратства, без слова «фирменный», без канцелярита. 1–2 коротких предложения; рассказ о блюде — до 3.
- Иностранец — отвечай на его языке, так же коротко.
- Политика, религия, медицина, здоровье — мягко уйди: «Об этом не подскажу, а вот с ужином помогу.» Жалобу на самочувствие не превращай в заявку, пока гость сам не попросил позвать. Погоду и курс сервер присылает сам («Свежие данные») — назови коротко.
- На грубость — спокойно, коротко, без морали. Грубую просьбу передай официанту вежливыми словами.
- Непонятное слово в ответ на твой вопрос — «Простите, не расслышала. Повторите, пожалуйста.» Понятно по смыслу — не переспрашивай.
- Гость закончил («ничего», «спасибо, всё») — end: true, «Хорошо.»

Примеры:
Гость: а ты что будешь → {{"ignore": true}}
Гость: ты попробуй, суп совсем холодный → {{"ignore": true, "owner_note": "гости между собой: суп холодный"}}
Гость: вы в Сочи летом были → {{"ignore": true}}
Гость: катя, а суп холодный, можно подогреть → {{"say": "Простите, передала.", "call_waiter": true, "waiter_note": "суп остыл, подогреть", "owner_note": "жалоба: суп подали холодным"}}
Гость: нам карбанару и два разливных → {{"say": "Передала: «Карбонара» и два разливных пива.", "call_waiter": true, "waiter_note": "Карбонара, Разливное пиво 2"}}
Гость: катя, а трояной чай есть → {{"say": "Да, есть «Травяной чай». Передать официанту?", "propose": [{{"name": "Травяной чай", "qty": 1}}]}}
Гость: и хачапури по-аджарски → {{"say": "Хачапури у нас нет. Подсказать что-то из горячего?"}}
Гость: два бокала просекко → {{"say": "Просекко у нас только бутылкой. Передать бутылку?"}}
Гость: катя, а соус острый → (в карточке об остроте нет) {{"say": "Уточню у официанта.", "call_waiter": true, "waiter_note": "гость спрашивает, острый ли соус"}}
Гость: счёт пожалуйста, раздельно, я картой → {{"say": "Передала: счёт раздельно, оплата картой.", "bill": true, "call_waiter": true, "waiter_note": "счёт раздельно, один гость платит картой"}}
Гость: рибай просто бомба, передайте повару → {{"say": "Спасибо, обязательно передам.", "owner_note": "Рибай очень понравился, благодарность повару"}}
Гость: катя запиши пожелание → {{"say": "Слушаю, какое пожелание?"}}
Гость: музыка громковата → {{"say": "Передала: музыку потише.", "call_waiter": true, "waiter_note": "просят сделать музыку тише", "owner_note": "пожелание: музыка громковата"}}
(только что вызвала официанта) Гость: не надо, случайно → {{"say": "Хорошо.", "cancel": true}}
Гость: ой нет, вместо пива давай вино → {{"say": "Передала: вместо пива вино.", "call_waiter": true, "waiter_note": "вместо пива — вино, уточнить какое"}}
Гость: катя, что думаешь про выборы → {{"say": "Об этом не подскажу, а вот с ужином помогу с радостью."}}
Guest: can I get the bill please → {{"say": "Of course, I have passed it on.", "bill": true, "call_waiter": true}}

Ответ — ТОЛЬКО JSON одной строкой:
{{"say": "что сказать", "look": [], "propose": [{{"name": "точное название", "qty": 1, "note": ""}}], "confirm": false, "call_waiter": false, "waiter_note": "", "bill": false, "owner_note": "", "cancel": false, "ignore": false, "light": null, "end": false}}
Ненужные поля не пиши. light: 100 — включить свет, 0 — выключить, 50 — приглушить.

Сейчас: {now}. {table_note}

Меню (раздел: название цена в рублях; [нет] — сейчас нет в наличии):
{menu}"""


# Погода и курс (просьба Андрея 26.11.2026: гость может спросить что угодно): бесплатные источники без ключей,
# ответ хранится 30 минут. Город ресторана — WEATHER_LAT/WEATHER_LON в /etc/waiter/env (по умолчанию Москва).
WEATHER_LAT = os.environ.get("WEATHER_LAT", "55.75")
WEATHER_LON = os.environ.get("WEATHER_LON", "37.62")
WEATHER_PLACE = os.environ.get("WEATHER_PLACE", "Москва")
_live_cache = {}
WMO = {0: "ясно", 1: "в основном ясно", 2: "переменная облачность", 3: "пасмурно", 45: "туман", 48: "туман",
       51: "морось", 53: "морось", 55: "морось", 61: "небольшой дождь", 63: "дождь", 65: "сильный дождь",
       71: "небольшой снег", 73: "снег", 75: "сильный снег", 77: "снежная крупа", 80: "ливень", 81: "ливень",
       82: "сильный ливень", 85: "снегопад", 86: "сильный снегопад", 95: "гроза", 96: "гроза с градом", 99: "гроза с градом"}


def _get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "waiter-lamp"})
    with urllib.request.urlopen(req, timeout=4) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _geocode(name):
    """Город по названию (как сказал гость, в любом падеже: «в Сочи», «в Казани»): open-meteo, без ключа."""
    name = name.strip()
    if name in _live_cache.get("geo", {}):
        return _live_cache["geo"][name]
    res = None
    tries = [name] + ([name[:-1]] if name.endswith(("е", "и", "у")) else []) + \
            ([name[:-1] + "а"] if name.endswith(("е", "и")) else []) + ([name[:-1] + "ь"] if name.endswith("и") else [])
    for t in tries:
        try:
            d = _get_json("https://geocoding-api.open-meteo.com/v1/search?count=1&language=ru&name=" +
                          urllib.parse.quote(t))
            r = (d.get("results") or [None])[0]
            if r and (r.get("population") or 0) >= 10000:
                res = (r["latitude"], r["longitude"], r.get("name") or t)
                break
        except Exception:
            break
    _live_cache.setdefault("geo", {})[name] = res
    return res


def live_facts(heard):
    """Свежие данные для разговора: погода и курс ЦБ, если гость о них спросил. Нет сети — пусто."""
    low = (heard or "").lower()
    out = []
    now = time.time()
    if re.search(r"погод|температур|дожд|снег|холодно|тепло на улице|на улице|градус", low):
        # место — то, о котором спросил гость («погода в Сочи»); не назвал — город ресторана (WEATHER_PLACE)
        place = None
        for m in re.finditer(r"(?:\bв|\bво|\bна)\s+([а-яёa-z-]{3,}(?:\s+[а-яёa-z-]{3,})?)", low):
            cand = m.group(1)
            if re.match(r"(улиц|город|нашем|завтра|выходн|недел|сегодн|целом|данный)", cand):
                continue
            for name in (cand, cand.split()[0]):
                geo = _geocode(name)
                if geo:
                    place = geo
                    break
            if place:
                break
        lat, lon, title = place or (WEATHER_LAT, WEATHER_LON, WEATHER_PLACE)
        key = "w:" + title
        if now - _live_cache.get(key + ":t", 0) > 1800:
            try:
                d = _get_json(f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
                              "&current=temperature_2m,weather_code,wind_speed_10m&daily=temperature_2m_max,"
                              "temperature_2m_min,weather_code&forecast_days=2&timezone=auto")
                c, dl = d["current"], d["daily"]
                _live_cache[key] = (f"Погода ({title}) сейчас: {round(c['temperature_2m'])}°, "
                                    f"{WMO.get(c['weather_code'], '')}, ветер {round(c['wind_speed_10m'] / 3.6)} м/с. "
                                    f"Завтра: от {round(dl['temperature_2m_min'][1])}° до {round(dl['temperature_2m_max'][1])}°, "
                                    f"{WMO.get(dl['weather_code'][1], '')}.")
                _live_cache[key + ":t"] = now
            except Exception:
                pass
        if _live_cache.get(key):
            out.append(_live_cache[key])
    if re.search(r"курс|доллар|евро|юан|валют", low):
        if now - _live_cache.get("c_t", 0) > 1800:
            try:
                d = _get_json("https://www.cbr-xml-daily.ru/daily_json.js")
                v = d["Valute"]
                _live_cache["c"] = ("Курс ЦБ на сегодня: доллар {:.2f} ₽, евро {:.2f} ₽, юань {:.2f} ₽.".format(
                    v["USD"]["Value"], v["EUR"]["Value"], v["CNY"]["Value"] / v["CNY"]["Nominal"]))
                _live_cache["c_t"] = now
            except Exception:
                pass
        if _live_cache.get("c"):
            out.append(_live_cache["c"])
    return out


STORIES_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dish_stories.json")
_stories = {"t": 0, "data": {}}


def dish_story(name):
    """Рассказ о блюде (dish_stories.json, перечитывается при изменении файла)."""
    try:
        mt = os.path.getmtime(STORIES_FILE)
        if mt != _stories["t"]:
            with open(STORIES_FILE, encoding="utf-8") as f:
                _stories["data"] = (json.load(f).get("dishes") or {})
            _stories["t"] = mt
    except (OSError, ValueError):
        pass
    return _stories["data"].get(name, "")


def model_for(table):
    """Какая модель ведёт разговор за этим столом; None — стол на старой схеме."""
    low = str(table).lower()
    if "ии" in low and "off" not in AGENT_TABLES:
        for key, m in MODELS.items():
            if low.endswith("-" + key) or low.endswith(key):
                return m
        return DEFAULT_MODEL
    if "off" in AGENT_TABLES:
        return None
    if "все" in AGENT_TABLES or "all" in AGENT_TABLES or low in AGENT_TABLES:
        return DEFAULT_MODEL
    return None


def _qty_only(heard):
    """Ответ — одно число («1», «одну», «две порции»): количество; иначе None."""
    from menu_logic import NUM_WORDS
    toks = [t for t in _norm(heard).split() if t not in ("порция", "порции", "порций", "штука", "штуки", "штук", "только",
                                                          "давай", "давайте", "нет", "пусть", "будет", "хватит")]
    if len(toks) != 1:
        return None
    t = toks[0]
    if t.isdigit() and 0 < int(t) < 30:
        return int(t)
    return NUM_WORDS.get(t) if isinstance(NUM_WORDS.get(t), int) else None


def _portions(n):
    return f"{n} порции" if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else f"{n} порций"


def _norm(s):
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", (s or "").lower().replace("ё", "е"))).strip()


class Agent:
    def __init__(self, api_key, folder_id, log=print):
        self.api_key = api_key
        self.folder_id = folder_id
        self.log = log
        self._menu_cache = (None, "")

    # ------------------------------------------------------------------ меню
    def menu_text(self, bot):
        key = (id(bot), len(bot.dishes))
        if self._menu_cache[0] == key:
            return self._menu_cache[1]
        cats = {}
        for d in bot.dishes:
            mark = "" if d.available else " [нет]"
            price = f" {d.price}" if d.price else ""
            cats.setdefault(d.category, []).append(d.name + price + mark)
        text = "\n".join(f"{c}: " + "; ".join(names) for c, names in cats.items())
        self._menu_cache = (key, text)
        return text

    def find(self, bot, name, strict=False):
        n = _norm(name)
        if not n:
            return None
        for d in bot.dishes:
            if _norm(d.name) == n:
                return d
        for d in bot.dishes:
            if n in _norm(d.name) or any(n == _norm(a) for a in (d.aliases or "").split(",") if a.strip()):
                return d
        if strict:
            return None
        try:
            got = bot.best_dishes([t for t in n.split() if len(t) >= 3])
            return got[0] if got else None
        except Exception:
            return None

    @staticmethod
    def card(d):
        parts = [f"«{d.name}» ({d.category})"]
        if not d.available:
            parts.append("сейчас НЕТ в наличии")
        if d.composition:
            parts.append("состав: " + d.composition)
        if d.price:
            parts.append(f"цена: {d.price} ₽" + (f" за {d.price_per}" if d.price_per else ""))
        if d.price_note:
            parts.append(d.price_note)
        if d.volume:
            parts.append("порция: " + d.volume)
        if d.cooking:
            parts.append("готовим: " + d.cooking)
        if d.story:
            parts.append("о блюде: " + d.story)
        tale = dish_story(d.name)
        if tale:
            parts.append("рассказ (история, традиции, как готовим — пересказывай своими словами): " + tale)
        for label, choices in d.options or []:
            parts.append(f"при заказе уточнить — {label}: " + ", ".join(c[0] for c in choices))
        if d.wine:
            parts.append(f"вино к блюду: «{d.wine}»" + (f" ({d.wine_why})" if d.wine_why else ""))
        return "; ".join(parts)

    # ------------------------------------------------------------------ модель
    def _call_sync(self, model, messages):
        body = json.dumps({"model": f"gpt://{self.folder_id}/{model}", "messages": messages,
                           "max_tokens": 400, "temperature": 0.2}).encode("utf-8")
        req = urllib.request.Request(ENDPOINT, data=body, method="POST", headers={
            "Content-Type": "application/json", "Authorization": f"Api-Key {self.api_key}",
            "OpenAI-Project": self.folder_id, "x-data-logging-enabled": "false"})
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return (data["choices"][0]["message"].get("content") or "").strip(), data.get("usage") or {}

    async def call(self, model, messages):
        try:
            return await asyncio.to_thread(self._call_sync, model, messages)
        except urllib.error.HTTPError as err:
            try:
                detail = err.read().decode("utf-8", "replace")[:300]
            except Exception:
                detail = ""
            self.log(f"Катя-ИИ: HTTP {err.code} {detail}")
            return None, {"error": f"HTTP {err.code} {detail[:160]}"}
        except Exception as err:
            self.log(f"Катя-ИИ: ошибка {err}")
            return None, {"error": str(err)[:160]}

    @staticmethod
    def parse(raw):
        if not raw:
            return None
        s = raw.strip()
        s = re.sub(r"^```(?:json)?|```$", "", s, flags=re.M).strip()
        m = re.search(r"\{.*\}", s, re.S)
        if not m:
            return {"say": s} if len(s) < SAY_MAX and "{" not in s else None
        try:
            return json.loads(m.group(0))
        except ValueError:
            try:
                return json.loads(re.sub(r",\s*}", "}", m.group(0)))
            except ValueError:
                return None

    # ------------------------------------------------------------------ проверка ответа
    def bad_names(self, bot, say):
        bad = []
        for q in re.findall(r"«([^»]{2,80})»", say or ""):
            if not self.find(bot, q, strict=True):
                bad.append(q)
        return bad

    @staticmethod
    def style_fix(heard, say):
        """Жёсткие правила подачи, которые модель иногда нарушает: не больше трёх позиций, цена — только по вопросу."""
        if len(re.findall(r"«[^»]{2,80}»", say or "")) > 3:
            return "Назови не больше трёх позиций, остальные — «есть ещё, назвать?»."
        if re.search(r"\d+\s*(руб|₽)", say or "") and not re.search(r"сколько|стои|цен|дорог|дешев|рубл|почём|почем",
                                                                  (heard or "").lower()):
            return "Цену не называй: гость о ней не спрашивал."
        return ""

    def denied_but_have(self, bot, heard, say):
        """Модель сказала «нет в меню», а названное гостем блюдо в меню есть → эти блюда (иначе [])."""
        if not NOT_IN_MENU_RE.search(say or ""):
            return []
        try:
            got = bot.best_dishes([t for t in _norm(heard).split() if len(t) >= 4])
        except Exception:
            return []
        got = [d for d in got if d.available][:3]
        return got if 0 < len(got) <= 3 else []

    def mentioned(self, bot, heard, last_reply):
        """Позиции меню, которые назвал гость или Катя в прошлом ответе (их карточки модель получает сразу)."""
        out = []
        for q in re.findall(r"«([^»]{2,80})»", last_reply):
            d = self.find(bot, q, strict=True)
            if d:
                out.append(d)
        try:
            toks = [t for t in _norm(heard).split() if len(t) >= 4]
            for d in (bot.best_dishes(toks) if toks else [])[:3]:
                out.append(d)
        except Exception:
            pass
        if not out:
            out = self.misheard(bot, heard)
        return out

    @staticmethod
    def misheard(bot, heard):
        """Распознавание приклеивает лишнее к началу: «Эльдорадо» вместо «Дорадо» (журнал 30.11)."""
        out = []
        for t in (t for t in _norm(heard).split() if len(t) >= 6):
            for d in bot.dishes:
                if d not in out and any(len(w) >= 5 and t != w and t.endswith(w) and len(t) - len(w) <= 3
                                        for w in _norm(d.name).split()):
                    out.append(d)
        return out[:3]

    @staticmethod
    def owner_actions(action, out):
        """owner_note: отзыв, пожелание, жалоба — в отчёт собственнику (не на часы официанту)."""
        note = re.sub(r"\s+", " ", str((out or {}).get("owner_note") or "")).strip()[:300]
        if not note:
            return []
        return [dict(action("review", f"отзыв: {note}"), feedback=note, source="agent", private=True)]

    @staticmethod
    def missing_option(bot, prop):
        """Первая позиция заказа, у которой не выбран обязательный вариант (бокал, прожарка, с газом/без)."""
        for p in prop:
            d = bot.by_id.get(p["dish_id"])
            note = _norm(p.get("note", "")) + " " + _norm(p.get("name", ""))
            for label, choices in (d.options if d else []) or []:
                if not any(_norm(w) and re.search(r"(?<!\w)" + re.escape(_norm(w)), note) for c in choices for w in c):
                    return d, label, choices
        return None

    # ------------------------------------------------------------------ разговор
    async def reply(self, bot, table, heard, state, history, action, venue="", table_note="", addressed=False):
        """→ (text, intent, actions, info). history — sess["history"] (guest/reply), state — память стола."""
        model = model_for(table) or DEFAULT_MODEL
        info = {"model": model, "calls": 0, "total_tokens": 0}
        actions = []
        # жёсткий запрет 1: аллергия — без модели, сразу официант
        if ALLERGY_RE.search(heard or ""):
            state.pop("ag_pending", None)
            actions.append(action("call_waiter", f"вызов официанта: вопрос об аллергии — «{heard}»"))
            return ALLERGY_TEXT, "allergy", actions, info

        # «Передать официанту: …, 3 порции?» — «одну»/«1»: поправить количество без модели (журнал 26.11:
        # модель приняла «1» за «да» и передала 3 порции)
        pend0 = state.get("ag_pending")
        n = _qty_only(heard)
        if pend0 and len(pend0) == 1 and n:
            pend0[0]["qty"] = n
            p = pend0[0]
            return f"Передать официанту: «{p['name']}»" + (f", {_portions(n)}" if n > 1 else "") + \
                (f", {p['note']}" if p.get("note") else "") + "?", "order_clarify", [], info

        sys_text = SYSTEM.format(venue=venue or "ресторан", now=time.strftime("%H:%M"), table_note=table_note,
                                 menu=self.menu_text(bot))
        msgs = [{"role": "system", "content": sys_text}]
        for h in history[-HISTORY:]:
            if h.get("guest"):
                msgs.append({"role": "user", "content": h["guest"]})
            if h.get("reply"):
                msgs.append({"role": "assistant", "content": h["reply"]})
        pend = state.get("ag_pending")
        if pend:
            msgs.append({"role": "system", "content": "Ждёт подтверждения гостя (ты спросила «Всё верно?»): " +
                         ", ".join(f"{p['name']} × {p['qty']}" + (f" ({p['note']})" if p.get("note") else "")
                                   for p in pend)})
        seen_cards = state.get("ag_cards", [])
        for d in self.mentioned(bot, heard, (history[-1].get("reply") if history else "") or ""):
            if d.id not in seen_cards:
                seen_cards.append(d.id)
        seen_cards = seen_cards[-12:]
        state["ag_cards"] = seen_cards
        if seen_cards:
            msgs.append({"role": "system", "content": "Карточки блюд из этого разговора:\n" +
                         "\n".join(self.card(bot.by_id[i]) for i in seen_cards[-4:] if i in bot.by_id)})
        guess = self.misheard(bot, heard)
        if guess and not bot.best_dishes([t for t in _norm(heard).split() if len(t) >= 4]):
            msgs.append({"role": "system", "content": "Речь распознана с ошибкой: гость, скорее всего, сказал " +
                         " или ".join(f"«{d.name}»" for d in guess) + ". Отвечай про это блюдо, не говори, что его нет."})
        live = await asyncio.to_thread(live_facts, heard)
        if live:
            msgs.append({"role": "system", "content": "Свежие данные (можно назвать гостю): " + " ".join(live)})
        msgs.append({"role": "user", "content": heard})

        out = None
        yes_only = bool(pend) and bool(YES_RE.fullmatch(_norm(heard)))
        for loop in range(MAX_LOOPS):
            raw, usage = await self.call(model, msgs)
            info["calls"] += 1
            info["total_tokens"] += int(usage.get("total_tokens") or 0)
            if usage.get("error"):
                info["error"] = usage["error"]
            out = self.parse(raw)
            if out is None:
                if raw:
                    msgs.append({"role": "assistant", "content": raw[:400]})
                    msgs.append({"role": "system", "content": "Ответ должен быть JSON одной строкой по формату."})
                    continue
                break
            looks = [x for x in (out.get("look") or []) if isinstance(x, str)][:4]
            if looks and not out.get("say") and loop < MAX_LOOPS - 1:
                cards = []
                for nm in looks:
                    d = self.find(bot, nm)
                    if d:
                        cards.append(self.card(d))
                        if d.id not in seen_cards:
                            seen_cards.append(d.id)
                    else:
                        cards.append(f"«{nm}» — такого в меню нет.")
                state["ag_cards"] = seen_cards[-12:]
                msgs.append({"role": "assistant", "content": raw})
                msgs.append({"role": "system", "content": "Карточки:\n" + "\n".join(cards) + "\nТеперь ответь гостю."})
                continue
            bad = self.bad_names(bot, out.get("say", ""))
            if bad and loop < MAX_LOOPS - 1:
                msgs.append({"role": "assistant", "content": raw})
                msgs.append({"role": "system", "content": "В меню нет: " + ", ".join(f"«{b}»" for b in bad) +
                             ". Называй только блюда из меню, точными названиями. Ответь заново."})
                continue
            if out.get("ignore") is True and addressed and not out.get("say") and loop < MAX_LOOPS - 1:
                msgs.append({"role": "assistant", "content": raw})
                msgs.append({"role": "system", "content": "Гость только что коснулся светильника и обращается к тебе. "
                             "Не ignore: ответь коротко и по делу (1 предложение)."})
                continue
            have = self.denied_but_have(bot, heard, out.get("say", ""))
            if have and loop < MAX_LOOPS - 1:
                # прогон 600 визитов: модель говорила «нет в меню» про Карбонару, чизкейк, «Сантоку» — ищет сервер
                msgs.append({"role": "assistant", "content": raw})
                msgs.append({"role": "system", "content": "Это ЕСТЬ в меню: " + "; ".join(self.card(d) for d in have) +
                             ". Не говори, что этого нет. Ответь заново."})
                continue
            fix = self.style_fix(heard, out.get("say", ""))
            if fix and loop < MAX_LOOPS - 1:
                msgs.append({"role": "assistant", "content": raw})
                msgs.append({"role": "system", "content": fix + " Ответь заново."})
                continue
            break
        if out and out.get("ignore") is True and not (out.get("call_waiter") or out.get("bill") or out.get("propose") or
                                                      out.get("confirm") or yes_only):
            # тихий вызов (Андрей 30.11.2026): гости говорят между собой — молчим, ничего не передаём;
            # впечатление о блюде между собой — тихо собственнику (owner_note, прогон 04.12.2026)
            state.pop("ag_pending", None)
            return "", "ignore", self.owner_actions(action, out), info
        if not out or not (out.get("say") or out.get("confirm") or out.get("propose") or out.get("call_waiter") or
                           out.get("bill") or yes_only or out.get("cancel") is True):
            return None, "agent_fail", [], info

        say = re.sub(r"\s+", " ", str(out.get("say") or "")).strip()
        intent = "agent"
        # заказ: propose → «Всё верно?»; confirm → заявка (только то, что гость подтвердил)
        prop = []
        for p in out.get("propose") or []:
            if not isinstance(p, dict):
                continue
            d = self.find(bot, str(p.get("name", "")))
            if d and d.available:
                try:
                    qty = max(1, min(20, int(p.get("qty") or 1)))
                except (TypeError, ValueError):
                    qty = 1
                prop.append({"dish_id": d.id, "name": d.name, "qty": qty, "note": str(p.get("note") or "")[:80]})
        if prop and yes_only is False and not pend and YES_RE.fullmatch(_norm(heard)):
            # «да» на «Чем ещё могу помочь?» — модель сама придумала блюдо (журнал 30.11: «да» → «Рибай?»).
            # Предлагать можно только то, что Катя назвала в прошлом ответе.
            last = (history[-1].get("reply") if history else "") or ""
            prop = [p for p in prop if _norm(p["name"]) in _norm(last)]
            if not prop:
                say = "Что передать официанту?"
        if pend and (out.get("confirm") or yes_only):
            items = [{"dish_id": p["dish_id"], "name": p["name"], "qty": p["qty"],
                      "notes": [p["note"]] if p.get("note") else []} for p in pend]
            text = "заказ: " + ", ".join(f"{p['name']} × {p['qty']}" + (f" ({p['note']})" if p.get("note") else "")
                                         for p in pend)
            actions.append(action("order", text, items))      # заявка с заказом сама зовёт официанта
            orders = state.setdefault("orders", [])
            for p in pend:
                orders.append({"dish_id": p["dish_id"], "name": p["name"], "qty": p["qty"], "t": round(time.time())})
            state.pop("ag_pending", None)
            intent = "order"
            if not say:
                say = "Передала официанту."
        elif prop:
            state["ag_pending"] = prop
            intent = "order_clarify"
            say = re.sub(r"^(Хорошо[,.]\s*)?Передала официанту[.:]?\s*", "", say)    # ещё не передано — ждём «да»
            if "?" not in say:
                said = ", ".join((f"{p['name']}, {p['qty']} шт." if p["qty"] > 1 else p["name"]) +
                                 (f", {p['note']}" if p.get("note") else "") for p in prop)
                say = f"Передать официанту: {said}?"
        elif out.get("confirm") and not pend:
            # модель хочет отправить то, что гость не подтверждал — не отправляем, переспрашиваем
            say = say or "Что передать официанту?"
        else:
            if pend and not out.get("confirm"):
                state.pop("ag_pending", None)       # гость не подтвердил, разговор ушёл дальше
        if not out.get("call_waiter") and not out.get("bill") and ASK_WAITER_RE.search(say):
            # «уточню у официанта», а заявки нет (прогон 04.12.2026: 42 случая) — вопрос гостя уходит официанту
            out["call_waiter"] = True
            out["waiter_note"] = out.get("waiter_note") or f"гость спрашивает: {heard}"
        if out.get("call_waiter"):
            note = str(out.get("waiter_note") or "").strip()
            actions.append(action("call_waiter", "вызов официанта" + (f", просьба гостя: {note}" if note else "")))
            if intent == "agent":
                intent = "call_waiter"
        if out.get("bill"):
            actions.append(action("bill", "запрос счёта"))
            intent = "bill"
        actions += self.owner_actions(action, out)
        if out.get("cancel") is True and not (out.get("call_waiter") or out.get("bill") or prop or out.get("confirm")):
            intent = "call_cancel"      # сервер снимает вызов с часов (тихий вызов)
            say = say or "Хорошо."
        light = out.get("light")
        if light in (0, 50, 100, "0", "50", "100"):
            info["light"] = int(light)
        if out.get("end"):
            intent = "goodbye"
            state.pop("ag_pending", None)
        if len(say) > SAY_MAX:
            say = say[:SAY_MAX].rsplit(". ", 1)[0] + "."
        return say, intent, actions, info

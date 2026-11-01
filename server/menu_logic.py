"""
Логика ответов помощника по меню (без нейросетей, только правила и база).

Все факты (цены, составы, аллергены, истории) берутся из таблицы меню.
Ничего не выдумывается: если в базе данных нет, помощник так и говорит
и предлагает позвать официанта.

Главная функция: Assistant(menu).answer(text, state) -> Reply
"""

import re
from dataclasses import dataclass, field

import openpyxl

DISCLAIMER = "Это справочная информация: при аллергии, пожалуйста, уточните у официанта."


# --------------------------------------------------------------------------
# Меню
# --------------------------------------------------------------------------

@dataclass
class Dish:
    id: int
    name: str
    category: str
    composition: str
    allergens: list
    price: int
    volume: str
    cooking: str
    story: str
    hit: bool
    available: bool
    features: str
    options: list = field(default_factory=list)   # что уточнить при заказе: [(название, [[вариант, синонимы...], ...])]
    price_per: str = ""          # «100 г сырого веса»: цена указана не за порцию, а за столько
    price_note: str = ""         # добавка к ответу о цене («Бутылка 750 мл: 3850 рублей.»)
    aliases: str = ""            # как ещё гости называют блюдо
    wine: str = ""               # название вина к блюду (из раздела «Вино»)
    wine_why: str = ""           # почему это вино подходит (фраза для гостя)
    allergens_known: bool = True  # False: состав неизвестен («уточнить»), безопасным блюдо не называем


def _s(v):
    return "" if v is None else str(v).strip()


def load_menu(path):
    """Читает лист «Меню» из xlsx. Названия колонок в первой строке не менять."""
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb["Меню"]
    rows = list(ws.iter_rows(values_only=True))
    head = [_s(h) for h in rows[0]]
    col = {name: i for i, name in enumerate(head)}
    dishes = []

    def opt(r, name):
        return _s(r[col[name]]) if name in col and col[name] < len(r) else ""

    for r in rows[1:]:
        if not r or r[col["Название"]] in (None, ""):
            continue
        allergens = [a.strip().lower() for a in _s(r[col["Аллергены"]]).split(",") if a.strip()]
        known = "уточнить" not in allergens
        allergens = [a for a in allergens if a != "уточнить"]
        if "арахис" in allergens and "орехи" not in allergens:
            allergens.append("орехи")     # арахис гости обычно называют орехами
        try:
            price = int(float(r[col["Цена, ₽"]]))
        except (TypeError, ValueError):
            price = 0
        dishes.append(Dish(
            id=int(r[col["id"]]),
            name=_s(r[col["Название"]]),
            category=_s(r[col["Категория"]]),
            composition=_s(r[col["Состав"]]),
            allergens=allergens,
            price=price,
            volume=_s(r[col["Вес / объём"]]),
            cooking=_s(r[col["Приготовление"]]),
            story=_s(r[col["История"]]),
            hit=_s(r[col["Хит"]]).lower() == "да",
            available=_s(r[col["Доступно"]]).lower() != "нет",
            features=_s(r[col["Особенности"]]).lower(),
            options=parse_options(opt(r, "Уточнить при заказе")),
            price_per=opt(r, "Цена за"),
            price_note=opt(r, "Цена, пояснение"),
            aliases=opt(r, "Другие названия"),
            wine=opt(r, "Вино к блюду"),
            wine_why=opt(r, "Почему это вино"),
            allergens_known=known,
        ))
    for d in dishes:
        if not d.options and "прожарк" in d.features:
            d.options = parse_options(DEFAULT_DONENESS)
    return dishes


NOTE_SPECIAL = ("гость просит посоветовать", "уточнить у гостя")
DEFAULT_DONENESS = ("Прожарка: с кровью (rare, рэр, рер, рейр), слабая (medium rare, медиум рэр, медиум рер), "
                    "средняя (medium, медиум, средне), полная (well done, велл дан, вел дан, полностью, прожаренный)")


def parse_options(cell):
    """«Прожарка: с кровью (rare, рэр), средняя (medium); Молоко: обычное, овсяное (растительное)»
    -> [("Прожарка", [["с кровью", "rare", "рэр"], ["средняя", "medium"]]), ("Молоко", [...])]"""
    res = []
    for part in cell.split(";"):
        if ":" not in part:
            continue
        label, rest = part.split(":", 1)
        choices = []
        for m in re.finditer(r"([^,(]+)(?:\(([^)]*)\))?", rest):
            main = m.group(1).strip()
            if not main:
                continue
            extra = [x.strip() for x in (m.group(2) or "").split(",") if x.strip()]
            choices.append([main] + extra)
        if label.strip() and len(choices) >= 2:
            res.append((label.strip(), choices))
    return res


def load_venue(path):
    """Листы «Заведение» и «Спецпредложения» (необязательные). Возвращает словарь."""
    venue = {"name": "", "assistant": "помощник", "wish": "Приятного аппетита!", "specials": []}
    try:
        wb = openpyxl.load_workbook(path, data_only=True)
    except OSError:
        return venue
    if "Заведение" in wb.sheetnames:
        keys = {"название заведения": "name", "имя помощника": "assistant", "пожелание в конце": "wish"}
        for r in wb["Заведение"].iter_rows(min_row=2, values_only=True):
            k = _s(r[0]).lower() if r else ""
            if k in keys and len(r) > 1 and _s(r[1]):
                venue[keys[k]] = _s(r[1])
    if "Спецпредложения" in wb.sheetnames:
        for r in wb["Спецпредложения"].iter_rows(min_row=2, values_only=True):
            if r and _s(r[0]) and (len(r) < 2 or _s(r[1]).lower() != "нет"):
                venue["specials"].append(_s(r[0]).rstrip("."))
    return venue


def local_hour():
    """Час по времени ресторана (VENUE_TZ, по умолчанию Москва): сервер в облаке живёт по UTC."""
    import datetime
    import os
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(os.environ.get("VENUE_TZ", "Europe/Moscow"))
    except Exception:
        tz = datetime.timezone(datetime.timedelta(hours=3))
    return datetime.datetime.now(tz).hour


def time_wish(wish, hour=None):
    """«Приятного вечера!» днём звучит странно: пожелание про время суток подстраиваем под часы."""
    if wish and not re.search(r"утр|дн[яе]|вечер|ноч", wish.lower()):
        return wish     # «Приятного аппетита!» — в любое время
    h = local_hour() if hour is None else hour
    if 5 <= h < 12:
        return "Хорошего утра!"
    if 12 <= h < 17:
        return "Хорошего дня!"
    return "Приятного вечера!"


def welcome_text(venue, hour=None):
    """Приветствие при посадке гостей: представиться, рассказать, как пользоваться, назвать спецпредложения."""
    place = f" в {venue['name']}" if venue.get("name") else ""
    t = (f"Здравствуйте! Добро пожаловать{place}. Меня зовут {venue.get('assistant') or 'помощник'}, "
         "я помощник официанта за вашим столом. Чтобы задать вопрос, коснитесь светильника на столе и спросите "
         "о любом блюде: "
         "что входит в состав, сколько стоит, какие в нём аллергены и как его готовят. "
         "Ещё я могу позвать официанта, передать ему заказ или попросить счёт.")
    sp = venue.get("specials") or []
    if sp:
        t += " Сегодня у нас " + ("есть спецпредложение: " if len(sp) == 1 else "есть спецпредложения: ") + \
            "; ".join(sp) + "."
    t += " " + time_wish(venue.get("wish") or "", hour)
    return t.strip()


# --------------------------------------------------------------------------
# Текст: нормализация и сравнение слов с учётом окончаний
# --------------------------------------------------------------------------

# разговорные слова гостя -> как в меню
SPOKEN = {"картошка": "картофель", "картошки": "картофель", "картошку": "картофель", "картошкой": "картофель",
          "картофан": "картофель", "мороженко": "мороженое", "шампусик": "шампанское",
          "рено": "вино",   # Яндекс иногда слышит «вино» как «рено»
          "уху": "уха", "ухи": "уха", "ухой": "уха",
          "офицер": "официант", "офицера": "официанта", "офицеру": "официанту",   # так Яндекс слышит «официант»
          "супчик": "суп", "супчика": "суп", "супчику": "суп", "супчиком": "суп", "супчики": "суп"}   # слово короткое, по общему началу не находится


# разговорные названия из нескольких слов -> как в меню («пицца четыре сыра» = «Кватро Формаджи», а не «Сыр фри» × 4)
SPOKEN_PHRASES = ((re.compile(r"\b(?:4|четыре|четырех|четырьмя)\s+сыр[а-я]*"), "кватро формаджи"),
                  (re.compile(r"\b(?:пять|пяти)\s+(сыр[а-я]*)"), r"5 \1"))


def tokens(text):
    text = text.lower().replace("ё", "е")
    for rx, to in SPOKEN_PHRASES:
        text = rx.sub(to, text)
    return [SPOKEN.get(t, t) for t in re.findall(r"[a-zа-я0-9]+", text)]


def same(a, b):
    """Слова считаются одинаковыми, если у них общее начало (разные окончания)."""
    if a == b:
        return True
    n = min(len(a), len(b))
    if n < 3 or max(len(a), len(b)) - n > 4:
        return False
    if n == 3 and max(len(a), len(b)) > 5 and max(a, b, key=len) != min(a, b, key=len) * 2:
        return False    # «суп» ~ «супов», «тар» ~ «тартар», но «кот» ≠ «которые»
    k = 0
    while k < n and a[k] == b[k]:
        k += 1
    if n <= 3:
        need = n
    elif n == 4:
        # «пиво» ~ «пива» (другое окончание), но «торт» ≠ «тори»: последняя буква должна быть гласной
        vowels = "аеиоуыэюяй"
        need = 3 if a[3] in vowels and b[3] in vowels else 4
    elif n <= 5:
        need = n - 1
        # «молоке» ≠ «Молом», «закат» ≠ «закаж»: отличаться может только окончание (гласная)
        if k == 4 and not (a[4] in "аеиоуыэюяйь" and b[4] in "аеиоуыэюяйь"):
            return False
    else:
        need = n - 2
    return k >= need


def starts(tok, *prefixes):
    return any(tok.startswith(p) for p in prefixes)


def has_word(toks, *prefixes):
    return any(starts(t, *prefixes) for t in toks)


def rub(n):
    if 11 <= n % 100 <= 14:
        w = "рублей"
    elif n % 10 == 1:
        w = "рубль"
    elif 2 <= n % 10 <= 4:
        w = "рубля"
    else:
        w = "рублей"
    return f"{n} {w}"


def say_volume(v):
    """300 г -> 300 граммов, 250 мл -> 250 миллилитров (чтобы озвучка читала правильно)."""
    v = re.sub(r"(\d)\s*мл\b", r"\1 миллилитров", v)
    v = re.sub(r"(\d)\s*г\b", r"\1 граммов", v)
    v = re.sub(r"(\d)\s*л\b", r"\1 литра", v)
    return v


def join_names(names):
    names = list(names)
    if not names:
        return ""
    if len(names) == 1:
        return names[0]
    return ", ".join(names[:-1]) + " и " + names[-1]


def few_names(names, limit=8):
    """Длинный список вслух не читаем: первые limit и «и другие» (число «и ещё 78» на слух ничего не даёт)."""
    names = list(names)
    if len(names) <= limit:
        return join_names(names)
    return ", ".join(names[:limit]) + " и другие"


# перечисление вслух: «Первое — «Карбонара». Второе — ...» и пауза между названиями (иначе на слух всё сливается)
ORDINALS_N = ("первое", "второе", "третье", "четвёртое", "пятое", "шестое", "седьмое", "восьмое", "девятое", "десятое",
              "одиннадцатое", "двенадцатое", "тринадцатое", "четырнадцатое", "пятнадцатое", "шестнадцатое",
              "семнадцатое", "восемнадцатое", "девятнадцатое", "двадцатое")
ORDINALS_M = tuple(o[:-2] + ("ой" if o in ("второе", "шестое", "седьмое", "восьмое") else "ий" if o == "третье" else "ый")
                   for o in ORDINALS_N)
COUNT_WORDS = {1: "одно", 2: "два", 3: "три", 4: "четыре", 5: "пять", 6: "шесть", 7: "семь", 8: "восемь", 9: "девять",
               10: "десять", 11: "одиннадцать", 12: "двенадцать", 13: "тринадцать", 14: "четырнадцать",
               15: "пятнадцать", 16: "шестнадцать", 17: "семнадцать", 18: "восемнадцать", 19: "девятнадцать",
               20: "двадцать"}
LIST_ORDINAL_STEMS = ("перв", "втор", "трет", "четв", "пят", "шест", "седьм", "восьм", "девят", "десят",
                      "одиннадцат", "двенадцат", "тринадцат", "четырнадцат", "пятнадцат", "шестнадцат",
                      "семнадцат", "восемнадцат", "девятнадцат", "двадцат")   # «расскажи про третье»
LIST_PICK_FILLER = {"а", "и", "ну", "про", "номер", "номером", "под", "вот", "это", "давай", "давайте", "пожалуйста",
                    "расскажи", "расскажите", "хочу", "можно", "мне", "блюдо", "позиция", "позицию", "пункт"}
MORE_LIST_WORDS = {"да", "давай", "давайте", "ага", "угу", "конечно", "хорошо", "ок", "пожалуйста", "а", "и", "еще",
                   "какие", "что", "там", "ну", "можно", "есть", "слушаю", "интересно", "ладно"}
LIST_GENERIC_WORDS = {"ролл", "пицца", "суши", "салат", "десерт", "кальцоне", "суп", "паста"}
LIST_CHUNK = 4      # за раз называем 4 блюда, дальше «Назвать остальные?» (5 называем все: «остальное одно» странно)
TTS_PAUSE = " sil<[350]> "   # разметка Яндекса: пауза 0,35 с сверх обычной паузы на точке
_TTS_PAUSE_RE = re.compile(r"(?<=\.) (?=(?:%s) — |Назвать остальные\?)" %
                           "|".join(w for o in ORDINALS_N + ORDINALS_M for w in (o.capitalize(), "И " + o)))


def list_pick(toks, n):
    """«расскажи про одиннадцатое», «пиццу 11», «номер 3»: номер пункта из перечисления (с 0) или None."""
    for t in toks:
        if t.isdigit() and 1 <= int(t) <= n:
            return int(t) - 1
        # длинные основы первыми: «пятнадцатое» — не «пятое»
        for i, stem in sorted(enumerate(LIST_ORDINAL_STEMS), key=lambda x: -len(x[1])):
            if t.startswith(stem):
                return i if i < n else None
    return None


def tts_markup(text):
    """Текст для озвучки: паузы перед каждым пунктом перечисления. На экран и в журнал идёт текст без разметки."""
    return _TTS_PAUSE_RE.sub(TTS_PAUSE, text)


def count_words(n, forms, masc=False):
    """4, («блюдо», «блюда», «блюд») -> «четыре блюда»."""
    w = forms[0] if n % 10 == 1 and n % 100 != 11 else \
        forms[1] if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else forms[2]
    num = COUNT_WORDS.get(n, str(n))
    if n == 1 and masc:
        num = "один"
    return f"{num} {w}"


def numbered(names, start=0, final=True, masc=False):
    """«Первое — «A». Второе — «B». И третье — «C».» (final: это конец всего списка, перед последним «И»)."""
    ords = ORDINALS_M if masc else ORDINALS_N
    parts = []
    for i, n in enumerate(names):
        k = start + i
        o = ords[k] if k < len(ords) else f"номер {k + 1}"
        o = ("и " + o if final and i == len(names) - 1 and len(names) > 1 else o)
        n, desc = n if isinstance(n, tuple) else (n, "")    # (название, пояснение нейросети «сухое из Италии»)
        parts.append(f"{o[0].upper() + o[1:]} — «{n.replace('«', '').replace('»', '')}»" + (f", {desc}" if desc else "") + ".")
    return " ".join(parts)


def portions(q):
    """2 -> «две порции», 5 -> «5 порций» (для озвучки заказа)."""
    words = {2: "две порции", 3: "три порции", 4: "четыре порции"}
    if q in words:
        return words[q]
    return f"{q} {'порций' if 5 <= q % 100 <= 20 or q % 10 in (0, 5, 6, 7, 8, 9) else 'порции'}"


def price_words(d):
    """«780 рублей» или «780 рублей за 100 граммов сырого веса» (если цена не за порцию)."""
    return rub(d.price) + (f" за {say_volume(d.price_per)}" if d.price_per else "")


WINE_CATEGORY = "Вино"
# «что у вас из рыбы?» — блюда, где рыба главная (анчоусы в соусе «Цезарь» не в счёт)
FISH_STEMS = ("рыб", "лосос", "тунец", "тунц", "дорадо", "угор", "угр", "сибас", "форел", "семг", "треск", "судак")
SEAFOOD_STEMS = ("кревет", "кальмар", "мидии", "мидий", "морепродукт", "краб", "осьминог", "гребеш", "устриц")
WINE_STYLES = [("красн", "красн"), ("бел", "бел"), ("розов", "розов"), ("игрист", "игрист"), ("брют", "брют"),
               ("сух", "сух"), ("полусладк", "полусладк"), ("сладк", "сладк")]


# --------------------------------------------------------------------------
# Словари
# --------------------------------------------------------------------------

STOP = set("""
а и в во на по с со у к о об от до из за для не ни но же ли бы то это этот эта эти там тут вот вон
я мы вы он она они мне меня нам нас вам вас вашем ваш ваши ваше его ее их мой наш
есть бывает быть будет был была были имеется
что чего чем как какой какая какое какие каких какую каков сколько когда где почему
пожалуйста скажите подскажите можно нельзя нужно надо
блюдо блюда блюде блюду блюдом порция порции порцию
сделан сделана сделано сделаны приготовлен приготовлена состоит входит входят добавляют кладут положили
самое самый самая самые очень сегодня сейчас еще ещё уже просто
про под при над такое такой такая такого такому таким таком такую такие таких такими
сырое сырой сырая сырые сырым сырого штук штуки штучек кусочков кусочка кусков
так тоже сам сама сами само все всех всего весь вся который которая которое которые которых
молодец молодцы умница тест теста
""".split())

# Аллергены: каноническое имя -> начала слов, по которым их узнаём в речи
ALLERGEN_WORDS = {
    "глютен": ["глютен", "клейковин"],
    "молоко": ["молок", "молоч", "лактоз"],
    "яйца": ["яйц", "яиц", "яичн", "яйко"],
    "рыба": ["рыба", "рыбу", "рыбы", "рыбе", "рыбой", "рыбк"],
    "ракообразные": ["ракообраз", "креветк", "краб", "лангуст"],
    "моллюски": ["моллюск", "мидии", "мидий", "устриц", "кальмар"],
    "орехи": ["орех", "орешк", "миндал", "фундук", "фисташ", "кешью"],
    "арахис": ["арахис"],
    "соя": ["соя", "сою", "сои", "соев"],
    "сельдерей": ["сельдер"],
    "горчица": ["горчиц"],
    "кунжут": ["кунжут"],
    "сульфиты": ["сульфит"],
    "люпин": ["люпин"],
}

# Какие слова в составе означают, что аллерген, скорее всего, пришёл оттуда
ALLERGEN_SOURCES = {
    "молоко": ["смета", "сыр", "молок", "сливк", "сливоч", "пармез", "моцарел", "маскарпоне",
               "горгонзол", "творог", "йогурт", "кефир", "пена"],
    "глютен": ["мука", "мук", "хлеб", "гренк", "сухар", "спагетти", "тесто", "печенье",
               "савоярди", "солод", "ячмен", "пшениц"],
    "яйца": ["яйц", "яиц", "желток"],
    "рыба": ["рыб", "анчоус", "лосос", "дорадо"],
    "орехи": ["орех", "амаретто", "миндал"],
    "горчица": ["горчиц"],
    "соя": ["соев"],
    "сульфиты": ["вино", "винограда"],
}

# Слова гостя -> начала слов в составе
INGREDIENT_SYNONYMS = {
    "мясо": ["говяд", "говяж", "свин", "свиные", "кур", "бекон", "мяс", "рибай", "ребра"],
    "мясной": ["говяд", "говяж", "свин", "свиные", "кур", "бекон", "мяс", "рибай", "ребра"],
    "алкоголь": ["ликер", "алкогол", "вино", "коньяк", "водк", "ром", "виски"],
    "алкогольный": ["ликер", "алкогол", "вино", "коньяк", "водк"],
    "курица": ["кур"],
    "свинина": ["свин"],
    "говядина": ["говяд", "говяж", "рибай"],
}

# Простые бытовые просьбы (не блюда): ключ -> (название заявки, признаки слов)
SERVICE_ITEMS = [
    ("water", "вода", {"вода", "воды", "воду", "водой", "воде"}, ()),
    ("cutlery", "замена приборов", set(), ("прибор", "вилк", "ложк", "нож", "ножи")),
    ("napkins", "салфетки", set(), ("салфет",)),
    ("salt", "соль", set(), ("соль", "соли", "солонк")),
    ("pepper", "перец", set(), ("перец", "перц")),
    ("sugar", "сахар", set(), ("сахар",)),
    ("ice", "лёд", set(), ("лед", "льда", "льду")),
    ("clean", "убрать со стола", set(), ("убер", "убра", "убир")),
    ("chair", "детский стул", set(), ("стул",)),
    ("menu", "меню", set(), ("меню",)),
]

PRONOUNS = {"он", "она", "оно", "его", "него", "нем", "нём", "нее", "неё", "ней", "этого", "этом", "этот",
            "эта", "эту", "это", "оно", "них", "они"}
FEATURE_TERMS = [("остр", "остр", "острое"), ("вегетариан", "вегетариан", "вегетарианское"),
                 ("постн", "вегетариан", "вегетарианское")]

YES_WORDS = {"да", "давай", "давайте", "ага", "угу", "позови", "позовите", "пожалуйста", "конечно", "хорошо", "ок"}
NO_WORDS = {"нет", "не", "неа", "спасибо", "отмена"}

THANKS_WORDS = {"спасибо", "благодарю", "спасибочки", "отлично", "супер", "понятно", "ясно", "хорошо", "ладно",
                "класс", "замечательно", "здорово", "окей", "ок"}
THANKS_FILLER = {"большое", "вам", "тебе", "огромное", "все", "ну", "а", "да", "так", "очень"}

FILLERS = {"эээ", "эм", "ну", "вот", "да", "нет", "ага", "угу", "неа", "ладно", "ммм", "хмм", "алло", "так"}

REQUEST_VERBS = ("принес", "принест", "дайт", "дай", "давай", "хочу", "хотим", "хотел", "закаж", "будем",
                 "поменя", "замен", "нужн", "нужен", "подайт", "отнес", "организ", "можно", "добавь")
# «О, Иль Лупо, отлично» сразу после совета этого вина — гость выбрал, это заказ
APPROVE_WORDS = {"отлично", "беру", "берем", "возьму", "возьмем", "супер", "подойдет", "идеально", "согласен",
                 "согласна", "годится", "пойдет", "давайте", "давай"}

# Признаки вопроса: тогда это не заказ, а запрос информации
QUESTION_WORDS = ("что", "сколько", "какой", "какая", "какое", "какие", "каких", "какую", "каким", "каком", "каков",
                  "почему", "где",
                  "расскаж", "подскаж", "посовет", "порекоменд", "рекоменд", "скаж", "узнать",
                  "состав", "цена", "стоит")
QUESTION_EXACT = {"ли", "как"}    # целым словом: «лимонад» и «какао» — не вопрос


def tail_words_differ(cats):
    """«Авторские коктейли», «Классические коктейли» — общее последнее слово; «Кофе», «Чай» — нет."""
    return len({tokens(c)[-1] if tokens(c) else c for c in cats}) > 1


def asks(toks):
    return any(t in QUESTION_EXACT for t in toks) or has_word(toks, *QUESTION_WORDS)

NUM_WORDS = {"один": 1, "одна": 1, "одну": 1, "одно": 1, "одного": 1, "два": 2, "две": 2, "двух": 2,
             "три": 3, "трех": 3, "четыре": 4, "четырех": 4, "пять": 5, "шесть": 6, "семь": 7,
             "восемь": 8, "девять": 9, "десять": 10, "пару": 2, "парочку": 2}

# чего нет в меню -> какие разделы предложить вместо (берётся первый, который есть в меню)
SUBSTITUTE_HINTS = {"суши": ["Суши", "Роллы", "Рыбное"], "ролл": ["Роллы", "Рыбное"], "сашими": ["Суши", "Рыбное"],
                    "креветк": ["Рыбное"], "морепродукт": ["Рыбное"],
                    "бургер": ["Блюдо на огне", "Мясное"], "шашлык": ["Блюдо на огне", "Мясное"],
                    "пельмен": ["Мясное", "Блюдо на огне"], "торт": ["Десерты"], "мороженое": ["Десерты"],
                    "пирожн": ["Десерты"], "борщ": ["Супы"], "солянк": ["Супы"], "окрошк": ["Супы"],
                    "щей": ["Супы"], "харчо": ["Супы"], "хачапури": ["Пиццы Кальцоне", "Неаполитанские пиццы"],
                    "пирог": ["Пиццы Кальцоне", "Неаполитанские пиццы"], "шаурм": ["Блюдо на огне"],
                    "плов": ["Блюдо на огне"], "котлет": ["Блюдо на огне"], "оливье": ["Салаты"],
                    "винегрет": ["Салаты"], "блин": ["Десерты"], "сырник": ["Десерты"]}

# оплата телефоном: NFC-метка сверху на светильнике
PAY_OFFER = ("Оплатить можно прямо сейчас телефоном: поднесите его к метке сверху на светильнике. "
             "Подсказать, как это сделать? Или позвать официанта со счётом?")
PAY_HOW = ("Разблокируйте телефон и поднесите его задней стороной к метке сверху на светильнике, почти вплотную, "
           "и подержите пару секунд. На экране откроется счёт: проверьте сумму и оплатите удобным способом. "
           "Если ничего не появилось, проверьте, что в настройках телефона включён NFC. "
           "Если не получится, скажите «позовите официанта», и он принесёт счёт.")
PAY_WAITER = "Хорошо, зову официанта и передала, что вы просите счёт. Спасибо, что выбрали нас!"
PAY_WORDS = ("оплат", "заплат", "расплат", "nfc", "энэфси", "метк", "бесконтакт", "телефоном")
# «картой» по общему началу похоже на «картофель»: при поиске блюд банковскую карту пропускаем
CARD_WORDS = {"карта", "карты", "карту", "картой", "карте", "картами", "картам", "карточкой", "карточку"}
# «а сколько бутылка?» про вино — не «Бутылочное пиво»
BOTTLE_WORDS = {"бутылка", "бутылки", "бутылку", "бутылкой", "бутылке", "бутылочку", "бутылочка", "бутылок"}

# отзыв: один короткий вопрос в конце (после счёта или вызова официанта, если уже заказывали)
REVIEW_ASK = "Пока ждёте, можно один короткий вопрос: как вам у нас, всё понравилось?"
REVIEW_GOOD = ("отлич", "хорош", "понрав", "вкусн", "супер", "класс", "замечат", "прекрасн", "здоров", "молод",
               "великолеп", "нормальн", "норм", "все хорошо", "доволь", "спасибо", "приятн", "уютн", "быстр",
               "шикарн", "восхит", "обалден", "чудесн", "бесподоб")
REVIEW_BAD = ("плох", "не понрав", "невкусн", "долго", "холодн", "пересол", "ужас", "кошмар", "грязн", "хамил",
              "груб", "недовол", "не очень", "так себе", "разочар", "медлен", "забыл", "пережар", "сыр ", "сырое")
# отзыв без вопроса Кати: «всё было очень вкусно», «передайте повару спасибо», «у вас долго несут»
REVIEW_SELF = (" было", " был ", " была", " были", "понравил", "передайте", "передай", "повар", "шеф", "несут", "несете",
               "ждем", "ждали", "у вас ")
REVIEW_QUESTION = tuple(" " + w for w in ("сколько", "какой", "какая", "какое", "какие", "посовет", "есть ли", "можно",
                                          "принес", "хочу", "хотим", "будет", "дайте", "позов", "счет", "что ", "где",
                                          "почему", "когда", "как "))
REVIEW_WANT = ("оставить отзыв", "оставлю отзыв", "написать отзыв", "сказать отзыв", "хочу отзыв", "есть отзыв",
               "пожаловаться", "жалоба", "похвалить")
REVIEW_SKIP = ("потом", "не сейчас", "не хочу", "некогда", "не буду", "отстань", "не надо", "нет времени")

# вопросы о заведении, а не о меню: отвечает официант
VENUE_WORDS = ("туалет", "уборн", "вайфа", "wifi", "вай", "интернет", "пароль", "парков", "гардероб", "курит",
               "покурит", "кальян", "зарядк", "розетк", "банкет", "брон", "забронир")

# приветствие, прощание, «кто ты»
GREET_WORDS = {"здравствуйте", "здравствуй", "привет", "приветствую", "приветик", "добрый", "доброе", "доброй"}
BYE_WORDS = {"пока", "свидания", "прощай", "прощайте", "счастливо", "доброго", "хорошего"}
GREET_FILLER = {"день", "вечер", "утро", "дня", "вечера", "ночи", "до", "всего", "вам", "тебе", "всем", "и", "а",
                "ну", "еще", "раз", "спасибо", "большое"}

# по случаю: «на компанию», «ребёнку», «что-нибудь лёгкое»
COMPANY_WORDS = ("компани", "друз", "толп")
KIDS_WORDS = ("ребен", "ребят", "дет", "малыш", "сын", "сыну", "доч")
LIGHT_WORDS = ("легк", "легон", "диет", "нежирн", "перекус")

# дополнительные слова, по которым узнаём раздел меню
CATEGORY_WORDS = {"Осеннее предложение": ["осен", "сезон"], "Соки и газировка": ["газиров", "газировк", "сок"],
                  "Фреш": ["свежевыжат"], "Ликёры": ["ликер", "ликёр"],
                  "Десерты": ["сладк", "сладен", "десерт"], "Блюдо на огне": ["огне", "огонь", "огня", "грил", "мангал", "мясн", "мяса", "мясо"],
                  "Холодные закуски": ["закуск"], "Горячие закуски": ["закуск"],
                  "Неаполитанские пиццы": ["пицц"], "Пиццы Кальцоне": ["кальцоне"],
                  "Антипасти": ["нарезк", "антипаст"], "Вино": ["вин", "вина"]}

# напитки (если их нет в меню, честно говорим и передаём просьбу официанту)
DRINK_PREFIXES = ("игрист", "просекк", "кофе", "капучин", "латте", "эспрессо", "американо", "раф", "чай", "чаю", "чая", "сок", "лимонад",
                  "морс", "пиво", "пива", "пивк", "коктейл", "виски", "водк", "водоч", "коньяк", "текил", "джин",
                  "газировк", "минерал", "смузи", "какао", "шампанск", "напит", "сидр", "глинтвейн", "тоник")
DRINK_EXACT = {"кола", "колу", "колы", "ром", "рома", "кока"}
# раздел меню — напитки, если в его названии есть такое слово («Авторские коктейли», «Кофе», «Ром»)
DRINK_CATEGORY_STEMS = ("напит", "кофе", "чай", "чаи", "лимонад", "фреш", "сок", "коктейл", "настойк", "коньяк",
                        "водк", "виски", "ром", "текил", "джин", "биттер", "вермут", "ликер", "пиво", "газиров", "бар")
STRONG_WORDS = ("покрепч", "крепк", "крепч", "крепл")
SOFT_WORDS = ("безалког", "безалкаг")


# --------------------------------------------------------------------------
# Ответ
# --------------------------------------------------------------------------

@dataclass
class Reply:
    intent: str
    text: str
    actions: list = field(default_factory=list)   # заявки официанту
    dish_ids: list = field(default_factory=list)
    ask_review: bool = False
    verbatim: bool = False    # готовая фраза ресторана («Подача»): говорить дословно, языковой моделью не пересказывать
    numbered: bool = False    # перечисление по номерам: модель его не пересказывает, даже если гость назвал раздел


def action(kind, text="", items=None):
    return {"type": kind, "text": text, "items": items or []}


class Assistant:
    def __init__(self, dishes):
        self.dishes = dishes
        self.categories = list(dict.fromkeys(d.category for d in dishes))   # в порядке меню
        # вес слова в названии: чем в меньшем числе блюд встречается, тем оно «приметнее»
        df = {}
        self.name_tokens = {}
        for d in dishes:
            toks = [t for t in tokens(d.name + " " + d.aliases) if t not in STOP and len(t) >= 3]
            self.name_tokens[d.id] = toks
            for t in set(toks):
                df[t[:6]] = df.get(t[:6], 0) + 1   # по началу слова: «картофель» и «картофелем» — одно слово
        self.df = df
        self.by_id = {d.id: d for d in dishes}
        self.by_name = {d.name.lower(): d for d in dishes}
        self.assistant_name = "помощник"   # имя из листа «Заведение», сервер ставит своё
        self.drink_cats = [c for c in self.categories if c != WINE_CATEGORY and self._drink_category(c)]

    def _drink_category(self, c):
        if any(starts(t, *DRINK_CATEGORY_STEMS) for t in tokens(c)):
            return True
        # «Осеннее предложение»: все позиции в миллилитрах и с пометкой про алкоголь (так их пишет import_menu.py)
        sel = [d for d in self.dishes if d.category == c]
        return bool(sel) and all(re.search(r"\bмл\b|\bл\b", d.volume) and "алкогол" in d.features for d in sel)

    def is_drink(self, d):
        return d.category in self.drink_cats

    # ---------- поиск блюд и категорий ----------

    def match_dishes(self, toks):
        """Возвращает список (блюдо, оценка), лучшие сверху."""
        scored = []
        for d in self.dishes:
            score = 0.0
            used = set()
            for nt in self.name_tokens[d.id]:
                for i, q in enumerate(toks):
                    if i in used or len(q) < 3 or q in STOP or q in CARD_WORDS or q in BOTTLE_WORDS or \
                            starts(q, "заказ", "закаж"):
                        continue
                    if same(q, nt):
                        # «карбонаре» ~ «карбонара» ближе, чем «сливки» ~ «сливочная»
                        k = 0
                        while k < min(len(q), len(nt)) and q[k] == nt[k]:
                            k += 1
                        score += (0.5 + 0.5 * k / max(len(q), len(nt))) / self.df[nt[:6]]
                        used.add(i)
                        break
            if score > 0:
                scored.append((d, score))
        scored.sort(key=lambda x: -x[1])
        return scored

    def best_dishes(self, toks):
        """Блюда с лучшей оценкой (несколько, если ничья)."""
        sc = self.match_dishes(toks)
        if not sc:
            return []
        top = sc[0][1]
        best = [d for d, s in sc if s >= top - 1e-9]
        if len(best) > 1:
            # «бекон»: блюдо «Бекон», а не «Пицца ... с беконом»; «тар-тар» — сам тар-тар, а не соус тар-тар
            first = [d for d in best if self.name_tokens[d.id] and
                     any(same(q, self.name_tokens[d.id][0]) for q in toks if len(q) >= 3 and q not in STOP)]
            if first:
                best = first
        if len(best) > 1:
            # «колу»: «Кока-кола» (другое название «кола») названа целиком, а «Кока-кола со льдом» — нет
            def whole(d):
                return any(nts and all(any(same(q, nt) for q in toks) for nt in nts)
                           for nts in ([t for t in tokens(x) if t not in STOP and len(t) >= 3]
                                       for x in [d.name] + d.aliases.split(",")))
            exact = [d for d in best if whole(d)]
            if exact and len(exact) < len(best):
                best = exact
        return best

    def category_tokens(self, c):
        return [t for t in tokens(c) if t not in STOP and len(t) >= 3]

    def category_hit(self, c, t):
        if any((len(t) >= 4 or len(ct) <= 4) and same(t, ct) for ct in self.category_tokens(c)):
            return True
        return len(t) >= 3 and any(t.startswith(w) or t == w for w in CATEGORY_WORDS.get(c, []))

    def match_categories(self, toks):
        hits = {c: {i for i, t in enumerate(toks) if self.category_hit(c, t)} for c in self.categories}
        cats = [c for c in self.categories if hits[c]]
        # раздел, чьи слова целиком входят в слова другого найденного раздела, лишний:
        # «горячие закуски» — не «Холодные закуски», «безалкогольные коктейли» — не «Авторские коктейли»
        return [c for c in cats if not any(hits[c] < hits[o] for o in cats)]

    # ---------- аллергены и состав ----------

    @staticmethod
    def allergen_in(tok):
        for canon, words in ALLERGEN_WORDS.items():
            if starts(tok, *words):
                return canon
        return None

    def allergen_sources(self, dish, allergen):
        comp = dish.composition.lower().replace("ё", "е")
        if allergen == "молоко":
            comp = comp.replace("кокосовое молоко", " ").replace("кокосовом молоке", " ")
        if allergen == "рыба":
            comp = comp.replace("рыбы", " рыбы")   # «уха из двух видов рыбы»: тоже рыба
        words = tokens(comp)
        found = []
        for w in words:
            if starts(w, *ALLERGEN_SOURCES.get(allergen, [])) and w not in found and w != "пена":
                found.append(w)
        return found[:3]

    def contains(self, dish, term):
        """Есть ли в блюде term. Возвращает (есть?, пояснение) или (None, '') если не ясно."""
        allergen = self.allergen_in(term)
        if allergen:
            if not dish.allergens_known:
                return None, ""
            src = self.allergen_sources(dish, allergen)
            listed = allergen in dish.allergens
            if listed or src:
                extra = f" ({', '.join(src)})" if src else ""
                return True, f"аллерген «{allergen}»{extra}"
            return False, ""
        text = (dish.composition + " " + dish.features).lower()
        orig = re.findall(r"[a-zа-яё0-9]+", text)
        stems = INGREDIENT_SYNONYMS.get(term)
        for o in orig:
            w = o.replace("ё", "е")
            if (stems and starts(w, *stems)) or (not stems and same(term, w)):
                return True, o
        return False, ""

    # ---------- главный метод ----------

    def answer(self, text, state=None):
        r = self._answer(text, state)
        if r and r.text and self.drink_cats and "блюд" in r.text:
            # «в блюде «Пина колада»» -> «в напитке «Пина колада»»
            for d in (self.by_id[i] for i in r.dish_ids if i in self.by_id):
                if self.is_drink(d):
                    for a, b in (("блюде", "напитке"), ("блюда", "напитка"), ("блюдо", "напиток")):
                        r.text = r.text.replace(f"{a} «{d.name}»", f"{b} «{d.name}»")
        return r

    def _answer(self, text, state=None):
        state = state if state is not None else {}
        want_pick = state.pop("want_pick", False)
        toks = tokens(text)
        raw_toks = list(toks)

        # гость отвечает на уточнение к заказу («Прожарка: с кровью, средняя...?»)
        if state.get("pending_order") and toks:
            return self.continue_order(text, toks, state)

        # ответ на предыдущее предложение позвать официанта
        pending = state.pop("pending", None)
        if pending == "relay" and toks and self.is_call_waiter(toks) and \
                all(t in THANKS_WORDS | THANKS_FILLER | YES_WORDS or has_word([t], "позов", "зови", "официант", "его", "просто")
                    for t in toks):
            # «Что передать?» — «спасибо, просто позови официанта»
            return self.with_review(Reply("call_waiter", "Сейчас позову официанта. Он скоро подойдёт.",
                                          [action("call_waiter", "вызов официанта")]), state, after_order=True)
        if pending == "relay" and toks and \
                not all(t in NO_WORDS | {"ничего", "надо", "нужно", "уже", "все"} for t in toks):
            # «Что передать официанту?» → «чтобы принёс пива»
            return self.relay_reply(" ".join(toks), state)
        more = state.pop("more_list", None)
        # только короткое согласие: «какие горячие закуски?» — уже новый вопрос, а не «назови остальные»
        if pending == "more_list" and more and toks and len(toks) <= 5 and \
                all(t in MORE_LIST_WORDS or starts(t, "остальн", "назов", "назв", "продолж", "дальш") for t in toks) and \
                (any(t in YES_WORDS for t in toks) or has_word(toks, "еще", "дальше", "остальн", "назов", "назв",
                                                                   "продолж", "слушаю")):
            # «Назвать остальные?» — «да», «давайте», «а какие ещё?»
            return self.say_list(more["lead"], [self.by_id[i] for i in more["ids"] if i in self.by_id], state,
                                 start=more["start"], tail=more.get("tail", ""), all_ids=more.get("all"))
        if pending == "review":
            r = self.review_reply(text, toks, state)
            if r:
                return r
        if pending == "pay_help" and len(toks) <= 7:
            # гость отказался от оплаты меткой: зовём официанта со счётом
            if any(t in ("нет", "неа", "не") for t in toks) or has_word(toks, "официант", "позов", "зови", "карт",
                                                                         "налич", "чек", "счет"):
                return self.with_review(Reply("bill", PAY_WAITER,
                                              [action("bill", "запрос счёта (гость не стал платить меткой)")],
                                              ask_review=True), state)
            if any(t in YES_WORDS or t in ("подскажи", "подскажите", "расскажи", "как", "покажи") for t in toks):
                state["pending"] = "pay_help"      # «не получилось» → зовём официанта
                return Reply("pay_help", PAY_HOW)
            if has_word(toks, "оплатил", "заплатил", "получилось", "готово", "прошло", "разбер", "сам", "сами"):
                return self.with_review(Reply("thanks", "Отлично! Спасибо, что выбрали нас!", ask_review=True), state,
                                        waiting=False)
        if pending == "suggest_waiter":
            # «пожалуйста» само по себе не согласие: «повтори, пожалуйста» — не вызов официанта
            # «давайте Нисуаз» — это заказ, а не «да, позовите»
            if any(t in YES_WORDS and t != "пожалуйста" for t in toks) and len(toks) <= 4 and \
                    not any(t in NO_WORDS or t.startswith("повтор") for t in toks) and \
                    not self.best_dishes([t for t in toks if t not in YES_WORDS]):
                return self.with_review(Reply("call_waiter", "Хорошо, зову официанта. Он скоро подойдёт.",
                                              [action("call_waiter", "вызов официанта")]), state, after_order=True)
            if any(t in NO_WORDS for t in toks) and len(toks) <= 4 and \
                    all(t in NO_WORDS | {"надо", "нужно", "зови", "зовите", "не", "пока", "ничего", "все"} for t in toks):
                # «не работает динамик» — не отказ, а жалоба: разбираем дальше
                return Reply("decline", "Хорошо. Если понадоблюсь, просто коснитесь светильника.")

        # гость сам хочет оставить отзыв или говорит его без вопроса
        r = self.spontaneous_review(text, toks, state)
        if r:
            return r

        # «спасибо», «хорошо, понятно»: просто вежливо отвечаем
        if toks and all(t in THANKS_WORDS | THANKS_FILLER for t in toks) and any(t in THANKS_WORDS for t in toks):
            thanked = any(t in ("спасибо", "благодарю", "спасибочки") for t in toks)
            return Reply("thanks", ("Пожалуйста! " if thanked else "Хорошо. ") + "Если что-то понадобится, спрашивайте.")

        # «здравствуйте», «до свидания», «кто ты?»
        r = self.small_talk(toks, state)
        if r:
            return r

        # проверка звука: «раз, два, три», «1 2 3», «меня слышно?»
        counting = {"раз", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять", "десять", "проверка",
                    "тест", "микрофон", "алло"}
        sound_check = toks and (all(t.isdigit() or t in counting for t in toks) and len(toks) >= 2 or
                                has_word(toks, "слышно", "слышишь", "слышите") and len(toks) <= 5)
        tech = has_word(toks, "динамик", "микрофон", "звук", "сломал", "глюч", "зависл") or \
            ("не" in toks and has_word(toks, "работа", "слыш", "отвеча", "говори"))
        if tech and has_word(toks, "микрофон", "слыш") and \
                not has_word(toks, "динамик", "звук", "сломал", "глюч", "зависл", "отвеча", "говори", "тих", "громк"):
            # «тест микрофона, работает или не работает?»: раз фразу распознали, микрофон работает
            return Reply("sound_check", "Слышу вас хорошо, микрофон работает. Спросите про любое блюдо "
                                        "или скажите, что вы любите.")
        if sound_check and not tech:
            return Reply("sound_check", "Слышу вас хорошо. Спросите про любое блюдо или скажите, что вы любите.")
        if tech and not self.best_dishes([t for t in toks if not t.isdigit() and t not in counting]):
            state["pending"] = "suggest_waiter"
            return Reply("tech", "Похоже, со мной что-то не так. Позвать официанта? Он поможет.",
                         [action("suggest_waiter", "")])

        # «нет, не надо», «нет, спасибо»
        if toks and toks[0] in ("нет", "не", "неа") and len(toks) <= 4 and \
                all(t in {"нет", "не", "неа", "надо", "нужно", "спасибо", "пока", "ничего", "все"} for t in toks):
            state.pop("pending", None)
            return Reply("decline", "Хорошо. Если понадоблюсь, просто коснитесь светильника.")

        # «а что-нибудь ещё?», «а другое?» после совета — новые блюда
        if state.get("shown") and len(toks) <= 5 and has_word(toks, "еще", "друг", "кроме") and \
                all(t in {"а", "что", "нибудь", "еще", "другое", "другое", "другого", "что-то", "то", "есть",
                          "посоветуете", "посоветуй", "можете", "кроме", "этого", "предложите", "ну"} for t in toks):
            r = self.suggest([d for d in self.dishes if d.available and d.category != WINE_CATEGORY and
                              not self.is_drink(d) and
                              (d.hit or d.story) and not self.allergy_hits(d, state) and
                              not any(w in d.category.lower() for w in ("соус", "гарнир", "антипаст"))],
                             state, "Ещё советую")
            if r:
                r.text = r.text.replace(" Ещё советую «", " И ещё «", 1) if r.text.count("Ещё советую") > 1 else r.text
                return r

        # «не знаю», «даже не знаю, что выбрать» — поможем выбрать
        if toks and all(t in {"не", "знаю", "даже", "что", "выбрать", "взять", "ну", "а", "я", "хм", "пока"} for t in toks) \
                and "знаю" in toks:
            return Reply("help_choose", "Давайте помогу. Что вы любите больше: мясо, рыбу или что-то лёгкое? "
                                        "Или могу посоветовать, что у нас заказывают чаще всего.")

        # туалет, вайфай, парковка — не про меню
        if has_word(toks, *VENUE_WORDS):
            state["pending"] = "suggest_waiter"
            return Reply("venue", "Это лучше спросить у официанта, он подскажет. Позвать его?",
                         [action("suggest_waiter", "")])

        # пустой звук / шум; «а из чего она?» после блюда — не шум, а вопрос про него
        meaningful = [t for t in toks if t not in STOP and len(t) >= 3 and t not in FILLERS]
        about_last = state.get("last_dish") and any(t in PRONOUNS for t in toks) and "из чего" in " ".join(toks)
        how_much = re.search(r"сколько (с нас|с меня)", " ".join(toks))    # «сколько с нас?» — это счёт
        # «11», «а пятое?» сразу после перечисления — номер пункта, а не шум
        list_num = bool(state.get("suggested")) and len(toks) <= 3 and \
            list_pick(toks, len(state["suggested"])) is not None
        if not toks or (not meaningful and len(toks) < 6 and not about_last and not how_much and not list_num):
            return self.unclear(state)

        # --- 1. вызов официанта ---
        if self.is_call_waiter(toks) and has_word(toks, "счет", "счета", "рассчит", "расчет", "расчит"):
            # «позови официанта, пусть принесёт счёт»: гость сам выбрал официанта, метку не предлагаем
            return self.with_review(Reply("bill", PAY_WAITER, [action("bill", "запрос счёта")], ask_review=True), state)
        note = self.relay_note(toks)
        if note is not None:
            # «позови официанта и передай, что я хочу вина», «попроси, чтобы принёс пива» — передаём и саму просьбу;
            # «передай, что я хочу» без продолжения — переспрашиваем, что передать
            return self.relay_reply(note, state)
        if self.is_call_waiter(toks):
            return self.with_review(Reply("call_waiter", "Сейчас позову официанта. Он скоро подойдёт.",
                                          [action("call_waiter", "вызов официанта")]), state, after_order=True)

        if self.complaint(text, toks):
            # отзыв в отчёт отсюда не пишем: «ты забыла…» и шутки уже давали ложные жалобы; решает официант
            return Reply("complaint", "Извините, пожалуйста. Сейчас позову официанта, он во всём разберётся.",
                         [action("call_waiter", f"гость недоволен: {text.strip()[:200]}")])

        if has_word(toks, "чаев"):
            state["pending"] = "suggest_waiter"
            return Reply("tips", "Чаевые можно оставить официанту, он подскажет, как удобнее. Позвать его?",
                         [action("suggest_waiter", "")])

        # «девушка не ест мясо» — это просьба о вегетарианском, а не совет про мясо
        if re.search(r"\bне (ест|ем|едим|едят|кушает|кушаю|кушаем|любит|люблю|употребля\w*) (мяс|мясн)", " ".join(toks)):
            return self.answer("Посоветуйте что-нибудь вегетарианское", state)

        # --- 2. счёт ---
        joined_all = " ".join(toks)
        bill_q = re.search(r"сколько (с нас|с меня|мы должны|я должен|я должна|всего)|сколько мы (там )?наел|"
                           r"на какую сумму", joined_all)
        if has_word(toks, "счет", "счета", "счету", "рассчит", "расчет", "расчит") or bill_q or \
                (has_word(toks, "чек") and not has_word(toks, "чем")):
            if has_word(toks, "раздел", "пополам", "отдельн", "убер", "убра", "лишн", "ошиб", "неправил", "вычерк"):
                # «разделить счёт на двоих», «уберите это из счёта»: это решает официант
                return Reply("bill", "Хорошо, позову официанта, он всё сделает со счётом.",
                             [action("bill", f"запрос счёта: {joined_all}")])
            if has_word(toks, "официант", "налич", "карт") or bill_q:
                return self.with_review(Reply("bill", PAY_WAITER, [action("bill", "запрос счёта")], ask_review=True),
                                        state)
            state["pending"] = "pay_help"
            return Reply("bill_offer", "Хорошо. " + PAY_OFFER)

        # «как оплатить телефоном?», «где метка?»
        if has_word(toks, *PAY_WORDS) and not self.best_dishes(toks):
            if any(t in CARD_WORDS for t in toks) or has_word(toks, "налич"):
                # «можно оплатить картой?» — нужен официант с терминалом
                return self.with_review(Reply("bill", PAY_WAITER, [action("bill", "запрос счёта (картой/наличными)")],
                                              ask_review=True), state)
            state["pending"] = "pay_help"
            return Reply("pay_help", PAY_HOW)

        # --- 2а. отмена заказа: «передумал», «не хочу стейк мачете» ---
        if self.is_cancel(toks) and not has_word(toks, "посовет", "порекоменд", "подскаж", "что", "какое", "какой") and \
                (state.get("orders") or has_word(toks, "заказ", "передума", "отмен") or self.best_dishes(toks)):
            return self.cancel_reply(toks, state)

        # --- 2б. что мы уже заказали (из памяти стола) ---
        joined0 = " ".join(toks)
        # «что ты передала официанту?» — повторяем, что ушло официанту
        if has_word(toks, "передал", "отправил") and ("что" in toks or "чего" in toks) and len(toks) <= 12:
            return self.orders_reply(state)
        if has_word(toks, "заказал", "заказано") or "наш заказ" in joined0 or "мой заказ" in joined0 or \
                "в заказе" in joined0 or "что заказ" in joined0:
            return self.orders_reply(state)

        # --- 3. аллергия ---
        # «в красной рыбе есть перец?», «и красную рыбу без гарнира»: «рыба» здесь часть названия, а не аллергия
        whole = self.best_dishes(toks) if not has_word(toks, "аллерг", "непереносим", "противопоказ") else []
        name_words = set(tokens(whole[0].name)) if len(whole) == 1 else set()
        in_name = lambda t: any(same(t, w) for w in name_words)
        allergens = []
        for t in toks:
            a = self.allergen_in(t)
            if a and a not in allergens and not in_name(t):
                allergens.append(a)
        # «без яиц» — про аллерген, «без гарнира» — нет
        after_bez = [toks[i + 1] for i, t in enumerate(toks[:-1]) if t == "без"]
        allergy_words = has_word(toks, "аллерг", "непереносим", "противопоказ") or \
            (allergens and has_word(toks, "нельзя")) or \
            any(self.allergen_in(t) and not in_name(t) for t in after_bez)
        # слова-аллергены не должны путать поиск блюда («орехи» ~ «орехами» в названии)
        dtoks = [t for t in toks if not self.allergen_in(t) or in_name(t)]
        if has_word(toks, "что", "нибудь", "чего"):
            # «есть что-то без сыра?» — ищут блюда БЕЗ сыра, а не «Сыр фри»
            dtoks = [t for i, t in enumerate(dtoks) if not (i and dtoks[i - 1] == "без")]

        # анкеры «к стейку» (сочетание), их не считаем искомым блюдом
        anchor = set()
        for i, t in enumerate(dtoks):
            if t == "к" and i + 1 < len(dtoks):
                anchor.add(dtoks[i + 1])
        cats = self.match_categories(dtoks)
        sections = state.pop("sections", None)
        if sections and len(cats) > 1 and any(c in sections for c in cats):
            cats = [c for c in cats if c in sections]     # «Коктейли у нас авторские, …» — «авторские»
        if WINE_CATEGORY in cats and "Десерты" in cats:
            cats.remove("Десерты")      # «сладкое вино» — про вино
        cat_tokens = {t for t in dtoks for c in cats if self.category_hit(c, t)}
        dish_toks = [t for t in dtoks if t not in anchor and t not in cat_tokens]
        found = self.best_dishes(dish_toks)
        if not found and cats:
            # слово совпало и с названием, и с категорией («пицца»): ищем уже с ним
            found = self.best_dishes([t for t in dtoks if t not in anchor]) if len(cats) == 1 and \
                len([d for d in self.dishes if d.category == cats[0]]) == 1 else []
        # «какое у вас красное вино?» — про раздел «Вино», а не про «Красную рыбу»;
        # «что у вас острое?» — про острые блюда, а не про «Кальцоне с острыми колбасками»
        marks = [p for p, _, _ in FEATURE_TERMS] + ["пикантн"]
        if WINE_CATEGORY in cats:
            marks += [p for p, _ in WINE_STYLES]
        if found and any(starts(t, *marks) for t in dish_toks):
            other = self.best_dishes([t for t in dish_toks if not starts(t, *marks)])
            if not other:
                found = []
            elif not set(d.id for d in found) <= set(d.id for d in other):
                found = other
        if len(found) > 1 and cats:
            # «пицца пепперони»: из равных по названию берём блюдо из названного раздела
            inside = [d for d in found if d.category in cats]
            if inside:
                found = inside
        if found and cats and all(c in self.drink_cats for c in cats) and \
                not any(d.category in cats for d in found):
            found = []      # «чёрный чай» — про чай, а не про картофель с чёрной солью
        if len(found) > 1 and len(dtoks) < len(toks):
            # «цезарь с креветками»: здесь «креветки» — часть названия, а не аллерген
            full = self.best_dishes([t for t in toks if t not in anchor and t not in cat_tokens])
            if len(full) == 1:
                found = full
        if len(found) > 1 and cat_tokens:
            # «ролл с тунцом»: из равных берём то, где в названии есть и «ролл»
            full = self.best_dishes([t for t in dtoks if t not in anchor])
            if len(full) == 1 and full[0] in found:
                found = full
        if len(found) > 1 and state.get("last_dish") in [d.id for d in found]:
            found = [self.by_id[state["last_dish"]]]     # «стейк» сразу после стейка Мачете — это Мачете
        dish = found[0] if len(found) == 1 else None
        ambiguous = found if len(found) > 1 else []

        # «сколько стоит борщ?», «а хачапури?» — такого блюда нет, а не «прошлое блюдо»
        if not found and not cats:
            left = [t for t in dtoks if t not in STOP and len(t) >= 3]
            if any(starts(t, k) for t in left for k in SUBSTITUTE_HINTS):
                return self.not_in_menu(left, state)

        # «расскажи про первое / второе» — из последнего совета
        n_sugg = len(state.get("suggested") or [])
        pick_i = list_pick(toks, n_sugg) if not found and n_sugg else None
        if pick_i is not None and cats and \
                getattr(self.by_id.get(state["suggested"][pick_i]), "category", None) not in cats:
            pick_i = None   # «хотел бы 1 вариант салата» после списка супов — не «первый суп»
        # «11», «а одиннадцатое?», «пиццу номер 11» сразу после перечисления — тоже про этот пункт
        bare_pick = pick_i is not None and len(toks) <= 4 and \
            all(t in LIST_PICK_FILLER or t in cat_tokens or list_pick([t], n_sugg) is not None for t in toks)
        if not found and n_sugg and (bare_pick or has_word(toks, "расскаж", "про", "подробн", "како", "сколько",
                                                              "стоит", "цен", "состав", "вход", "грам", "вес", "чего")) \
                and not (bare_pick and has_word(toks, "хочу", "давай", "можно")):
            if pick_i is not None:
                dish = self.by_id.get(state["suggested"][pick_i])
                cats = []
        elif not found and state.get("suggested") and len(toks) <= 6 and not asks(toks) and \
                (has_word(toks, *REQUEST_VERBS) or any(t in APPROVE_WORDS or t == "пожалуйста" for t in toks)) and \
                not self.is_cancel(toks):
            # «давайте второе», «хочу третье», «давай 11» после перечисления по номерам — заказ этого блюда
            if pick_i is not None:
                pick = self.by_id.get(state["suggested"][pick_i])
                r = pick and self.request_reply(f"хочу {pick.name}", tokens(f"хочу {pick.name}"), state)
                if r:
                    return self.remember(r, state, pick)

        # контекст «а сколько стоит?»: берём прошлое блюдо
        joined = " ".join(toks)
        comp_marker = has_word(toks, "состав", "ингредиент", "внутри") or "из чего" in joined or \
            "что входит" in joined or bool(re.search(r"что (в|во) \w+", joined))
        info_marker = comp_marker or "почем" in toks or has_word(toks, "стоит", "цен", "сколько", "вес", "грамм",
                                              "готов", "калор", "ккал")
        pronoun_used = False
        last = self.by_id.get(state.get("last_dish"))
        same_cat = bool(last) and cats == [last.category]      # «сколько штук в ролле?» после ролла
        # «а антипасти что это?» — раздел назван прямо: это про раздел, а не про прошлое блюдо;
        # «это сырое мясо?» после тар-тара — про тар-тар
        cat_named = any(same(t, w) for c in cats for w in tokens(c) if len(w) >= 4 for t in toks)
        if not dish and not ambiguous and state.get("last_dish") and \
                ((info_marker and (not cats or same_cat)) or
                 (any(t in PRONOUNS for t in toks) and (not cat_named or same_cat))):
            dish = self.by_id.get(state["last_dish"])
            pronoun_used = dish is not None

        # «можно Нисуаз без яйца?», «не люблю кинзу, можно без неё?» — просьба убрать ингредиент, а не заказ
        # и не аллергия: это решает кухня
        mod = re.search(r"\bбез (\w+)", joined)
        mod_dish = dish or (last if mod and mod.group(1) in PRONOUNS | {"нее", "него", "них", "этого"} else None)
        if mod and mod_dish and not has_word(toks, "аллерг", "непереносим", "противопоказ", "нельзя") and \
                (has_word(toks, "можно", "сделат", "сделает", "приготов", "получит", "реально") or "?" in text) and \
                not has_word(toks, "есть", "какие", "какое", "какой", "посовет", "порекоменд"):
            what = "этого" if mod.group(1) in PRONOUNS | {"нее", "него", "них", "этого"} else mod.group(1)
            state["pending"] = "suggest_waiter"
            return self.remember(Reply("modify", f"Приготовить «{mod_dish.name}» без {what} может только кухня, "
                                                 "официант уточнит. Позвать его?",
                                       [action("suggest_waiter", "")], [mod_dish.id]), state, mod_dish)

        known_allergens = state.get("allergens", [])
        if allergy_words and not allergens and known_allergens and \
                has_word(toks, "посовет", "порекоменд", "предлож", "взять", "выбрат", "можно", "подойд"):
            # «что посоветуете с учётом аллергии?»: аллергию гость уже назвал, советы её учитывают
            allergy_words = False
        elif allergy_words and not allergens and known_allergens:
            allergens = list(known_allergens)
        # «можно мне цезарь?» после слов об аллергии — это вопрос, можно ли, а не заказ
        if known_allergens and not allergy_words and (dish or ambiguous) and \
                has_word(toks, "можно", "подойд", "безопасн", "нельзя") and not has_word(toks, "принес", "давай", "хочу"):
            if ambiguous and not dish:
                names = join_names([d.name for d in ambiguous[:3]])
                return Reply("clarify", f"Уточните, пожалуйста, какое блюдо: {names}?")
            r = self.allergy_reply(toks, list(known_allergens), dish, [])
            return self.remember(r, state, dish)

        if allergy_words:
            if allergens and has_word(toks, "аллерг", "непереносим", "нельзя", "противопоказ"):
                known = state.setdefault("allergens", [])
                for a in allergens:
                    if a not in known:
                        known.append(a)
            r = self.allergy_reply(toks, allergens, dish, ambiguous)
            if r:
                return self.remember(r, state, dish)

        # --- 4. заказ / бытовые просьбы ---
        # «заменили чувствительность» — рассказ о прошлом, а не просьба «замените»
        req_toks = [t for t in toks if not (starts(t, "замен", "поменя") and t.endswith(("ли", "ла", "л", "ло")))]
        request_mode = has_word(req_toks, *REQUEST_VERBS) and not asks(toks)
        if not request_mode and len(toks) <= 3 and self.match_service(toks, toks) and \
                not asks(toks) and not has_word(toks, "есть", *KIDS_WORDS):
            request_mode = True     # «и салфетки», «ещё воды»
        # «два капучино», «борщ, пожалуйста» — тоже заказ
        if found and not asks(toks) and \
                (any(t in NUM_WORDS and not any(t in tokens(d.name) for d in found) for t in toks) or
                 "пожалуйста" in toks or
                 (toks[0] in ("и", "еще") and state.get("orders"))):     # «и капучино» после заказа
            request_mode = True
        if dish and not request_mode and want_pick and dish.category in self.drink_cats and len(toks) <= 4 and \
                not asks(toks) and not self.is_cancel(toks):
            # «Хочу кофе» — «Какой?» — «Капучино»: гость выбрал, это заказ
            r = self.request_reply(f"хочу {dish.name}", tokens(f"хочу {dish.name}"), state)
            if r:
                return self.remember(r, state, dish)
        if dish and not request_mode and dish.id in state.get("suggested", []) and len(toks) <= 6 and \
                any(t in APPROVE_WORDS for t in toks) and "?" not in text and \
                not asks(toks) and not self.is_cancel(toks):
            # «О, Иль Лупо, отлично» после совета: гость выбрал из предложенного
            r = self.request_reply(f"хочу {dish.name}", tokens(f"хочу {dish.name}"), state)
            if r:
                return self.remember(r, state, dish)
        if request_mode or (has_word(toks, "заказ") and has_word(toks, "хотим", "хочу", "готовы", "сделать")):
            r = self.request_reply(text, toks, state)
            if r:
                wish = re.search(r"\bбез \w+(?: \w+)?", joined)
                if wish and r.intent == "order" and r.actions and r.actions[0]["type"] == "order":
                    # «красную рыбу без гарнира»: пожелание уходит официанту вместе с заказом
                    r.actions[0]["text"] += f" | {wish.group(0)}"
                    r.text = r.text.replace("Он подойдёт", f"Отметила: {wish.group(0)}. Он подойдёт", 1)
                return self.remember(r, state, dish)
            last = self.by_id.get(state.get("last_dish"))
            rest = [t for t in toks if len(t) >= 3 and t not in STOP and t not in FILLERS and t not in PRONOUNS and
                    not starts(t, *REQUEST_VERBS, "закаж", "передай", "оформ", "беру", "официант", "отлич",
                               "хорош", "ладн", "тогда", "пожалуйста", "его", "него")]
            if not found and last and not rest and \
                    has_word(toks, "закаж", "передай", "оформ", "давай", "хочу", "беру", "будем", "буду"):
                # «закажи, пожалуйста» сразу после рассказа о блюде или вине
                r = self.request_reply(f"хочу {last.name}", tokens(f"хочу {last.name}") + toks, state)
                if r:
                    return self.remember(r, state, last)
            if ambiguous:
                # «можно мне цезарь?»: цезарей два — спрашиваем, какой
                names = join_names([d.name for d in ambiguous[:3]])
                return Reply("clarify", f"Какой именно: {names}?", [], [d.id for d in ambiguous[:3]])

        last = self.by_id.get(state.get("last_dish"))
        if not found and last and last.category == WINE_CATEGORY and has_word(toks, "бокал", "бутыл") and \
                has_word(toks, "закаж", "заказа", "принес", "принест", "давай", "хочу", "хотим", "налей", "можно") and \
                not self.is_cancel(toks) and "?" not in text:
            # «можешь заказать бокальчик такого» сразу после совета вина — это заказ того вина
            r = self.request_reply(f"хочу {last.name}", tokens(f"хочу {last.name}"), state)
            if r:
                if r.intent == "order" and r.actions and r.actions[0]["type"] == "order":
                    size = "бутылка" if has_word(toks, "бутыл") else "бокал"
                    r.actions[0]["text"] += f" | {size}"
                    r.text = r.text.replace("Он подойдёт", f"{size.capitalize()}. Он подойдёт", 1)
                return self.remember(r, state, last)

        # --- 4а. вино к блюду («какое вино к тар-тару?») ---
        if has_word(toks, "вин", "бокал", "выпит", "запит") and not (dish and dish.category == WINE_CATEGORY):
            r = self.wine_pairing(toks, dish, ambiguous, pronoun_used, state)
            if r:
                return r

        # --- 4б. напитки, которых нет в меню ---
        drink = self.drink_word(dtoks)
        any_drink = has_word(dtoks, "выпит", "попит") and not dish
        sparkling_q = drink and starts(drink, "игрист", "просекк", "шампан")
        if self.drink_cats and not found and not dish and not sparkling_q:
            r = self.bar_overview(toks, dtoks, drink, any_drink)
            if r:
                return r
        if (drink or any_drink) and not found and \
                (sparkling_q or not any(d.category == "Напитки" or self.is_drink(d) for d in self.dishes)):
            state["pending"] = "suggest_waiter"
            wine = " Из вина могу подсказать, что взять к блюду." if any(d.wine for d in self.dishes) else ""
            wines = [d for d in self.dishes if d.category == WINE_CATEGORY and d.available]
            if drink and starts(drink, "игрист", "просекк", "шампан"):
                sparkling = [d for d in wines if "игрист" in d.composition.lower()]
                if sparkling:
                    state.pop("pending", None)
                    return self.suggest(sparkling, state, "Из игристого советую", 2)
                pick = self.pick(wines, state, 2)
                return Reply("no_drinks", "Игристого вина в нашей карте нет. Из тихих вин советую " +
                             join_names([f"«{d.name}»" for d in pick]) + ", а остальные напитки подскажет "
                             "официант. Позвать его?", [action("suggest_waiter", "")], [d.id for d in pick])
            if any_drink and not drink and wines:
                pick = self.pick(wines, state, 2)
                wine = (f" Из вина советую {join_names([f'«{d.name}»' for d in pick])}, а если скажете, "
                        "к какому блюду, подберу пару.")
            return Reply("no_drinks", "Барной карты в моей базе пока нет, по напиткам подскажет официант." + wine +
                         " Позвать официанта?", [action("suggest_waiter", "")])

        # --- 5. вопросы про блюдо ---
        if has_word(toks, "отлича", "разниц", "сравн"):
            # «чем отличается цезарь с курицей от цезаря с креветками»: ищем каждое блюдо в своей половине
            pair = []
            ctoks = [t for t in toks if t not in anchor]   # здесь «креветки» — часть названия, а не аллерген
            for part in re.split(r"\s(?:от|или|и)\s", " ".join(ctoks)):
                best = self.best_dishes(tokens(part))
                if len(best) == 1 and best[0] not in pair:
                    pair.append(best[0])
            if len(pair) < 2:
                pair = []
                for d, _ in self.match_dishes(ctoks):
                    if d not in pair:
                        pair.append(d)
            if len(pair) >= 2:
                a, b = pair[:2]
                about = lambda d: self.pitch(d) or f"В составе: {d.composition}."
                t = f"«{a.name}»: {about(a)} А «{b.name}»: {about(b)}"
                state["compared"] = [a.id, b.id]
                return self.remember(Reply("compare", t, [], [a.id, b.id], verbatim=True), state, None)

        pair = [self.by_id[i] for i in state.get("compared", []) if i in self.by_id]
        pick_words = ("вкусн", "лучш", "выбрат", "посовет", "какой", "какое", "какую", "что", "а", "из", "них", "двух",
                      "ты", "вы", "бы", "взял", "сам", "тебе", "вам", "нрав", "больше")
        if pair and not dish and not ambiguous and len(toks) <= 5 and all(starts(t, *pick_words) for t in toks) and \
                has_word(toks, "вкусн", "лучш", "выбрат", "посовет", "какой", "какое", "какую", "нрав"):
            # «какой вкуснее?» сразу после сравнения двух блюд
            state.pop("compared", None)
            best = next((d for d in pair if d.hit), pair[0])
            other = pair[1] if best is pair[0] else pair[0]
            why = " Его гости заказывают чаще." if best.hit and not other.hit else ""
            state["last_dish"] = best.id
            return Reply("recommend", f"Я бы выбрала «{best.name}».{why} Но если вам ближе "
                                      f"{other.name[:1].lower() + other.name[1:]}, тоже не ошибётесь.", [], [best.id, other.id])

        if has_word(toks, "быстр", "долго", "ждать", "минут") and not dish and not ambiguous and has_word(toks, "что"):
            rec = self.recommend_reply(toks, dtoks, dish_toks, cats, found, anchor, dish, state)   # «что быстро?»
            if rec:
                return rec
        if has_word(toks, "быстр", "долго", "ждать", "минут"):
            name = f"блюда «{dish.name}»" if dish else "блюд"
            state["pending"] = "suggest_waiter"
            return Reply("cook_time", f"Точного времени приготовления {name} в моей базе нет. "
                                      "Обычно быстрее всего подают салаты и холодные закуски, "
                                      "а сколько ждать сегодня, скажет официант. Позвать его?",
                         [action("suggest_waiter", "")], [dish.id] if dish else [])

        if has_word(toks, "калор", "ккал", "белк", "углевод", "бжу", "жирност"):
            return self.no_data(dish, ambiguous, state)

        if has_word(toks, "готов", "приготов", "прожарк", "жарят", "варят", "рецепт", "делают", "делается"):
            r = self.need_dish(dish, ambiguous, state, "как готовится")
            if r:
                return r
            return self.remember(Reply("cooking", self.avail_prefix(dish) +
                                       (dish.cooking or "В базе нет описания приготовления этого блюда. "
                                        "Могу позвать официанта.")), state, dish)

        if comp_marker:
            r = self.need_dish(dish, ambiguous, state, "состав")
            if r:
                return r
            if dish.category == WINE_CATEGORY:
                return self.remember(Reply("composition", f"Вино «{dish.name}»: {dish.composition}."), state, dish)
            # «что в карбонаре и сколько она стоит?» — отвечаем на оба вопроса
            cost = f" Стоит {price_words(dish)}." if has_word(toks, "стоит", "стоим", "цена", "цену", "почем") else ""
            return self.remember(Reply("composition",
                                       f"В составе {'напитка' if self.is_drink(dish) else 'блюда'} «{dish.name}»: "
                                       f"{dish.composition}." + cost +
                                       self.avail_suffix(dish)), state, dish)

        if has_word(toks, "истори", "расскаж", "легенд", "интересн") or (dish and "что такое" in joined):
            if not dish and not ambiguous:
                left = [t for t in dtoks if t not in STOP and len(t) >= 3 and
                        not starts(t, "расскаж", "истори", "интересн", "легенд", "про")]
                if left and cats:
                    # «расскажи, какие салаты есть», «расскажи про красное вино»: это про раздел меню
                    rec = self.recommend_reply(toks, dtoks, dish_toks, cats, found, anchor, dish, state)
                    if rec:
                        return self.remember(rec, state, dish)
                if left:
                    return self.out_of_scope(state)
            r = self.need_dish(dish, ambiguous, state, "рассказать")
            if r:
                return r
            if dish.story:
                text = dish.story if dish.category == WINE_CATEGORY else self.pitch(dish)
                return self.remember(Reply("story", text, verbatim=True), state, dish)
            return self.remember(Reply("story", f"Истории про блюдо «{dish.name}» в базе пока нет. "
                                       "Могу рассказать, как оно готовится."), state, dish)

        if dish and has_word(toks, "штук", "кусоч", "кусков") and "штук" not in dish.name:
            vol = f" Порция: {say_volume(dish.volume)}." if dish.volume else ""
            return self.remember(Reply("weight", f"Сколько кусочков в блюде «{dish.name}», в моей базе не указано."
                                       + vol + " Официант подскажет точно."), state, dish)
        if has_word(toks, "грамм", "вес", "весит", "объем", "миллилитр", "порци", "больш", "размер", "маленьк") and \
                not has_word(toks, "стоит", "цен", "стоимост"):
            r = self.need_dish(dish, ambiguous, state, "вес")
            if r:
                return r
            if dish.volume:
                per = f" Цена {price_words(dish)}." if dish.price_per else ""
                return self.remember(Reply("weight", f"{'Объём' if self.is_drink(dish) else 'Порция блюда'} "
                                                     f"«{dish.name}»: {say_volume(dish.volume)}." +
                                           per + self.avail_suffix(dish)), state, dish)
            return self.no_data(dish, ambiguous, state)

        if has_word(toks, "стоит", "цен", "стоимост", "сколько") or "почем" in toks:   # «почему» — не цена
            same_price = self.category_price(cats) if not dish else None
            if same_price:
                return same_price
            r = self.need_dish(dish, ambiguous, state, "цена")
            if r:
                return r
            if dish.price_per:
                vol = f" за {say_volume(dish.price_per)}" + (f", порция {say_volume(dish.volume)}" if dish.volume else "")
            else:
                vol = f" за {say_volume(dish.volume)}" if dish.volume else ""
            note = f" {say_volume(dish.price_note)}" if dish.price_note else ""
            return self.remember(Reply("price", f"{dish.name}: {rub(dish.price)}{vol}.{note}" +
                                       self.avail_suffix(dish)), state, dish)

        # --- 6. «есть ли в блюде X» ---
        if dish:
            term = self.leftover_term([t for t in toks if t not in anchor], dish)
            feature_q = bool(term) and any(term.startswith(p) for p, _, _ in FEATURE_TERMS)
            if term and (has_word(toks, "есть", "содерж", "добавля", "кладут", "входит") or pronoun_used or feature_q):
                for prefix, feat, label in FEATURE_TERMS:
                    if term.startswith(prefix):
                        if feat in dish.features:
                            t = f"Да, блюдо «{dish.name}» у нас отмечено как {label}."
                        else:
                            t = f"Нет, блюдо «{dish.name}» не отмечено как {label}."
                        return self.remember(Reply("contains", t), state, dish)
                has, why = self.contains(dish, term)
                if self.allergen_in(term):
                    canon = self.allergen_in(term)
                    if has is None:
                        t = (f"Точного состава блюда «{dish.name}» в моей базе нет, про аллерген «{canon}» "
                             "лучше спросить официанта. Позвать его?")
                        return self.remember(Reply("contains", t, [action("suggest_waiter", "")]), state, dish)
                    if has:
                        t = f"Да, в блюде «{dish.name}» есть {why}. {DISCLAIMER}"
                    else:
                        t = (f"По нашей базе, в блюде «{dish.name}» аллергена «{canon}» нет. "
                             f"Аллергены блюда: {', '.join(dish.allergens) or 'не указаны'}. {DISCLAIMER}")
                    return self.remember(Reply("contains", t),
                                         state, dish)
                if has:
                    extra = ""
                    if "алкогол" in term and "алкогол" in dish.features:
                        extra = " Блюдо содержит алкоголь."
                    t = f"Да, в блюде «{dish.name}» есть: {why}.{extra}"
                else:
                    t = (f"Нет, по нашей базе «{term}» в составе блюда «{dish.name}» не указано. "
                         f"Состав: {dish.composition}.")
                return self.remember(Reply("contains", t), state, dish)

            # есть ли у вас X (наличие)
            if has_word(toks, "есть", "имеется", "бывает", "подаете", "готовите") or "у вас" in " ".join(toks):
                if dish.available and dish.story and dish.category != WINE_CATEGORY:
                    return self.remember(Reply("availability", f"Да, «{dish.name}» есть. " + self.pitch(dish),
                                               verbatim=True),
                                         state, dish)
                return self.remember(Reply("availability", self.availability_text(dish)), state, dish)

        if ambiguous and has_word(toks, "есть", "имеется"):
            names = join_names([d.name for d in ambiguous[:3]])
            return Reply("clarify", f"Уточните, пожалуйста, какое блюдо: {names}?")

        # --- 7. рекомендации и списки ---
        rec = self.recommend_reply(toks, dtoks, dish_toks, cats, found, anchor, dish, state)
        if rec:
            return self.remember(rec, state, dish)

        # --- 8. «есть ли у вас X», а X нет в меню ---
        if has_word(toks, "есть", "имеется", "бывает", "подаете", "готовите") or "у вас" in " ".join(toks):
            left = [t for t in dtoks if t not in STOP and len(t) >= 3]
            if left:
                return self.not_in_menu(left, state)

        # --- 9. просто назвали блюдо ---
        if dish and dish.story and dish.available and dish.category != WINE_CATEGORY:
            # гость просто назвал блюдо («тар-тар?»): отвечаем, как официант, фразой из «Подачи»
            return self.remember(Reply("dish_info", self.pitch(dish), verbatim=True), state, dish)
        if dish and dish.category == WINE_CATEGORY:
            # «Ленс Мозер, что это?»: про вино — сорт, стиль, страна, а не «состав и приготовление»
            glass = "150" in dish.volume
            t = f"{dish.name}: {dish.composition}. {rub(dish.price)} за {'бокал' if glass else 'бутылку'}."
            if dish.story:
                t += " " + dish.story.strip()
            return self.remember(Reply("dish_info", t + self.avail_suffix(dish)), state, dish)
        if dish:
            vol = f", {say_volume(dish.volume)}" if dish.volume else ""
            return self.remember(Reply("dish_info", f"{dish.name}: {price_words(dish)}{vol}. "
                                       "Могу рассказать про состав, приготовление или историю блюда." +
                                       self.avail_suffix(dish)), state, dish)

        return self.out_of_scope(state)

    # ---------- вспомогательные ответы ----------

    def allergy_hits(self, dish, state):
        if not dish.allergens_known:
            return []
        return [a for a in state.get("allergens", []) if a in dish.allergens or self.allergen_sources(dish, a)]

    def allergy_warning(self, dish, state):
        hits = self.allergy_hits(dish, state)
        if not hits:
            return ""
        return (f"Обратите внимание: в блюде «{dish.name}» есть {join_names([f'«{a}»' for a in hits])}, "
                "а вы говорили об аллергии.")

    def orders_reply(self, state):
        orders = state.get("orders", [])
        asked = state.get("asked", [])      # просьбы без блюда: кофе, салфетки
        if not orders and not asked:
            return Reply("orders", "Через меня заказов пока не было. Если заказывали у официанта, он подскажет.")
        total = {}
        for o in orders:
            total[o["name"]] = total.get(o["name"], 0) + o["qty"]
        listed = [f"{n}, {portions(q)}" if q > 1 else n for n, q in total.items()]
        listed += [a for a in asked if a not in listed]
        return Reply("orders", f"Через меня вы передали официанту: {join_names(listed)}.")

    def remember(self, reply, state, dish):
        if dish is not None:
            warn = self.allergy_warning(dish, state)
            if warn and reply.intent not in ("allergy", "contains") and warn not in reply.text:
                reply.text += " " + warn
            state["last_dish"] = dish.id
            if dish.id not in reply.dish_ids:
                reply.dish_ids.append(dish.id)
        if any(a["type"] == "suggest_waiter" for a in reply.actions):
            state["pending"] = "suggest_waiter"
        return reply

    def with_review(self, reply, state, after_order=False, waiting=True):
        """Ненавязчиво спросить отзыв: один раз за посадку; при вызове официанта — только если уже что-то заказали
        (в начале ужина спрашивать «всё ли понравилось» рано)."""
        if state.get("review_asked") or (after_order and not state.get("orders")):
            return reply
        state["review_asked"] = True
        state["pending"] = "review"
        state["review_source"] = "after_waiter" if after_order else "after_bill"
        reply.text += " " + (REVIEW_ASK if waiting else REVIEW_ASK.replace("Пока ждёте, можно", "Можно"))
        return reply

    @staticmethod
    def review_wish_only(toks):
        """«Ты забыла попросить отзыв», «я бы хотел оставить отзыв»: гость хочет дать отзыв, но самой оценки нет."""
        if not has_word(toks, "отзыв"):
            return False
        rest = [t for t in toks if not starts(t, "отзыв", "забыл", "попрос", "спрос", "остав", "хоч", "хотел", "сказ",
                                              "дать", "мож", "мог", "напис", "ты", "я", "мы", "бы", "вы", "у", "меня",
                                              "нас", "а", "и", "же", "ну", "вот", "еще", "кстати", "пожалуйста")]
        return not rest

    def spontaneous_review(self, text, toks, state):
        """Отзыв, который гость говорит сам, без вопроса Кати. Строгие признаки: оценка (вкусно, долго...)
        плюс слово о прошедшем («было», «понравилось», «передайте повару»), и это не вопрос и не заказ."""
        low = " " + " ".join(toks) + " "
        if any(w in low for w in REVIEW_WANT) or self.review_wish_only(toks) or \
                (has_word(toks, "отзыв") and has_word(toks, "остав", "сказ", "дать")):
            state["pending"] = "review"
            state["review_source"] = "spontaneous"
            return Reply("review_wait", "С радостью послушаю. Расскажите, как вам у нас?")
        if len(toks) < 3 or "?" in text or any(w in low for w in REVIEW_QUESTION):
            return None
        if not any(w in low for w in REVIEW_SELF) or not any(w in low for w in REVIEW_GOOD + REVIEW_BAD):
            return None
        if has_word(toks, "официант", "администратор") and \
                not any(w in low for w in REVIEW_GOOD + REVIEW_BAD if w != "спасибо"):
            return None     # «спасибо, передай официанту» — просьба к официанту, а не отзыв
        state["review_source"] = "spontaneous"
        return self.review_reply(text, toks, state)

    def review_reply(self, text, toks, state):
        """Ответ гостя на вопрос об отзыве. None — гость спросил о другом, отвечаем как обычно."""
        low = " ".join(toks) + " "
        if self.review_wish_only(toks):
            state["pending"] = "review"
            state.setdefault("review_source", "spontaneous")
            return Reply("review_wait", "С радостью послушаю. Расскажите, как вам у нас?")
        if (has_word(toks, "пробова", "попробова", "ели", "поел", "принесли", "рано") or "ел" in toks) and \
                ("не" in toks or "еще" in toks or "рано" in low):
            # «пока ещё ничего не пробовал»: спросим в другой раз, это не отзыв
            state["review_asked"] = False
            state.pop("review_source", None)
            return Reply("decline", "Тогда спрошу позже. Приятного аппетита!")
        if any(w in low for w in REVIEW_SKIP) or (toks and all(t in ("нет", "неа", "не") for t in toks)):
            return Reply("decline", "Хорошо, не буду отвлекать. Приятного отдыха!")
        bad = any(w in low for w in REVIEW_BAD)
        good = any(w in low for w in REVIEW_GOOD) and not bad
        question = has_word(toks, "сколько", "какой", "какая", "какое", "какие", "посовет", "есть", "где", "можно",
                            "принес", "как", "оплат", "позов", "счет", "что", "расскаж", "подскаж", "почему") \
            or "?" in text or bool(self.match_categories(toks)) \
            or bool(self.best_dishes(toks)) and not (good or bad)
        if question and not (good or bad):
            return None
        if not (good or bad) and len(toks) < 2:
            return None
        note = text.strip()[:300]
        src = state.pop("review_source", "after_bill")
        if bad:
            act = [dict(action("review", f"НЕДОВОЛЕН: {note}"), feedback=note, source=src)]
            if len([t for t in toks if t not in ("нет", "не", "а", "ну", "очень", "мне", "все", "вообще")]) <= 1 and \
                    not state.get("review_detail"):
                # «нет, не понравилось»: спросим, что именно, — иначе ресторану нечего исправлять
                state["review_detail"] = True
                state["pending"] = "review"
                state["review_source"] = src
                return Reply("review", "Мне очень жаль. Расскажите, пожалуйста, что именно было не так? Я передам.",
                             act)
            if has_word(toks, "официант", "обслуж", "персонал", "администрат", "менеджер", "хамил", "груб"):
                # жалоба на персонал: только в отчёт собственнику, в приложение официанта не отправляем
                # (решение Андрея 2026-10-24)
                act[0]["private"] = True
                return Reply("review", "Мне очень жаль. Я передала ваш отзыв руководству ресторана, "
                                       "его обязательно разберут. Спасибо, что сказали честно.", act)
            return Reply("review", "Мне очень жаль. Я передала ваши слова, к вам подойдёт официант "
                                   "и постарается всё исправить. Спасибо, что сказали честно.", act)
        if good:
            return Reply("review", "Спасибо, очень приятно! Передам команде, им будет радостно.",
                         [dict(action("review", f"доволен: {note}"), feedback=note, source=src)])
        return Reply("review", "Спасибо, передала ваш отзыв.",
                     [dict(action("review", f"отзыв: {note}"), feedback=note, source=src)])

    @staticmethod
    def is_cancel(toks):
        """«передумал», «отмени», «не хочу стейк», «уберите карбонару из заказа»."""
        if has_word(toks, "передума", "отмен", "отмените", "убер", "убра", "вычерк"):
            return True
        return any(t == "не" and i + 1 < len(toks) and starts(toks[i + 1], "хочу", "хотим", "надо", "нужн", "буд")
                   for i, t in enumerate(toks))

    def cancel_reply(self, toks, state):
        orders = state.get("orders", [])
        ordered = {o["dish_id"]: o["name"] for o in orders}
        mentioned = self.best_dishes([t for t in toks if not self.allergen_in(t)]) or self.best_dishes(toks)
        named = [d for d in mentioned if d.id in ordered]
        if mentioned and not named and len(mentioned) == 1:
            return Reply("order_cancel", f"Хорошо, {mentioned[0].name} не заказываю.", [], [mentioned[0].id])
        explicit = has_word(toks, "передума", "отмен", "убер", "убра", "вычерк")
        other = [t for t in toks if len(t) >= 3 and t not in STOP and t not in FILLERS and t not in PRONOUNS and
                 not starts(t, "надо", "нужн", "хоч", "хотим", "буд", "заказ", "послед", "пожалуйста", "спасибо",
                            "лучше", "тогда", "пока", "ничего", "все", "давай", "ладн", "наверн")]
        if not mentioned and not explicit and other:
            # «нет, кофе не надо»: отказ от того, чего нет в заказе, — заказанный Цезарь не трогаем
            return Reply("decline", "Хорошо, не надо.")
        if not orders:
            return Reply("order_cancel", "Через меня заказов пока не было, отменять нечего. "
                                         "Если заказывали у официанта, я могу его позвать. Позвать?",
                         [action("suggest_waiter", "")])
        target = named[:1] or [self.by_id[orders[-1]["dish_id"]]]
        d = target[0]
        qty = sum(o["qty"] for o in orders if o["dish_id"] == d.id)
        state["orders"] = [o for o in orders if o["dish_id"] != d.id]
        t = f"Хорошо, отменила: {d.name}. Официант получит отмену."
        if has_word(toks, "друг", "что-нибудь", "нибудь", "посовет", "вместо"):
            t += " Подсказать что-нибудь другое?"
        return Reply("order_cancel", t, [action("cancel", f"ОТМЕНА: {d.name} × {qty}",
                                               [{"dish_id": d.id, "name": d.name, "qty": qty}])], [d.id])

    def small_talk(self, toks, state):
        """Приветствие, прощание и «кто ты». «Привет, что посоветуешь?» — здороваемся и отвечаем на вопрос."""
        if not toks:
            return None
        joined = " ".join(toks)
        name = self.assistant_name or "помощник"
        social = GREET_WORDS | BYE_WORDS | GREET_FILLER | {name.lower()}
        if all(t in social for t in toks):
            if any(t in BYE_WORDS for t in toks) or "до свидания" in joined:
                return Reply("bye", "Всего доброго! Была рада помочь, приходите к нам ещё.")
            if any(t in GREET_WORDS for t in toks):
                me = "Я помощник официанта" if name == "помощник" else f"Я {name}, помощник официанта"
                return Reply("hello", f"Здравствуйте! {me}, помогу с меню. Спросите про любое блюдо "
                                      "или скажите, что вы любите, и я подскажу, что выбрать.")
        if has_word(toks, "поздорова", "приветств", "представ") and not self.best_dishes(toks):
            return Reply("hello", f"Здравствуйте! {'Я помощник официанта' if name == 'помощник' else f'Я {name}, помощник официанта'}, "
                                  "помогу с меню. Спросите про любое блюдо или скажите, что вы любите, и я подскажу, что выбрать.")
        if toks[0] in GREET_WORDS and len(toks) > 1:
            rest = list(toks[1:])
            while rest and rest[0] in GREET_FILLER | {name.lower()}:
                rest.pop(0)
            if rest:
                r = self.answer(" ".join(rest), state)
                if r.intent not in ("unclear", "out_of_scope"):
                    r.text = "Здравствуйте! " + r.text
                    return r
                return self.small_talk(toks[:1], state)
        if has_word(toks, "умеешь", "умеете") or ("кто" in toks and ("ты" in toks or "вы" in toks)) or \
                (("ты" in toks or "вы" in toks) and has_word(toks, "робот", "человек", "живая", "живой", "бот")) or \
                "о себе" in joined or "тебя зовут" in joined or "вас зовут" in joined:
            who = "Я помощник официанта" if name == "помощник" else f"Я {name}, помощник официанта"
            if has_word(toks, "робот", "человек", "живая", "живой", "бот"):
                return Reply("about", f"{who}: голосовая программа, не человек. Но меню знаю хорошо: "
                                      "спрашивайте про любое блюдо, а живой официант всегда рядом.")
            return Reply("about", f"{who}. Расскажу о любом блюде, "
                                  "подберу к нему вино, подскажу по аллергенам, передам заказ официанту "
                                  "или позову его.")
        return None

    def pick(self, sel, state, n=3, rotate=True, group=None):
        """n блюд для совета: сначала то, что ещё не советовали этому столу, среди них — хиты.
        Повторный вопрос «а ещё что посоветуете?» даёт новые блюда. rotate=False: «что самое популярное?» —
        честно хиты, даже если их уже называли. group(d): что важнее хита (0 раньше 1), например десерт в конце."""
        shown = state.get("shown", []) if rotate else []
        group = group or (lambda d: 0)
        sel = sorted(sel, key=lambda d: (d.id in shown, group(d), not d.hit, not d.story))
        out = sel[:n]
        state["shown"] = (shown + [d.id for d in out])[-30:]
        return out

    def say_list(self, lead, sel, state, start=0, tail="", all_ids=None):
        """Перечисление вслух: по номерам и по LIST_CHUNK за раз, дальше «Назвать остальные?».
        lead: «В разделе «Паста» у нас» (start=0) или «Дальше» (продолжение)."""
        ids = [d.id for d in sel]
        all_ids = all_ids or ids
        state["suggested"] = all_ids     # «расскажи про третье»
        masc = bool(sel) and all(d.category == "Напитки" or self.is_drink(d) for d in sel)
        forms = ("напиток", "напитка", "напитков") if masc else \
            ("вино", "вина", "вин") if all(d.category == WINE_CATEGORY for d in sel) else ("блюдо", "блюда", "блюд")
        names = [d.name for d in sel]
        if start == 0 and len(names) <= 2:
            t = f"{lead}: {join_names(names)}."
        else:
            now = names if len(names) <= LIST_CHUNK + 1 else names[:LIST_CHUNK]
            head = f"{lead} {count_words(len(names), forms, masc)}." if start == 0 else f"{lead}."
            t = head + " " + numbered(now, start, final=len(now) == len(names), masc=masc)
            if len(now) < len(names):
                left = len(names) - len(now)
                state["pending"] = "more_list"
                state["more_list"] = {"lead": "Дальше", "ids": ids[len(now):], "start": start + len(now),
                                      "tail": tail, "all": all_ids}
                return Reply("recommend", t + f" Есть ещё {count_words(left, forms, masc)}. Назвать остальные?", [],
                             ids[:len(now)], verbatim=True, numbered=True)
        if tail:
            t += " " + tail
        # нумерованный список нейросеть не пересказывает: сольёт названия в одну строку
        return Reply("recommend", t, [], ids, verbatim=True, numbered=len(names) > 2 or start > 0)

    def number_spoken(self, text, state):
        """Список блюд в ответе нейросети («У нас есть: ризони, карбонара, неро...») — по номерам и с паузами,
        как say_list. Возвращает новый текст или "" (меньше трёх блюд или это не один список)."""
        text = text.replace("«", "").replace("»", "")
        low = text.lower().replace("ё", "е")
        hits = []
        quoted = {}
        for d in self.dishes:
            q = re.search(r"«([^»]+)»", d.name)
            if q:
                quoted.setdefault(q.group(1).lower().replace("ё", "е"), []).append(d)
        for d in self.dishes:
            name = d.name.lower().replace("ё", "е").replace("«", "").replace("»", "")
            names = {name}
            first, _, rest = name.partition(" ")
            if rest and first in LIST_GENERIC_WORDS and len(rest.split()[0]) > 2:
                names.add(rest)     # «Золотой дракон с креветкой и угрём» без «Ролл»
            q = re.search(r"«([^»]+)»", d.name)
            if q and len(quoted[q.group(1).lower().replace("ё", "е")]) == 1:
                names.add(q.group(1).lower().replace("ё", "е"))   # «Золотой дракон», если такой один
            for nm in names:
                for m in re.finditer(r"(?<!\w)" + re.escape(nm) + r"(?!\w)", low):
                    hits.append((m.start(), m.end(), d))
        hits.sort(key=lambda h: (h[0], -(h[1] - h[0])))
        items, end = [], -1
        for h in hits:   # «Цезарь с курицей» внутри «Цезарь с курицей и беконом» не считаем
            if h[0] >= end and all(h[2].id != x[2].id for x in items):
                items.append(h)
                end = h[1]
        if len(items) < 3:
            return ""
        for a, b in zip(items, items[1:]):
            gap = text[a[1]:b[0]]
            if len(gap) > 90 or re.search(r"[.!?]\s", gap):
                return ""   # блюда в разных предложениях: это рассказ, а не перечисление
            g = gap.strip(" ,;")
            if g and not re.match(r"^(?:и|или)?\s*$", g) and not g.startswith(("—", "-", ":", "(")):
                return ""   # между названиями ещё что-то («Филадельфия, Калифорния и ...»): не разобрать
        last_end = re.search(r"[.!?](\s|$)", text[items[-1][1]:])
        tail_at = items[-1][1] + (last_end.end() if last_end else len(text) - items[-1][1])
        lead = text[:items[0][0]].rstrip(" :,—-«")
        suffix = text[tail_at:].strip()
        descs = []
        for i, (a, b, d) in enumerate(items):
            stop = items[i + 1][0] if i + 1 < len(items) else tail_at
            desc = text[b:stop].strip(" «»")
            desc = re.sub(r"^[\s—\-:,]+", "", desc)
            if desc.rstrip().endswith(":"):     # «— классические нигири, а также роллы:» — хвост перед новым списком
                desc = desc.rsplit(",", 1)[0] if "," in desc else ""
            desc = re.sub(r"[\s,;.!?]*(?:\b(?:и|или|а также)\s*)?[\s«»]*$", "", desc)
            said = text[a:b]    # как назвала нейросеть («Золотой дракон»): короче полного названия, на слух лучше
            descs.append((said[0].upper() + said[1:], desc))
        sel = [d for _, _, d in items]
        ids = [d.id for d in sel]
        masc = all(d.category == "Напитки" or self.is_drink(d) for d in sel)
        forms = ("напиток", "напитка", "напитков") if masc else \
            ("вино", "вина", "вин") if all(d.category == WINE_CATEGORY for d in sel) else ("блюдо", "блюда", "блюд")
        now = descs if len(descs) <= LIST_CHUNK + 1 else descs[:LIST_CHUNK]
        if lead and not text[:items[0][0]].rstrip(" «").endswith(":"):
            lead += " " + count_words(len(descs), forms, masc)    # «Из роллов есть шесть блюд.»
        out = (lead + ". " if lead else "") + numbered(now, final=len(now) == len(descs), masc=masc)
        state["suggested"] = ids
        state["last_dish"] = ids[0]
        if len(now) < len(descs):
            state["pending"] = "more_list"
            state["more_list"] = {"lead": "Дальше", "ids": ids[len(now):], "start": len(now), "tail": "", "all": ids}
            return out + f" Есть ещё {count_words(len(descs) - len(now), forms, masc)}. Назвать остальные?"
        return out + (" " + suffix if suffix else "")

    def suggest(self, sel, state, lead="Советую", n=3, rotate=True, group=None):
        """Совет как у официанта: первое блюдо с «вкусной» фразой из «Подачи», ещё пара названий, без цен."""
        pick = self.pick(sel, state, n, rotate, group)
        if not pick:
            return None
        first = pick[0]
        state["last_dish"] = first.id   # «а сколько он стоит?» — про первое, о котором рассказали
        state["suggested"] = [d.id for d in pick]   # «расскажи про второе»
        t = f"{lead} «{first.name}»."
        if first.story:
            t += " " + (first.story if first.category == WINE_CATEGORY else self.pitch(first))
        if first.category == WINE_CATEGORY:
            t += f" {price_words(first)}."
        if len(pick) > 1:
            t += " Ещё советую " + join_names([f"«{d.name}»" for d in pick[1:]]) + "."
        t += " Про любое расскажу подробнее."
        # фраза ресторана из «Подачи»: нейросеть её не пересказывает (иначе вернёт цены и сократит)
        return Reply("recommend", t, [], [d.id for d in pick], verbatim=True)

    def not_in_menu(self, left, state):
        hint = ""
        for k, cats_alt in SUBSTITUTE_HINTS.items():
            if any(starts(t, k) for t in left):
                for cat in cats_alt:
                    alt = [d for d in self.dishes if d.category == cat and d.available and
                           not self.allergy_hits(d, state)]
                    if alt:
                        d = self.pick(alt, state, 1)[0]
                        hint = f" Но из раздела «{cat}» советую «{d.name}». " + self.pitch(d)
                        state["last_dish"] = d.id
                        break
                break
        if not hint:
            hint = f" В меню есть разделы: {few_names([c.lower() for c in self.categories], 7)}."
        state["pending"] = "suggest_waiter"
        return Reply("not_in_menu", f"Такого блюда в нашем меню я не нашла.{hint.rstrip()} "
                                    "Если хотите, позову официанта.", [action("suggest_waiter", "")])

    def unclear(self, state):
        state["pending"] = "suggest_waiter"
        return Reply("unclear", "Не совсем расслышала. Повторите, пожалуйста, или позвать официанта?",
                     [action("suggest_waiter", "")])

    def out_of_scope(self, state):
        state["pending"] = "suggest_waiter"
        return Reply("out_of_scope",
                     "С этим не подскажу, я помогаю по меню. Позвать официанта?",
                     [action("suggest_waiter", "")])

    def no_data(self, dish, ambiguous, state):
        state["pending"] = "suggest_waiter"
        name = f" блюда «{dish.name}»" if dish else ""
        return Reply("no_data",
                     f"В моей базе нет таких данных{name}, придумывать не буду. Могу позвать официанта, "
                     "он уточнит. Позвать?", [action("suggest_waiter", "")], [dish.id] if dish else [])

    def category_price(self, cats):
        """«Сколько стоит лимонад?»: если у всех позиций раздела одна цена — называем её."""
        if len(cats) != 1:
            return None
        sel = [d for d in self.dishes if d.category == cats[0] and d.available]
        if len(sel) < 2 or len({(d.price, d.volume, d.price_note) for d in sel}) != 1:
            return None
        d = sel[0]
        vol = f" за {say_volume(d.volume)}" if d.volume else ""
        note = f" {say_volume(d.price_note)}" if d.price_note else ""
        return Reply("price", f"Все позиции раздела «{cats[0]}» стоят одинаково: {rub(d.price)}{vol}.{note}",
                     [], [x.id for x in sel])

    def need_dish(self, dish, ambiguous, state, what):
        """Если блюдо не определено, уточняем. Возвращает Reply или None, если блюдо есть."""
        if dish:
            return None
        if ambiguous:
            names = join_names([d.name for d in ambiguous[:3]])
            return Reply("clarify", f"Уточните, пожалуйста, какое блюдо: {names}?")
        return Reply("clarify", f"О каком блюде вы спрашиваете? Назовите его, и я отвечу.")

    def avail_prefix(self, dish):
        return "" if dish.available else f"Сейчас блюда «{dish.name}» нет в наличии. "

    def avail_suffix(self, dish):
        return "" if dish.available else " Сейчас этого блюда нет в наличии."

    @staticmethod
    def pitch(dish):
        """Фраза официанта о блюде (колонка «История» = лист «Подача»). Цену и вес не называем:
        гость спросит сам, если блюдо заинтересует (так решил Андрей 2026-10-24)."""
        s = dish.story.strip()
        if s and s[-1] not in ".!?":
            s += "."
        return s

    def availability_text(self, dish):
        if dish.available:
            return f"Да, «{dish.name}» есть, {price_words(dish)}."
        alt = [d for d in self.dishes if d.category == dish.category and d.available and d.id != dish.id]
        t = f"Сейчас «{dish.name}» нет в наличии."
        if alt:
            t += f" Из раздела «{dish.category}» могу предложить «{alt[0].name}». " + self.pitch(alt[0])
        return t

    def leftover_term(self, dtoks, dish):
        """Слово, о котором спрашивают («есть ли в карбонаре сливки»): то, что не относится к названию блюда."""
        name_toks = self.name_tokens[dish.id]
        for t in dtoks:
            if t in STOP or len(t) < 3:
                continue
            if any(same(t, nt) for nt in name_toks):
                continue
            if t in ("вас", "блюдо") or t in PRONOUNS or t in THANKS_WORDS or t in FILLERS:
                continue    # «хорошо, какие есть пасты», «есть ли в ней сливки»: это не ингредиент
            return t
        return None

    # ---------- звонок официанта ----------

    @staticmethod
    def is_call_waiter(toks):
        verbs = has_word(toks, "позов", "вызов", "вызва", "вызыв", "подойд", "подойт", "пригласит", "зови")
        waiter = has_word(toks, "официант", "администратор")
        if verbs and (waiter or len(toks) <= 3):
            return True
        if waiter and len(toks) <= 2:
            return True
        return False

    @staticmethod
    def relay_note(toks):
        """Просьба передать официанту: «попроси, чтобы принёс пива», «передайте официанту бокал пива»,
        «передай, что я хочу» (распознавание иногда пишет «передачу официанту»).
        None — это не просьба передать; "" — передать просят, но что именно, не сказано."""
        for i, t in enumerate(toks):
            # «позови официанта, пусть принесёт капучино» — тоже просьба для официанта
            nxt = toks[i + 1] if i + 1 < len(toks) else ""
            called = (t == "пусть" or t in ("чтобы", "чтоб") and (nxt in ("он", "она") or starts(nxt, "принес"))) and \
                has_word(toks[:i], "официант") and has_word(toks[:i], "позов", "зови", "позв", "вызов", "вызва")
            if not (starts(t, "передай", "передач", "попроси", "попрос") or t in ("скажи", "скажите") or called):
                continue
            rest = toks[i + 1:]
            waiter = has_word(toks, "официант", "администратор")
            # «передайте соль» — это просьба к Кате, «скажи, что в карбонаре» — вопрос к ней же
            if not waiter and (t in ("скажи", "скажите") or not (rest and rest[0] in ("что", "чтобы", "ему", "его"))):
                return None
            while rest and (rest[0] in ("ему", "его", "что", "чтобы", "мне", "пожалуйста", "и", "а", "он", "она") or
                            starts(rest[0], "официант", "администратор")):
                rest = rest[1:]
            if not [w for w in rest if w not in ("я", "мы", "хочу", "хотим", "хотел", "хотела", "хотели", "бы",
                                                 "он", "она", "пожалуйста", "нам", "мне")]:
                return ""
            note = " ".join(rest)
            note = re.sub(r"\b(я|мы)\s+(хочу|хотим|хотел бы|хотела бы|хотели бы)\b", "вы хотите", note)
            note = re.sub(r"\bпринес(ла|ли|ет|ут)?\b", "принести", note)
            return note
        return None

    def relay_reply(self, note, state):
        if not note:
            state["pending"] = "relay"
            return Reply("relay_ask", "Хорошо. Что передать официанту?")
        said = f"передам, что {note}" if note.startswith("вы хотите") else f"передам вашу просьбу: {note}"
        for_waiter = note.replace("вы хотите", "гость хочет")
        return self.with_review(Reply("call_waiter", f"Сейчас позову официанта и {said}.",
                                      [action("call_waiter", f"вызов официанта, просьба гостя: {for_waiter}")]),
                                state, after_order=True)

    @staticmethod
    def complaint(text, toks):
        """«Суп холодный», «в салате волос», «это пересолено», «принесли не то», «ждём уже полчаса»:
        гость недоволен тем, что уже принесли, — зовём официанта, а не советуем блюда."""
        low = " ".join(toks)
        if re.search(r"где (наш|мой) заказ|почему так долго", low):
            return True
        # «это сырое мясо?», «суп холодный?» — вопросы о блюде, а не жалоба
        if "?" in text or has_word(toks, "посовет", "порекоменд", "какие", "какой", "какая", "сколько", "ли") or \
                "закуск" in low:
            return False
        return bool(re.search(r"\b(пересол|недосол|недожар|пережар|волос|остыл|подгорел|испорч|невкусн|"
                              r"грязн)\w*", low)) or \
            bool(re.search(r"\b(холодн|прохладн)\w*\b", low) and has_word(toks, "суп", "блюдо", "мясо", "стейк", "это",
                                                                           "пицц", "паст", "еда", "принесли")) or \
            bool(re.search(r"принесли не то|не то принесли|это не (мое|наше)|я (это|такое) не заказ|"
                           r"мы (это|такое) не заказ|не заказывал|ждем (уже|давно)|долго (несут|ждем|нет)|"
                           r"где (наш|мой) заказ|почему так долго", low))

    # ---------- аллергия ----------

    def allergy_reply(self, toks, allergens, dish, ambiguous):
        if not allergens:
            return Reply("allergy", "К какому продукту у вас аллергия? Назовите, например, орехи или молоко. "
                                    "Либо позову официанта.", [action("suggest_waiter", "")])
        names = join_names([f"«{a}»" for a in allergens])

        if dish and not dish.allergens_known:
            return Reply("allergy", f"Точного состава блюда «{dish.name}» в моей базе нет, при аллергии на {names} "
                                    "обязательно спросите официанта. Позвать его?", [action("suggest_waiter", "")],
                         [dish.id])
        if dish:
            res = []
            for a in allergens:
                has, why = self.contains(dish, a)
                res.append((a, has, why))
            if any(h for _, h, _ in res):
                bad = join_names([f"«{a}»" for a, h, _ in res if h])
                t = f"В блюде «{dish.name}» указан аллерген {bad}. Лучше его не заказывать. {DISCLAIMER}"
            else:
                t = (f"По нашей базе в блюде «{dish.name}» аллергена {names} нет. "
                     f"Аллергены блюда: {', '.join(dish.allergens) or 'не указаны'}. {DISCLAIMER}")
            return Reply("allergy", t, [], [dish.id])

        marks = [t for t in toks if t in ("можно", "нельзя")]
        safe_q = has_word(toks, "подойд", "безопасн", "без") or (bool(marks) and marks[-1] == "можно")
        avail = [d for d in self.dishes if d.available]
        with_a = [d for d in avail if any(a in d.allergens for a in allergens)]
        without = [d for d in avail if d.allergens_known and not any(a in d.allergens for a in allergens)]
        if safe_q:
            if without:
                t = (f"Без аллергена {names} в нашей базе указаны: {few_names([d.name for d in without])}. "
                     "Но на кухне возможны следы, поэтому при аллергии обязательно уточните у официанта. "
                     "Позвать его?")
            else:
                t = f"Блюд без аллергена {names} в базе не нашлось. Позвать официанта?"
            ids = [d.id for d in without]
        else:
            if with_a:
                t = (f"{'Аллерген' if len(allergens) == 1 else 'Аллергены'} {names} указан в блюдах: {few_names([d.name for d in with_a], 10)}. "
                     "Это справочная информация, остальные блюда я безопасными не называю: "
                     "обязательно уточните у официанта. Позвать его?")
            else:
                t = (f"В нашей базе аллерген {names} не указан ни в одном блюде, но я не могу ручаться "
                     "за безопасность. Обязательно уточните у официанта. Позвать его?")
            ids = [d.id for d in with_a]
        return Reply("allergy", t, [action("suggest_waiter", "")], ids)

    # ---------- заказ и просьбы ----------

    def request_reply(self, text, toks, state=None):
        state = state if state is not None else {}
        raw = text.lower().replace("ё", "е")
        parts = re.split(r"\s+и\s+|,|\s+а еще\s+|\s+а также\s+|\s+плюс\s+", raw)
        items = []       # блюда
        services = []    # бытовые просьбы
        missing = []     # блюда, которых нет в наличии
        seen_dishes = set()
        already = {o["dish_id"] for o in state.get("orders", [])}
        dup = []         # уже заказано через меня
        vague = []       # «кофе» при барной карте: какой именно, спросим перечнем раздела
        for part in parts:
            ptoks = tokens(part)
            if not ptoks:
                continue
            svc = self.match_service(ptoks, toks)
            if svc and self.drink_cats:
                rest = [t for t in ptoks if not self.match_service([t], toks)]
                named = [d for d in self.best_dishes(rest) if self.is_drink(d) and
                         any(self.match_service([t], toks) for t in tokens(d.name))]
                if len(named) == 1:
                    svc = None
                    ptoks = rest
            if svc:
                if svc not in services:
                    services.append(svc)
                continue
            ptoks_d = [t for t in ptoks if not self.allergen_in(t)]
            dishes = self.best_dishes(ptoks_d)
            if len(dishes) > 1 and len(ptoks_d) < len(ptoks):
                dishes = self.best_dishes(ptoks) or dishes     # «цезарь с креветками»
            if not dishes and self.drink_word(ptoks):
                label = " ".join(t for t in ptoks if not starts(t, *REQUEST_VERBS, "официант", "передат", "передай",
                                                                "заказ") and t not in
                                 ("пожалуйста", "мне", "нам", "нас", "еще", "а", "и", "нет", "да", "ну", "я", "мы",
                                  "бы", "вот", "тогда", "лучше", "просто", "можно"))   # «нет, я кофе хочу» → «кофе»
                if label and any(c in self.drink_cats for c in self.match_categories(ptoks)):
                    vague.append(("drink", label))
                elif label and ("drink", label) not in services:
                    services.append(("drink", label))
                continue
            if len(dishes) != 1:
                continue
            d = dishes[0]
            if d.id in seen_dishes:
                continue
            seen_dishes.add(d.id)
            qty = 1
            name_toks = set(tokens(d.name))     # «Три шоколада», «Пять сыров»: число — часть названия
            for t in ptoks:
                if t in name_toks:
                    continue
                if t in NUM_WORDS:
                    qty = NUM_WORDS[t]
                    break
                if t.isdigit() and int(t) < 30:
                    qty = int(t)
                    break
            if not d.available:
                missing.append(d)
                continue
            explicit = any(t in NUM_WORDS or t.isdigit() for t in ptoks) or has_word(toks, "еще", "порци", "добав")
            if d.id in already and not explicit:
                dup.append(d)       # «закажи» второй раз — то же блюдо уже у официанта
                continue
            items.append((d, qty))

        if vague and not (items or services or missing or dup):
            state["want_pick"] = True     # «хочу кофе» -> перечень; следующее «капучино» — заказ
            return None
        services += [v for v in vague if v not in services]   # «карбонару и кофе»: кофе уточнит официант
        actions = []
        phrases = []
        ask = None
        held = [(d, q) for d, q in items if d.options]
        if held:
            # такие блюда передадим официанту, когда гость ответит на уточнение (прожарка, молоко...)
            items = [(d, q) for d, q in items if not d.options]
            po = {"items": [{"dish_id": d.id, "name": d.name, "qty": q, "notes": []} for d, q in held],
                  "queue": []}
            for i, (d, _) in enumerate(held):
                for k, (label, choices) in enumerate(d.options):
                    # «хочу мачете средней прожарки»: вариант назван сразу, переспрашивать не нужно
                    n = self.match_choice(toks, choices) if len(held) == 1 else None
                    if n is not None:
                        po["items"][i]["notes"].append(f"{label.lower()}: {choices[n][0]}")
                    else:
                        po["queue"].append([i, k])
            state["pending_order"] = po
            if po["queue"]:
                ask = self.option_question(po, first=True, also=bool(items))
            else:
                act, phrase = self.finish_order(state)
                actions.append(act)
                phrases.append(phrase + " Он скоро подойдёт.")
        if items:
            orders = state.setdefault("orders", [])
            for d, q in items:
                orders.append({"dish_id": d.id, "name": d.name, "qty": q})
            acts_items = [{"dish_id": d.id, "name": d.name, "qty": q} for d, q in items]
            spoken = join_names([f"{d.name}, {portions(q)}" if q > 1 else d.name for d, q in items])
            actions.append(action("order", "заказ: " + ", ".join(
                f"{d.name} × {q}" for d, q in items), acts_items))
            phrases.append(f"Записала и передала официанту: {spoken}." + ("" if held else " Он подойдёт и уточнит детали."))
            risky = [(d, self.allergy_hits(d, state)) for d, _ in items]
            risky = [(d, h) for d, h in risky if h]
            for d, h in risky:
                phrases.append(f"Обратите внимание: в блюде «{d.name}» есть "
                               f"{join_names([f'«{a}»' for a in h])}, а вы говорили об аллергии. "
                               "Я предупредила официанта.")
            if risky:
                actions[-1]["text"] += " | ВНИМАНИЕ, аллергия гостя: " + ", ".join(
                    sorted({a for _, h in risky for a in h}))
        for key, label in services:
            actions.append(action("service", label))
            state["asked"] = (state.get("asked", []) + [label])[-10:]
        if services:
            phrases.append("Передала официанту: " + join_names([lbl for _, lbl in services]) + ".")
        if missing:
            phrases.append("Сейчас нет в наличии: " + join_names([d.name for d in missing]) + ".")
        if dup:
            phrases.append(join_names([d.name for d in dup]) + " уже у официанта в заказе. Если нужна ещё порция, "
                           "скажите «ещё одну».")

        if ask:
            phrases.append(ask)
            intent = "order_clarify"
            return Reply(intent, " ".join(phrases), actions, [d.id for d, _ in items] + [d.id for d, _ in held])
        if not actions and not missing and dup:
            return Reply("order_dup", " ".join(phrases), [], [d.id for d in dup])
        if not actions and not missing:
            if has_word(toks, "заказ"):
                return Reply("call_waiter", "Хорошо, позову официанта, чтобы он принял заказ.",
                             [action("call_waiter", "стол готов сделать заказ")])
            return None
        intent = "order" if items or held else ("service" if services else "order_unavailable")
        return Reply(intent, " ".join(phrases), actions, [d.id for d, _ in items] + [d.id for d, _ in held])

    # ---------- уточнения к заказу (прожарка, молоко, ...) ----------

    def option_question(self, po, first=False, also=False):
        i, k = po["queue"][0]
        d = self.by_id[po["items"][i]["dish_id"]]
        label, choices = d.options[k]
        names = [c[0] for c in choices]
        name = d.name[:1].lower() + d.name[1:]
        lead = (f"Теперь {name}." if also else f"Хорошо, {name}.") if first or k == 0 else ""
        q = f"{label}: {', '.join(names[:-1])} или {names[-1]}?"
        return (lead + " " + q).strip()

    @staticmethod
    def match_choice(toks, choices):
        """Номер варианта, который назвал гость, или None. Выигрывает самое длинное совпадение."""
        best, best_score = None, 0
        for n, variants in enumerate(choices):
            for v in variants:
                vt = tokens(v)
                sig = [t for t in vt if len(t) >= 3] or vt
                if sig and all(any(same(t, u) for u in toks) for t in sig):
                    if len(sig) > best_score:
                        best, best_score = n, len(sig)
        return best

    def finish_order(self, state, note_rest=""):
        """Отправить отложенный заказ официанту. Возвращает (действие, фраза) или (None, '')."""
        po = state.pop("pending_order", None)
        if not po:
            return None, ""
        if note_rest:
            for i, k in po["queue"]:
                d = self.by_id[po["items"][i]["dish_id"]]
                po["items"][i]["notes"].append(f"{d.options[k][0].lower()}: {note_rest}")
        orders = state.setdefault("orders", [])
        parts, spoken = [], []
        for it in po["items"]:
            orders.append({"dish_id": it["dish_id"], "name": it["name"], "qty": it["qty"]})
            note = f" ({'; '.join(it['notes'])})" if it["notes"] else ""
            parts.append(f"{it['name']} × {it['qty']}{note}")
            spoken.append((f"{it['name']}, {portions(it['qty'])}" if it["qty"] > 1 else it["name"]) +
                          (", " + ", ".join(n.replace(": ", " ") for n in it["notes"] if not n.endswith(NOTE_SPECIAL))
                           if any(not n.endswith(NOTE_SPECIAL) for n in it["notes"]) else ""))
        act = action("order", "заказ: " + ", ".join(parts),
                     [{"dish_id": it["dish_id"], "name": it["name"], "qty": it["qty"], "notes": it["notes"]}
                      for it in po["items"]])
        d0 = self.by_id.get(po["items"][0]["dish_id"])
        warn = self.allergy_warning(d0, state) if d0 else ""
        if warn:
            act["text"] += " | ВНИМАНИЕ, аллергия гостя"
        return act, f"Записала и передала официанту: {join_names(spoken)}." + (" " + warn if warn else "")

    def continue_order(self, text, toks, state):
        po = state["pending_order"]
        i, k = po["queue"][0]
        d = self.by_id[po["items"][i]["dish_id"]]
        label, choices = d.options[k]
        joined = " ".join(toks)
        if self.is_cancel(toks) or joined in ("не надо", "нет не надо", "не нужно", "нет", "нет спасибо", "не буду"):
            state.pop("pending_order", None)
            return Reply("order_cancel", f"Хорошо, {d.name} не заказываю.")
        n = self.match_choice(toks, choices)
        if n is not None:
            po["items"][i]["notes"].append(f"{label.lower()}: {choices[n][0]}")
            po["queue"].pop(0)
            if po["queue"]:
                return Reply("order_clarify", self.option_question(po), [], [d.id])
            act, phrase = self.finish_order(state)
            return Reply("order", phrase + " Он скоро подойдёт.", [act], [d.id])
        other_topic = self.match_categories(toks) or [x for x in self.best_dishes(toks) if x.id != d.id]
        if not other_topic and has_word(toks, "посовет", "порекоменд", "знаю", "вкус", "люб", "обычн", "усмотрен",
                                        "все равно", "неважно", "какая", "какую", "какой"):
            act, phrase = self.finish_order(state, "гость просит посоветовать")
            return Reply("order", phrase + " Официант подойдёт и поможет с выбором.", [act], [d.id])
        # ответил что-то другое: заказ всё равно передаём, а вариант уточнит официант
        act, phrase = self.finish_order(state, "уточнить у гостя")
        other = self.answer(text, state)
        if other.intent in ("out_of_scope", "unclear") or not other.text:
            state.pop("pending", None)
            return Reply("order", phrase + " Детали уточнит официант.", [act], [d.id])
        return Reply("order", phrase + " Детали уточнит официант. " + other.text,
                     [act] + other.actions, [d.id] + other.dish_ids)

    @staticmethod
    def match_service(ptoks, all_toks):
        replace_verb = has_word(all_toks, "поменя", "замен")
        for key, label, exact, prefixes in SERVICE_ITEMS:
            for t in ptoks:
                if t in exact or (prefixes and starts(t, *prefixes)):
                    if key == "cutlery" and not replace_verb:
                        return key, "приборы"
                    return key, label
        return None

    # ---------- барная карта ----------

    def bar_groups(self):
        """Разделы бара: (без алкоголя, крепкое, остальное). Крепкое — порции до 50 мл с алкоголем."""
        soft, strong, other = [], [], []
        for c in self.drink_cats:
            sel = [d for d in self.dishes if d.category == c and d.available]
            if not sel:
                continue
            if all("без алкогол" in d.features for d in sel):
                soft.append(c)
            elif all("содержит алкогол" in d.features and re.match(r"\s*[1-5]?\d\s*мл", d.volume) for d in sel):
                strong.append(c)
            else:
                other.append(c)
        return soft, strong, other

    @staticmethod
    def cat_words(cats, merge=True):
        """[«Авторские коктейли», «Классические коктейли», «Кофе»] -> [«коктейли», «кофе»]"""
        out = []
        for c in cats:
            w = c.lower()
            if "коктейл" in w and merge:
                w = "коктейли"
            if w.endswith("чаи") and "чай" in out or w in out:
                continue
            if w not in out:
                out.append(w)
        return out

    def bar_overview(self, toks, dtoks, drink, any_drink):
        """«Что выпить?», «что у вас в баре?», «что покрепче?», «есть без алкоголя?»"""
        cats = [c for c in self.match_categories(dtoks) if c in self.drink_cats or c == WINE_CATEGORY]
        strong_q = has_word(toks, *STRONG_WORDS)
        kids_drink = has_word(toks, *KIDS_WORDS) and has_word(toks, "напит", "пить", "попит", "выпит")
        soft_q = kids_drink or has_word(toks, *SOFT_WORDS) or any(t == "без" and has_word(toks[i + 1:i + 2], "алког", "градус")
                                                   for i, t in enumerate(toks))
        bar_q = any(t in ("бар", "бара", "баре", "барная", "барной", "барную", "барное") for t in toks) or \
            has_word(toks, "напит", "выпит", "попит", "выпить")
        if cats and not (cats == ["Соки и газировка"] or all(has_word([t], "напит") for t in dtoks
                                                             if any(self.category_hit(c, t) for c in cats))):
            return None
        if not (strong_q or soft_q or bar_q or (drink and not cats) or any_drink):
            return None
        soft, strong, other = self.bar_groups()
        if soft_q:
            # разделы без алкоголя и одиночные безалкогольные позиции («Безалкогольное пиво»)
            words = self.cat_words(soft, merge=False)
            for c in other:
                free = [d.name for d in self.dishes if d.category == c and d.available and "без алкогол" in d.features]
                if 0 < len(free) <= 2:
                    words += [n[:1].lower() + n[1:] for n in free]
            if kids_drink:
                words = [w for w in words if "пиво" not in w]
            if not words:
                return None
            return Reply("bar", "Без алкоголя у нас " + join_names(words) + ". Что вам предложить?")
        if strong_q:
            if not strong:
                return None
            t = "Из крепкого у нас " + join_names(self.cat_words(strong))
            if any("настойк" in c.lower() for c in other) and not any("настойк" in c.lower() for c in strong):
                t += ", а ещё наши настойки"
            return Reply("bar", t + ". Что вам ближе?")
        named = [c for c in soft + other if any(starts(t, *DRINK_CATEGORY_STEMS) for t in tokens(c))]
        special = [c for c in soft + other if c not in named]       # «Осеннее предложение»
        t = "В баре у нас " + ", ".join(self.cat_words(named))
        if any(d.category == WINE_CATEGORY for d in self.dishes):
            t += ", вино"
        if strong:
            t += ", а из крепкого " + (join_names(self.cat_words(strong)) if len(strong) <= 4 else
                                      ", ".join(self.cat_words(strong)[:4]) + " и другое")
        t += "."
        if special:
            t += " Есть и " + join_names([c.lower() for c in special]) + "."
        return Reply("bar", t + " Что вам хочется?")

    def bar_sections(self, cats, sel, state):
        """«Какие коктейли есть?»: разделы авторские, классические, безалкогольные и один фирменный."""
        last = tokens(cats[0])[-1]
        kinds = [c.lower().replace(" " + last, "").strip() for c in cats]
        t = f"{cats[0].split()[-1].capitalize()} у нас {join_names(kinds)}."
        hit = next((d for d in sel if d.hit and d.story), None)
        ids = []
        state["sections"] = cats
        if hit:
            t += f" Фирменный — «{hit.name}». {self.pitch(hit)}"
            ids = [hit.id]
            state["last_dish"] = hit.id
        return Reply("recommend", t + " Какие назвать?", [], ids)

    # ---------- вино к блюду и напитки ----------

    @staticmethod
    def drink_word(toks):
        return next((t for t in toks if t in DRINK_EXACT or starts(t, *DRINK_PREFIXES)), None)

    def wine_pairing(self, toks, dish, ambiguous, pronoun_used, state):
        """Вино к блюду: «какое вино к тар-тару», «что выпить к нему», «вино под рибай».
        None, если блюда с подобранным вином в вопросе нет."""
        if not any(d.wine for d in self.dishes):
            return None
        cands = []
        if "к" in toks:
            after = [t for t in toks[toks.index("к") + 1:] if not self.allergen_in(t)]
            cands = self.best_dishes(after)
            if len(cands) > 1 and state.get("last_dish") in [d.id for d in cands]:
                cands = [self.by_id[state["last_dish"]]]     # «вино к стейку» после стейка Мачете
            cats = [c for c in self.match_categories(after[:1]) if c != WINE_CATEGORY]
            if cats and not any(d.category in cats for d in cands):
                # «вино к пасте»: к разделу «Пасты», а не к «пицце с пастрами»
                pairs = [(d, self.by_name.get(d.wine.lower())) for d in self.dishes
                         if d.category in cats and d.available and d.wine]
                pairs = [(d, w) for d, w in pairs if w and w.available][:3]
                if pairs:
                    t = "; ".join(f"к блюду «{d.name}» — {w.name} ({w.composition})" for d, w in pairs)
                    t = ("Смотря что выберете. " if len(pairs) > 1 else "") + t[0].upper() + t[1:] + \
                        ". Скажите, что выбрали, и я расскажу подробнее."
                    return Reply("wine_pairing", t, [], [w.id for _, w in pairs] + [d.id for d, _ in pairs])
        if not cands and dish:
            cands = [dish]
        if not cands and ambiguous:
            cands = ambiguous
        if not cands and state.get("last_dish") and (pronoun_used or "к" in toks):
            d = self.by_id.get(state["last_dish"])
            cands = [d] if d else []
        cands = [d for d in cands if d.wine and d.category != WINE_CATEGORY]
        if len(cands) > 1:
            return Reply("clarify", f"Уточните, пожалуйста, к какому блюду подобрать вино: "
                                    f"{join_names([d.name for d in cands[:3]])}?")
        if not cands:
            return None
        d = cands[0]
        w = self.by_name.get(d.wine.lower())
        if not w:
            return None
        glass = "150" in w.volume
        t = (f"К блюду «{d.name}» советую вино {w.name}: {w.composition}. "
             f"{rub(w.price)} за {'бокал' if glass else 'бутылку'}.")
        if d.wine_why:
            t += f" {d.wine_why.rstrip('.')}."
        if not w.available:
            t = f"Вино к блюду «{d.name}», {w.name}, сейчас закончилось. Официант подскажет замену."
        r = Reply("wine_pairing", t, [], [w.id, d.id])
        state["last_dish"] = w.id   # «а сколько бутылка?» — уже про вино
        return r

    # ---------- рекомендации ----------

    def recommend_reply(self, toks, dtoks, dish_toks, cats, found, anchor, dish, state=None):
        state = state if state is not None else {}
        r = self._recommend(toks, dtoks, dish_toks, cats, found, anchor, dish, state)
        if r and len(r.dish_ids) == 1:
            state["last_dish"] = r.dish_ids[0]   # «а сколько он стоит?» после совета одного блюда
        if r and state.get("allergens") and r.intent == "recommend" and getattr(self, "_last_filtered", False):
            r.text += (f" Блюда, где есть {join_names([f'«{a}»' for a in state['allergens']])}, я не предлагаю: "
                       "вы говорили об аллергии.")
        return r

    def _recommend(self, toks, dtoks, dish_toks, cats, found, anchor, dish, state):
        self._last_filtered = False
        recommend_verb = has_word(toks, "посовет", "порекоменд", "рекоменд", "подскаж", "взять", "закажем",
                                  "предлож", "предлаг", "выбрат", "попробова", "вариант")
        wants_hit = has_word(toks, "популярн", "хит", "любим", "заказыва", "вкусн", "фирмен", "необычн",
                             "особенн", "интересн") or \
            (has_word(toks, "лучш") and (recommend_verb or bool(found) or bool(cats) or
                                         asks(toks)))   # «так лучше работает» — не про меню
        veg = has_word(toks, "вегетариан", "постн", "мяса")
        mild = any(t in ("не", "без") and any(starts(u, "остр", "пикантн") for u in toks[i + 1:i + 3])
                   for i, t in enumerate(toks))       # «что не острое?», «не хочу острое», «без острого»
        spicy = has_word(toks, "остр", "пикантн") and not mild
        fish = has_word(toks, "рыб", "морепродукт") and not dish
        company = has_word(toks, *COMPANY_WORDS) and not dish
        kids = has_word(toks, *KIDS_WORDS) and not dish
        light = has_word(toks, *LIGHT_WORDS) and not dish
        occasion = company or kids or light
        hurry = has_word(toks, "тороп", "быстр", "спеш", "скорее") and not dish
        generic = recommend_verb or wants_hit or veg or spicy or mild or fish or occasion or hurry or bool(cats) or \
            bool(anchor)
        if not generic and not (found and has_word(toks, "из") and cats):
            return None
        if dish and not (recommend_verb or wants_hit or veg or spicy):
            return None     # «что такое десерт дня?» — про само блюдо, а не про весь раздел

        all_avail = [d for d in self.dishes if d.available]
        avail = [d for d in all_avail if not self.allergy_hits(d, state)]
        if mild:
            avail = [d for d in avail if "остр" not in d.features]
        self._last_filtered = len(avail) != len(all_avail)
        food = [d for d in avail if d.category != WINE_CATEGORY and not self.is_drink(d)]
        # к общему совету не предлагаем соус, гарнир или ломтик сыра из нарезки
        mains = [d for d in food if not any(w in d.category.lower() for w in ("соус", "гарнир", "антипаст"))]

        def in_cats(sel, *words):
            return [d for d in sel if any(w in d.category.lower() for w in words)]

        def dessert_last(d):
            return "десерт" in d.category.lower()

        def sea_or_fish(d):
            return any(starts(w, *(FISH_STEMS + SEAFOOD_STEMS)) for w in tokens(d.name + " " + d.composition))

        if occasion and not cats:
            if kids:
                sel = [d for d in in_cats(food, "паст", "пицц", "гарнир", "горяч", "десерт")
                       if "остр" not in d.features and "алкогол" not in d.features and not sea_or_fish(d) and
                       not re.search(r"пив|вин|трюфел", (d.story + d.name).lower())]
                r = self.suggest(sel, state, "Ребёнку обычно нравится", group=dessert_last)
                if r:
                    r.text = r.text.replace(" Про любое", " Острого в них нет. Про любое")
                    if has_word(toks, "меню"):
                        r.text = "Отдельного детского меню у нас нет. " + r.text
                    return r
            if company:
                r = self.suggest(in_cats(food, "сет", "пицц", "кальцоне") or mains, state, "На компанию советую")
                if r:
                    return r
            if light:
                sel = in_cats(food, "салат", "холодн") + [d for d in in_cats(food, "огне", "рыб") if sea_or_fish(d)]
                r = self.suggest(sel, state, "Из лёгкого советую",
                                 group=lambda d: 0 if "салат" in d.category.lower() else 1)
                if r:
                    return r

        if hurry and not cats:
            r = self.suggest(in_cats(food, "салат", "холодн"), state, "Если торопитесь, советую",
                             group=lambda d: 0 if "салат" in d.category.lower() else 1)
            if r:
                r.text = r.text.replace(" Про любое расскажу подробнее.",
                                        " Салаты и холодные закуски обычно подают быстрее всего.")
                return r

        if fish and not cats:
            sea = has_word(toks, "морепродукт")
            stems = SEAFOOD_STEMS if sea else FISH_STEMS
            sel = [d for d in food if any(starts(w, *stems) for w in tokens(d.name + " " + d.composition))]
            sel.sort(key=lambda d: d.category != "Блюдо на огне")
            r = self.suggest(sel, state, "Из морепродуктов советую" if sea else "Из рыбы советую")
            if r:
                return r

        if veg and not cats:
            sel = [d for d in avail if "вегетариан" in d.features and d in mains] or \
                [d for d in avail if "вегетариан" in d.features]
            r = self.suggest(sel, state, "Из вегетарианского советую", group=dessert_last)
            if r:
                return r
        if spicy:
            r = self.suggest([d for d in avail if "остр" in d.features], state, "Из острого советую")
            if r:
                return r
            return Reply("recommend", "Блюд, отмеченных как острые, в меню сейчас нет.")

        if cats:
            # «хочу пиццу и вино»: сначала перечисляем пиццы, вино подберём к выбранной (36 позиций вперемешку не слушают)
            wine_later = WINE_CATEGORY in cats and len(cats) > 1
            if wine_later:
                cats = [c for c in cats if c != WINE_CATEGORY]
            sel_all = [d for d in self.dishes if d.category in cats]
            if len(found) > 1:
                sel_all = [d for d in found if d.category in cats] or sel_all   # «ролл с тунцом»: только с тунцом
            if cats == [WINE_CATEGORY]:
                # «какое у вас красное вино?»: отбираем по стилю
                styles = [st for p, st in WINE_STYLES if has_word(toks, p)]
                if styles:
                    sel_all = [d for d in sel_all if all(st in d.composition.lower() for st in styles)] or sel_all
            sel = [d for d in sel_all if d.available and not self.allergy_hits(d, state)]
            if mild:
                sel = [d for d in sel if "остр" not in d.features]
            if has_word(toks, "мяс", "мясн"):
                sel = [d for d in sel if not sea_or_fish(d)] or sel   # «что из мяса?» — без «Красной рыбы»
            if fish or has_word(toks, "морепродукт", "кревет", "лосос"):
                # «салат с рыбкой»: только где рыба/морепродукты главные
                stems = FISH_STEMS if fish and not has_word(toks, "морепродукт") else FISH_STEMS + SEAFOOD_STEMS
                sel = [d for d in sel if any(starts(w, *stems) for w in tokens(d.name + " " + d.composition))] or sel
            where = f"В разделе «{cats[0]}»" if len(cats) == 1 else \
                "В разделах " + join_names([f"«{c}»" for c in cats])
            if mild:
                where = "Без остроты " + where[0].lower() + where[1:]
            gone = [d for d in sel_all if not d.available]
            if recommend_verb or wants_hit:
                r = self.suggest(sel, state, "Советую", 2)
                if not r:
                    return Reply("recommend", "В этом разделе сейчас ничего нет в наличии.")
                if cats == [WINE_CATEGORY] and any(d.wine for d in self.dishes):
                    r.text = r.text.replace(" Про любое расскажу подробнее.", "") + \
                        " Скажите, к какому блюду, и я подберу вино к нему."
                return r
            sel.sort(key=lambda d: not d.hit)
            if len(cats) > 1 and all(c in self.drink_cats for c in cats) and len(sel) > LIST_CHUNK + 1 and \
                    not found and not tail_words_differ(cats):
                return self.bar_sections(cats, sel, state)
            # «пицца маргарита есть?»: названа позиция, которой в разделе нет
            unknown = [t for t in dish_toks if t not in STOP and len(t) >= 4 and t not in FILLERS and
                       not asks([t]) and not has_word([t], "есть", "имеет", "посовет", "мяс", "меню", "хоч",
                                                                         "хотел", "вариант",
                                                                         "расскаж", "покаж", "назов", "перечисл") and
                       not (cats == [WINE_CATEGORY] and has_word([t], *[p for p, _ in WINE_STYLES], "полусух"))]
            if unknown and not found and has_word(toks, "есть", "имеет", "бывает"):
                where = "Такой позиции у нас нет. " + where
            tail = ("Сейчас нет в наличии: " + join_names([d.name for d in gone]) + ". ") if gone else ""
            if not sel:
                return Reply("recommend", f"{where} сейчас ничего нет в наличии.", [], [])
            r = self.say_list(f"{where} у нас", sel, state, tail=tail + "Про любое расскажу подробнее.")
            if wine_later:
                r.text = "Давайте сначала выберем блюдо, а вино подберу к нему. " + r.text
            return r

        # просили конкретный тип (например, «вино»), анкер «к стейку» отброшен
        if found and (recommend_verb or anchor):
            d = found[0] if len(found) == 1 else None
            if d:
                self._last_filtered = False
                if not d.available:
                    return Reply("recommend", self.availability_text(d), [], [d.id])
                if d.category in (WINE_CATEGORY, "Напитки") or not d.story:
                    t = f"{d.name}: {price_words(d)}"
                    if d.volume and not d.price_per:
                        t += f" за {say_volume(d.volume)}"
                    t += "."
                    if d.story:
                        t += " " + d.story
                else:
                    t = f"Советую «{d.name}». " + self.pitch(d)
                return Reply("recommend", t, [], [d.id])

        if anchor and not found:
            sel = [d for d in avail if d.category == "Напитки" or self.is_drink(d)]
            if sel:
                return self.say_list("Из напитков у нас", sel, state)

        # популярное; на повторный «что посоветуете?» — другие блюда
        popular_q = has_word(toks, "популярн", "хит", "заказыва")
        return self.suggest([d for d in mains if d.hit or d.story], state, rotate=not popular_q)

"""
Сценарий разговора Кати (решение Андрея 25.11.2026, «Схема разговора Кати»): разговор ведёт сервер, а не нейросеть.

Сервер помнит шаг (state["sc"]): какой вопрос задан, какие ответы ждём, тему (блюдо/напиток), раздел, что уже
предложено. Ответ гостя сопоставляется с ожидаемыми вариантами (слова, близкое слово, при желании — лёгкая модель);
темы меняет только гость. Заказ, «Всё верно?», счёт, аллергия, вопросы о составе и цене — как раньше, по правилам
menu_logic: сценарий им фразу отдаёт и свой шаг не теряет.

Основа — стандарт обслуживания ресторана (service_standard.json): дерево советов, пары к блюдам, вино по бокалу,
слова, которых Катя не говорит. Не поняла — переспрашивает тот же вопрос короче; официанта сама не зовёт.
"""
import difflib
import json
import os
import re

from menu_logic import Reply, tokens, has_word, starts, list_pick, price_words, WINE_CATEGORY, YES_WORDS

HERE = os.path.dirname(os.path.abspath(__file__))
STANDARD_FILE = os.path.join(HERE, "service_standard.json")

# Ответы правил, которые сценарий не перебивает: гость сказал что-то конкретное
RULES_KEEP = {"order", "order_clarify", "order_dup", "order_fix", "cancel", "bill", "bill_offer", "bill_ask", "bill_upsell",
              "pay_help", "allergy", "contains", "composition", "price", "weight", "cooking", "story", "dish_info",
              "availability", "call_waiter", "service", "complaint", "review", "orders", "orders_sent", "wait_time",
              "bill_sum", "goodbye", "stop", "light", "autotest", "remark", "repeat", "relay", "relay_ask",
              "sound_check", "tech", "no_data", "wine_pair", "wine_story", "hello", "thanks"}

NO = {"нет", "неа", "не", "ничего", "нисколько", "никакой", "никакое", "никакую"}
REFUSE = ("не хочу", "не надо", "не нужно", "отстань", "передумал", "передумала", "стоп", "замолч", "хватит", "не буду",
          "никакой", "никакое", "никакую", "отмена", "отмени")
ENOUGH = ("ничего", "хватит", "не надо", "не нужно", "всё", "все спасибо", "пока ничего", "больше ничего", "достаточно")
MORE = ("еще", "ещё", "другие", "другое", "другой", "другую", "остальн", "кроме", "иное", "иначе", "что еще", "варианты")
NOT_THAT = ("не то", "не хочу", "не нравит", "не люблю", "другое", "что-то другое", "не это", "не такое", "не подходит")
REPEAT = ("повтор", "какие ты", "какой ты", "каким ты", "что ты сказала", "с каким ты", "еще раз", "ещё раз",
          "не расслышал", "не понял")
COMP = ("что в", "из чего", "состав", "что входит", "что там")
TELL = ("расскаж", "подробн", "что за", "что такое", "какой он", "какая она", "опиши", "чем он", "чем она")


def _norm(text):
    return " ".join(tokens(text))


def _first_sentence(story, limit=16):
    """Короткое описание из «Подачи»: после двоеточия, до первой точки; длинное — до « — » или до запятой, слова не рвём."""
    s = (story or "").strip()
    if ":" in s[:40]:
        s = s.split(":", 1)[1].strip()
    s = re.split(r"(?<=[.!?])\s", s)[0].rstrip(".!? ")
    if len(s.split()) > limit and " — " in s and len(s.split(" — ")[0].split()) >= 4:
        s = s.split(" — ")[0]
    if len(s.split()) > limit + 4:
        head = " ".join(s.split()[:limit])
        s = head[:head.rfind(",")] if "," in head else head
    return s[:1].lower() + s[1:] if s and not s[:2].isupper() else s


# --------------------------------------------------------------------------- шаги и варианты ответа
# вариант: (метка, основы слов)
KIND = [("блюдо", ("блюд", "поест", "еда", "еду", "есть", "кушат", "покуш", "перекус", "плотн", "сыт", "голод",
                    "закуск", "салат", "горяч", "суп", "паст", "пицц", "ролл", "суши", "десерт", "мяс", "рыб", "сладк")),
        ("напиток", ("напит", "напи", "пить", "выпит", "попит", "выпьем", "кофе", "чай", "пиво", "пива", "вин", "коктейл",
                     "лимонад", "сок", "фреш", "вод", "алкогол", "безалког", "покрепч", "крепк", "настойк", "виски",
                     "коньяк", "водк", "освеж"))]
HUNGER = [("плотно", ("плотн", "поплотн", "сыт", "посытн", "голод", "наест", "основн", "горяч", "обед", "ужин", "серьезн")),
          ("перекусить", ("перекус", "легк", "легон", "немного", "небольш", "чуть", "закус", "салат", "ролл", "суши"))]
GROUP_MAIN = [("горячее", ("горяч", "мяс", "стейк", "огн", "огне", "гриль", "рыб", "птиц", "суп", "супчик", "второе",
                           "основн")),
              ("пасту", ("паст", "макарон", "спагет", "тальятел", "ризони", "карбонар")),
              ("пиццу", ("пицц", "кальцон"))]
GROUP_LIGHT = [("салат", ("салат",)),
               ("закуску", ("закуск", "закусоч", "антипаст", "тапас", "сыр", "колбас", "кревет")),
               ("роллы", ("ролл", "суши", "сет", "японск"))]
PRODUCT = [("мясо", ("говя", "свин", "бекон", "колбас", "пепперон", "телят", "ветчин", "баран", "стейк", "рибай",
                     "пастрам", "прошут", "мачете", "мяс")),
           ("птицу", ("кури", "курин", "индейк", "цыпл", "утк", "птиц")),
           ("рыбу", ("лосос", "рыб", "дорадо", "тунц", "тунец", "угр", "угор", "сибас", "семг", "форел", "уха", "самон")),
           ("морепродукты", ("кревет", "кальмар", "мид", "краб", "морепродукт", "осьминог", "эби", "морск")),
           ("что-то без мяса", ("без мяса", "вегет", "овощ", "гриб", "сыр", "постн"))]
PRODUCT_LABEL = {"мясо": "с мясом", "птицу": "с птицей", "рыбу": "с рыбой", "морепродукты": "с морепродуктами",
                 "что-то без мяса": "без мяса"}
DRINK_KIND = [("безалкогольное", ("безалког", "без алког", "безалк", "освеж", "кофе", "чай", "лимонад", "сок", "фреш",
                                  "вод", "кол", "спрайт", "швепс", "морс", "компот")),
              ("легче", ("легч", "полегч", "легк", "лёгк", "слаб")),
              ("покрепче", ("покрепч", "крепк", "крепч", "алкогол", "пиво", "пива", "вин", "виски", "коньяк", "водк",
                            "настойк", "коктейл", "ром", "текил", "джин", "градус"))]
SOFT = [("кофе", ("кофе", "кофей", "капуч", "латте", "американ", "эспрес", "раф")),
        ("чай", ("чай", "чая", "чаю", "чаек")),
        ("лимонад", ("лимонад", "сок", "фреш", "морс", "газиров", "кол", "спрайт", "швепс", "вод"))]
STRONG = [("пиво", ("пив",)), ("вино", ("вин", "бокал", "игрист", "шампан", "просекк")),
          ("что-то крепче", ("крепч", "покрепч", "крепк", "виски", "коньяк", "водк", "настойк", "ром", "текил", "джин"))]
LIGHTER = [("пиво", ("пив",)), ("вино", ("вин", "бокал", "игрист", "шампан", "просекк")),
           ("лёгкий коктейль", ("коктейл", "шприц", "апероль", "лёгк"))]
COFFEE = [("с молоком", ("молок", "сливк", "капуч", "латте", "раф", "флэт")), ("без молока", ("без", "черн", "эспрес", "американ"))]
TEA = [("классический", ("класс", "обычн", "черн", "зелен", "простой", "ассам", "сенча", "эрл")),
       ("авторский", ("автор", "фрукт", "ягод", "облеп", "малин", "необычн", "особ", "трав", "троян", "ромаш", "мят"))]
BEER = [("разливное", ("разлив", "кран")), ("в бутылке", ("бутыл",)), ("безалкогольное", ("безалког",))]
WINE = [("красное", ("красн",)), ("белое", ("бел",)), ("игристое", ("игрист", "шампан", "брют", "просекк", "кава")),
        ("розовое", ("розов", "розе"))]
SPIRIT = [("виски", ("виски",)), ("коньяк", ("коньяк",)), ("настойку", ("настойк", "наливк")),
          ("водку", ("водк",)), ("ром", ("ром",)), ("текилу", ("текил",)), ("джин", ("джин",))]
NAST = [("ягодную", ("ягод", "вишн", "черник", "малин", "гранат", "клюкв")),
        ("фруктовую", ("фрукт", "фейхоа", "облеп", "апельс", "цитрус")),
        ("с пряностями", ("пря", "специ", "остр", "чили", "перц", "ром", "барбарис"))]
NAST_TAG = {"ягодную": ("вишн", "черни", "гранат", "малина-чили"), "фруктовую": ("фейхоа", "облепих"),
            "с пряностями": ("специ", "чили", "барбарис")}
COCKTAIL = [("освежающий", ("освеж", "свеж", "легк", "кисл", "цитрус", "шприц")),
            ("послаще", ("слад", "сладк", "послащ", "десерт", "сливоч"))]

QUESTIONS = {
    "kind": "Подсказать блюдо или напиток?",
    "hunger": "Хотите поесть плотно или перекусить?",
    "group_main": "Горячее, пасту или пиццу?",
    "group_light": "Салат, закуску или роллы?",
    "dkind": "Вам безалкогольное или покрепче?",
    "dsoft": "Кофе, чай или лимонад?",
    "dstrong": "Пиво, вино или что-то крепче?",
    "dlight": "Пиво, вино или лёгкий коктейль?",
    "dcoffee": "С молоком или без молока?",
    "dtea": "Классический чай или авторский?",
    "dbeer": "Разливное или в бутылке?",
    "dwine": "Красное, белое или игристое?",
    "dspirit": "Виски, коньяк или настойку?",
    "dnast": "Ягодную, фруктовую или с пряностями?",
    "dcock": "Освежающий или послаще?",
}
OPTIONS = {"kind": KIND, "hunger": HUNGER, "group_main": GROUP_MAIN, "group_light": GROUP_LIGHT, "dkind": DRINK_KIND,
           "dsoft": SOFT, "dstrong": STRONG, "dlight": LIGHTER, "dcoffee": COFFEE, "dtea": TEA, "dbeer": BEER,
           "dwine": WINE, "dspirit": SPIRIT, "dnast": NAST, "dcock": COCKTAIL}
SHORT = {"kind": "Блюдо или напиток?", "hunger": "Плотно или перекусить?", "dkind": "Безалкогольное или покрепче?"}

GROUP_CATS = {"горячее": ["Блюдо на огне", "Супы"], "пасту": ["Пасты"], "пиццу": ["Неаполитанские пиццы", "Пиццы Кальцоне"],
              "салат": ["Салаты"], "закуску": ["Холодные закуски", "Горячие закуски", "Антипасти"],
              "роллы": ["Роллы", "Суши", "Сеты"]}
GROUP_NAME = {"горячее": "горячие блюда", "пасту": "пасты", "пиццу": "пиццы", "салат": "салаты", "закуску": "закуски",
              "роллы": "роллы"}
SIBLING = {"горячее": "пасту", "пасту": "пиццу", "пиццу": "горячее", "салат": "закуску", "закуску": "роллы",
           "роллы": "салат"}
DRINK_CATS = {"лимонад": ["Лимонады", "Фреш", "Соки и газировка", "Безалкогольные коктейли"],
              "классический": ["Чай"], "авторский": ["Авторские чаи", "Осеннее предложение"],
              "виски": ["Виски"], "коньяк": ["Коньяк"], "водку": ["Водка"], "ром": ["Ром"], "текилу": ["Текила"],
              "джин": ["Джин"], "лёгкий коктейль": ["Авторские коктейли", "Классические коктейли"]}
COFFEE_PICK = {"с молоком": ["Капучино", "Латте", "Флэт уайт"], "без молока": ["Американо", "Эспрессо", "Допио"]}
COCKTAIL_PICK = {"освежающий": ["Аперитив Шприц", "Освежающий просекко", "Апероль Шприц"],
                 "послаще": ["Пина колада", "Десертный алхимик", "Сладкий виски"]}
BEER_TEXT = {"разливное": "разливное пиво", "в бутылке": "бутылочное пиво", "безалкогольное": "безалкогольное пиво"}

FUZZY_CUTOFF = 0.66
SPLIT_FROM = 7          # раздел больше 7 блюд — сначала вопрос «с мясом, с рыбой…», иначе сразу два блюда
ADVICE = ("посовет", "подскаж", "подсказ", "помог", "помоч", "порекоменд", "выбр", "выбир", "совет")
MODEL_INTENTS = {"chat", "unclear", "out_of_scope", "clarify", "not_in_menu"}
PRICE = ("сколько", "стоит", "цен", "почем", "стоимост")
AGAIN = ("один", "одну", "одно", "такой", "такое", "такую", "такие", "повтор", "того же")


def _word_hits(toks, joined, opts):
    """Какие варианты гость назвал словами (по основам; «без мяса» — фразой)."""
    hit = []
    for label, stems in opts:
        if any((" " in s and s in joined) or (" " not in s and has_word(toks, s)) for s in stems):
            hit.append(label)
    return hit


def _fuzzy(toks, opts):
    """Ошибка распознавания: «питка» → «напиток». Близкое слово к самим вариантам ответа."""
    words = {}
    for label, stems in opts:
        for w in [label] + [s for s in stems if len(s) >= 4]:
            for part in w.split():
                if len(part) >= 4:
                    words[part] = label
    for t in toks:
        if len(t) < 4:
            continue
        m = difflib.get_close_matches(t, list(words), n=1, cutoff=FUZZY_CUTOFF)
        if m:
            return words[m[0]]
    return None


def pick_option(text, opts):
    toks = tokens(text)
    joined = " ".join(toks)
    hit = _word_hits(toks, joined, opts)
    if len(hit) == 1:
        return hit[0]
    if len(hit) > 1:
        # «не алкогольное» / «без молока»: если есть «без …», берём вариант с «без»
        for h in hit:
            if h.startswith("без") and "без" in toks:
                return h
        # «покрепче, пиво» — берём последнее названное
        last = max(hit, key=lambda h: max((i for i, t in enumerate(toks)
                                           if any(starts(t, s) for s in dict(opts)[h] if " " not in s)), default=-1))
        return last
    return _fuzzy(toks, opts)


class Scenario:
    def __init__(self, path=STANDARD_FILE):
        self.std = {}
        try:
            with open(path, encoding="utf-8") as f:
                self.std = json.load(f)
        except (OSError, ValueError):
            self.std = {}
        self.never = [tuple(x) for x in self.std.get("never_say", []) if isinstance(x, list) and len(x) == 2]
        self.by_glass = {k: v for k, v in (self.std.get("wine_by_glass") or {}).items() if not k.startswith("_")}
        self.wine_fix = {k: v for k, v in (self.std.get("wine_fix") or {}).items() if not k.startswith("_")}
        pair = self.std.get("pairing") or {}
        self.pair_cat = {k: v for k, v in (pair.get("by_category") or {}).items() if not k.startswith("_")}
        self.bread = pair.get("bread") or []
        self.beer_snacks = pair.get("beer_snacks") or []

    # ------------------------------------------------------------------ помощники меню
    @staticmethod
    def _find(bot, name):
        low = name.lower()
        return next((d for d in bot.dishes if d.name.lower() == low), None)

    def _pool(self, bot, cats):
        out = [d for c in cats for d in bot.dishes if d.category == c and d.available]
        out.sort(key=lambda d: (not d.hit,))
        return out

    @staticmethod
    def product(d):
        name = d.name.lower().replace("ё", "е")
        comp = (d.composition or "").lower().replace("ё", "е")
        for text in (name, comp):
            for label, stems in PRODUCT[:4]:
                if any(s in text for s in stems if " " not in s):
                    return label
        return "что-то без мяса"

    def glass_wine(self, bot, d):
        """Бокал вина к блюду: замена из стандарта → пара меню, если её наливают бокалом."""
        if d.name in self.by_glass:
            w = self._find(bot, self.by_glass[d.name][0])
            return w, self.by_glass[d.name][1]
        name, why = (self.wine_fix[d.name] if d.name in self.wine_fix else (d.wine, d.wine_why))
        w = self._find(bot, name) if name else None
        if w and "150" in (w.volume or "") and w.available:
            return w, why
        return None, ""

    @staticmethod
    def wine_color(w):
        c = (w.composition or "").lower()
        if any(x in c for x in ("игрист", "брют", "просекко", "кава", "креман")):
            return "игристое"
        for col in ("красное", "белое", "розовое"):
            if col in c:
                return col
        return ""

    # ------------------------------------------------------------------ речь
    def clean(self, text):
        """«Слова, которые меняем» из стандарта: Катя их не говорит."""
        low = text.lower()
        for bad, good in self.never:
            if bad in low:
                i = low.find(bad)
                if good:
                    text = text[:i] + good + text[i + len(bad):]
                else:
                    text = re.sub(r"\s*\b" + re.escape(bad) + r"\w*", "", text, flags=re.I)
                low = text.lower()
        return re.sub(r"\s{2,}", " ", text).strip()

    def ask(self, state, step, reply_intent="sc_ask", lead="", **extra):
        sc = state.setdefault("sc", {})
        sc.update(extra)
        sc["step"], sc["miss"] = step, 0
        state.pop("pending", None)
        q = QUESTIONS[step]
        if extra.get("question"):
            q = extra["question"]
        sc["q"] = q
        return Reply(reply_intent, (lead + " " + q).strip())

    def reask(self, state):
        sc = state["sc"]
        sc["miss"] = sc.get("miss", 0) + 1
        q = sc.get("q") or QUESTIONS.get(sc["step"], "")
        if sc["step"] in ("offer", "pair", "focus", "more"):
            q = sc.get("q") or "Что выберете?"
        short = SHORT.get(sc["step"], q)
        text = ("Простите, не расслышала. " + q) if sc["miss"] == 1 else ("Простите. " + short)
        return Reply("sc_reask", text)

    # ------------------------------------------------------------------ предложение
    def offer(self, bot, state, pool, title, kind="dish", n=2):
        sc = state.setdefault("sc", {})
        seen = set(sc.get("seen", []))
        rest = [d for d in pool if d.id not in seen]
        if not rest:
            return None
        pick = rest[:n]
        sc.update(step="offer", pool=[d.id for d in pool], offered=[d.id for d in pick], title=title, kind=kind, miss=0)
        sc["seen"] = list(seen | {d.id for d in pick})
        state.pop("pending", None)
        if kind == "dish" or len(pick) <= 2:
            parts = []
            for i, d in enumerate(pick):
                desc = _first_sentence(d.story)
                lead = "Советую" if i == 0 else "Или"
                parts.append(f"{lead} «{d.name}»" + (f": {desc}." if desc else "."))
            text = " ".join(parts) + " Что выберете?"
        else:
            names = [f"«{d.name}»" for d in pick]
            text = "Могу предложить " + ", ".join(names[:-1]) + " или " + names[-1] + ". Что выберете?"
        sc["q"] = "Что выберете?"
        return Reply("sc_offer", self.clean(text), dish_ids=[d.id for d in pick])

    def offer_more(self, bot, state):
        sc = state["sc"]
        pool = [bot.by_id[i] for i in sc.get("pool", []) if i in bot.by_id]
        r = self.offer(bot, state, pool, sc.get("title", ""), sc.get("kind", "dish"), n=len(sc.get("offered", [])) or 2)
        if r:
            r.text = r.text.replace("Советую", "Ещё советую", 1) if r.text.startswith("Советую") else "Ещё " + r.text[0].lower() + r.text[1:]
            return r
        group = sc.get("group")
        sib = SIBLING.get(group)
        if sib:
            sc.update(step="sibling", sibling=sib, q=f"Посмотреть {GROUP_NAME[sib]}?", miss=0)
            return Reply("sc_ask", f"Это все {GROUP_NAME.get(group, 'варианты')}. Посмотреть {GROUP_NAME[sib]}?")
        sc.update(step="offer", q="Что выберете?")
        names = [bot.by_id[i].name for i in sc.get("offered", []) if i in bot.by_id]
        return Reply("sc_offer", "Других вариантов здесь нет. " +
                     (f"Остаются «{names[0]}»" + (f" и «{names[1]}»" if len(names) > 1 else "") + ". Что выберете?"
                      if names else "Что-нибудь другое?"))

    def group_offer(self, bot, state, group, product=None):
        cats = GROUP_CATS[group]
        pool = self._pool(bot, cats)
        sc = state.setdefault("sc", {})
        sc["group"] = group
        if product:
            pool = [d for d in pool if self.product(d) == product] or pool
        elif len(pool) > SPLIT_FROM:
            counts = {}
            for d in pool:
                p = self.product(d)
                counts[p] = counts.get(p, 0) + 1
            labels = [p for p, _ in sorted(counts.items(), key=lambda x: -x[1])][:3]
            if len(labels) >= 2:
                opts = [(lab, dict(PRODUCT)[lab]) for lab in labels]
                lab2 = [PRODUCT_LABEL[x] for x in labels]
                q = ", ".join(lab2[:-1]) + " или " + lab2[-1] + "?"
                q = q[:1].upper() + q[1:]
                sc.update(step="product", popts=labels, q=q, miss=0, group=group)
                state.pop("pending", None)
                return Reply("sc_ask", q)
        return self.offer(bot, state, pool, GROUP_NAME[group]) or Reply("sc_offer", "Сейчас здесь ничего нет. Посмотрим другое?")

    def drink_offer(self, bot, state, cats=None, names=None, title="", n=3):
        if names:
            pool = [d for d in (self._find(bot, x) for x in names) if d and d.available]
        else:
            pool = self._pool(bot, cats or [])
        return self.offer(bot, state, pool, title, kind="drink", n=n) or \
            Reply("sc_offer", "Сейчас такого нет. Подсказать другой напиток?")

    def wine_offer(self, bot, state, color):
        wines = [d for d in bot.dishes if d.category == WINE_CATEGORY and d.available and self.wine_color(d) == color]
        glass = [d for d in wines if "150" in (d.volume or "")]
        # к заказанному блюду — его пара первой
        first = []
        for o in reversed(state.get("orders", [])):
            d = bot.by_id.get(o.get("dish_id"))
            if d and d.category != WINE_CATEGORY:
                w, _ = self.glass_wine(bot, d)
                if w and self.wine_color(w) == color:
                    first = [w]
                    break
        pool = first + [w for w in (glass or wines) if w not in first]
        return self.offer(bot, state, pool, "вина", kind="drink", n=2) or Reply("sc_offer", "Сейчас такого вина нет.")

    # ------------------------------------------------------------------ переходы
    def route(self, bot, state, step, label):
        """Гость выбрал вариант label на шаге step → следующий вопрос или предложение."""
        if step == "kind":
            return self.ask(state, "hunger" if label == "блюдо" else "dkind", kind="dish" if label == "блюдо" else "drink")
        if step == "hunger":
            return self.ask(state, "group_main" if label == "плотно" else "group_light")
        if step in ("group_main", "group_light"):
            return self.group_offer(bot, state, label)
        if step == "product":
            return self.group_offer(bot, state, state["sc"].get("group"), product=label)
        if step == "dkind":
            return self.ask(state, {"безалкогольное": "dsoft", "покрепче": "dstrong", "легче": "dlight"}[label])
        if step == "dsoft":
            if label == "кофе":
                return self.ask(state, "dcoffee")
            if label == "чай":
                return self.ask(state, "dtea")
            return self.drink_offer(bot, state, DRINK_CATS["лимонад"], title="напитки")
        if step in ("dstrong", "dlight"):
            if label == "пиво":
                return self.ask(state, "dbeer")
            if label == "вино":
                return self.ask(state, "dwine")
            if label == "лёгкий коктейль":
                return self.ask(state, "dcock")
            return self.ask(state, "dspirit")
        if step == "dbeer":
            return self.order_text(bot, state, BEER_TEXT[label])
        if step == "dcoffee":
            return self.drink_offer(bot, state, names=COFFEE_PICK[label], title="кофе")
        if step == "dtea":
            return self.drink_offer(bot, state, DRINK_CATS[label], title="чай")
        if step == "dwine":
            return self.wine_offer(bot, state, label)
        if step == "dspirit":
            if label == "настойку":
                return self.ask(state, "dnast")
            return self.drink_offer(bot, state, DRINK_CATS[label], title=label)
        if step == "dnast":
            tags = NAST_TAG[label]
            pool = [d for d in self._pool(bot, ["Настойки"]) if any(t in d.name.lower() for t in tags)]
            return self.offer(bot, state, pool, "настойки", kind="drink", n=3) or \
                self.drink_offer(bot, state, ["Настойки"], title="настойки")
        if step == "dcock":
            return self.drink_offer(bot, state, names=COCKTAIL_PICK[label], title="коктейли", n=2)
        return None

    def jump(self, bot, state, text, deeper_than=None):
        """Гость сам назвал раздел или вид напитка («а пиццы есть?», «давай пиво»): сразу туда (тему меняет только гость)."""
        toks = tokens(text)
        joined = " ".join(toks)
        levels = (("group_main", GROUP_MAIN[1:]), ("group_light", GROUP_LIGHT), ("dbeer_jump", [("пиво", ("пив",))]),
                  ("dwine_jump", [("вино", ("вин",))]), ("dsoft", SOFT), ("dkind", DRINK_KIND[:2]))
        if deeper_than in ("dsoft",):
            levels = ()
        elif deeper_than in ("dstrong", "dlight", "dkind"):
            levels = tuple(x for x in levels if x[0] in ("dbeer_jump", "dwine_jump", "dsoft")) if deeper_than == "dkind" \
                else tuple(x for x in levels if x[0] in ("dbeer_jump", "dwine_jump"))
        for step, opts in levels:
            hit = _word_hits(toks, joined, opts)
            if len(hit) == 1:
                if step == "dbeer_jump":
                    return self.ask(state, "dbeer", kind="drink")
                if step == "dwine_jump":
                    return self.ask(state, "dwine", kind="drink")
                return self.route(bot, state, step, hit[0])
        if deeper_than in (None, "kind", "hunger") and has_word(toks, "горяч", "стейк", "огн", "суп"):
            return self.group_offer(bot, state, "горячее")
        return None

    # ------------------------------------------------------------------ вход
    def active(self, state):
        sc = state.get("sc") or {}
        return bool(sc.get("step"))

    def wants_start(self, state, toks=()):
        if state.get("pending") in ("call_help", "more_help"):
            return True
        # «Что ему передать?» — «помоги выбрать поесть», «подсказать что»: совет сценарием
        return state.get("pending") in ("call_extra", "take_order") and has_word(toks, *ADVICE) or \
            (state.get("pending") in ("call_extra", "take_order") and "не знаю" in " ".join(toks))

    def handle(self, bot, text, state, rules_peek):
        """Фраза гостя, когда сценарий ведёт разговор. rules_peek(text) → Reply правил на копии состояния.
        Возвращает Reply или None (тогда отвечают правила как обычно)."""
        state["sc_on"] = 1        # пару после заказа предлагает сценарий (after_order), правила — только «Что-нибудь ещё?»
        toks0 = tokens(text)
        if state.get("pending") == "call_extra" and not self.active(state) and toks0 and \
                not has_word(toks0, *ADVICE) and "не знаю" not in " ".join(toks0):
            peek0 = rules_peek(text)
            if peek0 is not None and peek0.intent in MODEL_INTENTS:
                # «Что ему передать?» — непонятная фраза (шум, ошибка распознавания): переспросить, советов не давать
                return Reply("sc_reask", "Простите, не расслышала. Что передать официанту?")
            return None
        start = not self.active(state) and self.wants_start(state, toks0)
        if not self.active(state) and not start:
            return None
        if start:
            pend = state.pop("pending", None)
            state["sc"] = {"step": "kind", "q": QUESTIONS["kind"], "miss": 0, "seen": (state.get("sc") or {}).get("seen", [])}
            def peek_as_was(t):
                # правила должны видеть тот шаг, что был до сценария («Подсказать блюдо или напиток?» → «и чизкейк»)
                if pend:
                    state["pending"] = pend
                try:
                    return rules_peek(t)
                finally:
                    state.pop("pending", None)
            r = self.escape(bot, text, state, peek_as_was, self._handle(bot, text, state, peek_as_was, True))
            if r is None:
                # конкретная просьба («и чизкейк») — правилам с тем же шагом, что был
                state.pop("sc", None)
                if pend:
                    state["pending"] = pend
            return r
        if (state.get("sc") or {}).get("step") in ("kind", "more"):
            # «Подсказать блюдо или напиток?» / «Что-нибудь ещё?» — для правил это тот же шаг, что call_help:
            # «и чизкейк» — дозаказ с «Всё верно?», а не рассказ о блюде
            def peek_help(t):
                state["pending"] = "call_help"
                try:
                    return rules_peek(t)
                finally:
                    state.pop("pending", None)
            r = self.escape(bot, text, state, peek_help, self._handle(bot, text, state, peek_help, False))
            if r is None:
                state.pop("sc", None)
                state["pending"] = "call_help"
            return r
        return self.escape(bot, text, state, rules_peek, self._handle(bot, text, state, rules_peek, False))

    def escape(self, bot, text, state, rules_peek, r):
        """Сценарий не понял ответ («Простите, не расслышала…»). Не крутим вопрос по кругу (журнал 26.11: 9 раз
        «Классический чай или авторский?»): отказ — отпускаем; другая тема, которую поняли правила, — к правилам;
        «посоветуй» — выбираем сами; второй раз не поняли — выбираем сами (вопрос) или отпускаем (предложение)."""
        if r is None or r.intent != "sc_reask" or not self.active(state):
            return r
        sc = state["sc"]
        step = sc["step"]
        toks = tokens(text)
        joined = " ".join(toks)
        if any(p in joined for p in REFUSE) or (toks and toks[0] in NO):
            state.pop("sc", None)
            return Reply("sc_end", "Хорошо. Если понадоблюсь, коснитесь светильника.")
        peek = rules_peek(text) if toks else None
        if peek is not None and peek.intent not in MODEL_INTENTS | {"greeting", "goodbye", "thanks"} and \
                not peek.intent.startswith("sc_"):
            state.pop("sc", None)          # гость сменил тему («какие есть десерты?») — отвечают правила
            return None
        offered = [bot.by_id[i] for i in sc.get("offered", []) if i in bot.by_id]
        if has_word(toks, *ADVICE) or "не знаю" in joined or "на ваш вкус" in joined or "любой" in toks or "любое" in toks:
            if step in ("offer", "focus", "pair") and offered:
                d = offered[0]
                sc.update(step="focus", focus=d.id, q="Принести?", miss=0)
                return Reply("sc_offer", f"Тогда советую «{d.name}». Принести?", dish_ids=[d.id])
            opts = OPTIONS.get(step) if step != "product" else [(lab, ()) for lab in sc.get("popts", [])]
            if opts:
                sc["miss"] = 0
                r2 = self.route(bot, state, step, opts[0][0])
                if r2 is not None:
                    r2.text = "Подскажу сама. " + r2.text
                    return r2
        if sc.get("miss", 0) >= 3:
            # два переспроса не помогли — отпускаем гостя (официанта сама не зовём, решение Андрея 25.11)
            state.pop("sc", None)
            return Reply("sc_end", "Хорошо. Если понадоблюсь, коснитесь светильника.")
        return r

    def _handle(self, bot, text, state, rules_peek, start):
        sc = state["sc"]
        step = sc["step"]
        toks = tokens(text)
        joined = " ".join(toks)
        if not toks:
            return self.reask(state)

        hard = [p for p in REFUSE if p in joined and p != "не хочу"]
        refuse_all = joined.endswith("не хочу") or re.search(r"не хочу .*\bхочу ", joined)
        if step in ("pair", "offer", "focus") and ("зачем" in toks or hard or refuse_all):
            # «зачем мне закуски к пиву», «не хочу пиво, хочу чай» (журнал 26.11): не повторяем предложение
            state.pop("sc", None)
            tail = joined.rsplit("хочу ", 1)[1] if "хочу " in joined and not joined.endswith("не хочу") else ""
            tail = "" if tail.startswith(("пив", "закус")) else tail
            j = self.jump(bot, state, tail) if tail else None
            if j:
                j.text = "Хорошо. " + j.text
                return j
            return Reply("sc_end", "Хорошо, не буду. Если что-то понадобится, скажите.")
        peek = rules_peek(text)
        if step in ("offer", "focus") and has_word(toks, *ADVICE) and sc.get("offered") and \
                not any(p in joined for p in MORE + NOT_THAT):
            # «что порекомендуешь?» на «Что выберете?» — выбираем из предложенного сами, а не начинаем заново
            d = bot.by_id.get(sc["offered"][0])
            if d:
                sc.update(step="focus", focus=d.id, q="Принести?", miss=0)
                return Reply("sc_offer", f"Тогда советую «{d.name}». Принести?", dish_ids=[d.id])
        # конкретное (заказ, счёт, состав, аллергия…) — отвечают правила; шаг сценария остаётся
        if peek is not None and peek.intent in RULES_KEEP and not self._is_our_answer(bot, step, text, toks, joined, sc):
            return None

        if any(p in joined for p in ENOUGH) or (all(t in NO | {"спасибо", "пока"} for t in toks)):
            if step in ("pair", "more", "sibling", "focus"):
                state.pop("sc", None)
                return Reply("sc_end", "Хорошо.")
            if step in ("kind",) or all(t in NO | {"спасибо"} for t in toks):
                state.pop("sc", None)
                return Reply("sc_end", "Хорошо. Если понадоблюсь, коснитесь светильника.")

        if step in ("more", "pair") and has_word(toks, *AGAIN) and state.get("orders"):
            last = bot.by_id.get(state["orders"][-1].get("dish_id"))
            if last:
                return self.order_text(bot, state, "ещё " + last.name)
        if step == "more":
            if all(t in YES_WORDS | {"да", "хочу", "можно", "еще", "что", "нибудь", "то"} for t in toks):
                return self.ask(state, "kind")
            return self.jump(bot, state, text) or self.ask(state, "kind")

        if step == "sibling":
            if all(t in YES_WORDS | {"да", "можно", "посмотрим", "давай", "давайте"} for t in toks) or has_word(toks, "посмотр"):
                return self.group_offer(bot, state, sc.get("sibling"))
            return self.jump(bot, state, text) or self.ask(state, "kind", lead="Хорошо.")

        if step == "pair":
            return self.pair_answer(bot, state, text, toks, rules_peek)

        if step in ("offer", "focus"):
            return self.offer_answer(bot, state, text, toks, joined)

        if step in ("kind", "hunger", "dkind", "dsoft", "dstrong", "dlight"):
            j = self.jump(bot, state, text, deeper_than=step)
            if j:
                return j
        label = pick_option(text, OPTIONS.get(step, []) if step != "product" else
                            [(lab, dict(PRODUCT)[lab]) for lab in sc.get("popts", [])])
        if label:
            return self.route(bot, state, step, label)
        j = self.jump(bot, state, text)
        if j:
            return j
        if start and step == "kind":
            return Reply("sc_ask", QUESTIONS["kind"])      # «посоветуй», «не знаю»: просто вопрос, без «не расслышала»
        if all(t in YES_WORDS | {"да", "можно", "помоги", "подскажи", "посоветуй", "можешь"} for t in toks):
            q = sc.get("q") or QUESTIONS.get(step, "")
            return Reply("sc_ask", "Подскажите, что именно: " + q[:1].lower() + q[1:])
        return self.reask(state)

    def _is_our_answer(self, bot, step, text, toks, joined, sc=None):
        """Ответ на наш вопрос, хотя правила видят в нём своё («пиво» — заказ, «салат» — раздел)."""
        if step in ("offer", "focus", "pair"):
            offered = [bot.by_id[i] for i in (sc or {}).get("offered", []) if i in bot.by_id]
            if any(len(t) >= 4 and any(starts(w, t[:max(4, len(t) - 2)]) for w in _norm(d.name).split())
                   for d in offered for t in toks):
                return True
            if step == "pair" and toks and all(t in YES_WORDS | {"да", "давай", "давайте", "принеси", "принесите", "неси", "можно", "хочу"} for t in toks):
                return True       # «давай» на «Принести?» — это про предложенное, а не повтор заказа
            return bool(list_pick(toks, 3) is not None or has_word(toks, *AGAIN) and step == "pair" or any(p in joined for p in MORE + NOT_THAT + REPEAT + TELL))
        opts = OPTIONS.get(step, [])
        if not opts:
            return False
        if has_word(toks, *[w for w in ("закаж", "принес", "принеси", "хочу", "буду", "возьму", "давай") ]) and \
                len(toks) > 2 and step not in ("dbeer",):
            return False        # «принеси бокал пива» — заказ
        return pick_option(text, opts) is not None

    def offer_answer(self, bot, state, text, toks, joined):
        sc = state["sc"]
        offered = [bot.by_id[i] for i in sc.get("offered", []) if i in bot.by_id]
        if any(p in joined for p in REPEAT):
            names = " или ".join(f"«{d.name}»" for d in offered)
            return Reply("sc_offer", f"Я советовала {names}. Что выберете?", dish_ids=[d.id for d in offered])
        n = list_pick(toks, len(offered))
        named = [d for d in offered if any(len(t) >= 4 and any(starts(w, t[:max(4, len(t) - 2)]) for w in _norm(d.name).split())
                                          for t in toks)]
        if named and any(p in joined for p in COMP) and (n is None):
            parts = [f"«{d.name}»: {d.composition.rstrip('.')}" for d in named[:2] if d.composition]
            if parts:
                return Reply("sc_comp", ". ".join(parts) + ". Что выберете?", dish_ids=[d.id for d in named[:2]])
        target = offered[n] if n is not None else (named[0] if len(named) == 1 else None)
        if sc["step"] == "focus" and target is None and sc.get("focus") in bot.by_id:
            if all(t in YES_WORDS | {"да", "принеси", "принесите", "неси", "хочу", "беру", "его", "ее", "можно"} for t in toks):
                target = bot.by_id[sc["focus"]]
        if target and has_word(toks, *PRICE):
            return Reply("sc_price", f"«{target.name}» — {price_words(target)}. Что выберете?", dish_ids=[target.id])
        if target and any(p in joined for p in TELL):
            sc.update(step="focus", focus=target.id, q="Принести?")
            story = (target.story or "").strip() or _first_sentence(target.story)
            return Reply("sc_tell", self.clean(f"{story} Принести?"), dish_ids=[target.id])
        if target:
            return self.order(bot, state, target)
        if any(p in joined for p in NOT_THAT) or (sc["step"] == "focus" and toks[0] in NO):
            return self.step_back(bot, state)
        if any(p in joined for p in MORE):
            return self.offer_more(bot, state)
        j = self.jump(bot, state, text)
        if j:
            return j
        if all(t in YES_WORDS | {"да"} for t in toks) and len(offered) == 1:
            return self.order(bot, state, offered[0])
        return self.reask(state)

    def step_back(self, bot, state):
        sc = state["sc"]
        group = sc.get("group")
        if sc.get("kind") == "drink" or not group:
            return self.ask(state, "dkind" if sc.get("kind") == "drink" else "kind", lead="Хорошо.")
        opts = GROUP_MAIN if group in ("горячее", "пасту", "пиццу") else GROUP_LIGHT
        others = [lab for lab, _ in opts if lab != group]
        q = f"Тогда, может, {others[0]} или {others[1]}?"
        step = "group_main" if opts is GROUP_MAIN else "group_light"
        return self.ask(state, step, question=q, lead="Хорошо.")

    def order_text(self, bot, state, text):
        keep_seen = state.get("sc", {}).get("seen", [])
        state.pop("sc", None)
        state["sc_seen"] = keep_seen
        return bot.answer("давай " + text, state)

    def after_rules(self, reply, state):
        """Правила ответили на вопрос в сторону (состав, цена) посреди выбора: вернуть к открытому вопросу."""
        sc = state.get("sc") or {}
        if sc.get("step") and sc["step"] not in ("pair", "more", "sibling") and reply.text and \
                not reply.text.rstrip().endswith("?") and not reply.actions:
            reply.text = reply.text.rstrip() + " " + (sc.get("q") or "Что выберете?")
        return reply

    def order(self, bot, state, d):
        """Выбор сделан: дальше заказ по правилам («Всё верно?», размер бокала, прожарка)."""
        keep_seen = state.get("sc", {}).get("seen", [])
        state.pop("sc", None)
        state["sc_seen"] = keep_seen
        r = bot.answer("давай " + d.name, state)
        return r

    # ------------------------------------------------------------------ после заказа: одна пара (стандарт, решения Андрея 25.11)
    def after_order(self, bot, reply, state):
        """Правила передали заказ («Передала официанту. Что-нибудь ещё?»): одна пара к заказу вместо «Что-нибудь ещё?»."""
        items = [it for a in reply.actions if a.get("type") == "order" for it in a.get("items") or []]
        if not items or not reply.text.rstrip().endswith("Что-нибудь ещё?"):
            return reply          # правила уже предложили своё (бокал вина к блюду) — второе предложение не добавляем
        paired = set(state.get("sc_paired", []))
        offer, opts = "", []
        for it in items:
            d = bot.by_id.get(it.get("dish_id"))
            if not d:
                continue
            what = self.pair_cat.get(d.category)
            what = what.lower() if isinstance(what, str) else what
            if what is None or d.category in paired:
                continue
            if d.category == "Пиво":
                snacks = [s for s in (self._find(bot, x) for x in self.beer_snacks) if s and s.available][:2]
                if len(snacks) == 2:
                    offer = f"К пиву могу предложить «{snacks[0].name}» или «{snacks[1].name}». Что-нибудь из этого?"
                    opts = snacks
            elif "вино" in what:
                w, _ = self.glass_wine(bot, d)
                bread = [b for b in (self._find(bot, x) for x in self.bread) if b and b.available]
                if w:
                    offer = f"К этому блюду советую бокал «{w.name}»" + \
                        (f", а к нему хлеб: «{bread[0].name}» или «{bread[1].name}»" if len(bread) >= 2 else "") + ". Принести?"
                    opts = [w] + bread[:2]
            elif "хлеб" in what:
                bread = [b for b in (self._find(bot, x) for x in self.bread) if b and b.available]
                if len(bread) >= 2:
                    offer = ("К супу" if "суп" in d.category.lower() else "К блюду") + f" хлеб: «{bread[0].name}» или «{bread[1].name}»?"
                    opts = bread[:2]
            if offer:
                paired.add(d.category)
                break
        state["sc_paired"] = list(paired)
        txt = reply.text
        if offer:
            txt = re.sub(r"\s*Что-нибудь ещё\?$", "", txt).rstrip() + " " + offer
            state.pop("pending", None)
            state["sc"] = {"step": "pair", "offered": [d.id for d in opts], "q": offer.split(". ")[-1], "miss": 0,
                           "seen": state.get("sc_seen", [])}
        elif txt.endswith("Что-нибудь ещё?"):
            state.pop("pending", None)
            state["sc"] = {"step": "more", "q": "Что-нибудь ещё?", "miss": 0, "seen": state.get("sc_seen", [])}
        reply.text = txt
        return reply

    def pair_answer(self, bot, state, text, toks, rules_peek):
        sc = state["sc"]
        offered = [bot.by_id[i] for i in sc.get("offered", []) if i in bot.by_id]
        joined = " ".join(toks)
        if toks[0] in NO or any(p in joined for p in ENOUGH):
            state.pop("sc", None)
            return Reply("sc_end", "Хорошо.")
        n = list_pick(toks, len(offered))
        named = [d for d in offered if any(len(t) >= 4 and t in _norm(d.name).split() for t in toks)]
        wine = next((d for d in offered if d.category == WINE_CATEGORY), None)
        if wine and has_word(toks, "вин", "бокал") and wine not in named:
            named.insert(0, wine)
        if n is not None:
            named = [offered[n]]
        if not named and all(t in YES_WORDS | {"да", "принеси", "принесите", "неси", "хочу", "можно", "его", "давай"} for t in toks):
            named = [wine] if wine else offered[:1]
        if named:
            state.pop("sc", None)
            return bot.answer("давай " + " и ".join(d.name for d in named), state)
        if any(p in joined for p in TELL) and offered:
            d = named[0] if named else offered[0]
            return Reply("sc_tell", self.clean((d.story or "") + " Принести?"), dish_ids=[d.id])
        state.pop("sc", None)
        return None

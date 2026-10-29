"""
Перевод меню ресторана из таблицы для официантов в формат помощника (menu.xlsx).

Исходная таблица (как «Меню_Династия_для_официантов.xlsx»):
    лист «Меню»          Раздел | Фирм. | Блюдо | Примерный состав | Выход | Цена
    лист «Подача»        Раздел | Фирм. | Блюдо | Как презентовать гостю | Цена
    лист «Вино к блюдам» Раздел | Фирм. | Блюдо | Вино | Сорт · стиль · страна | Бутылка 750 мл | Бокал 150 мл | Почему подходит
    лист «Бар»           Раздел | Фирм. | Напиток | Состав | Откуда состав | Объём | Цена | Цена, пояснение |
                         Как презентовать гостю | Другие названия | Уточнить при заказе | Аллергены | Алкоголь |
                         Проверить у бармена   (необязательный)

Запуск:  python import_menu.py Меню_Династия_для_официантов.xlsx          (получится menu.xlsx рядом)
         python import_menu.py исходник.xlsx --out menu.xlsx --name 'ресторан «Династия»'

Чего в исходнике нет, скрипт выводит сам по составу, и это НАДО СВЕРИТЬ С ШЕФОМ:
  - аллергены (молоко, глютен, яйца, рыба, ...): по словам в составе;
  - «вегетарианское», «острое», «содержит алкоголь».
Лист «Справка» в menu.xlsx перечисляет, что выведено автоматически.
"""

import argparse
import re
import sys

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill

HEAD = ["id", "Название", "Категория", "Состав", "Аллергены", "Цена, ₽", "Вес / объём", "Цена за",
        "Цена, пояснение", "Приготовление", "История", "Хит", "Доступно", "Особенности", "Внешний код (iiko)",
        "Уточнить при заказе", "Другие названия", "Вино к блюду", "Почему это вино"]

WINE_CATEGORY = "Вино"

# аллерген -> признаки в составе/названии (начала слов после замены ё на е); NOT — исключения
ALLERGEN_RULES = {
    "молоко": ["сыр", "сырн", "крем-сыр", "крем-чиз", "сливк", "сливоч", "пармез", "моцарел", "горгонзол",
               "бри", "фета", "феты", "маасдам", "камамбер", "чеддер", "молок", "молоч", "маскарпоне",
               "джелато", "мороже", "мусс", "крем"],
    "глютен": ["мук", "хлеб", "гренк", "сухар", "спагетти", "тесто", "тальятелле", "ризони", "паста",
               "пшенич", "панко", "панировк", "чиабатт", "фокачч", "бисквит", "песочн", "темпур", "лапш",
               "соевый", "соевом", "терияки", "унаги", "устричн", "пицц", "кальцоне"],
    "яйца": ["яйц", "яиц", "яичн", "желток", "омлет", "тамаго", "безе", "майонез", "майо", "цезар",
             "тар-тар", "бисквит", "меренг", "чизкейк"],
    "рыба": ["рыб", "лосос", "тунец", "тунц", "дорадо", "угор", "угр", "анчоус", "бонито", "масаго", "сурими",
             "цезар", "уха"],
    "ракообразные": ["кревет", "краб", "эби"],
    "моллюски": ["кальмар", "мидии", "мидий", "устричн", "каракатиц", "морепродукт"],
    "орехи": ["орех", "кешью", "фисташ", "миндал", "фундук"],
    "арахис": ["арахис"],
    "соя": ["соев", "сои", "терияки", "унаги"],
    "кунжут": ["кунжут", "чука"],
    "горчица": ["горчиц", "дижон"],
    "сельдерей": ["сельдер"],
    "сульфиты": ["вино", "винн", "винный"],
}
ALLERGEN_NOT = {
    "молоко": ["кокосовое молоко", "кокосовом молоке", "сырой", "сырого", "сыровял"],   # кокосовое молоко — не коровье
    "глютен": ["рисовая лапша", "паста том ям", "кукурузная"],
}

MEAT_FISH = ["говяд", "говяж", "свин", "кур", "бекон", "индейк", "ветчин", "колбас", "пепперони", "прошутто",
             "пастрами", "корейк", "рибай", "диафрагм", "скерт", "мачете", "тар-тар из", "карпаччо",
             "тунец", "тунц", "лосос", "рыб", "кревет", "кальмар", "мидии", "угор", "угр", "краб", "сурими",
             "анчоус", "дорадо", "бонито", "устрич", "каракатиц", "икра", "масаго", "морепродукт", "том ям",
             "цезар", "уха", "эби", "бульон"]
SPICY = ["чили", "шрирача", "остр", "аджика", "спайси", "пепперони", "том ям"]
NOT_SPICY = ["свит чили", "сладкий перец чили"]

# блюда, о составе которых точно не знаем: никаких «вегетарианское», аллергены «уточнить»
UNKNOWN_COMPOSITION = ("уточнить", "уточнять", "меняется")

# что гость может сказать иначе, чем написано в меню
ALIASES = {
    "Джелато ванильное": "мороженое",
    "Рибай": "стейк рибай",
    "Пад-Тай с курицей и креветками": "пад тай",
    "Том Ям с морепродуктами": "томям",
    "Дорадо с соусом тар-тар": "дорада",
}

# фразы из «Подачи», написанные для официанта: помощник за столом так сказать не может
PITCH_FIX = {
    "Десерт дня от шефа": "Сегодня у шефа особенный десерт, что именно он приготовил, подскажет официант.",
}

DONENESS = ("Прожарка: с кровью (rare, рэр, рер, рейр), слабая (medium rare, медиум рэр, медиум рер), "
            "средняя (medium, медиум, средне), полная (well done, велл дан, вел дан, полностью, прожаренный)")
OPTIONS = {
    "Рибай": DONENESS,
    "Стейк Мачете": DONENESS,
    "Джелато ванильное": "Топпинг: маракуйя, шоколад, карамель",
}


def s(v):
    return "" if v is None else str(v).strip()


def norm(text):
    return text.lower().replace("ё", "е")


def has_any(text, stems, not_stems=()):
    t = norm(text)
    for bad in not_stems:
        t = t.replace(bad, " ")
    words = re.findall(r"[a-zа-я0-9-]+", t)
    for st in stems:
        if " " in st or "-" in st:
            if st in t:
                return True
        elif any(w.startswith(st) or w.split("-")[-1].startswith(st) for w in words):
            return True
    return False


def derive_allergens(name, comp):
    text = f"{name}. {comp}"
    return [a for a, stems in ALLERGEN_RULES.items() if has_any(text, stems, ALLERGEN_NOT.get(a, ()))]


def derive_features(name, comp, section):
    text = f"{name}. {comp}"
    f = []
    unknown = any(u in norm(comp) for u in UNKNOWN_COMPOSITION)
    if not unknown and not has_any(text, MEAT_FISH):
        f.append("вегетарианское")
    if has_any(text, SPICY, NOT_SPICY):
        f.append("острое")
    if has_any(comp, ["вино", "ликер", "ликёр"]):
        f.append("содержит алкоголь")
    if name in OPTIONS and "Прожарка" in OPTIONS[name]:
        f.append("прожарка на выбор")
    return ", ".join(f)


def volume_and_unit(vol, comp):
    """Выход из меню -> (вес для гостя, «цена за»). «150/30 г» -> «150 г и 30 г соуса»."""
    v = s(vol)
    if v in ("", "—", "-"):
        return "", ""
    m = re.match(r"за\s+(\d+\s*г)\s*\(от\s+(\d+\s*г),\s*сырой вес\)", v)
    if m:   # «Блюдо на огне»: цена за 100 г сырого веса, порция от 300 г
        return f"от {m.group(2)}", f"{m.group(1)} сырого веса"
    m = re.match(r"(\d+)\s*/\s*(\d+)\s*г$", v)
    if m:
        what = "компоте" if "компоте" in norm(comp) else "соуса"
        return f"{m.group(1)} г и {m.group(2)} г {what}", ""
    m = re.match(r"(\d+\s*г)\s*/\s*(\d+)\s*шт", v)
    if m:
        return f"{m.group(1)}, {m.group(2)} штук", ""
    return v, ""


def wine_name(raw):
    """«Сторкс (красное)» -> «Сторкс красное», «Хунтос (Juntos)» -> «Хунтос»."""
    return re.sub(r"\s*\(([^)]*)\)", lambda m: "" if re.search(r"[a-z]", m.group(1), re.I) else " " + m.group(1),
                  s(raw)).strip()


def bar_rows(wb, problems):
    """Лист «Бар»: напитки. Аллергены и «алкоголь» берём из листа, а не выводим по словам."""
    out = []
    for r in rows(wb, "Бар"):
        (section, star, name, comp, source, vol, price, note, pitch, aliases, options, allergens, alcohol,
         check) = (list(r) + [None] * 14)[:14]
        name = s(name)
        try:
            price = int(float(price))
        except (TypeError, ValueError):
            problems.append(f"нет цены: {name}")
            price = 0
        features = ["содержит алкоголь" if s(alcohol).lower() == "да" else "без алкоголя"]
        if has_any(f"{name}. {comp}", SPICY, NOT_SPICY):
            features.append("острое")
        if not pitch:
            problems.append(f"нет фразы для подачи: {name}")
        out.append({
            "Название": name, "Категория": s(section), "Состав": s(comp), "Аллергены": s(allergens),
            "Цена, ₽": price, "Вес / объём": s(vol), "Цена за": "", "Цена, пояснение": s(note), "Приготовление": "",
            "История": s(pitch), "Хит": "да" if s(star) else "нет", "Доступно": "да",
            "Особенности": ", ".join(features), "Внешний код (iiko)": "", "Уточнить при заказе": s(options),
            "Другие названия": s(aliases), "Вино к блюду": "", "Почему это вино": "",
            "_примерный": s(source).lower().startswith("пример"), "_проверить": s(check),
        })
    return out


def rows(wb, sheet):
    if sheet not in wb.sheetnames:
        return []
    out = []
    for r in wb[sheet].iter_rows(min_row=2, values_only=True):
        if r and s(r[0]) and len(r) > 2 and s(r[2]):
            out.append(r)
    return out


def convert(src, out, venue_name):
    wb = openpyxl.load_workbook(src, data_only=True)
    menu = rows(wb, "Меню")
    if not menu:
        sys.exit("В файле нет листа «Меню» с блюдами")
    pitch = {s(r[2]): s(r[3]) for r in rows(wb, "Подача")}
    wine_rows = rows(wb, "Вино к блюдам")
    pairing = {s(r[2]): r for r in wine_rows}

    problems = []
    dishes = []
    names = set()
    for r in menu:
        section, star, name, comp, vol, price = (list(r) + [None] * 6)[:6]
        name, section, comp = s(name), s(section), s(comp)
        orig = name
        name = re.sub(r"(\d+)\s*шт\b\.?", r"\1 штук", name)     # «46 шт» озвучка читает как «шт»
        if name in names:
            problems.append(f"повтор блюда: {name}")
        names.add(name)
        try:
            price = int(float(price))
        except (TypeError, ValueError):
            problems.append(f"нет цены: {name}")
            price = 0
        volume, unit = volume_and_unit(vol, comp)
        unknown = any(u in norm(comp) for u in UNKNOWN_COMPOSITION)
        allergens = "уточнить" if unknown else ", ".join(derive_allergens(name, comp))
        cooking = ""
        if section == "Блюдо на огне":
            cooking = "Готовим на открытом огне. Цена указана за 100 граммов сырого веса, порция от 300 граммов."
        w = pairing.get(orig)
        wine, why = "", ""
        if w and s(w[3]) not in ("", "—"):
            wine, why = wine_name(w[3]), s(w[7])
        dishes.append({
            "Название": name, "Категория": section, "Состав": comp, "Аллергены": allergens, "Цена, ₽": price,
            "Вес / объём": volume, "Цена за": unit, "Цена, пояснение": "", "Приготовление": cooking,
            "История": PITCH_FIX.get(orig, pitch.get(orig, "")), "Хит": "да" if s(star) else "нет", "Доступно": "да",
            "Особенности": derive_features(name, comp, section), "Внешний код (iiko)": "",
            "Уточнить при заказе": OPTIONS.get(name, ""), "Другие названия": ALIASES.get(name, ""),
            "Вино к блюду": wine, "Почему это вино": why,
        })
        if not pitch.get(orig):
            problems.append(f"нет фразы для подачи: {name}")

    # винная карта: из листа «Вино к блюдам», каждое вино один раз
    wines = {}
    for r in wine_rows:
        wname = s(r[3])
        if wname in ("", "—"):
            continue
        style, bottle, glass = s(r[4]), r[5], r[6]
        if wname in wines:
            if (style, bottle, glass) != wines[wname]["raw"]:
                problems.append(f"у вина «{wname}» разные цены или описание в разных строках")
            wines[wname]["pairs"].append(re.sub(r"(\d+)\s*шт\b\.?", r"\1 штук", s(r[2])))
            continue
        wines[wname] = {"raw": (style, bottle, glass), "pairs": [s(r[2])]}
    for wname, w in wines.items():
        style, bottle, glass = w["raw"]
        clean = wine_name(wname)
        try:
            bottle = int(float(bottle))
        except (TypeError, ValueError):
            bottle = 0
        try:
            glass = int(float(glass))
        except (TypeError, ValueError):
            glass = 0
        if glass:
            price, volume = glass, "150 мл"
            note = "Это цена за бокал." + (f" Бутылка 750 мл: {bottle} рублей." if bottle else "")
        else:
            price, volume, note = bottle, "750 мл", "Это цена за бутылку, бокалами не подаём."
        if not price:
            problems.append(f"нет цены у вина «{wname}»")
        comp = ", ".join(p.strip() for p in style.split("·") if p.strip())
        pairs = w["pairs"][:3]
        story = "Хорошо подходит к блюдам: " + ", ".join(pairs) + "." if pairs else ""
        aliases = wname if re.search(r"[a-z]", wname, re.I) and clean != wname else ""
        dishes.append({
            "Название": clean, "Категория": WINE_CATEGORY, "Состав": comp, "Аллергены": "сульфиты",
            "Цена, ₽": price, "Вес / объём": volume, "Цена за": "", "Цена, пояснение": note, "Приготовление": "",
            "История": story, "Хит": "нет", "Доступно": "да", "Особенности": "содержит алкоголь",
            "Внешний код (iiko)": "", "Уточнить при заказе": "", "Другие названия": aliases,
            "Вино к блюду": "", "Почему это вино": "",
        })

    # барная карта: из листа «Бар» (если есть)
    drinks = bar_rows(wb, problems)
    for d in drinks:
        if d["Название"] in names:
            problems.append(f"повтор названия: {d['Название']}")
        names.add(d["Название"])
    dishes += drinks

    # ---- запись
    ow = openpyxl.Workbook()
    ws = ow.active
    ws.title = "Меню"
    ws.append(HEAD)
    for i, d in enumerate(dishes, 1):
        ws.append([i] + [d[h] for h in HEAD[1:]])
    bold = Font(bold=True)
    for c in ws[1]:
        c.font = bold
        c.fill = PatternFill("solid", fgColor="DDEBF7")
    widths = {"A": 5, "B": 40, "C": 20, "D": 60, "E": 30, "F": 9, "G": 18, "H": 16, "I": 24, "J": 30, "K": 60,
              "L": 6, "M": 9, "N": 26, "O": 10, "P": 30, "Q": 18, "R": 24, "S": 50}
    for k, v in widths.items():
        ws.column_dimensions[k].width = v
    ws.freeze_panes = "C2"

    wv = ow.create_sheet("Заведение")
    wv.append(["Поле", "Значение", "Подсказка"])
    wv.append(["Название заведения", venue_name,
               "Так, как звучит после слов «Добро пожаловать в»: например, ресторан «Династия»"])
    wv.append(["Имя помощника", "Катя", "Как помощник представляется гостям"])
    wv.append(["Пожелание в конце", "Приятного вечера!", "Последняя фраза приветствия"])

    sp = ow.create_sheet("Спецпредложения")
    sp.append(["Предложение (как сказать гостю)", "Активно", "Подсказка"])
    sp.append(["", "нет", "Пишите так, как помощник скажет вслух. «нет» = помощник не упоминает"])

    hp = ow.create_sheet("Справка")
    notes = [
        f"Меню сделано из файла «{src.split('/')[-1]}» скриптом import_menu.py.",
        f"Блюд: {len(menu)}, вин: {len(wines)} (винная карта собрана из листа «Вино к блюдам»), "
        f"напитков бара: {len(drinks)} (лист «Бар»).",
        "ПРОВЕРИТЬ С ШЕФОМ: колонки «Аллергены» и «Особенности» (вегетарианское, острое, алкоголь) "
        "выведены автоматически по словам в составе. Составы в исходнике помечены как примерные.",
        "«Блюдо на огне»: цена за 100 г сырого веса (колонка «Цена за»), порция от 300 г.",
        ("ПРОВЕРИТЬ С БАРМЕНОМ: у " + str(sum(d["_примерный"] for d in drinks)) + " напитков состав примерный "
         "(в меню его нет, составлен по названию); фразы для гостя написаны по названию и составу; "
         "аллергены напитков проставлены вручную. Список ниже." if drinks else
         "Чего нет в исходнике: напитков (кофе, чай, лимонады, пиво, крепкое)."),
        "Чего нет в исходнике: стоп-листа, способов приготовления.",
        "Колонки не переименовывать. Пустые «Доступно» = в наличии; «нет» = в стоп-листе.",
    ] + ([f"Замечания к исходнику: {p}" for p in problems] or ["Замечаний к исходнику нет."]) + \
        [f"Бар, проверить: {d['Название']}: " + "; ".join(x for x in (
            "состав примерный" if d["_примерный"] else "", d["_проверить"]) if x)
         for d in drinks if d["_примерный"] or d["_проверить"]]
    for n in notes:
        hp.append([n])
    hp.column_dimensions["A"].width = 120
    for row in hp.iter_rows():
        row[0].alignment = Alignment(wrap_text=True)
    ow.save(out)
    return len(menu), len(wines), len(drinks), problems


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("--out", default="menu.xlsx")
    ap.add_argument("--name", default="ресторан «Династия»")
    a = ap.parse_args()
    n, w, b, problems = convert(a.src, a.out, a.name)
    print(f"Готово: {a.out}, блюд {n}, вин {w}, напитков бара {b}")
    for p in problems:
        print("  замечание:", p)


if __name__ == "__main__":
    main()

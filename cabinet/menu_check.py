"""
Проверка меню, которое ресторан загружает в кабинет.

Меню — таблица xlsx того же вида, что server/menu.xlsx (лист «Меню», необязательные «Заведение» и «Спецпредложения»).
Проверка говорит понятным языком, что не так и в какой строке, а потом читает меню так же, как сервер Кати
(menu_logic.load_menu), и задаёт несколько вопросов, чтобы было видно, как Катя будет отвечать.
"""
import os
import sys

import openpyxl

SERVER_DIR = os.environ.get("WAITER_SERVER_DIR") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server")
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)
from menu_logic import Assistant, load_menu, load_venue   # noqa: E402

REQUIRED = ["id", "Название", "Категория", "Состав", "Аллергены", "Цена, ₽", "Вес / объём",
            "Приготовление", "История", "Хит", "Доступно", "Особенности"]
MAX_ERRORS = 30
SAMPLE_QUESTIONS = ["Что посоветуете?", "Что у вас есть без глютена?"]


def _s(v):
    return "" if v is None else str(v).strip()


TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "menu_template.xlsx")


def template_bytes():
    """Шаблон для ресторанов (menu_template.xlsx рядом): учебное меню server/tests/menu_test.xlsx без тестовых
    вопросов. Лежит в кабинете, потому что папки tests на сервере нет."""
    with open(TEMPLATE, "rb") as f:
        return f.read()


def check_menu(path):
    """Возвращает отчёт: {"ok", "dishes", "categories", "errors", "warnings", "samples", "venue"}."""
    rep = {"ok": False, "dishes": 0, "categories": [], "errors": [], "warnings": [], "samples": [], "venue": {}}
    err, warn = rep["errors"], rep["warnings"]
    try:
        wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    except Exception:   # битый файл, не xlsx, xls вместо xlsx ...
        err.append("Файл не открывается как таблица Excel (.xlsx). Сохраните его в Excel как «Книга Excel (.xlsx)».")
        return rep
    if "Меню" not in wb.sheetnames:
        err.append("В файле нет листа «Меню». Есть листы: %s. Возьмите за основу шаблон." % ", ".join(wb.sheetnames))
        return rep
    rows = list(wb["Меню"].iter_rows(values_only=True))
    wb.close()
    if not rows:
        err.append("Лист «Меню» пустой.")
        return rep
    head = [_s(h) for h in rows[0]]
    missing = [c for c in REQUIRED if c not in head]
    if missing:
        err.append("В первой строке листа «Меню» не хватает колонок: %s." % ", ".join("«%s»" % c for c in missing))
        return rep
    col = {name: i for i, name in enumerate(head)}

    def cell(r, name):
        i = col[name]
        return r[i] if i < len(r) else None

    ids, names, count = {}, {}, 0
    for n, r in enumerate(rows[1:], start=2):
        if not r or _s(cell(r, "Название")) == "":
            if r and any(_s(v) for v in r):
                err.append("Строка %d: не заполнено «Название»." % n)
            continue
        count += 1
        name = _s(cell(r, "Название"))
        try:
            did = int(float(cell(r, "id")))
            if did in ids:
                err.append("Строка %d: id %d уже есть в строке %d. У каждого блюда свой id." % (n, did, ids[did]))
            ids[did] = n
        except (TypeError, ValueError):
            err.append("Строка %d («%s»): в колонке id должно быть число." % (n, name))
        if name.lower() in names:
            warn.append("Строка %d: блюдо «%s» уже есть в строке %d." % (n, name, names[name.lower()]))
        names[name.lower()] = n
        if not _s(cell(r, "Категория")):
            err.append("Строка %d («%s»): не заполнена «Категория»." % (n, name))
        price = cell(r, "Цена, ₽")
        try:
            if float(price) < 0:
                raise ValueError
        except (TypeError, ValueError):
            err.append("Строка %d («%s»): «Цена, ₽» должна быть числом, сейчас «%s»." % (n, name, _s(price)))
        if not _s(cell(r, "Аллергены")):
            warn.append("Строка %d («%s»): не заполнены «Аллергены». Если не знаете, напишите «уточнить»: "
                        "тогда Катя не назовёт блюдо безопасным." % (n, name))
        if not _s(cell(r, "Состав")):
            warn.append("Строка %d («%s»): не заполнен «Состав»." % (n, name))
        if len(err) >= MAX_ERRORS:
            err.append("Ошибок слишком много, дальше не проверяю. Исправьте эти и загрузите файл снова.")
            break
    if count == 0:
        err.append("В листе «Меню» нет ни одного блюда.")
    rep["dishes"] = count
    if len(warn) > MAX_ERRORS:
        rep["warnings"] = warn[:MAX_ERRORS] + ["…и ещё %d замечаний." % (len(warn) - MAX_ERRORS)]
    if err:
        return rep

    # читаем так же, как сервер Кати, и пробуем ответить
    try:
        dishes = load_menu(path)
        venue = load_venue(path)
        bot = Assistant(dishes)
    except Exception as e:   # то, что не поймали проверки выше
        err.append("Сервер не смог прочитать меню: %s" % e)
        return rep
    rep["dishes"] = len(dishes)
    rep["categories"] = list(dict.fromkeys(d.category for d in dishes))
    rep["venue"] = {"name": venue.get("name", ""), "assistant": venue.get("assistant", ""),
                    "specials": len(venue.get("specials", []))}
    questions = list(SAMPLE_QUESTIONS)
    if dishes:
        questions.insert(1, "Сколько стоит %s?" % dishes[0].name)
    for q in questions:
        rep["samples"].append(ask(bot, q))
    rep["ok"] = True
    return rep


def ask(bot, question):
    r = bot.answer(question, {})
    return {"q": question, "a": r.text, "intent": r.intent}


def ask_file(path, question):
    """Вопрос к меню из файла: «как Катя ответит» в кабинете."""
    return ask(Assistant(load_menu(path)), question)

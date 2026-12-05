"""
Приём накладных по фото: шеф фотографирует листы поставщика (счёт, УПД, ТОРГ-12, накладная от руки), кабинет читает
их, сверяет суммы, подбирает поставщика и товары iiko и готовит приход. Решения Андрея 12.11.2026:
  - цена в iiko вносится С НДС; на этом экране шеф цены видит (бумага и так у него в руках);
  - цена выросла против прошлого прихода от этого же поставщика — строка красная (RISE_RED процентов и больше);
  - фото листов хранятся рядом с накладной, их можно поднять из истории;
  - в iiko пока НИЧЕГО не пишется: готовая накладная ждёт отдельную учётку iiko с одним правом «создавать приходные».

Как читаем лист:
  1. Yandex Vision OCR (тот же ключ YC_API_KEY, роль ai.vision.user): текст и таблицы листа, в том числе боком.
  2. Модель кабинета (brain.load_models) лишь раскладывает этот текст по полям: вид, поставщик, номер, дата, строки.
     Считает и сверяет программа: количество × цена = сумма строки, сумма строк = итог, числа есть в тексте листа.
  3. Если OCR недоступен — модель с картинкой (CHEF_VISION_MODELS), если она настроена.
Листы одной поставки склеиваются: счёт на оплату и УПД/ТОРГ-12 на тот же товар — один приход, номер и дата из УПД.

Настройки:
    CHEF_OCR_MODELS      модели OCR по очереди, по умолчанию «table,handwritten»
    CHEF_VISION_MODELS   запасные модели с картинкой, по умолчанию «giga:GigaChat-2-Max,yandex:gemma-3-27b-it»
"""
import base64
import datetime
import hashlib
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

from stock import day, norm, num, same_word, words

RISE_RED = 5.0            # рост цены от стольких процентов — красным
RISE_SHOW = 0.5           # меньше — считаем, что цена та же (копейки округления)
MAX_PAGES = 8             # листов в одной накладной
MAX_PHOTO = 15 * 1024 * 1024
PRICE_LOOK = 180          # прошлые приходы для сравнения цен ищем за полгода
OCR_URL = "https://ocr.api.cloud.yandex.net/ocr/v1/recognizeText"
OCR_TIMEOUT = 60
LLM_TIMEOUT = 150
ANSWER_TOKENS = (6000, 2000)     # длина ответа модели: сначала с запасом на большой лист; отказала — просим короче
DOC_KINDS = ("упд", "торг-12", "накладная")
KIND_NAMES = {"упд": "УПД", "торг-12": "ТОРГ-12", "накладная": "Накладная", "счёт": "Счёт на оплату", "": "Документ"}
MONTHS = {"январ": 1, "феврал": 2, "март": 3, "апрел": 4, "ма": 5, "июн": 6, "июл": 7, "август": 8, "сентябр": 9,
          "октябр": 10, "ноябр": 11, "декабр": 12}
VAT_RATES = (0.05, 0.07, 0.10, 0.20, 0.22)   # ставки НДС: доля налога от суммы без НДС (с 2026 года основная 22%)
# строки итогов, а не товара: «Итого», «Всего к оплате», «Всего НДС 10%», «В том числе НДС», «Итого по листу»
SUMMARY_RE = re.compile(r"^\W*(итог|всего|в\s*том\s*числе|в\s*т\.?\s*ч|сумма\s+ндс|ндс\b|к\s+оплате|total)")
# итог документа в тексте листа: «Всего к оплате», «Итого», но не «Всего НДС 10%» и не «в том числе НДС»
TOTAL_RE = re.compile(r"(всего\s+к\s+оплате|итого|к\s+оплате|всего\s+по\s+(?:накладн|документ|счет))")
NOT_TOTAL_RE = re.compile(r"(в\s*том\s*числе|в\s*т\.?\s*ч|всего\s+ндс|ндс\s*\d|сумма\s+ндс|по\s+листу|по\s+странице)")
MONEY_RE = re.compile(r"(?<![\d.,])\d{1,3}(?:[ \u00a0]\d{3})*[.,;:]\d{2}(?![\d.,])|(?<![\d.,])\d+[.,;:]\d{2}(?![\d.,])")
PACKS = {"шт", "уп", "кор", "блок", "бут", "бан", "пач", "ведро", "меш", "ящ", "рул", "пак"}
FORMS = {"ооо", "ип", "ао", "зао", "пао", "оао", "общество", "ограниченной", "ответственностью", "индивидуальный",
         "предприниматель", "торговый", "дом", "торговая", "сеть", "компания", "тд", "тс"}

SYSTEM = (
    "Ты переписываешь данные одного листа документа поставщика ресторана: счёт на оплату, УПД (универсальный "
    "передаточный документ), товарная накладная ТОРГ-12 или простая накладная, в том числе заполненная от руки. "
    "Тебе дают распознанный текст листа и его таблицы. Ничего не считай, не исправляй и не придумывай: пиши только "
    "то, что есть на листе. Чего нет — оставь пустым.\n"
    "Ответ строго в таком виде:\n"
    "ВИД: упд | торг-12 | счёт | накладная | другое\n"
    "ПОСТАВЩИК: название продавца (поставщика), не покупателя\n"
    "ИНН: ИНН продавца, только цифры\n"
    "НОМЕР: номер документа\n"
    "ДАТА: дата документа, ДД.ММ.ГГГГ\n"
    "ИТОГО: итог к оплате с НДС по всему документу\n"
    "СТРОКИ:\n"
    "номер | код товара | название | количество | единица | цена | сумма без НДС | сумма с НДС | пометка от руки\n"
    "Правила для строк. Одна строка товара на листе — одна строка ответа, в том же порядке, девять полей через «|». "
    "Числа пиши как на листе. Если у строки одна сумма и не сказано, что она без НДС, пиши её в «сумма с НДС». "
    "В УПД и ТОРГ-12 «стоимость без налога» — это «сумма без НДС», «стоимость с налогом» — «сумма с НДС». "
    "«Пометка от руки» — то, что дописано ручкой рядом со строкой (другое количество, вес); галочки не пиши. "
    "Строки «Итого», «Всего к оплате», пустые строки бланка и строки без количества не пиши. "
    "Если на листе нет шапки (это продолжение таблицы), оставь поля шапки пустыми. "
    "Лист мог быть снят боком, и текст идёт вперемешку: строки товаров бери из таблиц после слова «ТАБЛИЦА». "
    "Никаких пояснений, вступлений, JSON и оформления: только эти строки. Образец ответа:\n"
    "ВИД: упд\nПОСТАВЩИК: ООО Пример\nИНН: 0000000000\nНОМЕР: 15\nДАТА: 01.02.2026\nИТОГО: 330,00\nСТРОКИ:\n"
    "1 | 00123 | Товар первый 1 кг | 2 | кг | 100,00 | 200,00 | 220,00 | \n"
    "2 |  | Товар второй | 1 | шт | 100,00 | 100,00 | 110,00 | 0,9")


class ReadError(Exception):
    """Понятная шефу причина, почему лист не прочитан."""


# ---------------------------------------------------------------- числа, даты, единицы
def number(v):
    """«1 240,00» -> 1240.0, «2,968» -> 2.968, «12.000» -> 12.0; непонятное -> None."""
    s = str(v or "").replace(" ", " ")
    s = re.sub(r"(?<=\d)\s*[;:]\s*(?=\d{2}(?!\d))", ",", s)   # OCR пишет копейки через «;» или «:»: «24 924;72» = 24 924,72
    s = re.sub(r"[^\d,.\-]", "", s)
    if not re.search(r"\d", s):
        return None
    if "," in s and "." in s:
        s = s.replace("." if s.find(".") < s.find(",") else ",", "")
    s = s.replace(",", ".")
    if s.count(".") > 1:
        s = s.replace(".", "", s.count(".") - 1)
    try:
        return float(s)
    except ValueError:
        return None


def iso_date(v):
    """«09.11.2026», «9 ноября 2026 г.», «06.11.26» -> «2026-11-09»; непонятное -> ''."""
    s = norm(str(v or ""))
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", s)
    if m:
        s = "%s.%s.%s" % (m.group(3), m.group(2), m.group(1))
    m = re.search(r"(\d{1,2})[.\-/ ](\d{1,2})[.\-/ ](\d{2,4})", s)
    mon = None
    if m:
        d, mon, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
    else:
        m = re.search(r"(\d{1,2})\s+([а-я]+)\s+(\d{4})", s)
        if m:
            d, y = int(m.group(1)), int(m.group(3))
            mon = next((n for k, n in MONTHS.items() if m.group(2).startswith(k) and (k != "ма" or m.group(2) in ("мая", "май"))), None)
    if not m or not mon:
        return ""
    try:
        return datetime.date(y + 2000 if y < 100 else y, mon, d).isoformat()
    except ValueError:
        return ""


def unit_of(u):
    """Единица к короткому виду: «штука» -> «шт», «гр.» -> «г», «КОР» -> «кор»."""
    u = re.sub(r"[^а-яa-z]", "", norm(u))
    for full, short in (("килограмм", "кг"), ("кг", "кг"), ("грамм", "г"), ("гр", "г"), ("литр", "л"), ("мл", "мл"),
                        ("шт", "шт"), ("упак", "уп"), ("уп", "уп"), ("кор", "кор"), ("блок", "блок"), ("бут", "бут"),
                        ("бан", "бан"), ("пач", "пач"), ("ведр", "ведро"), ("меш", "меш"), ("ящ", "ящ"), ("рул", "рул"),
                        ("пак", "пак"), ("порц", "порц")):
        if u.startswith(full):
            return short
    return "л" if u == "л" else "г" if u == "г" else u


def close(a, b, tol):
    return abs(a - b) <= tol


def money(x):
    return round(x + 0.0, 2)


# ---------------------------------------------------------------- разбор ответа модели: один лист
def digits_in(text):
    """Все числа листа: и как написаны, и со склеенными разрядами («1 240,00» -> 1240.0). По ним сверяем цифры модели."""
    text = text or ""
    flat = re.sub(r"(?<=\d)[ \u00a0](?=\d{3}(?!\d))", "", text)
    found = set()
    text, flat = (re.sub(r"(?<=\d)[;:](?=\d{2}(?!\d))", ",", t) for t in (text, flat))
    for t in re.findall(r"\d[\d.,]*", text) + re.findall(r"\d[\d.,]*", flat):
        n = number(t.strip(",."))
        if n is not None:
            found.add(round(n, 3))
    return found


def seen(value, tokens):
    """Число модели есть на листе? Сравниваем как числа: «12,000» и «12» — одно и то же."""
    return value is None or tokens is None or round(value, 3) in tokens


def totals_in(text):
    """Итоги документа, напечатанные на листе («Всего к оплате», «Итого»): суммы с копейками из этих строк текста и таблиц.
    В строке «Всего к оплате» УПД три числа (без НДС, НДС, с НДС): итог с НДС из них самый большой."""
    found = []
    for line in (text or "").splitlines():
        low = norm(line)
        if not TOTAL_RE.search(low) or NOT_TOTAL_RE.search(low):
            continue
        sums = [number(m) for m in MONEY_RE.findall(line)]
        sums = [x for x in sums if x]
        if sums:
            found.append(max(sums))
    return found


def summary_row(name):
    return bool(SUMMARY_RE.match(norm(name)))


HEAD_KEYS = (("ВИД", ("вид", "тип")), ("ПОСТАВЩИК", ("поставщик", "продавец", "supplier", "seller", "vendor")),
             ("ИНН", ("инн", "inn")), ("НОМЕР", ("номер", "№", "number")), ("ДАТА", ("дата", "date")),
             ("ИТОГО", ("итого", "всего", "total")), ("СТРОКИ", ("строки", "товары", "позиции", "rows", "items", "lines")))
ROW_KEYS = (("n", "номер", "№", "п/п"), ("code", "код", "артикул"), ("name", "название", "наименование", "товар"),
            ("qty", "количество", "кол-во", "кол", "quantity"), ("unit", "единица", "ед"), ("price", "цена"),
            ("net", "сумма без ндс", "без ндс", "стоимость без налога"),
            ("gross", "сумма с ндс", "с ндс", "стоимость с налогом", "сумма", "стоимость"),
            ("note", "пометка от руки", "пометка", "примечание"))


def head_key(word):
    """Как модель ни назови поле («Вид документа», «Продавец», "supplier") — наше название или ''."""
    w = norm(re.sub(r"[\"'«»_]", " ", str(word))).strip()
    return next((k for k, names in HEAD_KEYS if any(w.startswith(n) for n in names)), "")


def from_json(out):
    """Модель ответила JSON вместо строк — переписываем его в наш вид; не JSON -> ''."""
    a, b = out.find("{"), out.rfind("}")
    if a < 0 or b <= a:
        return ""
    try:
        data = json.loads(out[a:b + 1])
    except ValueError:
        return ""
    if not isinstance(data, dict):
        return ""
    lines, rows = [], []
    for k, v in data.items():
        key = head_key(k)
        if key == "СТРОКИ" and isinstance(v, list):
            rows = v
        elif key and not isinstance(v, (dict, list)):
            lines.append("%s: %s" % (key, "" if v is None else v))
    lines.append("СТРОКИ:")
    for r in rows:
        if isinstance(r, dict):
            low = {norm(str(k)).replace("_", " ").strip(): v for k, v in r.items()}
            r = [next((low[n] for n in names if low.get(n) is not None), "") for names in ROW_KEYS]
        if isinstance(r, list):
            lines.append(" | ".join(re.sub(r"[|\n]", " ", "" if c is None else str(c)) for c in r))
    return "\n".join(lines)


def parse_sheet(out, source=None):
    """Ответ модели -> лист {"kind", "supplier", "inn", "number", "date", "total", "rows"}. source — текст OCR для сверки."""
    out = re.sub(r"<think>.*?</think>", "", out or "", flags=re.S)
    out = from_json(out) or out
    head, lines, in_rows = {}, [], False
    for line in out.splitlines():
        # модели любят оформление: «**ВИД:** упд», «- НОМЕР: 5», таблицу с «|---|» — снимаем его
        line = re.sub(r"^[\s>\-•–—]+(?=\S)", "", re.sub(r"[*`#]", "", line)).strip()
        if not line or re.fullmatch(r"[|\s:\-]+", line):
            continue
        if line.count("|") < 4:                            # поля через табуляцию или «;» вместо «|»
            for sep in ("\t", ";"):
                if line.count(sep) >= 4:
                    line = line.replace(sep, "|")
                    break
        m = re.match(r"^\|?\s*([^:|]{1,30}?)\s*[:|]\s*(.*)$", line)
        key = head_key(m.group(1)) if m and line.count("|") <= 2 else ""
        if key:
            in_rows = key == "СТРОКИ"
            if not in_rows and key not in head:
                head[key] = m.group(2).strip(" |")
            continue
        if line.count("|") >= 4:                           # строки товара узнаём и без слова «СТРОКИ»
            cells = [c.strip() for c in line.strip("|").split("|")]
            if in_rows or sum(1 for c in cells if number(c) is not None) >= 2:
                lines.append(cells)
    kind = norm(head.get("ВИД", ""))
    kind = ("упд" if "упд" in kind or "универсальн" in kind or "фактур" in kind else "торг-12" if "торг" in kind else
            "счёт" if "счет" in kind else "накладная" if "накладн" in kind else "")
    tokens = digits_in(source) if source else None
    rows = []
    for c in lines:
        c = (c + [""] * 9)[:9]
        if norm(c[2]) in ("название", "наименование", "товар") or not c[2]:
            continue                       # модель повторила заголовок таблицы
        if summary_row(c[2]) or summary_row(c[0]):
            continue                       # «Всего НДС 10%», «Итого по листу»: это итог, а не товар — иначе сумма задвоится
        qty, price, net, gross = number(c[3]), number(c[5]), number(c[6]), number(c[7])
        if qty is None and gross is None and net is None:
            continue
        row = {"n": c[0][:8], "code": re.sub(r"\s+", "", c[1])[:40], "name": re.sub(r"\s+", " ", c[2])[:200],
               "qty": qty, "unit": unit_of(c[4]), "price": price, "net": net, "gross": gross, "note": c[8][:80], "flags": []}
        if not all(seen(v, tokens) for v in (qty, price, net, gross)):
            row["flags"].append("digits")          # такого числа на листе нет: модель ошиблась или OCR не разобрал
        check_row(row)
        rows.append(row)
    inn = re.sub(r"\D", "", head.get("ИНН", ""))
    return {"kind": kind, "supplier": re.sub(r"\s+", " ", head.get("ПОСТАВЩИК", ""))[:200],
            "inn": inn if len(inn) in (10, 12) else "", "number": re.sub(r"^№\s*", "", head.get("НОМЕР", ""))[:40],
            "date": iso_date(head.get("ДАТА", "")), "total": number(head.get("ИТОГО", "")), "rows": rows,
            "totals": totals_in(source)}


COLS = (("name", ("наименован", "назван", "товар")), ("qty", ("кол",)), ("unit", ("ед",)), ("price", ("цена",)),
        ("net", ("без ндс", "без налога", "без учета")), ("gross", ("с ндс", "с налогом", "с учетом", "всего", "сумма", "стоимость")),
        ("code", ("код", "артикул")), ("n", ("№", "п/п", "номер")))


def table_cols(grid):
    """Шапка таблицы товаров -> (строка шапки, {поле: колонка}); нет шапки -> (None, {})."""
    top = next((k for k, r in enumerate(grid[:12]) if any(norm(c).startswith(("наименован", "товар", "назван")) for c in r)), None)
    if top is None:
        return None, {}
    under = []                                  # вторая строка заголовка: «код | условное обозначение»
    for r in grid[top + 1:top + 3]:
        if sum(1 for c in r if number(c) is not None) >= 2:
            break
        under.append(r)
    sub = [norm(" ".join(r[k] for r in under if k < len(r))) for k in range(len(grid[top]))]
    titles = [norm(t) for t in grid[top]]
    cols = {}
    for key, names in COLS:
        for name in names:
            k = next((k for k, t in enumerate(titles) if k not in cols.values() and (t.startswith(name) if len(name) < 4 else name in t)
                      and not (key == "gross" and name in ("сумма", "стоимость") and ("налога" in t or "ндс" in t))
                      and not (key == "code" and "вид" in t)), None)
            if k is not None:
                if key == "unit" and "код" in sub[k] and k + 1 < len(titles) and not titles[k + 1]:
                    k += 1                      # УПД: под «Единица измерения» две колонки, нужна вторая
                cols[key] = k
                break
    return top, cols


def grids_of(text):
    return [[[c.strip() for c in ln.split("|")] for ln in part.split("\n\n")[0].splitlines()]
            for part in (text or "").split("ТАБЛИЦА:\n")[1:]]


def table_hint(text):
    """Колонки таблицы товаров с этого листа: (ширина, {поле: колонка}). Второй лист УПД идёт без шапки — читаем его по первому."""
    for grid in grids_of(text):
        top, cols = table_cols(grid)
        if {"name", "qty"} <= set(cols):
            return len(grid[top]), cols
    return None


def table_sheet(text, hint=None):
    """Запасной путь без модели: строки товаров прямо из таблицы OCR, по заголовкам колонок. Шапку заполняет шеф.
    hint — колонки с прошлого листа той же накладной: лист-продолжение без шапки читается по ним."""
    best = []
    for grid in grids_of(text):
        top, cols = table_cols(grid)
        if top is None and hint:
            wide = [r for r in grid if len(r) == hint[0]]
            if len(wide) * 2 >= len(grid):          # та же ширина таблицы, что на прошлом листе
                top, cols = -1, dict(hint[1])
        if top is None:
            continue
        if not {"name", "qty"} <= set(cols):
            continue
        rows = []
        for r in grid[top + 1:]:
            get = lambda key: r[cols[key]] if key in cols and cols[key] < len(r) else ""
            name, qty = get("name"), number(get("qty"))
            if not re.search(r"[А-Яа-яA-Za-z]{3}", name) or qty is None or summary_row(name):
                continue
            rows.append(check_row({"n": get("n")[:8], "code": re.sub(r"\s+", "", get("code"))[:40], "name": name[:200], "qty": qty,
                                   "unit": unit_of(get("unit")), "price": number(get("price")), "net": number(get("net")),
                                   "gross": number(get("gross")), "note": "", "flags": []}))
        if sum(1 for r in rows if not r["flags"]) > sum(1 for r in best if not r["flags"]):
            best = rows
    if not best:
        return None
    full = text.split("ТАБЛИЦА:")[0]
    m = re.search(r"№\s*([^\s,;]{1,30})\s+от\s+([^\n]{6,24})", full)
    inn = re.search(r"ИНН[^\d]{0,12}(\d{10,12})", full)
    low = norm(full[:600])
    kind = ("упд" if "универсальн" in low or "фактур" in low else "торг-12" if "торг-12" in low or "товарная накладная" in low else
            "счёт" if "счет на оплату" in low or "счет №" in low else "накладная")
    totals = totals_in(text)
    return {"kind": kind, "supplier": "", "inn": inn.group(1) if inn and len(inn.group(1)) in (10, 12) else "",
            "number": m.group(1) if m else "", "date": iso_date(m.group(2)) if m else "",
            "total": max(totals) if totals else None, "rows": best, "totals": totals}


def vat_rate(share):
    """Доля налога от суммы без НДС -> ставка из VAT_RATES (допуск на копейки) или None."""
    return next((r for r in VAT_RATES if abs(share - r) <= 0.004), None)


def unshift(value, targets, tol):
    """Число прочитано без запятой (2 492 472 вместо 24 924,72): сдвиг на 1–3 знака даёт одно из ожидаемых чисел -> исправленное."""
    for k in (1, 2, 3):
        v = value / 10 ** k
        if any(t and close(v, t, max(tol, t * 0.0005)) for t in targets):
            return money(v)
    return None


def check_row(row):
    """Сумма строки с НДС и сверка «количество × цена». Цена на листе бывает без НДС (УПД) или с НДС (счёт)."""
    qty, price, net, gross = row["qty"], row["price"], row["net"], row["gross"]
    calc = qty * price if qty and price is not None else None
    tol = max(0.06, abs(qty or 0) * 0.006)
    if calc and net and not close(net, calc, tol):
        fixed = unshift(net, [calc], tol)
        if fixed is not None:
            net = row["net"] = fixed
            row["flags"].append("shift")
    if gross and (net or calc):
        base = [x for x in (net, calc) if x]
        want = [b * (1 + r) for b in base for r in (0,) + VAT_RATES]
        if not any(close(gross, w, max(tol, w * 0.0005)) for w in want) and gross > max(base) * 1.3:
            fixed = unshift(gross, want, tol)
            if fixed is not None:
                gross = row["gross"] = fixed
                row["flags"].append("shift")
    if net and gross is not None and gross < net - 0.01:
        rate = vat_rate(gross / net)
        if rate:                                   # в «с НДС» попала колонка «сумма налога»: 331,44 при 1 506,56 без НДС
            gross = row["gross"] = net + gross
        else:
            row["flags"].append("vat")             # с НДС меньше, чем без НДС: колонки перепутаны
    elif net and gross and vat_rate(gross / net - 1) is None and not close(gross, net, 0.02):
        row["flags"].append("vat")                 # с НДС больше, чем без НДС, не на ставку НДС: цифра прочитана неверно
    if gross is None and net is not None:
        gross = net
        row["flags"].append("net")                 # «с НДС» не прочитана: пока стоит сумма без НДС (pack досчитает по ставке)
    elif gross is None and qty is not None and price is not None:
        gross = qty * price                        # колонки суммы на листе нет (накладная от руки): количество × цена
    row["gross"] = money(gross) if gross is not None else None
    if qty and price is not None:
        tol = max(0.06, abs(qty) * 0.006)          # цена округлена до копейки
        calc = qty * price
        if not any(v is not None and close(calc, v, tol) for v in (net, gross)):
            row["flags"].append("math")            # количество × цена не даёт суммы: какая-то цифра прочитана неверно
    elif qty is None or gross is None:
        row["flags"].append("empty")
    return row


# ---------------------------------------------------------------- склейка листов одной поставки
def fill_vat(rows):
    """Строки, где не прочиталась сумма с НДС (стоит сумма без НДС): если у остальных строк ставка одна, досчитываем по ней.
    Ставки разные (10% и 22% в одном УПД) — оставляем шефу: строка помечена."""
    rates = {vat_rate(r["gross"] / r["net"] - 1) for r in rows if r["net"] and r["gross"] and "net" not in r["flags"] and "vat" not in r["flags"]}
    rates.discard(None)
    if len(rates) != 1 or not any("net" in r["flags"] for r in rows):
        return
    rate = rates.pop()
    for r in rows:
        if "net" in r["flags"] and r["net"]:
            r["gross"] = money(r["net"] * (1 + rate))
            r["flags"].remove("net")
            r["flags"].append("vat_calc")


def pack(sheets):
    rows, keys = [], set()
    for s in sheets:
        for r in s["rows"]:
            key = (r["n"], norm(r["name"]), r["qty"], r["gross"])
            if r["n"] and key in keys:
                continue                   # тот же лист сфотографирован дважды
            keys.add(key)
            rows.append(dict(r, flags=list(r["flags"])))
    first = lambda k: next((s[k] for s in sheets if s[k]), "")       # noqa: E731
    total = next((s["total"] for s in reversed(sheets) if s["total"]), None)
    fill_vat(rows)
    rows_sum = money(sum(r["gross"] or 0 for r in rows))
    tol = max(0.1, 0.02 * len(rows))
    printed = [t for s in sheets for t in s.get("totals") or ()]
    if rows and (total is None or not close(rows_sum, total, tol)):
        # модель взяла не то число итога (без НДС, «Всего НДС 22%») или не нашла его: на листе есть итог, равный сумме строк
        total = next((t for t in printed if close(rows_sum, t, tol)), total)
    if total is None and printed:
        total = max(printed)
    if total is not None and close(rows_sum, total, tol):
        for r in rows:                              # сумма сошлась с итогом: без НДС и было верно (поставщик без НДС)
            if "net" in r["flags"]:
                r["flags"].remove("net")
    return {"kind": first("kind"), "supplier": first("supplier"), "inn": first("inn"), "number": first("number"),
            "date": first("date"), "total": total, "rows": rows, "rows_sum": rows_sum,
            "complete": bool(rows) and total is not None and close(rows_sum, total, max(0.1, 0.02 * len(rows)))}


def merge(sheets):
    """Листы -> один приход. Решение Андрея 19.11.2026: одна приёмка — всегда один документ одного поставщика
    (УПД, счёт-фактура, ТОРГ-12…), счёт и УПД вместе не снимают. Поэтому строки всех листов идут в накладную,
    ни один лист не откладывается «для сверки»; один лист, снятый дважды, строки не двоит (pack)."""
    sheets = [s for s in sheets if s and (s["rows"] or s["kind"] or s["total"])]
    if not sheets:
        return None
    doc = pack(sheets)
    kind = next((s["kind"] for s in sheets if s["kind"] and s["kind"] != "счёт"), doc["kind"])
    warns = [] if doc["rows"] else ["Строк с товаром на фото не нашлось. Сфотографируйте лист с таблицей целиком."]
    return {"kind": kind, "supplier": doc["supplier"], "inn": doc["inn"], "number": doc["number"], "date": doc["date"],
            "total": doc["total"], "rows": doc["rows"], "notes": [], "warns": warns}


def rub(x):
    s = "%.2f" % x
    whole, _, frac = s.partition(".")
    whole = re.sub(r"(?<=\d)(?=(\d{3})+$)", " ", whole)
    return whole + ("," + frac if frac != "00" else "") + " ₽"


# ---------------------------------------------------------------- подбор поставщика, товара и единиц
def supplier_key(inn, name):
    return inn if inn else "n:" + " ".join(firm_words(name))


def firm_words(name):
    return [w for w in re.findall(r"[а-яa-z0-9]+", norm(name)) if w not in FORMS and len(w) >= 2]


def vendor_guess(name, vendors):
    """Поставщик iiko с тем же названием без «ООО», «ИП» и кавычек; иначе ''. Фамилия ИП должна совпасть."""
    mine = firm_words(name)
    best, score = "", 0
    for v in vendors:
        theirs = firm_words(v)
        hit = sum(1 for w in mine if w in theirs)
        if theirs and mine and mine[0] in theirs and hit > score:
            best, score = v, hit
    return best


def item_key(row):
    return "c:" + row["code"] if row.get("code") else "n:" + norm(row["name"])


def product_guess(name, catalog):
    """Товар iiko, похожий по словам названия; None, если уверенного совпадения нет."""
    mine = words(name)
    if not mine:
        return None
    best = []
    for p in catalog:
        theirs = words(p["name"])
        if not theirs or not same_word(mine[0], theirs[0]):
            continue
        hit = sum(1 for t in theirs if any(same_word(w, t) for w in mine))
        if hit >= min(2, len(theirs)):
            best.append((hit / len(theirs), hit, p))
    best.sort(key=lambda x: (-x[0], -x[1], len(x[2]["name"])))
    if not best or (len(best) > 1 and best[0][:2] == best[1][:2]):
        return None                        # два одинаково похожих товара: пусть выберет шеф
    return best[0][2]


UNITS_FIXED = 1795082400           # 2026-11-19 10:00 UTC: связки, запомненные раньше, с коэффициентом 1 при разных единицах — под вопросом
SIZE_RE = r"(\d+(?:\.\d+)?)\s*(килограмм[а-я]*|кг|грамм[а-я]*|гр|г|миллилитр[а-я]*|мл|литр[а-я]*|л)(?![а-яa-z])"
TIMES = r"\s*[x×х*]\s*"


def pack_size(text, iu, box):
    """Фасовка из названия -> (сколько единиц iiko в одной упаковке, тот ли это вид единицы). «2 шт × 1,2 л», «6х1л», «500гр/уп».
    box — единица накладной сама по себе упаковка (коробка, блок): тогда «12шт*0,5л» = 6 л в коробке."""
    text = norm(text).replace(",", ".")
    for m in re.finditer(SIZE_RE, text):
        val, u = float(m.group(1)), m.group(2)
        if val <= 0:
            continue
        kind = "кг" if u.startswith(("кг", "кил", "г")) else "л"
        v = val * (0.001 if u.startswith(("г", "мл", "милл")) else 1.0)
        times = 1
        if box:
            before = re.search(r"(\d+)\s*(?:шт\.?)?" + TIMES + r"$", text[:m.start()])
            after = re.match(TIMES + r"(\d+)(?:\s*шт)?(?![.\d])", text[m.end():])
            times = int((before or after).group(1)) if before or after else 1
        return round(v * times, 4), kind == iu
    return None


def factor_guess(name, doc_unit, iiko_unit, iiko_name=""):
    """Сколько единиц iiko в одной единице накладной: (коэффициент, уверен ли). «Основа 1,2л», шт -> л: 1,2.
    Не уверены — строку не передать, пока шеф не скажет, сколько это в единицах iiko (решение Андрея 19.11.2026)."""
    du, iu = unit_of(doc_unit), unit_of(iiko_unit)
    if not iu:
        return 1.0, False
    if du == iu:
        return 1.0, True
    if (du, iu) in (("г", "кг"), ("мл", "л")):
        return 0.001, True
    if (du, iu) in (("кг", "г"), ("л", "мл")):
        return 1000.0, True
    if (du, iu) in (("кг", "л"), ("л", "кг")):
        return 1.0, False                        # литр не всегда килограмм: спросим шефа
    if iu in ("кг", "л", "г", "мл") and (du in PACKS or not du):
        base = "кг" if iu in ("кг", "г") else "л"
        for text in (name, iiko_name):
            got = pack_size(text, base, du in PACKS and du != "шт")
            if got:
                v = got[0] * (1000.0 if iu in ("г", "мл") else 1.0)
                return round(v, 4), got[1] and bool(du)    # нет единицы в накладной: возможно, там уже кг — спросим
    if du in PACKS and iu in ("шт", "порц") and du != "шт":
        m = re.search(r"(\d+)\s*шт", norm(name))
        if m:
            return float(m.group(1)), True
    return 1.0, False


# ---------------------------------------------------------------- прошлые цены (iiko, только чтение)
def price_history(rows):
    """Строки OLAP приходов -> {товар: [{"date", "who", "price", "doc"}]}, свежие сверху. Цена = сумма / количество."""
    hist = {}
    for r in rows:
        qty, total = num(r.get("Amount.In")), num(r.get("Sum.Incoming"))
        if r.get("TransactionType") not in (None, "INVOICE") or qty <= 0 or total <= 0:
            continue
        hist.setdefault(r.get("Product.Id"), []).append({"date": day(r.get("DateTime.DateTyped")), "price": total / qty,
                                                         "who": (r.get("Counteragent.Name") or "").strip(),
                                                         "doc": str(r.get("Document") or "").strip()})
    for v in hist.values():
        v.sort(key=lambda x: x["date"], reverse=True)
    return hist


def vendors_of(hist):
    return sorted({h["who"] for v in hist.values() for h in v if h["who"]}, key=norm)


def price_note(pid, vendor, price, hist):
    """Сравнение с прошлым приходом этого товара от этого же поставщика: {"old", "date", "pct", "level"} или None."""
    prev = next((h for h in hist.get(pid, ()) if norm(h["who"]) == norm(vendor)), None) if vendor else None
    if not prev or not price:
        return None
    pct = (price - prev["price"]) / prev["price"] * 100
    level = "red" if pct >= RISE_RED else "up" if pct >= RISE_SHOW else "down" if pct <= -RISE_SHOW else "same"
    return {"old": money(prev["price"]), "date": prev["date"], "pct": round(pct, 1), "level": level}


def in_iiko(vendor, number_, hist):
    """Дата прихода, если накладная с таким номером от этого поставщика уже есть в iiko; иначе ''."""
    if not (vendor and number_):
        return ""
    return next((h["date"] for v in hist.values() for h in v
                 if norm(h["who"]) == norm(vendor) and norm(h["doc"]) == norm(number_)), "")


# ---------------------------------------------------------------- накладная на экране шефа
def screen(data, catalog, links, vendor_links, hist):
    """Накладная для экрана: строки с товаром iiko, количеством в единицах iiko, ценой с НДС и сравнением цен.
    data — что хранится в базе: {"doc", "edits"}; links — {(поставщик, ключ строки): {"product_id", "factor"}}."""
    doc, edits = data.get("doc") or {}, data.get("edits") or {}
    by_id = {p["id"]: p for p in catalog}
    by_name = {norm(p["name"]): p for p in catalog}
    vendors = vendors_of(hist)
    skey = supplier_key(doc.get("inn", ""), doc.get("supplier", ""))
    vendor = edits.get("supplier")
    vendor_how = "chef"
    if vendor is None:
        vendor, vendor_how = vendor_links.get(skey, ""), "known"
        if not vendor:
            vendor, vendor_how = vendor_guess(doc.get("supplier", ""), vendors), "guess"
    rows, total, todo = [], 0.0, 0
    for i, r in enumerate(doc.get("rows") or []):
        e = (edits.get("rows") or {}).get(str(i), {})
        qty = e.get("qty", r["qty"])
        gross = e.get("gross", r["gross"])
        if "qty" in e and "gross" not in e and r["qty"] and r["gross"] is not None:
            gross = money(r["gross"] / r["qty"] * qty)           # пришло меньше, чем напечатано: сумма по той же цене
        link = links.get((skey, item_key(r)))
        prod, how = None, ""
        if "product_id" in e:
            prod, how = by_id.get(e["product_id"]), "chef"
        elif link and link["product_id"] in by_id:
            prod, how = by_id[link["product_id"]], "known"
        else:
            prod = by_name.get(norm(r["name"])) or product_guess(r["name"], catalog)
            how = "guess" if prod else ""
        factor, sure = 1.0, True
        if prod:
            if "factor" in e:
                factor = e["factor"]
            elif link and how == "known" and ((link.get("factor") or 1.0) != 1.0 or (link.get("updated") or 0) >= UNITS_FIXED
                                              or unit_of(r["unit"]) == unit_of(prod["unit"])):
                factor = link.get("factor") or 1.0
            else:                                # до 19.11.2026 при разных единицах запоминалось 1 без вопроса — подберём заново
                factor, sure = factor_guess(r["name"], r["unit"], prod["unit"], prod["name"])
        if e.get("ok") and how == "guess":
            how = "chef"
        skip = bool(e.get("skip"))
        iqty = round(qty * factor, 3) if qty is not None else None
        price = gross / iqty if gross is not None and iqty else None
        flags = [f for f in r["flags"] if not (f in ("math", "digits", "empty") and ("qty" in e or "gross" in e))
                 and not (f in ("vat", "net", "vat_calc", "shift") and "gross" in e)]
        if r.get("note") and "qty" not in e:
            flags.append("note")               # шеф что-то дописал ручкой рядом со строкой: спросим, сколько пришло
        if prod and not sure and "factor" not in e:
            flags.append("unit")
        if e.get("ok"):
            flags = []
        if not skip:
            total += gross or 0
            if not prod or not iqty or gross is None or how == "guess" or flags:
                todo += 1
        rows.append({"i": i, "n": r["n"], "code": r["code"], "name": r["name"], "qty": qty, "unit": r["unit"],
                     "gross": gross, "note": r.get("note", ""), "flags": flags, "skip": skip, "how": how,
                     "product_id": prod["id"] if prod else "", "product": prod["name"] if prod else "",
                     "iiko_unit": prod["unit"] if prod else "", "iiko_qty": iqty, "factor": factor,
                     "price": money(price) if price else None,
                     "cmp": price_note(prod["id"], vendor, price, hist) if prod and not skip else None})
    number_, date = edits.get("number", doc.get("number", "")), edits.get("date", doc.get("date", ""))
    warns = list(doc.get("warns") or [])
    live = [r for r in rows if not r["skip"]]
    notes = list(doc.get("notes") or [])
    touched = any(k in e for e in (edits.get("rows") or {}).values() for k in ("qty", "gross", "skip"))
    total_doc = edits.get("total", doc.get("total"))
    gap = None                                  # сумма строк не равна итогу на листе: передать можно, только когда шеф сверил
    if total_doc is not None and live and touched and not close(total, total_doc, 0.1):
        notes.append("По строкам %s, на листе итог %s: вы поправили количество или убрали строку." % (rub(total), rub(total_doc)))
    elif total_doc is not None and live and not close(total, total_doc, max(0.1, 0.02 * len(live))):
        gap = money(total - total_doc)
        warns.append("Сумма строк %s не равна итогу на листе %s (%s %s). %s"
                     % (rub(total), rub(total_doc), "больше на" if gap > 0 else "меньше на", rub(abs(gap)), why_gap(live, total, total_doc)))
    elif total_doc is None and live:
        warns.append("Итог на листе не прочитан: сверьте сумму по строкам %s с бумагой и впишите итог с листа." % rub(total))
    dup = in_iiko(vendor, number_, hist)
    if dup:
        warns.append("Накладная № %s от этого поставщика уже есть в iiko (%s.%s)." % (number_, dup[8:10], dup[5:7]))
    blockers = []
    if not vendor:
        blockers.append("выберите поставщика")
    if not date:
        blockers.append("укажите дату")
    if not live:
        blockers.append("нет строк")
    bad = [r for r in live if not r["product_id"] or not r["iiko_qty"] or r["gross"] is None]
    if bad:
        blockers.append("строк без товара iiko или количества: %d" % len(bad))
    units = [r for r in live if r not in bad and "unit" in r["flags"]]
    if units:
        blockers.append("строк, где непонятно, сколько это в единицах iiko: %d" % len(units))
    if gap is not None and not edits.get("total_ok"):
        blockers.append("сумма строк не сходится с итогом на листе: исправьте строку или подтвердите, что сверили с бумагой")
    return {"kind": KIND_NAMES.get(doc.get("kind", ""), "Документ"), "supplier_doc": doc.get("supplier", ""), "inn": doc.get("inn", ""),
            "supplier": vendor, "supplier_how": vendor_how if vendor else "", "vendors": vendors,
            "number": number_, "date": date, "total": money(total), "total_doc": total_doc, "gap": gap,
            "total_ok": bool(edits.get("total_ok")), "rows": rows,
            "notes": notes, "warns": warns, "todo": todo, "blockers": blockers,
            "red": sum(1 for r in live if r["cmp"] and r["cmp"]["level"] == "red")}


def why_gap(rows, total, total_doc):
    """Почему сумма строк не сходится с итогом листа — подсказка шефу, где искать."""
    diff = total - total_doc
    tips = []
    for r in rows:                              # разница ровно в одну строку: она лишняя (повтор, строка итога) или не прочитана
        if r["gross"] and close(abs(diff), r["gross"], 0.05):
            tips.append("Разница равна строке «%s»: %s." % (r["name"][:60], "она лишняя (повтор или строка итога?)" if diff > 0
                                                             else "проверьте, нет ли ещё такой же строки на листе"))
            break
    rate = next((x for x in VAT_RATES if close(total * (1 + x), total_doc, max(0.1, 0.02 * len(rows)))), None)
    if rate:
        tips.append("Похоже, в строках суммы без НДС, а итог с НДС %d%%." % round(rate * 100))
    elif diff < 0 and not tips:
        tips.append("Возможно, не прочиталась строка: сравните число строк с листом (на экране %d)." % len(rows))
    bad = [r for r in rows if set(r["flags"]) & {"math", "digits", "vat", "net", "shift"}]
    if bad:
        tips.append("Проверьте строки со значком ⚠: %d." % len(bad))
    return " ".join(tips) or "Проверьте суммы строк по бумаге: цифра могла прочитаться неверно."


def for_iiko(view, store):
    """Что уйдёт в iiko, когда появится учётка с правом создавать приходные: накладная БЕЗ проведения."""
    return {"store": store, "supplier": view["supplier"], "number": view["number"], "date": view["date"], "conducted": False,
            "items": [{"product_id": r["product_id"], "product": r["product"], "amount": r["iiko_qty"], "unit": r["iiko_unit"],
                       "price": r["price"], "sum": r["gross"]} for r in view["rows"] if not r["skip"]],
            "sum": view["total"]}


def learned(view):
    """Связки для памяти после отправки: [(ключ строки, товар, коэффициент)] — в следующий раз подставятся сами."""
    return [(item_key(r), r["product_id"], r["factor"]) for r in view["rows"] if not r["skip"] and r["product_id"]]


# ---------------------------------------------------------------- чтение листа: OCR + модель, запасной путь — модель с картинкой
def mime_of(data):
    return ("JPEG" if data[:3] == b"\xff\xd8\xff" else "PNG" if data[:8] == b"\x89PNG\r\n\x1a\n" else
            "PDF" if data[:4] == b"%PDF" else "")


def ocr_text(ann):
    """Ответ Yandex Vision OCR -> текст для модели: сплошной текст листа и таблицы строками через «|»."""
    parts = []
    full = (ann.get("fullText") or "").strip()
    if not full:
        full = "\n".join(ln.get("text", "") for b in ann.get("blocks") or [] for ln in b.get("lines") or [])
    if full:
        parts.append("ТЕКСТ ЛИСТА:\n" + full)
    for t in ann.get("tables") or []:
        grid = {}
        for c in t.get("cells") or []:
            try:
                r, col = int(c.get("rowIndex") or 0), int(c.get("columnIndex") or 0)
            except (TypeError, ValueError):
                continue
            grid.setdefault(r, {})[col] = re.sub(r"\s+", " ", c.get("text") or "").strip()
        lines = [" | ".join(grid[r].get(c, "") for c in range(max(grid[r]) + 1)) for r in sorted(grid)]
        if lines:
            parts.append("ТАБЛИЦА:\n" + "\n".join(lines))
    return "\n\n".join(parts)


class Reader:
    def __init__(self, models, env=None, log=print, opener=None):
        env = os.environ if env is None else env
        self.models = models                       # [(название, клиент, модель)] — те же, что понимают вопросы шефа
        self.key, self.folder = env.get("YC_API_KEY") or "", env.get("YC_FOLDER_ID") or ""
        self.ocr_models = [m.strip() for m in (env.get("CHEF_OCR_MODELS") or "table,handwritten").split(",") if m.strip()]
        self.vision = [tuple(p.strip().split(":", 1)) for p in
                       (env.get("CHEF_VISION_MODELS") or "giga:GigaChat-2-Max,yandex:gemma-3-27b-it").split(",") if ":" in p]
        self.log = log
        self.opener = opener or urllib.request.urlopen
        self.reasons, self.trace, self.hint = [], [], None

    def enabled(self):
        return bool(self.models and (self.key or self.vision))

    # ---- OCR
    def ocr(self, image, model):
        kind = mime_of(image)
        if not kind:
            raise ReadError("Фото не открылось: нужен снимок JPEG или PNG.")
        if not self.key:
            raise ReadError("Распознавание текста на сервере не настроено.")
        body = json.dumps({"mimeType": kind, "languageCodes": ["ru", "en"], "model": model,
                           "content": base64.b64encode(image).decode()}).encode()
        req = urllib.request.Request(OCR_URL, data=body, method="POST", headers={
            "Content-Type": "application/json", "Authorization": "Api-Key " + self.key, "x-folder-id": self.folder,
            "x-data-logging-enabled": "false"})
        try:
            with self.opener(req, timeout=OCR_TIMEOUT) as r:
                data = json.loads(r.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            text = e.read().decode("utf-8", "replace")[:200]
            raise ReadError("Распознавание текста ответило ошибкой %d: %s" % (e.code, text))
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise ReadError("Распознавание текста не ответило: %s" % getattr(e, "reason", e))
        ann = ((data.get("result") or data).get("textAnnotation")) or {}
        if ann.get("rotate") not in (None, "", "ANGLE_0"):
            self.trace.append("ПОВОРОТ листа по мнению распознавания: %s" % ann.get("rotate"))
        return ocr_text(ann)

    # ---- модель раскладывает текст по полям
    def ask(self, text):
        kind_only = None
        for name, llm, model in self.models:
            out = None
            for tokens in ANSWER_TOKENS:
                try:
                    out = llm._call_sync(SYSTEM, text[:60000], tokens, 0.0, model=model, timeout=LLM_TIMEOUT)
                    break
                except Exception as e:
                    self.fail(name, e)
            if out is None:
                continue
            self.trace.append("ОТВЕТ %s:\n%s" % (name, out))
            sheet = parse_sheet(out, text)
            if sheet["rows"]:
                return sheet, name
            if sheet["kind"]:                      # шапка без строк: спросим следующую модель, эта — про запас
                kind_only = kind_only or (sheet, name)
                self.reasons.append("%s не нашла строк с товаром" % name)
                continue
            start = re.sub(r"\s+", " ", out or "").strip()[:140]
            self.reasons.append("%s ответила не в том виде: «%s»" % (name, start) if start else "%s вернула пустой ответ" % name)
            self.log("Накладная: %s вернула непонятный ответ: %r" % (name, (out or "")[:200]))
        return kind_only or (None, "")

    def fail(self, name, e):
        """Причина отказа модели — в журнал и шефу на экран (коротко, без ключей: в ответах сервисов их нет)."""
        if isinstance(e, urllib.error.HTTPError):
            try:
                body = re.sub(r"\s+", " ", e.read().decode("utf-8", "replace"))[:160]
            except Exception:
                body = ""
            why = "ошибка %d %s" % (e.code, body)
        elif "timed out" in repr(e).lower() or isinstance(e, TimeoutError):
            why = "не ответила за %d с" % LLM_TIMEOUT
        else:
            why = re.sub(r"\s+", " ", repr(e))[:160]
        self.reasons.append("%s: %s" % (name, why.strip()))
        self.log("Накладная: %s не ответила: %s" % (name, why))

    # ---- запасной путь: модель с картинкой
    def look(self, image):
        b64 = base64.b64encode(image).decode()
        mime = "image/png" if mime_of(image) == "PNG" else "image/jpeg"
        ask = "Вот фото листа. Перепиши его данные в указанном виде."
        for who, model in self.vision:
            llm = next((m[1] for m in self.models if (type(m[1]).__name__ == "GigaChatLLM") == (who == "giga")), None)
            if llm is None:
                continue
            try:
                if who == "giga":
                    fid = giga_upload(llm, image, mime, self.opener)
                    msgs = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": ask, "attachments": [fid]}]
                    out = chat(llm.base + "/chat/completions", {"Authorization": "Bearer " + llm._token()},
                               {"model": model, "messages": msgs, "max_tokens": 8000, "temperature": 0.01}, self.opener, llm.ctx)
                else:
                    from llm import ENDPOINT
                    msgs = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": [
                        {"type": "text", "text": ask}, {"type": "image_url", "image_url": {"url": "data:%s;base64,%s" % (mime, b64)}}]}]
                    out = chat(ENDPOINT, {"Authorization": "Api-Key " + llm.api_key, "OpenAI-Project": llm.folder_id,
                                          "x-data-logging-enabled": "false"},
                               {"model": "gpt://%s/%s" % (llm.folder_id, model), "messages": msgs, "max_tokens": 8000,
                                "temperature": 0}, self.opener)
            except Exception as e:
                self.fail(model + " по фото", e)
                continue
            self.trace.append("ОТВЕТ %s по фото:\n%s" % (model, out))
            sheet = parse_sheet(out)
            if sheet["rows"]:
                return sheet, model + " по фото"
        return None, ""

    def read_page(self, image, hint=None):
        """Один лист -> (лист, чем прочитан). Берём вариант, где больше строк сошлось по арифметике.
        hint — колонки таблицы с прошлого листа (лист-продолжение без шапки); свои колонки листа — в self.hint."""
        best, why, empty = None, "", True
        self.reasons, self.trace, self.hint = [], [], None   # почему не вышло и что именно ответили сервисы (для разбора сбоев)
        for model in self.ocr_models:
            try:
                text = self.ocr(image, model)
            except ReadError as e:
                why = str(e)
                self.log("Накладная:", why)
                break
            self.trace.append("ТЕКСТ %s:\n%s" % (model, text))
            if not text.strip():
                continue
            self.hint = self.hint or table_hint(text)
            empty = False
            sheet, name = self.ask(text)
            if sheet:
                good = sum(1 for r in sheet["rows"] if not r["flags"])
                if best is None or good > best[2]:
                    best = (sheet, "%s, текст %s" % (name, model), good)
                if sheet["rows"] and good == len(sheet["rows"]):
                    break                          # всё сошлось: второй проход не нужен
        if best is None or not best[0]["rows"]:
            for block in self.trace:                # модели не справились: строки прямо из таблицы распознавания
                sheet = table_sheet(block, hint) if block.startswith("ТЕКСТ ") else None
                if sheet and any(not r["flags"] for r in sheet["rows"]):
                    if best is not None:            # шапка от модели, строки из таблицы
                        sheet = dict(sheet, **{k: best[0][k] or sheet[k] for k in ("kind", "supplier", "inn", "number", "date", "total")})
                    return sheet, "таблица листа без ИИ: шапку и строки проверьте"
            sheet, name = self.look(image)
            if sheet:
                return sheet, name
        if best is None:
            if not why and empty:
                why = "На фото не нашлось текста. Снимите лист ближе и ровнее, без бликов."
            raise ReadError(why or "Лист не прочитан: ИИ не ответил. %s" % "; ".join(dict.fromkeys(self.reasons))[:900])
        return best[0], best[1]


def chat(url, headers, body, opener, ctx=None):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers=dict({"Content-Type": "application/json", "Accept": "application/json"}, **headers))
    kw = {"context": ctx} if ctx is not None else {}
    with opener(req, timeout=LLM_TIMEOUT, **kw) as r:
        data = json.loads(r.read().decode("utf-8"))
    return (data["choices"][0]["message"].get("content") or "").strip()


def giga_upload(llm, image, mime, opener):
    """Фото в хранилище GigaChat: модель смотрит на файл по его номеру."""
    bound = uuid.uuid4().hex
    body = (("--%s\r\nContent-Disposition: form-data; name=\"purpose\"\r\n\r\ngeneral\r\n" % bound).encode() +
            ("--%s\r\nContent-Disposition: form-data; name=\"file\"; filename=\"page.%s\"\r\nContent-Type: %s\r\n\r\n"
             % (bound, "png" if mime.endswith("png") else "jpg", mime)).encode() + image + ("\r\n--%s--\r\n" % bound).encode())
    req = urllib.request.Request(llm.base + "/files", data=body, method="POST", headers={
        "Content-Type": "multipart/form-data; boundary=" + bound, "Accept": "application/json",
        "Authorization": "Bearer " + llm._token()})
    with opener(req, timeout=OCR_TIMEOUT, context=llm.ctx) as r:
        return json.loads(r.read().decode("utf-8"))["id"]


# ---------------------------------------------------------------- запись в iiko: приходная накладная БЕЗ проведения
# Единственное место, где кабинет шефа пишет в iiko. Отдельная учётка iiko с одним правом «создавать приходные накладные»
# (решение Андрея 12.11.2026); учётка api_reports сюда не подставляется. Адреса — только эти четыре.
# Та же учётка создаёт и акты инвентаризации без проведения (решение Андрея 18.11.2026: право «создавать инвентаризации»).
WRITE_PATHS = {"/auth", "/logout", "/suppliers", "/documents/import/incomingInvoice", "/documents/import/incomingInventory"}
IMPORT_PATH = "/documents/import/incomingInvoice"
INVENTORY_PATH = "/documents/import/incomingInventory"
STATUS_NEW = "NEW"          # NEW — не проведена; проводит бухгалтер в iikoOffice. Другого статуса программа не шлёт.
WRITE_TIMEOUT = 90


class IikoRefused(Exception):
    """iiko не приняла накладную. unclear — ответа не дождались: накладная могла создаться, повтор только после проверки."""

    def __init__(self, message, unclear=False):
        Exception.__init__(self, message)
        self.unclear = unclear


def invoice_xml(doc):
    """Приходная накладная для iiko (resto API, XML). Статус всегда NEW: без проведения."""
    items = []
    for n, it in enumerate(doc["items"], 1):
        amount, total = float(it["amount"]), float(it["sum"])
        items.append("<item><num>%d</num><product>%s</product><store>%s</store><amount>%s</amount><actualAmount>%s</actualAmount>"
                     "<price>%s</price><sum>%s</sum></item>" % (
                         n, escape(it["product_id"]), escape(doc["store_id"]), ("%.3f" % amount), ("%.3f" % amount),
                         ("%.2f" % (total / amount)), ("%.2f" % total)))
    d = datetime.date.fromisoformat(doc["date"])
    return ("<document><items>%s</items><comment>%s</comment><documentNumber>%s</documentNumber><dateIncoming>%s</dateIncoming>"
            "<useDefaultDocumentTime>true</useDefaultDocumentTime><incomingDocumentNumber>%s</incomingDocumentNumber>"
            "<defaultStore>%s</defaultStore><supplier>%s</supplier><status>%s</status></document>" % (
                "".join(items), escape(doc.get("comment", "")), escape(doc["doc_number"]), d.strftime("%d.%m.%Y"),
                escape(doc.get("number", "")), escape(doc["store_id"]), escape(doc["supplier_id"]), STATUS_NEW))


def inventory_xml(doc):
    """Акт инвентаризации для iiko (resto API, XML). Статус всегда NEW: без проведения, проводит бухгалтер.
    В акте только пересчитанные товары: остальные товары склада он не трогает. Количество — в основной единице товара."""
    items = "".join("<item><status>SAVE</status><recalculationNumber>0</recalculationNumber><productId>%s</productId>"
                    "<amountContainer>%s</amountContainer><comment>%s</comment></item>" % (
                        escape(it["product_id"]), "%.3f" % float(it["amount"]), escape(it.get("comment", "")))
                    for it in doc["items"])
    return ("<document><documentNumber>%s</documentNumber><dateIncoming>%s</dateIncoming>"
            "<useDefaultDocumentTime>false</useDefaultDocumentTime><status>%s</status><storeId>%s</storeId>"
            "<comment>%s</comment><items>%s</items></document>" % (
                escape(doc["doc_number"]), doc["when"], STATUS_NEW, escape(doc["store_id"]), escape(doc.get("comment", "")), items))


class Writer:
    def __init__(self, url, login, password, opener=None, log=print):
        self.url = url.rstrip("/") + "/api"
        self.login = login
        self.pass_hash = hashlib.sha1(password.encode()).hexdigest()
        self.opener = opener or urllib.request.urlopen
        self.log = log

    def call(self, method, path, params, body=None):
        if path not in WRITE_PATHS:
            raise IikoRefused("Запрос %s в iiko не разрешён." % path)
        req = urllib.request.Request(self.url + path + "?" + urllib.parse.urlencode(params), data=body, method=method)
        if body is not None:
            req.add_header("Content-Type", "application/xml")
        try:
            with self.opener(req, timeout=WRITE_TIMEOUT) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            text = re.sub(r"\s+", " ", e.read().decode("utf-8", "replace")).strip()[:300]
            if path == "/auth":
                raise IikoRefused("iiko не пустила учётку %s (%d): %s. Проверьте логин, пароль и право входа." % (self.login, e.code, text or "нет ответа"))
            if e.code in (401, 403):
                raise IikoRefused("У учётки %s в iiko нет права на это действие (%d, %s): %s" % (self.login, e.code, path, text or "нет ответа"))
            raise IikoRefused("iiko ответила ошибкой %d (%s): %s" % (e.code, path, text or "нет ответа"), unclear=path in (IMPORT_PATH, INVENTORY_PATH) and e.code >= 500)
        except (urllib.error.URLError, OSError) as e:
            raise IikoRefused("Нет связи с сервером iiko: %s" % getattr(e, "reason", e), unclear=path in (IMPORT_PATH, INVENTORY_PATH))

    def session(self, fn):
        key = self.call("GET", "/auth", {"login": self.login, "pass": self.pass_hash}).strip()
        try:
            return fn(key)
        finally:
            try:
                self.call("GET", "/logout", {"key": key})
            except IikoRefused:
                pass

    def check(self):
        """Учётка входит в iiko? Только вход и выход, ничего не меняет."""
        return self.session(lambda key: True)

    def send(self, doc):
        """Создаёт приходную накладную без проведения; возвращает номер документа в iiko."""
        def work(key):
            try:
                people = ET.fromstring(self.call("GET", "/suppliers", {"key": key}))
            except ET.ParseError:
                raise IikoRefused("iiko вернула непонятный список поставщиков.")
            found = [e.findtext("id") for e in people.iter("employee")
                     if norm(e.findtext("name") or "") == norm(doc["supplier"]) and (e.findtext("deleted") or "false") != "true"]
            if not found:
                raise IikoRefused("В справочнике iiko нет поставщика «%s». Заведите его в iiko или выберите другого." % doc["supplier"])
            out = self.call("POST", IMPORT_PATH, {"key": key}, invoice_xml(dict(doc, supplier_id=found[0])).encode("utf-8"))
            try:
                res = ET.fromstring(out)
            except ET.ParseError:
                raise IikoRefused("iiko ответила непонятно: %s" % out[:300], unclear=True)
            if (res.findtext("valid") or "").strip() != "true":
                raise IikoRefused("iiko не приняла накладную: %s" % re.sub(r"\s+", " ", (res.findtext("errorMessage") or out))[:400])
            return (res.findtext("documentNumber") or doc["doc_number"]).strip()
        return self.session(work)

    def send_inventory(self, doc):
        """Создаёт акт инвентаризации без проведения; возвращает номер документа в iiko."""
        def work(key):
            out = self.call("POST", INVENTORY_PATH, {"key": key}, inventory_xml(doc).encode("utf-8"))
            try:
                res = ET.fromstring(out)
            except ET.ParseError:
                raise IikoRefused("iiko ответила непонятно: %s" % out[:300], unclear=True)
            if (res.findtext("valid") or "").strip() != "true":
                raise IikoRefused("iiko не приняла акт: %s" % re.sub(r"\s+", " ", (res.findtext("errorMessage") or out))[:400])
            return (res.findtext("documentNumber") or doc["doc_number"]).strip()
        return self.session(work)

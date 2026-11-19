"""
Остатки склада кухни из iiko ресторана (resto API). Только чтение: вход, справочники, остатки, расход, выход.

Что берём (всё доступно учётке api_reports без права B_EN):
    GET  /resto/api/corporation/stores                  склады (ищем «Склад кухня»)
    GET  /resto/api/products                            номенклатура (XML: id, название, тип, единица «кг»)
    GET  /resto/api/v2/reports/balance/stores           остатки на сейчас
    POST /resto/api/v2/reports/olap  (TRANSACTIONS)     расход склада кухни за 14 дней: на сколько дней хватит;
                                                        движения товара, приходы с поставщиками, инвентаризации
Движения продукта, разбор «почему минус» и закупка по поставщикам — в конце файла. Всё считает программа,
ИИ лишь понимает просьбу шефа (brain.py). Суммы в рублях шефу не показываем; исключение — приём накладных
(invoice.py): price_rows() берёт суммы прошлых приходов, чтобы показать рост цены.

Настройки (переменные окружения, те же, что у кабинета управляющего, файл /etc/waiter/iiko-server.env):
    IIKO_SERVER_URL       адрес сервера iiko, например https://ресторан.iiko.it/resto
    IIKO_SERVER_LOGIN     логин сотрудника только для просмотра (api_reports)
    IIKO_SERVER_PASSWORD  его пароль
    CHEF_STORE            название склада, по умолчанию «Склад кухня»
    CHEF_ROLE             «chef» (кабинет шефа, по умолчанию) или «bar» (кабинет старшего бармена: тот же код,
                          склад бара, адрес /bar/, своя база); у бара название склада — BAR_STORE, по умолчанию
                          «Склад бар», а не нашёлся — единственный склад, в названии которого есть «бар»
    REPORTS_TZ            часовой пояс ресторана, по умолчанию Europe/Moscow (сервер кабинета живёт по UTC,
                          а iiko понимает время запроса как время ресторана)
"""
import datetime
import hashlib
import json
import math
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

# Кабинет шефа и кабинет старшего бармена (просьба Андрея 19.11.2026: «точно такой же, только остатки бара») —
# один и тот же код; разница только в складе, адресе и словах на экране. Роль задаёт служба: CHEF_ROLE=bar у waiter-bar.
PROFILES = {
    "chef": {"prefix": "/chef", "title": "Кабинет шефа", "of": "кабинета шефа", "short": "Шеф", "who": "шеф", "area": "кухни",
             "store_env": "CHEF_STORE", "store": "Склад кухня", "hint": None, "port": 8790},
    "bar": {"prefix": "/bar", "title": "Кабинет бармена", "of": "кабинета бармена", "short": "Бар", "who": "бармен", "area": "бара",
            "store_env": "BAR_STORE", "store": "Склад бар", "hint": "бар", "port": 8791},
}
ROLE = (os.environ.get("CHEF_ROLE") or "chef").strip().lower()
ROLE = ROLE if ROLE in PROFILES else "chef"
PROFILE = PROFILES[ROLE]

TIMEOUT = 90
DAYS = 14                    # за сколько дней считаем средний расход
LOW_DAYS = 3                 # «мало» — хватит меньше чем на 3 дня
HISTORY_DAYS = 120           # движения товара: последний приход ищем за 4 месяца
INVENTORY_LOOK = 180         # инвентаризации склада ищем за полгода
IDLE_DAYS = 60               # без движения дольше этого товар нигде не показываем (просьба шефа); вернётся сам с первым приходом или расходом
PURCHASE_LOOK = 90           # закупка: у кого покупали и сколько расходовали
GOODS = ("GOODS", "PREPARED")  # товары и заготовки; блюда меню (DISH) на складе — учётные остатки, шефу не нужны
# Расход склада: продажи (списание по кассовой смене), акты списания, перемещения на другие склады
OUT_TYPES = ("SESSION_WRITEOFF", "WRITEOFF", "TRANSFER", "PRODUCTION", "DISASSEMBLE")

# Разрешённые адреса: только чтение. Любой другой запрос в iiko отклоняется ещё до отправки.
READ_ONLY_PATHS = {"/auth", "/logout", "/corporation/stores", "/products", "/v2/reports/balance/stores",
                   "/v2/reports/olap"}


class StockError(Exception):
    """Понятная пользователю ошибка: нет связи, неверный пароль, iiko ответила ошибкой."""


class WriteRefused(StockError):
    """Попытка вызвать адрес не из списка чтения."""


def venue_now():
    """Время ресторана. Сервер кабинета живёт по UTC, а iiko понимает время в запросе как своё (московское):
    с datetime.now() остатки приходили на 3 часа назад, а после полуночи «сегодня» было ещё вчера."""
    try:
        tz = ZoneInfo((os.environ.get("REPORTS_TZ") or "").strip() or "Europe/Moscow")
    except Exception:         # нет базы часовых поясов: московское время
        tz = datetime.timezone(datetime.timedelta(hours=3))
    return datetime.datetime.now(tz).replace(tzinfo=None)


def venue_today():
    return venue_now().date()


def norm(s):
    """Название для сравнения: без регистра, «ё» = «е», без лишних пробелов."""
    return re.sub(r"\s+", " ", (s or "").lower().replace("ё", "е")).strip()


def from_env(env=None):
    env = os.environ if env is None else env
    url = (env.get("IIKO_SERVER_URL") or "").strip().rstrip("/")
    login = (env.get("IIKO_SERVER_LOGIN") or "").strip()
    if not (url and login):
        return None
    return Server(url, login, env.get("IIKO_SERVER_PASSWORD") or "",
                  store=(env.get(PROFILE["store_env"]) or "").strip() or PROFILE["store"], hint=PROFILE["hint"])


class Server:
    def __init__(self, url, login, password, store="Склад кухня", opener=None, hint=None):
        self.url = url.rstrip("/") + "/api"
        self.login = login
        self.pass_hash = hashlib.sha1(password.encode()).hexdigest()     # resto API принимает пароль как SHA1
        self.store = store
        self.hint = hint          # склад не нашёлся по названию — берём единственный, где есть это слово («бар»)
        self.chosen = False       # склад выбрал владелец кабинета: никаких догадок
        self.opener = opener or urllib.request.urlopen
        self.lock = threading.Lock()      # одна сессия iiko за раз: каждая занимает лицензию

    def call(self, method, path, params, body=None):
        if path not in READ_ONLY_PATHS:
            raise WriteRefused("Запрос %s в iiko не разрешён: кабинет шефа только читает." % path)
        url = self.url + path + "?" + urllib.parse.urlencode(params)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with self.opener(req, timeout=TIMEOUT) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            text = e.read().decode("utf-8", "replace").strip()[:300]
            if path == "/auth" and e.code in (401, 403):
                raise StockError("iiko не пустила учётку (%d): %s. Проверьте логин, пароль и права сотрудника %s."
                                 % (e.code, text or "нет ответа", self.login))
            raise StockError("iiko ответила ошибкой %d: %s" % (e.code, text or "нет ответа"))
        except (urllib.error.URLError, OSError) as e:
            raise StockError("Нет связи с сервером iiko: %s" % getattr(e, "reason", e))

    def session(self, fn):
        """Один вход в iiko на всю работу и выход после неё: сессия занимает лицензию."""
        with self.lock:
            key = self.call("GET", "/auth", {"login": self.login, "pass": self.pass_hash}).strip()
            try:
                return fn(key)
            finally:
                try:
                    self.call("GET", "/logout", {"key": key})
                except StockError:
                    pass          # не вышли — iiko сама закроет сессию по времени

    def fetch(self):
        """Всё для кабинета одним входом в iiko: список товаров склада с остатками и расходом."""
        return self.session(self.fetch_with)

    def olap(self, key, rows, days, fields=("Amount.In", "Amount.Out"), **filters):
        """Отчёт по проводкам склада кухни за days дней, включая сегодня."""
        today = venue_today()
        flt = {"DateTime.DateTyped": {"filterType": "DateRange", "periodType": "CUSTOM",
                                      "from": (today - datetime.timedelta(days=days)).isoformat(),
                                      "to": (today + datetime.timedelta(days=1)).isoformat(),
                                      "includeLow": True, "includeHigh": False},
               "Account.Name": {"filterType": "IncludeValues", "values": [self.store]}}
        flt.update({k.replace("_", "."): {"filterType": "IncludeValues", "values": list(v)} for k, v in filters.items()})
        text = self.call("POST", "/v2/reports/olap", {"key": key}, {
            "reportType": "TRANSACTIONS", "buildSummary": "false", "groupByRowFields": list(rows),
            "groupByColFields": [], "aggregateFields": list(fields), "filters": flt})
        try:
            return json.loads(text)["data"]
        except (ValueError, KeyError, TypeError):
            raise StockError("iiko вернула непонятный отчёт о движениях: %s" % text[:200])

    def moves(self, raw_names):
        """Движения товаров (названия как в iiko) и даты инвентаризаций склада: (строки, [даты по порядку])."""
        def work(key):
            rows = self.olap(key, ["Product.Name", "DateTime.DateTyped", "TransactionType", "Document", "Counteragent.Name",
                                   "Contr-Product.Name", "Contr-Account.Name", "Comment"], HISTORY_DAYS,
                             Product_Name=raw_names)
            inv = self.olap(key, ["DateTime.DateTyped"], INVENTORY_LOOK, TransactionType=["INVENTORY_CORRECTION"])
            return rows, sorted({day(r.get("DateTime.DateTyped")) for r in inv})
        return self.session(work)

    def purchase_rows(self):
        """Для закупки: кто и когда поставлял и сколько уходило, по всем товарам склада."""
        return self.session(lambda key: self.olap(
            key, ["Product.Id", "TransactionType", "DateTime.DateTyped", "Counteragent.Name"], PURCHASE_LOOK,
            TransactionType=("INVOICE",) + OUT_TYPES))

    def count_rows(self):
        """Для пересчёта: дни прихода и расхода каждого товара склада за полгода (без сумм)."""
        return self.session(lambda key: self.olap(key, ["Product.Id", "TransactionType", "DateTime.DateTyped"], COUNT_LOOK))

    def price_rows(self, days):
        """Для приёма накладных: прошлые приходы с суммой (цена = сумма / количество), поставщиком и номером документа.
        Единственное место, где кабинет шефа берёт из iiko деньги (решение Андрея 12.11.2026: на накладной шеф цены видит)."""
        return self.session(lambda key: self.olap(
            key, ["Product.Id", "DateTime.DateTyped", "Counteragent.Name", "Document"], days,
            fields=("Amount.In", "Sum.Incoming"), TransactionType=("INVOICE",)))

    def fetch_with(self, key):
        try:
            stores = {s.findtext("id"): (s.findtext("name") or "").strip()
                      for s in ET.fromstring(self.call("GET", "/corporation/stores", {"key": key})).iter("corporateItemDto")}
            products = {p.findtext("id"): {c.tag: (c.text or "") for c in p}
                        for p in ET.fromstring(self.call("GET", "/products", {"key": key})).iter("productDto")}
        except ET.ParseError:
            raise StockError("iiko вернула непонятный справочник.")
        store = pick_store(stores, self.store, None if self.chosen else self.hint)
        if not store:
            raise StockError("В iiko нет склада «%s». Есть: %s." % (self.store, ", ".join(sorted(stores.values()))))
        self.store = stores[store]        # как записано в iiko: отчёты фильтруют по точному названию
        now = venue_now()
        try:
            balance = json.loads(self.call("GET", "/v2/reports/balance/stores",
                                           {"key": key, "timestamp": now.strftime("%Y-%m-%dT%H:%M:%S")}))
        except ValueError:
            raise StockError("iiko вернула непонятные остатки.")
        moves = self.olap(key, ["Product.Id", "TransactionType", "DateTime.DateTyped"], IDLE_DAYS)
        return build(products, balance, moves, store, stores[store], stores, now.date())

    def stores(self):
        """Склады iiko по названию — владелец кабинета выбирает свой, если сам не нашёлся."""
        def read(key):
            try:
                return sorted({(s.findtext("name") or "").strip() for s in
                               ET.fromstring(self.call("GET", "/corporation/stores", {"key": key})).iter("corporateItemDto")
                               if (s.findtext("type") or "STORE") == "STORE"} - {""}, key=norm)
            except ET.ParseError:
                raise StockError("iiko вернула непонятный справочник.")
        return self.session(read)


def pick_store(stores, name, hint=None):
    """id склада: по точному названию; иначе (для бара) — единственный, в названии которого есть подсказка."""
    got = next((k for k, v in stores.items() if norm(v) == norm(name)), None)
    if got or not hint:
        return got
    like = [k for k, v in stores.items() if re.search(r"(^|[^а-яё])%s" % re.escape(hint), norm(v))]
    return like[0] if len(like) == 1 else None


def num(v):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def build(products, balance, moves, store_id, store_name, stores=None, today=None):
    """Товары склада: остаток, единица, расход в день и на сколько дней хватит; others — остаток на других складах."""
    today = today or venue_today()
    since, amount, out, used, seen, others = (today - datetime.timedelta(days=DAYS)).isoformat(), {}, {}, set(), set(), {}
    for r in balance:
        if r.get("store") == store_id:
            amount[r.get("product")] = amount.get(r.get("product"), 0.0) + num(r.get("amount"))
        elif (stores or {}).get(r.get("store")) and num(r.get("amount")):
            others.setdefault(r.get("product"), {})[stores[r["store"]]] = round(num(r.get("amount")), 3)
    for r in moves:
        pid, when = r.get("Product.Id"), day(r.get("DateTime.DateTyped"))
        seen.add(pid)
        # движение — приход или расход с количеством; пересчёт на инвентаризации и нулевые строки iiko не считаются
        if r.get("TransactionType") != "INVENTORY_CORRECTION" and (num(r.get("Amount.In")) or num(r.get("Amount.Out"))):
            used.add(pid)
        if r.get("TransactionType") in OUT_TYPES and since <= when < today.isoformat():
            out[pid] = out.get(pid, 0.0) + num(r.get("Amount.Out"))
    items = []
    for pid in used:
        p = products.get(pid)
        if not p or p.get("productType") not in GOODS:
            continue
        a = round(amount.get(pid, 0.0), 3)
        per_day = out.get(pid, 0.0) / DAYS
        days = round(a / per_day, 1) if per_day > 0 and a > 0 else None
        items.append({"id": pid, "name": re.sub(r"\s+", " ", p.get("name") or "").strip(), "raw": p.get("name") or "",
                      "type": p.get("productType"),
                      "others": others.get(pid) or {}, "amount": a,
                      "unit": (p.get("mainUnit") or "").strip(), "per_day": round(per_day, 3), "days": days,
                      "state": "minus" if a < 0 else "zero" if a == 0 else
                               "low" if days is not None and days < LOW_DAYS else "ok"})
    items.sort(key=lambda i: norm(i["name"]))
    idle = sum(1 for pid in ({k for k, v in amount.items() if round(v, 3)} | seen) - used
               if products.get(pid, {}).get("productType") in GOODS)
    # catalog — вся номенклатура товаров (и без движения): по ней подбирают строки накладной поставщика
    catalog = sorted(({"id": pid, "name": re.sub(r"\s+", " ", p.get("name") or "").strip(), "unit": (p.get("mainUnit") or "").strip()}
                      for pid, p in products.items() if p.get("productType") == "GOODS" and p.get("deleted") != "true"
                      and (p.get("name") or "").strip()), key=lambda p: norm(p["name"]))
    return {"store": store_name, "store_id": store_id, "updated": int(time.time()), "items": items, "idle": idle, "catalog": catalog}


class Cache:
    """Последние остатки в памяти. Свежие — не старше MAX_AGE; иначе снова идём в iiko."""
    MAX_AGE = 300

    def __init__(self, server):
        self.server = server
        self.data = None
        self.lock = threading.Lock()
        self.saved = {}       # движения и данные закупки: ключ -> (время, данные)

    def get(self, refresh=False):
        with self.lock:
            if refresh or not self.data or time.time() - self.data["updated"] > self.MAX_AGE:
                self.data = self.server.fetch()
            return self.data

    def remember(self, key, fn):
        with self.lock:
            got = self.saved.get(key)
            if got and time.time() - got[0] <= self.MAX_AGE:
                return got[1]
            data = fn()
            for k in [k for k, v in self.saved.items() if time.time() - v[0] > self.MAX_AGE]:
                del self.saved[k]
            self.saved[key] = (time.time(), data)
            return data

    def moves(self, raw_names):
        names = sorted(raw_names)
        return self.remember(("moves",) + tuple(names), lambda: self.server.moves(names))

    def purchase_rows(self):
        return self.remember(("purchase",), self.server.purchase_rows)

    def count_rows(self):
        return self.remember(("count",), self.server.count_rows)

    def price_rows(self, days):
        return self.remember(("prices", days), lambda: self.server.price_rows(days))


# ---------------------------------------------------------------- движения, «почему минус», закупка
# Причины минуса — вероятные: iiko знает только документы. Чего в документах нет (выбросили без акта, взяли
# без оформления), программа не видит и честно отсылает к пересчёту.
LABELS = {"INVOICE": "Приход по накладной", "RETURNED_INVOICE": "Возврат поставщику",
          "SESSION_WRITEOFF": "Продажи (по техкартам)", "WRITEOFF": "Акты списания", "TRANSFER": "Перемещения",
          "PRODUCTION": "Приготовление", "DISASSEMBLE": "Разбор", "INVENTORY_CORRECTION": "Инвентаризация"}
MOVE_DAYS = 30               # за сколько дней показываем движения, если шеф не сказал
INVENTORY_DAYS = 35          # инвентаризации не было дольше месяца
COVER = 7                    # на сколько дней закупаем, если шеф не сказал
WINDOW = 7                   # за сколько дней смотрим расход, если шеф не сказал
MIN_DAYS = 3                 # расход «с прошлой закупки» считаем не меньше чем за 3 дня
PIECES = {"шт", "порц", "уп", "упак", "пач", "бут", "бан"}   # такие единицы закупаем целыми
OTHER_STORE = "С другого склада"
UNKNOWN = "Поставщик неизвестен"
MANUAL = "добавлено шефом"
# слова, которые не отличают один продукт от другого: «Филе кур охл» и «Филе куриное с/м» — похожи
WEAK = {"охл", "охлажденное", "охлажденный", "охлажденная", "замороженное", "замороженный", "с/м", "см", "п/ф", "пф",
        "кг", "шт", "уп", "для", "без", "свежий", "свежее", "свежая", "вес", "штат", "ассор"}


def day(v):
    return str(v or "")[:10]


def human(d):
    """«2026-10-28» -> «28.10»."""
    return "%s.%s" % (d[8:10], d[5:7]) if len(d) >= 10 else d


def amt(x, unit=""):
    s = ("%.3f" % x).rstrip("0").rstrip(".").replace(".", ",")
    return (s + " " + unit).strip() if unit else s


def clean(rows, raw_name=None):
    """Строки OLAP -> [{"date", "type", "doc", "who", "to", "account", "comment", "in", "out"}], старые сверху."""
    out = []
    for r in rows:
        if raw_name is not None and r.get("Product.Name") != raw_name:
            continue
        out.append({"date": day(r.get("DateTime.DateTyped")), "type": r.get("TransactionType") or "",
                    "doc": str(r.get("Document") or ""), "who": (r.get("Counteragent.Name") or "").strip(),
                    "to": (r.get("Contr-Product.Name") or "").strip(), "account": (r.get("Contr-Account.Name") or "").strip(),
                    "comment": (r.get("Comment") or "").strip(), "in": float(r.get("Amount.In") or 0),
                    "out": float(r.get("Amount.Out") or 0)})
    return sorted(out, key=lambda r: r["date"])


def balances(rows, amount):
    """Остаток на конец каждого дня: идём назад от сегодняшнего. ({дата: остаток}, остаток до первого движения)."""
    by = {}
    for r in rows:
        by[r["date"]] = by.get(r["date"], 0.0) + r["in"] - r["out"]
    bal, ends = amount, {}
    for d in sorted(by, reverse=True):
        ends[d] = round(bal, 3)
        bal -= by[d]
    return ends, round(bal, 3)


def totals(rows):
    """Итог по видам движения: [{"type", "label", "in", "out"}]: приход первым, потом самый большой расход."""
    by = {}
    for r in rows:
        t = by.setdefault(r["type"], {"type": r["type"], "label": LABELS.get(r["type"], r["type"]), "in": 0.0, "out": 0.0})
        t["in"] += r["in"]
        t["out"] += r["out"]
    res = [dict(t, **{"in": round(t["in"], 3), "out": round(t["out"], 3)}) for t in by.values() if t["in"] or t["out"]]
    return sorted(res, key=lambda t: (t["type"] != "INVOICE", -t["out"], -t["in"]))


def where_to(rows, name, limit=8):
    """На что ушло: блюда и заготовки из проводок. Сам товар в этом списке не нужен."""
    by = {}
    for r in rows:
        if r["out"] > 0 and r["to"] and norm(r["to"]) != norm(name):
            by[r["to"]] = by.get(r["to"], 0.0) + r["out"]
    return [{"name": k, "out": round(v, 3)} for k, v in sorted(by.items(), key=lambda kv: -kv[1])[:limit]]


def last_income(rows):
    """Последний приход по накладной: {"date", "amount", "who", "doc"} или None."""
    inc = [r for r in rows if r["type"] == "INVOICE" and r["in"] > 0]
    if not inc:
        return None
    d = inc[-1]["date"]
    same = [r for r in inc if r["date"] == d]
    return {"date": d, "amount": round(sum(r["in"] for r in same), 3),
            "who": ", ".join(dict.fromkeys(r["who"] for r in same if r["who"])),
            "doc": ", ".join(dict.fromkeys(r["doc"] for r in same if r["doc"]))}


def report(item, rows, days, today):
    """Всё движение одного товара за days дней. Приход ищем по всей истории, даже если он раньше периода."""
    start = (today - datetime.timedelta(days=days)).isoformat()
    period = [r for r in rows if r["date"] >= start]
    ends, _ = balances(rows, item["amount"])
    lines = {}
    for r in period:
        # продажи за день — одной строкой, остальные документы по отдельности
        key = (r["date"], r["type"], "" if r["type"] == "SESSION_WRITEOFF" else r["doc"])
        ln = lines.setdefault(key, {"date": r["date"], "type": r["type"], "label": LABELS.get(r["type"], r["type"]),
                                    "doc": key[2], "who": r["who"], "comment": r["comment"], "in": 0.0, "out": 0.0})
        ln["in"] += r["in"]
        ln["out"] += r["out"]
    days_list = [dict(x, **{"in": round(x["in"], 3), "out": round(x["out"], 3), "balance": ends.get(x["date"])})
                 for x in sorted(lines.values(), key=lambda x: x["date"], reverse=True) if x["in"] or x["out"]]
    return {"id": item["id"], "name": item["name"], "unit": item["unit"], "amount": item["amount"], "state": item["state"],
            "days": days, "last_income": last_income(rows), "totals": totals(period), "where": where_to(period, item["name"]),
            "lines": days_list[:150]}


def words(name):
    res = []
    for w in re.findall(r"[а-яa-z/]+", norm(name)):
        if len(w) >= 3 and w not in WEAK:
            res.append(w)
    return res


def same_word(a, b):
    return a[:3] == b[:3] and (a.startswith(b) or b.startswith(a) or a[:4] == b[:4])


def similar(item, items, limit=3):
    """Другие карточки с похожим названием и плюсом: приход мог уйти на них. Первое слово должно совпасть."""
    mine = words(item["name"])
    if not mine:
        return []
    found = []
    for o in items:
        if o["id"] == item["id"] or o["amount"] <= 0 or o["unit"] != item["unit"]:
            continue
        theirs = words(o["name"])
        if not theirs or not same_word(mine[0], theirs[0]):
            continue
        hit = sum(1 for w in mine if any(same_word(w, t) for t in theirs))
        if hit >= min(2, len(mine), len(theirs)):      # «Лук зелёный» — не то же, что «Лук синий»
            found.append((hit, o))
    found.sort(key=lambda x: (-x[0], -x[1]["amount"]))
    return [{"name": o["name"], "amount": o["amount"], "unit": o["unit"]} for _, o in found[:limit]]


def why(item, rows, items, inventories, today):
    """Почему не хватает товара. {"since", "long", "inventory", "summary", "causes"}: причины по убыванию вероятности,
    всё только из документов iiko. since — день, когда по учёту ушло в минус; long — минус старше истории."""
    u = item["unit"]
    ends, before = balances(rows, item["amount"])
    since, long_ago = None, False
    if item["amount"] < 0:
        for d in sorted(ends):
            if ends[d] < 0 and since is None:
                since = d
            elif ends[d] >= 0:
                since = None
        long_ago = before < 0 and since == (min(ends) if ends else None)
    start = since or (rows[0]["date"] if rows else "")
    part = [r for r in rows if r["date"] >= start] if start else []
    income = sum(r["in"] for r in part if r["type"] == "INVOICE")
    spent = sum(r["out"] for r in part if r["type"] in OUT_TYPES)
    fixed = sum(r["out"] - r["in"] for r in part if r["type"] == "INVENTORY_CORRECTION")
    acts = sum(r["out"] for r in part if r["type"] == "WRITEOFF")
    last = last_income(rows)
    inv = inventories[-1] if inventories else None
    inv_days = (today - datetime.date.fromisoformat(inv)).days if inv else None
    causes = []

    def add(code, title, text, **more):
        causes.append(dict({"code": code, "title": title, "text": text}, **more))

    if spent > 0 and not income:
        if last:
            add("no_income", "Накладную могли не внести",
                "С %s прихода не было, а расход %s. Последний приход — %s, %s%s. Проверьте, есть ли непроведённая накладная."
                % (human(start), amt(spent, u), human(last["date"]), amt(last["amount"], u),
                   " от " + last["who"].rstrip(".") if last["who"] else ""))
        else:
            add("no_income", "Прихода нет совсем",
                "За 4 месяца в iiko нет ни одного прихода, а расход %s. Если это своя заготовка, значит нет акта "
                "приготовления; если покупной товар — приход записан на другую карточку или не внесён." % amt(spent, u))
    if acts and acts >= spent / 2:
        top = where_to([r for r in part if r["type"] == "WRITEOFF"], item["name"], 3)
        add("acts", "Основной расход — акты списания",
            "Актами списано %s из %s расхода%s." % (amt(acts, u), amt(spent, u), ": " + ", ".join(
                "%s — %s" % (t["name"], amt(t["out"], u)) for t in top) if top else ""))
    if income and spent > income:
        top = where_to(part, item["name"], 3)
        add("norm", "Расход больше прихода",
            "С %s пришло %s, а по документам ушло %s. Если на полке товар был, проверьте вес в техкарте%s."
            % (human(start), amt(income, u), amt(spent, u), " (больше всего: " + ", ".join(
                "%s — %s" % (t["name"], amt(t["out"], u)) for t in top) + ")" if top else ""))
    twins = similar(item, items)
    if twins:
        add("similar", "Приход мог уйти на другую карточку",
            "Есть похожие товары с плюсом: %s." % "; ".join("%s (%s)" % (t["name"], amt(t["amount"], t["unit"])) for t in twins),
            items=twins)
    others = {k: v for k, v in (item.get("others") or {}).items() if v > 0}
    if others:
        add("other_store", "Товар числится на другом складе",
            "На других складах: %s. Возможно, не сделали перемещение на кухню."
            % "; ".join("%s — %s" % (k, amt(v, u)) for k, v in others.items()))
    if fixed > 0 and fixed >= abs(min(item["amount"], 0)) / 3:
        add("inventory_fix", "Часть ушла на инвентаризации", "Инвентаризация с %s списала %s." % (human(start), amt(fixed, u)))
    if inv_days is None or inv_days > INVENTORY_DAYS:
        add("inventory_old", "Инвентаризации давно не было",
            "Последняя инвентаризация склада: %s (%d дн. назад). Ошибки учёта копятся." % (human(inv), inv_days)
            if inv else "За полгода в iiko нет инвентаризаций склада: ошибки учёта копятся.")
    if not causes:
        add("unknown", "По документам причина не видна",
            "Документы iiko минус не объясняют: возможно, товар потратили или выбросили без акта.")
    return {"since": since, "long": long_ago, "start": start, "income": round(income, 3), "spent": round(spent, 3),
            "inventory": inv, "inventory_days": inv_days, "causes": causes,
            "advice": "Точно покажет только пересчёт: посчитайте товар на полке."}


# ---------------------------------------------------------------- закупка
def order_qty(x, unit):
    """Округляем вверх: штуки целыми, вес и литры до десятых."""
    if norm(unit).rstrip(".") in PIECES:
        return float(math.ceil(x - 1e-9))
    return round(math.ceil(x * 10 - 1e-9) / 10, 1)


def purchase(items, rows, cover, window, since_last, today):
    """Предложение закупки по поставщикам. rows — строки OLAP (Product.Id, тип, день, контрагент) за 90 дней.
    Сколько: расход в день × на сколько дней закупаем − что есть на складе (минус считаем как ноль и помечаем).
    Поставщик: у кого покупали этот товар последним; заготовки без прихода в закупку не идут."""
    by_item = {}
    for r in rows:
        by_item.setdefault(r.get("Product.Id"), []).append(r)
    groups, suppliers, own = {}, {}, 0
    start = (today - datetime.timedelta(days=window)).isoformat()
    for it in items:
        rs = by_item.get(it["id"], [])
        inv = sorted((r for r in rs if r.get("TransactionType") == "INVOICE" and float(r.get("Amount.In") or 0) > 0),
                     key=lambda r: day(r.get("DateTime.DateTyped")))
        who = [(r.get("Counteragent.Name") or "").strip() for r in inv]
        last_day = day(inv[-1].get("DateTime.DateTyped")) if inv else ""
        supplier = who[-1] if who and who[-1] else UNKNOWN if inv else ""
        if not inv and any(r.get("TransactionType") == "TRANSFER" and float(r.get("Amount.In") or 0) > 0 for r in rs):
            supplier = OTHER_STORE
        if supplier:
            suppliers[it["id"]] = supplier
        since, span = start, window
        if since_last and last_day:
            span = max(MIN_DAYS, (today - datetime.date.fromisoformat(last_day)).days)
            since = (today - datetime.timedelta(days=span)).isoformat()
        out = sum(float(r.get("Amount.Out") or 0) for r in rs if r.get("TransactionType") in OUT_TYPES
                  and day(r.get("DateTime.DateTyped")) >= since)
        if out <= 0:
            continue
        if not supplier:
            own += 1            # расходуется, но не покупается: своя заготовка
            continue
        per_day = out / span
        need = per_day * cover - max(it["amount"], 0)
        if need <= 0:
            continue
        flags = []
        if it["amount"] < 0:
            flags.append("в учёте минус %s, считаю как 0: проверьте полку" % amt(-it["amount"], it["unit"]))
        if len(inv) <= 1:
            flags.append("покупали редко: расход мог быть разовым")
        groups.setdefault(supplier, []).append({
            "id": it["id"], "name": it["name"], "unit": it["unit"], "qty": order_qty(need, it["unit"]), "stock": it["amount"],
            "per_day": round(per_day, 3), "days": span, "last": last_day, "flags": flags,
            "alt": [w for w in dict.fromkeys(reversed(who)) if w and w != supplier][:3]})
    tail = (OTHER_STORE, UNKNOWN)
    res = [{"supplier": s, "cover": cover, "items": sorted(v, key=lambda i: norm(i["name"]))}
           for s, v in sorted(groups.items(), key=lambda kv: (kv[0] in tail, norm(kv[0])))]
    return {"cover": cover, "window": window, "since_last": bool(since_last), "made": today.isoformat(),
            "groups": res, "suppliers": suppliers, "own": own}


def purchase_edit(p, items, removes=(), sets=()):
    """Правка закупки голосом или руками: убрать товар, поменять количество, добавить. Возвращает, что не нашлось."""
    by_name = {norm(i["name"]): i for i in items}
    missing = []

    def find(pid):
        return next(((g, x) for g in p["groups"] for x in g["items"] if x["id"] == pid), (None, None))

    for name in removes:
        it = by_name.get(norm(name))
        g, x = find(it["id"]) if it else (None, None)
        if x:
            g["items"].remove(x)
        else:
            missing.append(name)
    for name, qty in sets:
        it = by_name.get(norm(name))
        if not it:
            missing.append(name)
            continue
        g, x = find(it["id"])
        if x and qty <= 0:
            g["items"].remove(x)
        elif x:
            x["qty"] = qty
        elif qty > 0:
            supplier = p.get("suppliers", {}).get(it["id"]) or UNKNOWN
            g = next((g for g in p["groups"] if g["supplier"] == supplier), None)
            if not g:
                g = {"supplier": supplier, "items": []}
                p["groups"].append(g)
            g["items"].append({"id": it["id"], "name": it["name"], "unit": it["unit"], "qty": qty, "stock": it["amount"],
                               "per_day": 0, "days": 0, "last": "", "flags": [MANUAL], "alt": []})
            g["items"].sort(key=lambda i: norm(i["name"]))
    p["groups"] = [g for g in p["groups"] if g["items"]]
    return missing


def purchase_set(p, pid, qty):
    """Шеф поправил строку на экране: новое количество или 0 — убрать. False, если такой строки нет."""
    for g in p["groups"]:
        for x in g["items"]:
            if x["id"] == pid:
                if qty > 0:
                    x["qty"] = qty
                else:
                    g["items"].remove(x)
                    p["groups"] = [g for g in p["groups"] if g["items"]]
                return True
    return False


def purchase_put(p, supplier, row):
    """Кладёт строку к поставщику; если товар уже был у другого поставщика, переносит."""
    for g in p["groups"]:
        g["items"] = [x for x in g["items"] if x["id"] != row["id"]]
    g = next((g for g in p["groups"] if g["supplier"] == supplier), None)
    if not g:
        g = {"supplier": supplier, "cover": p.get("cover"), "items": []}
        p["groups"].append(g)
    g["items"].append(row)
    g["items"].sort(key=lambda i: norm(i["name"]))
    p["groups"] = [g for g in p["groups"] if g["items"]]


def purchase_add(p, items, supplier, name, qty, unit):
    """Шеф сам добавил позицию к поставщику: товар со склада или любое название (например, то, что давно не покупали)."""
    name = re.sub(r"\s+", " ", name).strip()
    it = next((i for i in items if norm(i["name"]) == norm(name)), None)
    pid = it["id"] if it else "x:" + hashlib.sha1(norm(name).encode()).hexdigest()[:16]
    purchase_put(p, supplier, {"id": pid, "name": it["name"] if it else name, "unit": it["unit"] if it else unit, "qty": qty,
                               "stock": it["amount"] if it else None, "per_day": 0, "days": 0, "last": "", "flags": [MANUAL], "alt": []})


def purchase_merge(old, new, supplier=None):
    """Новый расчёт поверх черновика того же дня. С поставщиком — меняется только его список. Что шеф добавил сам, остаётся."""
    mine = [(g["supplier"], x) for g in old["groups"] for x in g["items"] if MANUAL in x["flags"]]
    res = new
    if supplier:
        res = dict(old, suppliers=new["suppliers"], own=new["own"], groups=[g for g in old["groups"] if g["supplier"] != supplier])
        res["groups"] += [g for g in new["groups"] if g["supplier"] == supplier]
        res["groups"].sort(key=lambda g: (g["supplier"] in (OTHER_STORE, UNKNOWN), norm(g["supplier"])))
    for s, x in mine:
        purchase_put(res, s, x)
    return res


def vendors(p):
    """Поставщики, к которым можно составить закупку: все, у кого покупали, и все, кто уже есть в черновике."""
    names = {v for v in p.get("suppliers", {}).values() if v not in (OTHER_STORE, UNKNOWN)} | {g["supplier"] for g in p["groups"]}
    return sorted(names, key=lambda s: (s in (OTHER_STORE, UNKNOWN), norm(s)))


# ---------------------------------------------------------------- пересчёт склада раз в неделю (просьба Андрея 18.11.2026)
# Первое время пересчитываем не весь склад, а самые «ходовые» товары: чем чаще товар приходит и уходит, тем быстрее
# копятся ошибки учёта. Список делится на 2–3 дня недели небольшими частями. Мест хранения в iiko нет: их ведёт кабинет,
# шеф раскладывает товары сам, и в каждом дне товары идут по порядку обхода (одно место — подряд).
# Заготовки (п/ф): у той, что оформляют актом приготовления, в iiko свой остаток — её считают как товар. Заготовку без
# прихода iiko списывает сразу сырьём по техкарте: остатка у неё нет, пересчитывать нечего, в список она не идёт.
COUNT_LOOK = 180             # движения смотрим за полгода
COUNT_TOP = 0                # сколько товаров пересчитываем: 0 — сколько покажут данные (авто)
COUNT_WEEKLY = 26            # авто: товар в движении хотя бы раз в неделю (26 дней из полугода)
COUNT_MIN, COUNT_MAX = 10, 60    # авто: не меньше и не больше стольких товаров в неделю
# полосы «как часто товар в движении» за полгода (дней с приходом или расходом): для сводки шефу и Андрею
BANDS = (("почти каждый день", 120), ("2–4 раза в неделю", 52), ("раз в неделю", 26), ("реже", 1))
COUNT_DAYS = (0, 2, 4)       # дни недели пересчёта: пн, ср, пт
WEEKDAYS = ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")
WD_SHORT = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")
NO_PLACE = "Место не указано"
COUNT_IN = ("INVOICE", "PRODUCTION", "TRANSFER", "DISASSEMBLE")     # откуда у заготовки берётся свой остаток


def count_pick(items, rows, top=COUNT_TOP):
    """Что пересчитывать: товары склада по числу дней с движением за полгода. rows — OLAP (Product.Id, тип, день).
    top=0 — сколько скажут данные: все, что в движении хотя бы раз в неделю (не меньше COUNT_MIN, не больше COUNT_MAX).
    Возвращает (список, сколько заготовок пропущено: они списываются сырьём, сводка по частоте движения)."""
    act, out_days, own = {}, {}, set()
    for r in rows:
        pid, kind, d = r.get("Product.Id"), r.get("TransactionType"), day(r.get("DateTime.DateTyped"))
        if kind == "INVENTORY_CORRECTION" or not (num(r.get("Amount.In")) or num(r.get("Amount.Out"))):
            continue
        act.setdefault(pid, set()).add(d)
        if kind in OUT_TYPES and num(r.get("Amount.Out")) > 0:
            out_days.setdefault(pid, set()).add(d)
        if kind in COUNT_IN and num(r.get("Amount.In")) > 0:
            own.add(pid)
    picked, skipped = [], 0
    for it in items:
        if it.get("type") == "PREPARED" and it["id"] not in own:
            skipped += 1
            continue
        if it["id"] in act:
            picked.append({"id": it["id"], "name": it["name"], "unit": it["unit"], "prepared": it.get("type") == "PREPARED",
                           "move_days": len(act[it["id"]]), "out_days": len(out_days.get(it["id"], ()))})
    picked.sort(key=lambda x: (-x["move_days"], -x["out_days"], norm(x["name"])))
    bands = [{"label": label, "from": low, "count": 0} for label, low in BANDS]
    for x in picked:
        next(b for b in bands if x["move_days"] >= b["from"])["count"] += 1
    stats = {"total": len(picked), "bands": bands, "weekly": sum(1 for x in picked if x["move_days"] >= COUNT_WEEKLY),
             "auto": not top}
    if not top:
        top = min(COUNT_MAX, max(COUNT_MIN, stats["weekly"]))
    return picked[:max(1, int(top))], skipped, stats


def count_split(picked, days, places=None, kinds=None):
    """Делит список на дни недели поровну. Одно место хранения (или, пока мест нет, один вид товара) по возможности
    целиком в один день: шеф открывает холодильник один раз. Возвращает {день недели: [id по порядку обхода]}."""
    places, kinds, days = places or {}, kinds or {}, sorted(set(days))
    if not days:
        return {}
    group = lambda x: places.get(x["id"]) or kinds.get(x["id"]) or ""      # noqa: E731
    by = {}
    for x in picked:
        by.setdefault(group(x), []).append(x)
    target = math.ceil(len(picked) / len(days))
    pieces = []
    for g, xs in by.items():
        xs = sorted(xs, key=lambda x: norm(x["name"]))
        for i in range(0, len(xs), target):          # место больше дневной нормы — делим на части
            pieces.append((g, xs[i:i + target]))
    pieces.sort(key=lambda p: (-len(p[1]), norm(p[0])))
    load = {d: [] for d in days}
    for g, xs in pieces:
        d = min(days, key=lambda d: (len(load[d]), days.index(d)))
        load[d].extend(xs)
    order = lambda x: (places.get(x["id"]) is None, norm(places.get(x["id"]) or ""), norm(x["name"]))   # noqa: E731
    return {d: [x["id"] for x in sorted(xs, key=order)] for d, xs in load.items()}


def count_day(plan, today):
    """День недели пересчёта на сегодня или None."""
    return today.weekday() if today.weekday() in plan.get("days", ()) else None


def count_diff(book, fact):
    """Расхождение пересчёта с iiko: факт − учёт, округлено до граммов."""
    return round(fact - book, 3)

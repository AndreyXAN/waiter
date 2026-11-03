"""
Остатки склада кухни из iiko ресторана (resto API). Только чтение: вход, справочники, остатки, расход, выход.

Что берём (всё доступно учётке api_reports без права B_EN):
    GET  /resto/api/corporation/stores                  склады (ищем «Склад кухня»)
    GET  /resto/api/products                            номенклатура (XML: id, название, тип, единица «кг»)
    GET  /resto/api/v2/reports/balance/stores           остатки на сейчас
    POST /resto/api/v2/reports/olap  (TRANSACTIONS)     расход склада кухни за 14 дней: на сколько дней хватит

Настройки (переменные окружения, те же, что у кабинета управляющего, файл /etc/waiter/iiko-server.env):
    IIKO_SERVER_URL       адрес сервера iiko, например https://ресторан.iiko.it/resto
    IIKO_SERVER_LOGIN     логин сотрудника только для просмотра (api_reports)
    IIKO_SERVER_PASSWORD  его пароль
    CHEF_STORE            название склада, по умолчанию «Склад кухня»
"""
import datetime
import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

TIMEOUT = 90
DAYS = 14                    # за сколько дней считаем средний расход
LOW_DAYS = 3                 # «мало» — хватит меньше чем на 3 дня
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
                  store=(env.get("CHEF_STORE") or "").strip() or "Склад кухня")


class Server:
    def __init__(self, url, login, password, store="Склад кухня", opener=None):
        self.url = url.rstrip("/") + "/api"
        self.login = login
        self.pass_hash = hashlib.sha1(password.encode()).hexdigest()     # resto API принимает пароль как SHA1
        self.store = store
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

    def fetch(self):
        """Всё для кабинета одним входом в iiko: список товаров склада с остатками и расходом."""
        with self.lock:
            key = self.call("GET", "/auth", {"login": self.login, "pass": self.pass_hash}).strip()
            try:
                return self.fetch_with(key)
            finally:
                try:
                    self.call("GET", "/logout", {"key": key})
                except StockError:
                    pass          # не вышли — iiko сама закроет сессию по времени

    def fetch_with(self, key):
        try:
            stores = {s.findtext("id"): (s.findtext("name") or "").strip()
                      for s in ET.fromstring(self.call("GET", "/corporation/stores", {"key": key})).iter("corporateItemDto")}
            products = {p.findtext("id"): {c.tag: (c.text or "") for c in p}
                        for p in ET.fromstring(self.call("GET", "/products", {"key": key})).iter("productDto")}
        except ET.ParseError:
            raise StockError("iiko вернула непонятный справочник.")
        store = next((k for k, v in stores.items() if norm(v) == norm(self.store)), None)
        if not store:
            raise StockError("В iiko нет склада «%s». Есть: %s." % (self.store, ", ".join(sorted(stores.values()))))
        now = datetime.datetime.now()
        try:
            balance = json.loads(self.call("GET", "/v2/reports/balance/stores",
                                           {"key": key, "timestamp": now.strftime("%Y-%m-%dT%H:%M:%S")}))
        except ValueError:
            raise StockError("iiko вернула непонятные остатки.")
        today = now.date()
        olap = self.call("POST", "/v2/reports/olap", {"key": key}, {
            "reportType": "TRANSACTIONS", "buildSummary": "false",
            "groupByRowFields": ["Product.Id", "TransactionType"], "groupByColFields": [],
            "aggregateFields": ["Amount.Out"],
            "filters": {"DateTime.DateTyped": {"filterType": "DateRange", "periodType": "CUSTOM",
                                               "from": (today - datetime.timedelta(days=DAYS)).isoformat(),
                                               "to": today.isoformat(), "includeLow": True, "includeHigh": False},
                        "Account.Name": {"filterType": "IncludeValues", "values": [stores[store]]}}})
        try:
            moves = json.loads(olap)["data"]
        except (ValueError, KeyError, TypeError):
            raise StockError("iiko вернула непонятный отчёт о расходе: %s" % olap[:200])
        return build(products, balance, moves, store, stores[store])


def num(v):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def build(products, balance, moves, store_id, store_name):
    """Товары склада: остаток, единица, расход в день и на сколько дней хватит."""
    amount, out, moved = {}, {}, set()
    for r in balance:
        if r.get("store") == store_id:
            amount[r.get("product")] = amount.get(r.get("product"), 0.0) + num(r.get("amount"))
    for r in moves:
        pid = r.get("Product.Id")
        moved.add(pid)
        if r.get("TransactionType") in OUT_TYPES:
            out[pid] = out.get(pid, 0.0) + num(r.get("Amount.Out"))
    items = []
    for pid in set(amount) | moved:
        p = products.get(pid)
        if not p or p.get("productType") not in GOODS:
            continue
        a = round(amount.get(pid, 0.0), 3)
        if not a and pid not in moved:
            continue
        per_day = out.get(pid, 0.0) / DAYS
        days = round(a / per_day, 1) if per_day > 0 and a > 0 else None
        items.append({"id": pid, "name": re.sub(r"\s+", " ", p.get("name") or "").strip(), "amount": a,
                      "unit": (p.get("mainUnit") or "").strip(), "per_day": round(per_day, 3), "days": days,
                      "state": "minus" if a < 0 else "zero" if a == 0 else
                               "low" if days is not None and days < LOW_DAYS else "ok"})
    items.sort(key=lambda i: norm(i["name"]))
    return {"store": store_name, "updated": int(time.time()), "items": items}


class Cache:
    """Последние остатки в памяти. Свежие — не старше MAX_AGE; иначе снова идём в iiko."""
    MAX_AGE = 300

    def __init__(self, server):
        self.server = server
        self.data = None
        self.lock = threading.Lock()

    def get(self, refresh=False):
        with self.lock:
            if refresh or not self.data or time.time() - self.data["updated"] > self.MAX_AGE:
                self.data = self.server.fetch()
            return self.data

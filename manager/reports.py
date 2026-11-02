"""
Отчёты кабинета управляющего из iiko: сводка (выручка, заказы, гости, средний чек, часы, блюда, официанты,
оплаты, скидки), удалённые блюда и заказы подробно и «Контроль» — признаки, которые стоит проверить
(возвраты чеков, удаления после кухни, заказы без оплаты, кто сам себе подтверждает удаления).

Данные берутся с сервера iiko ресторана (iikoRMS, тот же, к которому подключается iikoOffice) через его API
(resto API), а не через iikoCloud: только там есть OLAP-отчёты. Только чтение: модуль умеет войти, построить
OLAP-отчёт и выйти, больше ничего (READ_ONLY_PATHS; check_manager.py проверяет). Отчёт строится запросом POST,
но ничего в iiko не меняет. Учётка в iiko — отдельный сотрудник api_reports с правами только на просмотр
отчётов (B_RPT, B_CASR, B_VOTR, B_STO, B_VN, B_PER, B_VE).

Каждый вход в API занимает в iiko лицензию, поэтому после каждого похода в iiko выходим (logout), а полученные
дни храним у себя: прошедшие дни больше не меняются, сегодня и вчера обновляются раз в 10 минут или сразу
по кнопке «Обновить данные».

Секреты — только на сервере, в /etc/waiter/iiko-server.env (root, 600; служба подключает его EnvironmentFile):
    IIKO_SERVER_URL          адрес сервера iiko, например https://dinastiya-lugansk.iiko.it/resto
    IIKO_SERVER_LOGIN        логин сотрудника iiko для отчётов (api_reports)
    IIKO_SERVER_PASSWORD     его пароль
    REPORTS_TZ               часовой пояс ресторана для «сегодня», по умолчанию Europe/Moscow
"""
import datetime
import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

TIMEOUT = 120
MAX_DAYS = 92                 # самый длинный период отчёта (с ним же грузится прошлый период для сравнения)
FRESH_TTL = 10 * 60           # сегодня и вчера: сами обновляются не чаще раза в 10 минут
LIMIT = 500                   # строк в списке
LONG_OPEN_MIN = 180           # заказ висит после пречека дольше 3 часов
BIG_DISCOUNT = 0.45           # скидка от 45% суммы заказа

# Адреса resto API, которые только читают. Ничего другого модуль не вызывает.
READ_ONLY_PATHS = frozenset({
    "/auth",                  # вход: выдаёт ключ сессии
    "/logout",                # выход: освобождает лицензию
    "/v2/reports/olap",       # OLAP-отчёт (только строит отчёт)
})


def inc(*v):
    return {"filterType": "IncludeValues", "values": list(v)}


# Продажи без удалённых блюд, удалённых заказов и возвратов чеков — так считает OLAP-отчёт iikoOffice.
SOLD = {"DeletedWithWriteoff": inc("NOT_DELETED"), "OrderDeleted": inc("NOT_DELETED"), "Storned": inc("FALSE")}
# Блюда, удалённые из заказа (сам заказ остался): со списанием продуктов и без.
DELETED_ITEMS = {"DeletedWithWriteoff": {"filterType": "ExcludeValues", "values": ["NOT_DELETED"]},
                 "OrderDeleted": inc("NOT_DELETED"), "Storned": inc("FALSE")}
DELETED_ORDERS = {"OrderDeleted": inc("DELETED"), "Storned": inc("FALSE")}
STORNO = {"Storned": inc("TRUE")}

REV, ORD, GUESTS = "DishDiscountSumInt", "UniqOrderId.OrdersCount", "GuestNum"
ORDER = ["OrderNum", "TableNum", "OrderWaiter.Name"]
# раздел: (поля группировки кроме даты, поля сумм, фильтр). «Заказов» (OrdersCount), а не «Чеков»: по ним iiko
# считает средний чек («Средняя сумма заказа»).
QUERIES = {
    "totals": ([], [REV, "DishSumInt", "DiscountSum", ORD, GUESTS], SOLD),
    "hours": (["HourOpen"], [REV, ORD, GUESTS], SOLD),
    "dishes": (["DishName"], [REV, "DishAmountInt"], SOLD),
    "waiters": (["OrderWaiter.Name"], [REV, ORD, GUESTS, "DiscountSum"], SOLD),
    "pay": (["PayTypes"], [REV, ORD], SOLD),
    "pay_waiter": (["OrderWaiter.Name", "PayTypes"], [REV], SOLD),
    "discounts": (["OrderDiscount.Type"], ["DiscountSum", ORD], SOLD),
    # по заказам: скидки, кто подтвердил, оплата, сколько висел после пречека
    "orders": (ORDER + ["AuthUser", "Cashier", "OrderDiscount.Type", "PayTypes", "OrderTime.PrechequeLength"],
               [REV, "DishSumInt", "DiscountSum"], SOLD),
    "deleted": (ORDER + ["WaiterName", "AuthUser", "RemovalType", "DeletionComment", "DishName",
                         "DishServicePrintTime", "DeletedWithWriteoff"], ["DishSumInt", "DishAmountInt"], DELETED_ITEMS),
    "deleted_orders": (ORDER + ["Cashier", "RemovalType", "PrechequeTime"], ["DishSumInt"], DELETED_ORDERS),
    "storno": (ORDER + ["Cashier", "AuthUser", "PayTypes"], [REV], STORNO),
}


class ReportsError(Exception):
    """Ошибка связи с iiko; текст можно показать в кабинете."""


class WriteRefused(ReportsError):
    """Попытка вызвать адрес не из списка чтения."""


def from_env(env=None):
    """Сервер iiko по ключам из окружения или None, если они не настроены."""
    env = os.environ if env is None else env
    url = (env.get("IIKO_SERVER_URL") or "").strip().rstrip("/")
    login = (env.get("IIKO_SERVER_LOGIN") or "").strip()
    if not (url and login):
        return None
    return Server(url, login, env.get("IIKO_SERVER_PASSWORD") or "",
                  tz=(env.get("REPORTS_TZ") or "").strip() or "Europe/Moscow")


def num(v):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def name(v, empty="—"):
    """Имя сотрудника из iiko без хвоста «_1000041747» (так iiko помечает сотрудников с картой)."""
    v = (v or "").strip()
    if "_" in v and v.rsplit("_", 1)[1].isdigit():
        v = v.rsplit("_", 1)[0]
    return v or empty


class Server:
    """Сервер iiko ресторана: только вход, OLAP-отчёт и выход."""

    def __init__(self, url, login, password, tz="Europe/Moscow", opener=None):
        self.url = url.rstrip("/") + "/api"
        self.login = login
        self.pass_hash = hashlib.sha1(password.encode()).hexdigest()     # resto API принимает пароль как SHA1
        try:
            self.tz = ZoneInfo(tz)
        except Exception:         # нет базы часовых поясов (Windows без tzdata): московское время
            self.tz = datetime.timezone(datetime.timedelta(hours=3))
        self.opener = opener or urllib.request.urlopen
        self.lock = threading.Lock()      # одна сессия iiko за раз: каждая занимает лицензию

    def call(self, method, path, params, body=None):
        if path not in READ_ONLY_PATHS:
            raise WriteRefused("Запрос %s в iiko не разрешён: отчёты только читают." % path)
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
                raise ReportsError("iiko не пустила учётку отчётов (%d): %s. Проверьте логин, пароль и права "
                                   "сотрудника %s." % (e.code, text or "нет ответа", self.login))
            raise ReportsError("iiko ответила ошибкой %d: %s" % (e.code, text or "нет ответа"))
        except (urllib.error.URLError, OSError) as e:
            raise ReportsError("Нет связи с сервером iiko: %s" % getattr(e, "reason", e))

    def fetch(self, d_from, d_to):
        """Все разделы за дни d_from..d_to одним входом в iiko: {дата: {раздел: строки}}."""
        with self.lock:
            key = self.call("GET", "/auth", {"login": self.login, "pass": self.pass_hash}).strip()
            try:
                return self.fetch_with(key, d_from, d_to)
            finally:
                try:
                    self.call("GET", "/logout", {"key": key})
                except ReportsError:
                    pass          # не вышли — iiko сама закроет сессию по времени

    def fetch_with(self, key, d_from, d_to):
        days = {}
        d = d_from
        while d <= d_to:
            days[d.isoformat()] = {k: [] for k in QUERIES}
            d += datetime.timedelta(days=1)
        for section, (fields, aggs, flt) in QUERIES.items():
            filters = {"OpenDate.Typed": {"filterType": "DateRange", "periodType": "CUSTOM",
                                          "from": d_from.isoformat(), "to": d_to.isoformat(),
                                          "includeLow": True, "includeHigh": True}}
            filters.update(flt)
            res = self.call("POST", "/v2/reports/olap", {"key": key},
                            {"reportType": "SALES", "buildSummary": "false",
                             "groupByRowFields": ["OpenDate.Typed"] + fields,
                             "groupByColFields": [], "aggregateFields": aggs, "filters": filters})
            try:
                data = json.loads(res)["data"]
            except (ValueError, KeyError, TypeError):
                raise ReportsError("iiko вернула непонятный отчёт: %s" % res[:200])
            for r in data:
                day = days.get(str(r.pop("OpenDate.Typed", "") or "")[:10])
                if day is not None:
                    day[section].append(r)
        return days


class Reports:
    """Дни из iiko хранятся в папке кабинета; периоды считаем из них."""

    def __init__(self, server, folder):
        self.server = server
        self.folder = folder
        os.makedirs(folder, exist_ok=True)

    def today(self):
        return datetime.datetime.now(self.server.tz).date()

    def path(self, day):
        return os.path.join(self.folder, "%s.json" % day)

    def load(self, day):
        try:
            with open(self.path(day), encoding="utf-8") as f:
                saved = json.load(f)
            return saved if all(k in saved for k in QUERIES) else None     # день старой версии — перечитать
        except (OSError, ValueError):
            return None

    def stale(self, day, saved, now):
        if saved is None:
            return True
        d = datetime.date.fromisoformat(day)
        fetched = datetime.datetime.fromtimestamp(saved["fetched"], self.server.tz).date()
        if fetched - d >= datetime.timedelta(days=2):
            return False      # день закрыт: заказы этого дня уже не изменятся
        return now - saved["fetched"] > FRESH_TTL

    def days(self, d_from, d_to, force_from=None):
        """{дата: день} за период; чего нет, что устарело или не раньше force_from — одним походом в iiko."""
        now = time.time()
        out, need = {}, []
        d = d_from
        while d <= d_to:
            key = d.isoformat()
            saved = self.load(key)
            if (force_from and d >= force_from) or self.stale(key, saved, now):
                need.append(d)
            else:
                out[key] = saved
            d += datetime.timedelta(days=1)
        if need:
            for key, day in self.server.fetch(min(need), max(need)).items():
                day["fetched"] = now
                tmp = self.path(key) + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(day, f, ensure_ascii=False)
                os.replace(tmp, self.path(key))
                out[key] = day
        return out

    def period(self, d_from, d_to):
        if d_from > d_to:
            d_from, d_to = d_to, d_from
        d_to = min(d_to, self.today())
        d_from = min(d_from, d_to)
        if (d_to - d_from).days + 1 > MAX_DAYS:
            raise ReportsError("Слишком длинный период: не больше %d дней." % MAX_DAYS)
        return d_from, d_to

    def report(self, d_from, d_to, refresh=False):
        """Всё за период: сводка, удаления, контроль; итоги прошлого периода той же длины для сравнения."""
        d_from, d_to = self.period(d_from, d_to)
        length = (d_to - d_from).days + 1
        p_to = d_from - datetime.timedelta(days=1)
        p_from = p_to - datetime.timedelta(days=length - 1)
        days = self.days(p_from, d_to, force_from=d_from if refresh else None)
        keys = sorted(k for k in days if k >= d_from.isoformat())
        cur = [days[k] for k in keys]
        rep = summary(cur)
        rep.update({
            "period": {"from": d_from.isoformat(), "to": d_to.isoformat(), "days": length},
            "prev_period": {"from": p_from.isoformat(), "to": p_to.isoformat()},
            "prev_totals": totals([days[k] for k in days if k < d_from.isoformat()]),
            "daily": [dict(totals([days[k]]), date=k) for k in keys],
            "deleted": deletions(days, keys),
            "control": control(days, keys),
            "today": self.today().isoformat(),
            "updated": int(min(x["fetched"] for x in cur)) if cur else int(time.time()),
        })
        return rep


def totals(days):
    t = {"revenue": 0.0, "full": 0.0, "discount": 0.0, "orders": 0.0, "guests": 0.0}
    for day in days:
        for r in day["totals"]:
            t["revenue"] += num(r.get(REV))
            t["full"] += num(r.get("DishSumInt"))
            t["discount"] += num(r.get("DiscountSum"))
            t["orders"] += num(r.get(ORD))
            t["guests"] += num(r.get(GUESTS))
    t["avg_check"] = t["revenue"] / t["orders"] if t["orders"] else 0.0
    t["per_guest"] = t["revenue"] / t["guests"] if t["guests"] else 0.0
    return {k: round(v, 2) for k, v in t.items()}


def grouped(days, section, field, sums, label, sort_key, fix=lambda v: v):
    g = {}
    for day in days:
        for r in day[section]:
            row = g.setdefault(fix(r.get(field)) or "", {k: 0.0 for k in sums})
            for k, src in sums.items():
                row[k] += num(r.get(src))
    out = [dict({k: round(v, 2) for k, v in s.items()}, name=n or label) for n, s in g.items()]
    return sorted(out, key=lambda x: -x[sort_key])


def summary(days):
    waiters = grouped(days, "waiters", "OrderWaiter.Name", {"revenue": REV, "orders": ORD, "guests": GUESTS,
                                                            "discount": "DiscountSum"}, "Без официанта", "revenue", name)
    cash = {}
    for day in days:
        for r in day["pay_waiter"]:
            c = cash.setdefault(name(r.get("OrderWaiter.Name")), [0.0, 0.0])
            c[1] += num(r.get(REV))
            if (r.get("PayTypes") or "").lower().startswith("налич"):
                c[0] += num(r.get(REV))
    for w in waiters:
        w["avg_check"] = round(w["revenue"] / w["orders"], 2) if w["orders"] else 0
        c = cash.get(w["name"])
        w["cash_share"] = round(c[0] / c[1] * 100, 1) if c and c[1] else 0
    hours = grouped(days, "hours", "HourOpen", {"revenue": REV, "orders": ORD, "guests": GUESTS}, "", "revenue")
    return {
        "totals": totals(days),
        "hours": sorted(({"hour": int(h.pop("name")), **h} for h in hours if str(h["name"]).isdigit()),
                        key=lambda x: x["hour"]),
        "dishes": grouped(days, "dishes", "DishName", {"revenue": REV, "qty": "DishAmountInt"}, "Без названия",
                          "revenue")[:LIMIT],
        "waiters": waiters,
        "pay": grouped(days, "pay", "PayTypes", {"revenue": REV, "orders": ORD}, "Без оплаты", "revenue"),
        "discounts": [d for d in grouped(days, "discounts", "OrderDiscount.Type", {"sum": "DiscountSum", "orders": ORD},
                                         "Скидки на блюда (без типа)", "sum") if d["sum"]],
    }


def orders_of(days, keys, section, sums, extra):
    """Строки раздела, сложенные по заказам. extra: {поле в ответе: поле iiko} — значения через запятую."""
    out = {}
    for k in keys:
        for r in days[k][section]:
            o = out.setdefault((k, r.get("OrderNum")), {"date": k, "num": r.get("OrderNum"), "table": r.get("TableNum"),
                                                         "waiter": name(r.get("OrderWaiter.Name")),
                                                         **{s: 0.0 for s in sums}, **{e: set() for e in extra}})
            for s, src in sums.items():
                o[s] += num(r.get(src))
            for e, src in extra.items():
                v = r.get(src)
                if v not in (None, ""):
                    o[e].add(name(v) if src in ("AuthUser", "Cashier") else str(v))
    for o in out.values():
        for e in extra:
            o[e] = ", ".join(sorted(o[e]))
        for s in sums:
            o[s] = round(o[s], 2)
    return out


def deletions(days, keys):
    """Удалённые блюда (заказ остался) и удалённые заказы целиком — построчно, для отчёта об удалениях."""
    items = []
    for k in keys:
        for r in days[k]["deleted"]:
            items.append({"date": k, "num": r.get("OrderNum"), "table": r.get("TableNum"),
                          "waiter": name(r.get("WaiterName") or r.get("OrderWaiter.Name")),
                          "auth": name(r.get("AuthUser")), "reason": r.get("RemovalType") or "",
                          "comment": r.get("DeletionComment") or "", "dish": r.get("DishName") or "",
                          "qty": round(num(r.get("DishAmountInt")), 3), "sum": round(num(r.get("DishSumInt")), 2),
                          "kitchen": bool(r.get("DishServicePrintTime")),
                          "writeoff": r.get("DeletedWithWriteoff") == "DELETED_WITH_WRITEOFF"})
    items.sort(key=lambda x: (x["date"], x["num"] or 0))
    orders = sorted(orders_of(days, keys, "deleted_orders", {"sum": "DishSumInt"},
                              {"cashier": "Cashier", "reason": "RemovalType", "precheque": "PrechequeTime"}).values(),
                    key=lambda o: (o["date"], o["num"] or 0))
    return {"items": items[-2000:], "items_total": len(items),
            "sum": round(sum(i["sum"] for i in items), 2), "qty": round(sum(i["qty"] for i in items), 2),
            "kitchen_sum": round(sum(i["sum"] for i in items if i["kitchen"] and not i["writeoff"]), 2),
            "writeoff_sum": round(sum(i["sum"] for i in items if i["writeoff"]), 2),
            "orders": orders, "orders_sum": round(sum(o["sum"] for o in orders), 2)}


def control(days, keys):
    """«Контроль»: что стоит проверить. Это сигналы, а не доказательства — смотреть вместе с камерами."""
    items = deletions(days, keys)["items"]
    auth = {}
    for i in items:
        a = auth.setdefault(i["auth"], {"name": i["auth"], "count": 0, "sum": 0.0, "self": 0, "self_sum": 0.0})
        a["count"] += 1
        a["sum"] += i["sum"]
        if i["auth"] == i["waiter"] and i["auth"] != "—":
            a["self"] += 1
            a["self_sum"] += i["sum"]
    total = len(items) or 1
    approvers = sorted(({**a, "share": round(a["count"] / total * 100, 1), "sum": round(a["sum"], 2),
                         "self_sum": round(a["self_sum"], 2)} for a in auth.values()), key=lambda a: -a["count"])
    storno = sorted(orders_of(days, keys, "storno", {"sum": REV},
                              {"cashier": "Cashier", "auth": "AuthUser", "pay": "PayTypes"}).values(),
                    key=lambda o: (o["date"], o["num"] or 0))
    by_cashier = {}
    for o in storno:
        c = by_cashier.setdefault(o["cashier"] or "—", {"name": o["cashier"] or "—", "count": 0})
        c["count"] += 1
    orders = orders_of(days, keys, "orders", {"revenue": REV, "full": "DishSumInt", "discount": "DiscountSum"},
                       {"auth": "AuthUser", "cashier": "Cashier", "discount_type": "OrderDiscount.Type",
                        "pay": "PayTypes", "precheque_min": "OrderTime.PrechequeLength"})
    comps = [o for o in orders.values() if o["full"] > 0 and
             (o["revenue"] <= 0.5 or "без оплаты" in o["pay"] or o["discount"] / o["full"] >= BIG_DISCOUNT)]
    long_open = []
    for o in orders.values():
        mins = max((int(x) for x in o["precheque_min"].split(", ") if x.lstrip("-").isdigit()), default=0)
        if mins >= LONG_OPEN_MIN:
            long_open.append(dict(o, minutes=mins))
    kitchen = [i for i in items if i["kitchen"] and not i["writeoff"]]
    return {
        "approvers": approvers,
        "storno": storno[-500:], "storno_count": len(storno),
        "storno_by_cashier": sorted(by_cashier.values(), key=lambda c: -c["count"]),
        "comps": sorted(comps, key=lambda o: -o["full"])[:LIMIT], "comps_count": len(comps),
        "comps_sum": round(sum(o["full"] - o["revenue"] for o in comps), 2),
        "kitchen": sorted(kitchen, key=lambda i: -i["sum"])[:LIMIT], "kitchen_sum": round(sum(i["sum"] for i in kitchen), 2),
        "long_open": sorted(long_open, key=lambda o: -o["minutes"])[:LIMIT], "long_open_count": len(long_open),
        "orders_total": len(orders),
    }

"""
Финансы ресторана для кабинета владельца: деньги в кассах и на счетах, расходы по статьям, движение денег и то,
что стоит проверить (возможные утечки). Раздел видит только один человек: см. allowed() и FINANCE_OWNER_EMAIL.

Данные берутся с сервера iiko ресторана (resto API, учётка только на просмотр). Только чтение: ALLOWED перечисляет
каждый адрес и его метод, любой другой запрос отклоняется ещё до отправки.

    GET  /v2/entities/list?rootType=Account       план счетов (какие счета — деньги, какие — статьи)
    GET  /v2/reports/balance/counteragents        настоящие остатки на нужный момент
    POST /v2/reports/olap (TRANSACTIONS)          обороты и операции
    GET  /v2/cashshifts/list                      кассовые смены

Цифры не сохраняются: ни на диск, ни в базу, ни в журнал. Результат живёт только в памяти службы 10 минут
(каждый поход в iiko занимает лицензию) и уходит только владельцу.

Что важно про данные iiko (проверено на настоящем сервере 05.11.2026):
  - StartBalance.Money и FinalBalance.Money в OLAP считаются от нуля за выбранный период, это не остатки. Настоящие
    остатки даёт balance/counteragents; остаток на начало + приход − расход сходится с ним до рубля (reconciled).
  - cashDiff смены — не недостача, а сумма, изъятая из кассы при закрытии (равна payIncome). Настоящее расхождение:
    на начало + наличные + внесения − изъятия + payIncome − остаток в кассе.
  - Оклады iiko начисляет одной суммой в последний день месяца. Пока её нет, расходы месяца занижены (salary_gap),
    поэтому «заработали» и «мы должны» учитывают оценку ещё не начисленных окладов (unaccrued) и показывают её отдельно.
  - В отчёте об остатках минус — мы должны, плюс — должны нам (касса в плюсе, обязательства и выручка в минусе).
  - Налоги iiko записывает при оплате из выписки: неоплаченный налог в долгах не виден.

Настройки (переменные окружения, файлы /etc/waiter/iiko-server.env и /etc/waiter/finance.env):
    IIKO_SERVER_URL, IIKO_SERVER_LOGIN, IIKO_SERVER_PASSWORD   сервер iiko и учётка только на просмотр
    FINANCE_OWNER_EMAIL         почта единственного человека, которому открыт раздел; пусто — раздел закрыт для всех
    FINANCE_PERSONAL_ACCOUNTS   статьи на людей и собственников, через «;» (имена только на сервере, не в репозитории)
    REPORTS_TZ                  часовой пояс ресторана, по умолчанию Europe/Moscow
"""
import bisect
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
from zoneinfo import ZoneInfo

TIMEOUT = 120
MAX_DAYS = 92                # самый длинный период отчёта
CACHE_TTL = 10 * 60          # сколько держим отчёт в памяти
CACHE_SIZE = 8               # разных периодов в памяти
HISTORY_DAYS = 120           # минимум истории для зарплаты, инвентаризации и выписок
COMPARE_PERIODS = 3          # статью сравниваем со средним за столько прошлых таких же периодов
COMPARE_MIN_DAYS = 28        # короче месяца аренда и налоги то попадают в период, то нет: сравнение врёт
GROWTH = 1.3                 # статья выросла на 30%...
GROWTH_MIN = 20000           # ...и хотя бы на такую сумму
ACQUIRING_DAYS = 3           # на эквайринге денег больше, чем за столько дней продаж по картам
BANK_STALE_DAYS = 5          # по живому счёту столько дней нет операций: похоже, выписку не загрузили
BANK_ACTIVE_DAYS = 10        # «живой» счёт: столько дней с операциями за 30 дней до последней
ADVANCE_STALE_DAYS = 14      # подотчётные деньги без движения
INVENTORY_DAYS = 35          # инвентаризации не было дольше месяца
SALARY_LUMP = 100000         # начисление от этой суммы — месячное, а не разовое
MONTH_DAYS = 30.4            # средняя длина месяца: из месячного оклада — оклад за день
MONTHS_SHOWN = 4             # месяцев в таблице «Заработали»
DUPLICATE_MIN = 3000         # одинаковые платежи меньше этой суммы не сравниваем
DUPLICATE_GAP = 3            # одинаковые платежи не дальше стольких дней друг от друга
DUPLICATE_REGULAR = 4        # столько одинаковых платежей за период — уже регулярные, а не двойные
MANUAL_MIN = 5000            # ручные проводки в списке: от этой суммы
CANCEL_EXACT_MIN = 15        # чек перебит: та же сумма в течение стольких минут после отмены...
CANCEL_NEAR_MIN = 5          # ...или похожая в течение стольких минут
CANCEL_NEAR = 0.3            # похожая: ±30% (в случайный момент такая находится заметно реже, проверено на данных)
CANCEL_LATE_MIN = 60         # чек отменили позже чем через столько минут после оплаты
# «Коротко»: ориентиры для ресторана, доли выручки в процентах
FOOD_OK = 32                 # продукты: хорошо до стольких процентов...
FOOD_HIGH = 35               # ...а выше этого — пора разбираться
STAFF_OK = 30                # зарплата и персонал вместе с оценкой окладов
STAFF_HIGH = 35
PLACE_HIGH = 15              # аренда и коммунальные
MARGIN_LOW = 10              # заработали меньше стольких процентов выручки
DISCOUNT_HIGH = 5            # скидки от выручки до скидок
REVENUE_DROP = 10            # выручка ниже обычного на столько процентов
WEAK_DAY = 0.7               # день недели слабее среднего дня в столько раз
WEEKDAY_WEEKS = 8            # дни недели сравниваем за столько недель
DAYS_SHOWN = 31              # таблица «По дням» для периодов не длиннее
ATTENTION_SHOWN = 5          # сигналов в «Коротко»
OPS_LIMIT = 100             # операций на статью в ответе
LIST_LIMIT = 50              # строк в списке сигнала

# Каждый адрес iiko и его метод. Только чтение; отчёт строится запросом POST, но ничего в iiko не меняет.
ALLOWED = {
    "/auth": "GET",
    "/logout": "GET",
    "/v2/entities/list": "GET",
    "/v2/reports/balance/counteragents": "GET",
    "/v2/reports/olap": "POST",
    "/v2/cashshifts/list": "GET",
    "/v2/reports/olap/columns": "GET",       # какие поля есть в OLAP-отчёте (для кухни)
    "/v2/entities/products/list": "GET",     # номенклатура: блюда, которые есть в iiko, но не продаются
    "/employees": "GET",                     # список сотрудников (имена для явок)
    "/employees/roles": "GET",               # должности
    "/employees/attendance": "GET",          # явки: кто когда пришёл и ушёл
    "/employees/schedule": "GET",            # график смен
}

IO = ["Sum.Incoming", "Sum.Outgoing"]
OPS = ["DateTime.DateTyped", "Account.Name", "Counteragent.Name", "Comment", "Document", "TransactionType"]
LUMP_ACCOUNTS = {"зарплата"}                 # начисляется раз в месяц: рост по такой статье ничего не значит
OWNER_WORDS = ("собственник", "учредител")   # статьи собственников узнаём и без настройки
NOT_SPENDING = {"CASH", "OTHER_CURRENT_LIABILITY"}   # перемещения между своими счетами и выручка: не траты
DUPLICATE_TYPES = {"IMPORTED_BANK_STATEMENT", "CUSTOM", "INCOMING_SERVICE_PAYMENT", "INVOICE_PAYMENT"}
BLOCKS = (
    ("Зарплата и персонал", ("зарплат", "премия", "бесплатная еда", "развоз персонала", "содержание штата",
                             "спецодежда", "под зп")),
    ("Помещение", ("аренд", "коммунальн", "содержание помещения", "реконструкц", "утилизац")),
    ("Налоги и банк", ("налог", "комисси")),
    ("Реклама и маркетинг", ("реклам", "маркетинг")),
    ("Оборудование и хозяйство", ("оборудовани", "инвентар", "посуд", "хими", "програм", "связи", "канцеляр",
                                  "хозяйствен", "фритюр", "операционн", "административн")),
)
BLOCK_GOODS = "Продукты и склад"
BLOCK_PERSONAL = "Статьи на людей и собственников"
BLOCK_OTHER = "Прочее"
FLOW_NAMES = {
    "OTHER_CURRENT_LIABILITY": "Выручка (за вычетом отмен чеков)",
    "ACCOUNTS_PAYABLE": "Поставщики и услуги",
    "EMPLOYEES_LIABILITY": "Зарплата сотрудникам",
    "DEBTS_OF_EMPLOYEES": "Подотчёт (выдано минус возвращено)",
    "EXPENSES": "Прямые расходы (налоги, комиссии, ручные)",
    "OTHER_EXPENSES": "Прямые расходы (налоги, комиссии, ручные)",
    "COST_OF_GOODS_SOLD": "Прямые расходы (налоги, комиссии, ручные)",
    "EQUITY": "Собственникам и капитал",
    "INCOME": "Прочие доходы",
    "OTHER_INCOME": "Прочие доходы",
}
TYPE_NAMES = {
    "IMPORTED_BANK_STATEMENT": "Выписка банка", "CUSTOM": "Ручная проводка", "INCOMING_SERVICE": "Акт услуг",
    "INCOMING_SERVICE_PAYMENT": "Оплата услуг", "INCOMING_SERVICE_PAYMENT_AUTO": "Оплата услуг",
    "INVOICE": "Накладная", "INVOICE_PAYMENT": "Оплата накладной", "INVOICE_PAYMENT_AUTO": "Оплата накладной",
    "PAYOUT": "Выплата", "ADVANCE": "Аванс", "WRITEOFF": "Списание", "BONUS": "Премия", "EMPLOYEE_PAYMENT": "Оклад",
    "TARIFF_HOUR": "Часы", "INCENTIVE_PAYMENT": "Мотивация", "PENALTY": "Штраф", "PAYIN": "Внесение",
    "PAY_COLLECTION": "Выемка", "SESSION_ACCEPTANCE": "Приём смены", "CASH": "Наличные", "CARD": "Карта",
}


class FinanceError(Exception):
    """Ошибка связи с iiko; текст можно показать владельцу."""


class WriteRefused(FinanceError):
    """Попытка вызвать адрес или метод не из списка чтения."""


def inc(*v):
    return {"filterType": "IncludeValues", "values": list(v)}


def num(v):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def money(v):
    return round(v, 2) + 0.0     # + 0.0: без «-0.0» в ответе


def day(v):
    return str(v or "")[:10]


def label(v):
    return (v or "").strip()


def person(v, empty="—"):
    """Имя из iiko без хвоста «_1000041747» (так iiko помечает сотрудников с картой)."""
    v = label(v)
    if "_" in v and v.rsplit("_", 1)[1].isdigit():
        v = v.rsplit("_", 1)[0]
    return v or empty


def owner_email(env=None):
    env = os.environ if env is None else env
    return (env.get("FINANCE_OWNER_EMAIL") or "").strip().lower()


def allowed(user, env=None):
    """Открыто только суперадминистратору с почтой из настроек сервера. Нет настройки — закрыто для всех."""
    owner = owner_email(env)
    return bool(owner and user and user["is_super"] and (user["email"] or "").strip().lower() == owner)


def from_env(env=None):
    """Сервер iiko по ключам из окружения или None, если они не настроены."""
    env = os.environ if env is None else env
    url = (env.get("IIKO_SERVER_URL") or "").strip().rstrip("/")
    login = (env.get("IIKO_SERVER_LOGIN") or "").strip()
    if not (url and login):
        return None
    personal = [p.strip() for p in (env.get("FINANCE_PERSONAL_ACCOUNTS") or "").split(";") if p.strip()]
    return Server(url, login, env.get("IIKO_SERVER_PASSWORD") or "",
                  tz=(env.get("REPORTS_TZ") or "").strip() or "Europe/Moscow", personal=personal)


class Server:
    """Сервер iiko ресторана: только чтение (ALLOWED)."""

    def __init__(self, url, login, password, tz="Europe/Moscow", personal=(), opener=None):
        self.url = url.rstrip("/") + "/api"
        self.login = login
        self.pass_hash = hashlib.sha1(password.encode()).hexdigest()     # resto API принимает пароль как SHA1
        try:
            self.tz = ZoneInfo(tz)
        except Exception:         # нет базы часовых поясов (Windows без tzdata): московское время
            self.tz = datetime.timezone(datetime.timedelta(hours=3))
        self.personal = list(personal)
        self.opener = opener or urllib.request.urlopen
        self.lock = threading.Lock()      # одна сессия iiko за раз: каждая занимает лицензию

    def call(self, method, path, params, body=None):
        if ALLOWED.get(path) != method:
            raise WriteRefused("Запрос %s %s в iiko не разрешён: финансы только читают." % (method, path))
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
                raise FinanceError("iiko не пустила учётку отчётов (%d): %s." % (e.code, text or "нет ответа"))
            raise FinanceError("iiko ответила ошибкой %d: %s" % (e.code, text or "нет ответа"))
        except (urllib.error.URLError, OSError) as e:
            raise FinanceError("Нет связи с сервером iiko: %s" % getattr(e, "reason", e))

    def json(self, path, params):
        text = self.call("GET", path, params)
        try:
            return json.loads(text)
        except ValueError:
            raise FinanceError("iiko вернула непонятный ответ на %s." % path)

    def session(self, fn):
        """Один вход в iiko на всю работу и выход после неё: лицензия освобождается."""
        with self.lock:
            key = self.call("GET", "/auth", {"login": self.login, "pass": self.pass_hash}).strip()
            try:
                return fn(key)
            finally:
                try:
                    self.call("GET", "/logout", {"key": key})
                except FinanceError:
                    pass      # не вышли — iiko сама закроет сессию по времени


def windows(d_from, d_to):
    """Диапазоны дат запросов: период, история для сравнения и год для подотчёта."""
    length = (d_to - d_from).days + 1
    return {"period": d_from,
            "history": d_from - datetime.timedelta(days=max(length * COMPARE_PERIODS, HISTORY_DAYS)),
            "year": d_to - datetime.timedelta(days=365)}


# раздел: (поля группировки, суммы, фильтр, с какого дня)
QUERIES = {
    "cash_daily": (["DateTime.DateTyped", "Account.Name"], IO, {"Account.Type": inc("CASH")}, "history"),
    "articles_daily": (["DateTime.DateTyped", "Account.Name", "Account.Type"], IO,
                       {"Account.Type": inc("EXPENSES", "OTHER_EXPENSES", "COST_OF_GOODS_SOLD", "INCOME")}, "history"),
    "accruals": (["DateTime.DateTyped"], ["Sum.Outgoing"],
                 {"Account.Type": inc("EMPLOYEES_LIABILITY"), "TransactionType": inc("EMPLOYEE_PAYMENT")}, "history"),
    "flows": (["Account.Name", "Contr-Account.Type", "TransactionType"], IO, {"Account.Type": inc("CASH")}, "period"),
    "receipts": (["DateSecondary.DateTimeTyped", "DateTime.DateTyped", "OrderNum", "TransactionType", "Comment"], IO,
                 {"Account.Type": inc("CASH"), "TransactionType": inc("CASH", "CARD")}, "period"),
    "money_ops": (OPS + ["Contr-Account.Type", "Contr-Account.Name"], IO, {"Account.Type": inc("CASH")}, "period"),
    "article_ops": (OPS, IO, {"Account.Type": inc("EXPENSES", "OTHER_EXPENSES")}, "period"),
    "owner_ops": (OPS, IO, {"Account.Type": inc("EQUITY")}, "period"),
    "advance": (["Counteragent.Id", "Counteragent.Name", "DateTime.DateTyped"], IO,
                {"Account.Type": inc("DEBTS_OF_EMPLOYEES")}, "year"),
    "names": (["Counteragent.Id", "Counteragent.Name"], ["Sum.Incoming"],     # в отчёте об остатках только номера
              {"Account.Type": inc("ACCOUNTS_PAYABLE", "EMPLOYEES_LIABILITY", "DEBTS_OF_EMPLOYEES")}, "year"),
}


def fetch_raw(server, key, d_from, d_to):
    """Всё нужное из iiko одним входом: как есть, без расчётов."""
    since = windows(d_from, d_to)
    end = d_to + datetime.timedelta(days=1)
    raw = {"accounts": server.json("/v2/entities/list", {"key": key, "rootType": "Account"}),
           "balance_start": server.json("/v2/reports/balance/counteragents",
                                        {"key": key, "timestamp": d_from.isoformat() + "T00:00:00"}),
           "balance_end": server.json("/v2/reports/balance/counteragents",
                                      {"key": key, "timestamp": d_to.isoformat() + "T23:59:59"}),
           "shifts": server.json("/v2/cashshifts/list", {"key": key, "openDateFrom": d_from.isoformat(),
                                                         "openDateTo": d_to.isoformat(), "status": "ANY"})}
    for section, (fields, aggs, flt, start) in QUERIES.items():
        filters = {"DateTime.DateTyped": {"filterType": "DateRange", "periodType": "CUSTOM",
                                          "from": since[start].isoformat(), "to": end.isoformat(),
                                          "includeLow": True, "includeHigh": False}}
        filters.update(flt)
        res = server.call("POST", "/v2/reports/olap", {"key": key},
                          {"reportType": "TRANSACTIONS", "buildSummary": "false", "groupByRowFields": fields,
                           "groupByColFields": [], "aggregateFields": aggs, "filters": filters})
        try:
            raw[section] = json.loads(res)["data"]
        except (ValueError, KeyError, TypeError):
            raise FinanceError("iiko вернула непонятный отчёт (%s)." % section)
    return raw


def cash_kind(name):
    n = name.lower()
    if "эквайринг" in n:
        return "acquiring"
    return "bank" if re.search(r"банк|сбер|псб|втб|альфа|безнал|расч[её]тн", n) else "cash"


def balances_of(rows, types):
    """{id счёта: сумма} по счетам нужных типов из отчёта об остатках."""
    out = {}
    for r in rows:
        acc = r.get("account")
        if acc in types:
            out[acc] = out.get(acc, 0.0) + num(r.get("sum"))
    return out


def money_accounts(raw, d_from, d_to, today):
    """Деньги: на начало, приход, расход, на конец, последняя операция. Сверка: начало + приход − расход = конец."""
    names = {a["id"]: label(a.get("name")) for a in raw["accounts"] if a.get("type") == "CASH"}
    start, end = balances_of(raw["balance_start"], names), balances_of(raw["balance_end"], names)
    moves, last, active = {}, {}, {}
    for r in raw["cash_daily"]:
        n, d = label(r.get("Account.Name")), day(r.get("DateTime.DateTyped"))
        i, o = num(r.get("Sum.Incoming")), num(r.get("Sum.Outgoing"))
        if not (i or o):
            continue
        last[n] = max(last.get(n, ""), d)
        active.setdefault(n, set()).add(d)
        if d_from.isoformat() <= d <= d_to.isoformat():
            m = moves.setdefault(n, [0.0, 0.0])
            m[0] += i
            m[1] += o
    out = []
    for acc, n in names.items():
        i, o = moves.get(n, (0.0, 0.0))
        s, e = start.get(acc, 0.0), end.get(acc, 0.0)
        if max(abs(s), abs(e), i, o) < 0.5:
            continue          # счёт-группа или пустой
        recent = 0
        if n in last:
            floor = (datetime.date.fromisoformat(last[n]) - datetime.timedelta(days=30)).isoformat()
            recent = sum(1 for d in active[n] if d >= floor)
        out.append({"name": n, "kind": cash_kind(n), "start": money(s), "in": money(i), "out": money(o), "end": money(e),
                    "last": last.get(n, ""), "recent_days": recent, "diff": money(s + i - o - e)})
    order = {"cash": 0, "bank": 1, "acquiring": 2}
    return sorted(out, key=lambda a: (order[a["kind"]], -a["end"]))


def flows_of(raw):
    """Откуда пришли и куда ушли деньги. Перемещения между своими счетами считаем отдельно."""
    out, internal = {}, 0.0
    for r in raw["flows"]:
        t = r.get("Contr-Account.Type")
        i, o = num(r.get("Sum.Incoming")), num(r.get("Sum.Outgoing"))
        if t == "CASH":
            internal += o
            continue
        f = out.setdefault(FLOW_NAMES.get(t, "Прочее"), [0.0, 0.0])
        f[0] += i
        f[1] += o
    rows = [{"name": n, "in": money(v[0]), "out": money(v[1]), "net": money(v[0] - v[1])} for n, v in out.items()]
    return sorted(rows, key=lambda f: -f["net"]), money(internal)


def block_of(name, kind, personal):
    n = name.lower()
    if kind == "COST_OF_GOODS_SOLD":
        return BLOCK_GOODS
    if name in personal or any(w in n for w in OWNER_WORDS):
        return BLOCK_PERSONAL
    for block, words in BLOCKS:
        if any(w in n for w in words):
            return block
    return BLOCK_OTHER


def op_row(r):
    return {"date": day(r.get("DateTime.DateTyped")), "who": person(r.get("Counteragent.Name"), ""),
            "comment": label(r.get("Comment")), "doc": label(r.get("Document")),
            "type": TYPE_NAMES.get(r.get("TransactionType"), r.get("TransactionType") or ""),
            "sum": money(num(r.get("Sum.Incoming")) - num(r.get("Sum.Outgoing")))}


def articles_of(raw, d_from, d_to, personal):
    """Статьи за период и средние за прошлые такие же периоды, по блокам. Без выручки."""
    length = (d_to - d_from).days + 1
    lo = d_from - datetime.timedelta(days=length * COMPARE_PERIODS)
    cur, was, kinds, revenue, revenue_was = {}, {}, {}, 0.0, 0.0
    for r in raw["articles_daily"]:
        d = day(r.get("DateTime.DateTyped"))
        if not lo.isoformat() <= d <= d_to.isoformat():
            continue
        now = d >= d_from.isoformat()
        name, kind = label(r.get("Account.Name")), r.get("Account.Type")
        net = num(r.get("Sum.Incoming")) - num(r.get("Sum.Outgoing"))
        if kind == "INCOME":
            if now:
                revenue -= net
            else:
                revenue_was -= net
            continue
        kinds[name] = kind
        target = cur if now else was
        target[name] = target.get(name, 0.0) + net
    ops = {}
    for r in raw["article_ops"]:
        ops.setdefault(label(r.get("Account.Name")), []).append(op_row(r))
    blocks = {}
    for name, kind in kinds.items():
        c, b = cur.get(name, 0.0), was.get(name, 0.0) / COMPARE_PERIODS
        if abs(c) < 0.5 and abs(b) < 0.5:
            continue
        rows = sorted(ops.get(name, []), key=lambda o: -abs(o["sum"]))
        art = {"name": name, "sum": money(c), "base": money(b),
               "share": round(c / revenue * 100, 1) if revenue > 0 else 0,
               "delta": round((c - b) / b * 100) if b >= 1 else None,
               "grew": length >= COMPARE_MIN_DAYS and name.lower() not in LUMP_ACCOUNTS
               and c >= b * GROWTH and c - b >= GROWTH_MIN,
               "ops": rows[:OPS_LIMIT], "ops_total": len(rows)}
        blocks.setdefault(block_of(name, kind, personal), []).append(art)
    out = []
    for n, arts in blocks.items():
        total, base = sum(a["sum"] for a in arts), sum(a["base"] for a in arts)
        out.append({"name": n, "sum": money(total), "base": money(base),
                    "share": round(total / revenue * 100, 1) if revenue > 0 else 0,
                    "delta": round((total - base) / base * 100) if base >= 1 else None,
                    "articles": sorted(arts, key=lambda a: -a["sum"])})
    return sorted(out, key=lambda b: -b["sum"]), money(revenue), money(revenue_was / COMPARE_PERIODS)


def moment(r):
    """Точное время проводки; если его нет — начало учётного дня."""
    v = str(r.get("DateSecondary.DateTimeTyped") or r.get("DateTime.DateTyped") or "")[:19]
    return datetime.datetime.fromisoformat(v)


def repayment(pays, times, used, c):
    """Индекс оплаты, которой чек перебили. Повторная оплата всегда идёт новым номером заказа. Точная сумма — в течение
    CANCEL_EXACT_MIN минут, изменённая (добавили блюдо, дали скидку) — в течение CANCEL_NEAR_MIN минут."""
    start = bisect.bisect_right(times, c["t"])

    def first(mins, tol):
        i = start
        while i < len(pays) and pays[i]["t"] <= c["t"] + datetime.timedelta(minutes=mins):
            if i not in used and abs(pays[i]["sum"] - c["sum"]) <= c["sum"] * tol:
                return i
            i += 1
        return None
    exact = first(CANCEL_EXACT_MIN, 0)
    return (exact, "same") if exact is not None else (first(CANCEL_NEAR_MIN, CANCEL_NEAR), "changed")


def cancels_of(raw):
    """Отмены чеков по проводкам. Проверено на настоящих данных: сразу за отменой обычно идёт новая оплата. Если
    похожей нет — деньги могли остаться у кассира; это и есть сигнал. Заодно видно, когда отменяют: через час и позже
    после оплаты (обычно в конце смены) и как меняют вид оплаты."""
    pays, items, paid_at = [], [], {}
    for r in raw["receipts"]:
        i, o = num(r.get("Sum.Incoming")), num(r.get("Sum.Outgoing"))
        if not (i > 0 or o > 0):
            continue
        t, d, order, kind = moment(r), day(r.get("DateTime.DateTyped")), r.get("OrderNum"), r.get("TransactionType")
        if i > 0:
            pays.append({"t": t, "sum": i, "type": kind})
            paid_at.setdefault((d, order, round(i)), []).append(t)
        if o > 0:
            # «Отмена чека заказа № 1 от 05.10.2026 20:00, кассир: Имя_1000041, авторизовал: Имя»
            m = re.search(r"кассир:\s*(.+?)(?:,\s*авторизовал:\s*(.+))?$", label(r.get("Comment")))
            items.append({"t": t, "date": d, "num": order, "type": kind, "sum": money(o), "cashier": person(m.group(1)) if m else "—",
                          "auth": person(m.group(2)) if m and m.group(2) else ""})
    pays.sort(key=lambda p: p["t"])
    times, used, cashiers = [p["t"] for p in pays], set(), {}
    switched = {"CASH": [0, 0.0], "CARD": [0, 0.0]}      # вид отменённой оплаты, сменившийся на другой
    items.sort(key=lambda c: c["t"])
    for c in items:
        before = [t for t in paid_at.get((c["date"], c["num"], round(c["sum"])), []) if t <= c["t"]]
        c["gap"] = round((c["t"] - max(before)).total_seconds() / 60) if before else None
        i, c["status"] = repayment(pays, times, used, c)
        if i is None:
            c["status"] = "none"
        else:
            used.add(i)
            if pays[i]["type"] != c["type"] and c["type"] in switched:
                switched[c["type"]][0] += 1
                switched[c["type"]][1] += c["sum"]
        c["time"] = c["t"].strftime("%d.%m %H:%M")     # с датой: чек вчерашней смены могут отменить следующим утром
        del c["t"]
        p = cashiers.setdefault(c["cashier"], {"name": c["cashier"], "count": 0, "sum": 0.0, "unpaid": 0.0, "late": 0, "self": 0})
        p["count"] += 1
        p["sum"] += c["sum"]
        if c["auth"] == c["cashier"]:
            p["self"] += 1
        if c["status"] == "none":
            p["unpaid"] += c["sum"]
        if c["gap"] is not None and c["gap"] >= CANCEL_LATE_MIN:
            p["late"] += 1
    unpaid = [c for c in items if c["status"] == "none"]
    late = [c for c in items if c["gap"] is not None and c["gap"] >= CANCEL_LATE_MIN]
    changed = [c for c in items if c["status"] == "changed"]
    return {"count": len(items), "sum": money(sum(c["sum"] for c in items)),
            "self_count": sum(p["self"] for p in cashiers.values()),
            "unpaid_count": len(unpaid), "unpaid_sum": money(sum(c["sum"] for c in unpaid)),
            "unpaid_cash": money(sum(c["sum"] for c in unpaid if c["type"] == "CASH")),
            "unpaid_items": sorted(unpaid, key=lambda c: -c["sum"]),
            "changed_count": len(changed), "changed_sum": money(sum(c["sum"] for c in changed)),
            "late_count": len(late), "late_sum": money(sum(c["sum"] for c in late)),
            "late_items": sorted(late, key=lambda c: -c["sum"]),
            "cash_to_card": {"count": switched["CASH"][0], "sum": money(switched["CASH"][1])},
            "card_to_cash": {"count": switched["CARD"][0], "sum": money(switched["CARD"][1])},
            "by_cashier": sorted(({**p, "sum": money(p["sum"]), "unpaid": money(p["unpaid"])}
                                  for p in cashiers.values()), key=lambda p: (-p["unpaid"], -p["sum"]))}


def shifts_of(raw, d_from, d_to, today):
    """Смены: настоящее расхождение (см. начало файла), не принятые, наличные и карты по кассам."""
    rows = [s for s in raw["shifts"] if d_from.isoformat() <= day(s.get("openDate")) <= d_to.isoformat()]
    diffs, stuck, regs, closed = [], [], {}, 0
    for s in rows:
        reg = regs.setdefault(s.get("cashRegNumber"), {"name": s.get("cashRegNumber"), "shifts": 0, "cash": 0.0, "card": 0.0})
        reg["shifts"] += 1
        reg["cash"] += num(s.get("salesCash"))
        reg["card"] += num(s.get("salesCard"))
        status = s.get("sessionStatus")
        opened = day(s.get("openDate"))
        if status != "ACCEPTED" and (today - datetime.date.fromisoformat(opened)).days >= 2:
            stuck.append({"date": opened, "reg": s.get("cashRegNumber"), "num": s.get("sessionNumber"), "status": status})
        if status == "OPEN":
            continue
        closed += 1
        res = (num(s.get("sessionStartCash")) + num(s.get("salesCash")) + num(s.get("payIn")) - num(s.get("payOut"))
               + num(s.get("payIncome")) - num(s.get("cashRemain")))
        if abs(res) >= 1:
            diffs.append({"date": opened, "reg": s.get("cashRegNumber"), "num": s.get("sessionNumber"), "sum": money(res)})
    registers = []
    for r in sorted(regs.values(), key=lambda x: str(x["name"])):
        all_sales = r["cash"] + r["card"]
        registers.append({**r, "cash": money(r["cash"]), "card": money(r["card"]),
                          "cash_share": round(r["cash"] / all_sales * 100, 1) if all_sales else 0})
    return {"count": len(rows), "closed": closed, "diffs": sorted(diffs, key=lambda x: -abs(x["sum"])),
            "stuck": stuck, "registers": registers, "writeoff": money(sum(num(s.get("sumWriteoffOrders")) for s in rows))}


def advance_of(raw, d_from, d_to, today):
    """Подотчёт: кто сколько держит сейчас, сколько выдано и возвращено за период, когда было движение."""
    accounts = {a["id"]: label(a.get("name")) for a in raw["accounts"] if a.get("type") == "DEBTS_OF_EMPLOYEES"}
    info = {}
    for r in raw["advance"]:
        cid = str(r.get("Counteragent.Id") or "")
        i, o, d = num(r.get("Sum.Incoming")), num(r.get("Sum.Outgoing")), day(r.get("DateTime.DateTyped"))
        p = info.setdefault(cid, {"name": person(r.get("Counteragent.Name")), "last": "", "issued": 0.0, "returned": 0.0})
        if i or o:
            p["last"] = max(p["last"], d)
        if d_from.isoformat() <= d <= d_to.isoformat():
            p["issued"] += i
            p["returned"] += o
    held = {}
    for r in raw["balance_end"]:
        if r.get("account") in accounts:
            k = (r.get("account"), str(r.get("counteragent") or ""))
            held[k] = held.get(k, 0.0) + num(r.get("sum"))
    out = []
    for (acc, cid), s in held.items():
        if abs(s) < 1:
            continue
        p = info.get(cid, {"name": "Без имени", "last": "", "issued": 0.0, "returned": 0.0})
        idle = (today - datetime.date.fromisoformat(p["last"])).days if p["last"] else None
        out.append({"account": accounts[acc], "name": p["name"], "sum": money(s), "last": p["last"], "idle": idle,
                    "issued": money(p["issued"]), "returned": money(p["returned"])})
    return sorted(out, key=lambda a: -a["sum"])


def lumps_of(raw):
    """Месячные начисления окладов: [(дата, сумма)] по порядку."""
    return sorted((day(r.get("DateTime.DateTyped")), num(r.get("Sum.Outgoing"))) for r in raw["accruals"]
                  if num(r.get("Sum.Outgoing")) >= SALARY_LUMP)


def unaccrued(lumps, lo, hi):
    """Оценка окладов за дни периода lo..hi, которые iiko ещё не начислила: дни после последнего начисления
    × среднее начисление за день. Месяц с начислением в последний день даёт ноль."""
    past = [(d, v) for d, v in lumps if d <= hi.isoformat()]
    if not past:
        return 0.0
    recent = [v for _, v in past[-3:]]
    start = max(datetime.date.fromisoformat(past[-1][0]) + datetime.timedelta(days=1), lo)
    return money(max((hi - start).days + 1, 0) * sum(recent) / len(recent) / MONTH_DAYS)


def months_of(raw, lumps, d_from, d_to):
    """Сколько заработали: месяц периода и до трёх прошлых. Заработали = выручка − расходы − оценка окладов."""
    hist = windows(d_from, d_to)["history"]
    out, first = [], d_to.replace(day=1)
    for _ in range(MONTHS_SHOWN):
        last = (first + datetime.timedelta(days=32)).replace(day=1) - datetime.timedelta(days=1)
        if first < hist:
            break                     # этот месяц в истории неполный: не показываем неверную цифру
        hi = min(last, d_to)
        revenue, expenses = 0.0, 0.0
        for r in raw["articles_daily"]:
            if first.isoformat() <= day(r.get("DateTime.DateTyped")) <= hi.isoformat():
                net = num(r.get("Sum.Incoming")) - num(r.get("Sum.Outgoing"))
                if r.get("Account.Type") == "INCOME":
                    revenue -= net
                else:
                    expenses += net
        salary = unaccrued(lumps, first, hi)
        out.append({"month": first.isoformat()[:7], "revenue": money(revenue), "expenses": money(expenses), "salary": salary,
                    "earned": money(revenue - expenses - salary), "open": hi < last})
        first = (first - datetime.timedelta(days=1)).replace(day=1)
    return out


def balance_groups(rows, accounts, names):
    """Долги из отчёта об остатках. В iiko минус — это мы должны, плюс — должны нам (проверено на настоящих данных).
    Поставщика считаем одной суммой: его аванс и долг перед ним гасят друг друга."""
    kinds = {a["id"]: (a.get("type"), label(a.get("name")).lower()) for a in accounts}
    suppliers, held, staff, lines = {}, {}, 0.0, {"guests": 0.0, "loans": 0.0, "other": 0.0}
    for r in rows:
        kind, name = kinds.get(r.get("account"), (None, ""))
        s, cid = num(r.get("sum")), str(r.get("counteragent") or "")
        if kind == "ACCOUNTS_PAYABLE":
            suppliers[cid] = suppliers.get(cid, 0.0) + s
        elif kind == "DEBTS_OF_EMPLOYEES":
            held[cid] = held.get(cid, 0.0) + s
        elif kind == "EMPLOYEES_LIABILITY":
            staff += s
        elif kind == "CLIENTS_LIABILITY" or "предоплат" in name:
            lines["guests"] += s
        elif kind == "LONG_TERM_LIABILITY":
            lines["loans"] += s
        elif kind == "OTHER_CURRENT_LIABILITY" and "нераспределенн" not in name:      # выручка в пути, а не долг
            lines["other"] += s

    def named(values, sign):
        rows_ = [{"name": names.get(k, "Без имени"), "sum": money(v * sign)} for k, v in values.items() if v * sign >= 1]
        return sorted(rows_, key=lambda x: -x["sum"])
    owed, advances = named(suppliers, -1), named(suppliers, 1)
    staff += sum(v for v in held.values() if v < 0)       # сотрудник потратил больше, чем взял под отчёт: должны мы
    return {"suppliers": money(sum(x["sum"] for x in owed)), "supplier_items": owed,
            "advances": money(sum(x["sum"] for x in advances)), "advance_items": advances,
            "held": money(sum(v for v in held.values() if v > 0)),
            "staff": money(max(-staff, 0.0)), "staff_over": money(max(staff, 0.0)),
            "guests": money(max(-lines["guests"], 0.0)), "loans": money(max(-lines["loans"], 0.0)), "other": money(max(-lines["other"], 0.0))}


def position_of(raw, cash_total, lumps, d_to):
    """Есть денег, нам должны, мы должны и что останется, если все рассчитаются."""
    names = {str(r.get("Counteragent.Id")): person(r.get("Counteragent.Name")) for r in raw["names"]}
    end = balance_groups(raw["balance_end"], raw["accounts"], names)
    start = balance_groups(raw["balance_start"], raw["accounts"], names)
    earliest = datetime.date.fromisoformat(lumps[-1][0]) + datetime.timedelta(days=1) if lumps else d_to
    pending = unaccrued(lumps, earliest, d_to) if lumps and earliest <= d_to else 0.0

    def line(name, key, items=None, estimate=False, value=None):
        return {"name": name, "sum": end[key] if value is None else value, "start": None if value is not None else start[key],
                "items": (items or [])[:LIST_LIMIT], "items_total": len(items or []), "estimate": estimate}
    to_us = [line("Авансы поставщикам", "advances", end["advance_items"]), line("Под отчётом у сотрудников", "held"),
             line("Сотрудники получили больше начисленного", "staff_over")]
    we_owe = [line("Поставщикам и за услуги", "suppliers", end["supplier_items"]), line("Сотрудникам: начислено, но не выдано", "staff"),
              line("Оклады, которые iiko ещё не начислила (примерно)", "staff", estimate=True, value=pending),
              line("Гостям: депозиты и предоплаты", "guests"), line("Кредиты", "loans"), line("Налоги и прочие обязательства", "other")]
    to_us = [x for x in to_us if abs(x["sum"]) >= 1 or abs(x["start"] or 0) >= 1]
    we_owe = [x for x in we_owe if abs(x["sum"]) >= 1 or abs(x["start"] or 0) >= 1]
    to_us_total, owe_total = sum(x["sum"] for x in to_us), sum(x["sum"] for x in we_owe)
    return {"money": money(cash_total), "to_us": to_us, "to_us_total": money(to_us_total), "we_owe": we_owe, "we_owe_total": money(owe_total),
            "pending_salary": pending, "net": money(cash_total + to_us_total - owe_total)}


def salary_gap(raw, d_to, today):
    """Начислен ли оклад за последний закончившийся месяц. Без него расходы занижены примерно на estimate."""
    lumps = lumps_of(raw)
    if not lumps:
        return None
    next_day = d_to + datetime.timedelta(days=1)
    month_end = d_to if next_day.day == 1 else d_to.replace(day=1) - datetime.timedelta(days=1)
    if month_end >= today or lumps[-1][0] >= month_end.isoformat():
        return None
    recent = [v for _, v in lumps[-3:]]
    return {"month_end": month_end.isoformat(), "last": lumps[-1][0], "estimate": money(sum(recent) / len(recent))}


def money_rows(raw):
    """Деньги, ушедшие наружу: без перемещений между счетами, выручки и выемок из кассы."""
    out = []
    for r in raw["money_ops"]:
        s = num(r.get("Sum.Outgoing"))
        if s <= 0 or r.get("Contr-Account.Type") in NOT_SPENDING or r.get("TransactionType") == "PAY_COLLECTION":
            continue
        out.append({"date": day(r.get("DateTime.DateTyped")), "from": label(r.get("Account.Name")),
                    "to": person(r.get("Counteragent.Name"), "") or label(r.get("Contr-Account.Name")),
                    "has_who": bool(label(r.get("Counteragent.Name"))), "article": label(r.get("Contr-Account.Name")),
                    "comment": label(r.get("Comment")), "doc": label(r.get("Document")),
                    "kind": r.get("TransactionType"), "type": TYPE_NAMES.get(r.get("TransactionType"), r.get("TransactionType") or ""),
                    "sum": money(s)})
    return out


def duplicates_of(rows):
    """Один получатель, одна сумма, разные документы, не дальше DUPLICATE_GAP дней: возможный двойной платёж."""
    groups, out = {}, []
    for r in rows:
        if r["kind"] in DUPLICATE_TYPES and r["sum"] >= DUPLICATE_MIN:
            groups.setdefault((r["to"], round(r["sum"])), []).append(r)
    for g in groups.values():
        if len(g) >= DUPLICATE_REGULAR:
            continue          # одна и та же сумма снова и снова — регулярный платёж (развоз, проценты), а не двойной
        g.sort(key=lambda r: r["date"])
        for a, b in zip(g, g[1:]):
            gap = (datetime.date.fromisoformat(b["date"]) - datetime.date.fromisoformat(a["date"])).days
            if gap <= DUPLICATE_GAP and not (a["doc"] and a["doc"] == b["doc"]):
                out.append({"to": a["to"], "sum": a["sum"], "first": a["date"], "second": b["date"],
                            "comment": b["comment"] or a["comment"]})
    return sorted(out, key=lambda d: -d["sum"])


def signal(level, title, text, total=None, cols=None, rows=None):
    return {"level": level, "title": title, "text": text, "sum": total, "cols": cols or [], "rows": (rows or [])[:LIST_LIMIT],
            "rows_total": len(rows or [])}


def signals_of(rep, raw, rows, d_from, d_to, today):
    """Что стоит проверить. Это повод посмотреть, а не доказательство: у каждого сигнала бывает честное объяснение."""
    out = []
    length = rep["period"]["days"]
    c = rep["cancels"]
    if c["unpaid_count"]:
        out.append(signal("bad" if c["unpaid_cash"] else "warn", "Отмены чеков без новой оплаты",
                          "Чек отменили, а похожей оплаты сразу после этого нет. Наличными из них: %s ₽. Бывает честный "
                          "возврат гостю; но так же выглядит случай, когда гость заплатил, а деньги остались у кассира. "
                          "Сверьте с камерами по времени." % f"{c['unpaid_cash']:,.0f}".replace(",", " "), c["unpaid_sum"],
                          [["Дата", "date"], ["Время", "text"], ["Заказ", "text"], ["Оплата", "text"], ["Кассир", "text"], ["Сумма", "rub"]],
                          [[x["date"], x["time"], x["num"], TYPE_NAMES.get(x["type"], x["type"]), x["cashier"], x["sum"]] for x in c["unpaid_items"]]))
    if c["self_count"]:
        out.append(signal("warn", "Кассир сам подтверждает свои отмены", "%d из %d отмен подтвердил тот же человек, который их "
                          "сделал. Проверки вторым человеком нет: стоит поручить подтверждение отмен другому сотруднику."
                          % (c["self_count"], c["count"])))
    if c["late_count"]:
        out.append(signal("warn", "Чеки отменяют спустя час и позже", "Оплата прошла, а чек отменили намного позже, обычно в конце "
                          "смены. Часто так исправляют ошибочный вид оплаты перед сверкой с терминалом; но так же выглядит и "
                          "перебивка наличных. Минуты — от оплаты до отмены.", c["late_sum"],
                          [["Дата", "date"], ["Время отмены", "text"], ["Заказ", "text"], ["Кассир", "text"], ["Минут", "text"], ["Сумма", "rub"]],
                          [[x["date"], x["time"], x["num"], x["cashier"], x["gap"], x["sum"]] for x in c["late_items"]]))
    if c["cash_to_card"]["count"]:
        out.append(signal("warn", "Наличные перебиты на карту", "Чек сначала оплатили наличными, а потом картой (%d раз). Если гость "
                          "и правда платил наличными, этих денег на терминале не будет, и остаток на эквайринге будет копиться: "
                          "сверьте карты по кассе с поступлениями от банка. Обратно, с карты на наличные: %d раз."
                          % (c["cash_to_card"]["count"], c["card_to_cash"]["count"]), c["cash_to_card"]["sum"]))
    s = rep["shifts"]
    if s["diffs"]:
        out.append(signal("bad", "Расхождения по кассовым сменам",
                          "Наличных по кассе и сданных денег не сходится: минус — не хватает, плюс — лишние.",
                          money(sum(x["sum"] for x in s["diffs"])), [["Дата", "date"], ["Касса", "text"], ["Смена", "text"], ["Разница", "rub"]],
                          [[x["date"], x["reg"], x["num"], x["sum"]] for x in s["diffs"]]))
    if s["stuck"]:
        out.append(signal("warn", "Смены не приняты", "Смена открыта или не принята дольше двух дней: деньги этой смены "
                          "ещё не дошли до учёта.", None, [["Дата", "date"], ["Касса", "text"], ["Смена", "text"], ["Статус", "text"]],
                          [[x["date"], x["reg"], x["num"], x["status"]] for x in s["stuck"]]))
    gap = rep["salary"]
    if gap:
        out.append(signal("warn", "Оклады за прошлый месяц ещё не начислены",
                          "Последнее начисление — %s, за месяц до %s его нет. Расходы и результат занижены примерно на "
                          "эту сумму. Выплаты при этом идут: это учёт, а не экономия." % (gap["last"], gap["month_end"]),
                          gap["estimate"]))
    neg = [a for a in rep["accounts"] if a["end"] <= -1 and a["start"] <= -1]
    if neg:
        out.append(signal("warn", "Минус на счёте", "В кассе или на счёте не может быть меньше нуля: какой-то приход не "
                          "записан или расход записан лишний.", money(sum(a["end"] for a in neg)),
                          [["Счёт", "text"], ["Остаток", "rub"]], [[a["name"], a["end"]] for a in neg]))
    bank_days = [a["last"] for a in rep["accounts"] if a["kind"] == "bank" and a["last"]]
    cards = {}
    for r in raw["flows"]:
        if r.get("TransactionType") == "CARD":
            n = label(r.get("Account.Name"))
            cards[n] = cards.get(n, 0.0) + num(r.get("Sum.Incoming")) - num(r.get("Sum.Outgoing"))
    for a in rep["accounts"]:
        per_day = cards.get(a["name"], 0.0) / length
        if a["kind"] == "acquiring" and per_day > 0 and a["end"] / per_day >= ACQUIRING_DAYS:
            out.append(signal("warn", "Деньги с карт не дошли до счёта",
                              "На эквайринге остаток за %d дн. продаж по картам. Обычно банк переводит за 1–2 дня. Либо не "
                              "загружена выписка (последняя операция по счёту %s), либо деньги не пришли." %
                              (round(a["end"] / per_day), max(bank_days) if bank_days else "неизвестна"), a["end"]))
    stale = [a for a in rep["accounts"] if a["kind"] == "bank" and a["last"] and a["recent_days"] >= BANK_ACTIVE_DAYS
             and (today - datetime.date.fromisoformat(a["last"])).days > BANK_STALE_DAYS]
    if stale:
        out.append(signal("warn", "Выписка банка давно не загружалась", "По этим счетам обычно есть операции почти каждый "
                          "день, а теперь их нет. Остаток здесь может отличаться от настоящего.", None,
                          [["Счёт", "text"], ["Последняя операция", "date"], ["Остаток", "rub"]], [[a["name"], a["last"], a["end"]] for a in stale]))
    idle = [a for a in rep["advance"] if a["sum"] >= 1 and (a["idle"] is None or a["idle"] >= ADVANCE_STALE_DAYS)]
    if idle:
        out.append(signal("warn", "Подотчётные деньги без отчёта", "Деньги выданы, а отчёта или возврата нет от %d дней."
                          % ADVANCE_STALE_DAYS, money(sum(a["sum"] for a in idle)),
                          [["Кто", "text"], ["Держит", "rub"], ["Последнее движение", "date"]], [[a["name"], a["sum"], a["last"]] for a in idle]))
    grew = [a for b in rep["blocks"] for a in b["articles"] if a["grew"]]
    if grew:
        out.append(signal("warn", "Статьи выросли", "Расход заметно выше среднего за %d прошлых таких же периода. Посмотрите "
                          "операции статьи ниже: за что и кому." % COMPARE_PERIODS, money(sum(a["sum"] - a["base"] for a in grew)),
                          [["Статья", "text"], ["Сейчас", "rub"], ["В среднем было", "rub"], ["Рост", "rub"]],
                          [[a["name"], a["sum"], a["base"], money(a["sum"] - a["base"])] for a in sorted(grew, key=lambda x: x["base"] - x["sum"])]))
    inv = max((day(r.get("DateTime.DateTyped")) for r in raw["articles_daily"]
               if "инвентаризац" in label(r.get("Account.Name")).lower() and day(r.get("DateTime.DateTyped")) <= d_to.isoformat()
               and abs(num(r.get("Sum.Incoming")) - num(r.get("Sum.Outgoing"))) >= 1), default="")
    if not inv or (d_to - datetime.date.fromisoformat(inv)).days > INVENTORY_DAYS:
        out.append(signal("warn", "Давно не было инвентаризации",
                          ("Последняя запись о недостаче или излишках — %s." % inv if inv else "За последние месяцы нет записей о недостаче или излишках.")
                          + " Пока её нет, пропажа продуктов не видна ни в каких расходах."))
    dups = duplicates_of(rows)
    if dups:
        out.append(signal("warn", "Возможные двойные платежи", "Один получатель, одна сумма, разные документы и рядом по датам. "
                          "Бывает честно (одинаковые счета), но проверить просто.", money(sum(d["sum"] for d in dups)),
                          [["Кому", "text"], ["Сумма", "rub"], ["Первый", "date"], ["Второй", "date"], ["Комментарий", "text"]],
                          [[d["to"], d["sum"], d["first"], d["second"], d["comment"]] for d in dups]))
    blind = [r for r in rows if not r["has_who"] and not r["comment"]]
    if blind:
        out.append(signal("warn", "Деньги ушли без получателя и комментария", "По записи не понять, кому и за что заплатили.",
                          money(sum(r["sum"] for r in blind)), [["Дата", "date"], ["Со счёта", "text"], ["Статья", "text"], ["Сумма", "rub"]],
                          [[r["date"], r["from"], r["article"], r["sum"]] for r in sorted(blind, key=lambda r: -r["sum"])]))
    manual = [r for r in rows if r["kind"] == "CUSTOM"]
    if manual:
        big = [r for r in manual if r["sum"] >= MANUAL_MIN]
        out.append(signal("info", "Ручные проводки", "Эти расходы внесены вручную, а не по документу или выписке. В списке — от "
                          f"{MANUAL_MIN:,} ₽.".replace(",", " "), money(sum(r["sum"] for r in manual)),
                          [["Дата", "date"], ["Со счёта", "text"], ["Статья", "text"], ["Кому", "text"], ["Комментарий", "text"], ["Сумма", "rub"]],
                          [[r["date"], r["from"], r["article"], r["to"] if r["has_who"] else "", r["comment"], r["sum"]]
                           for r in sorted(big, key=lambda r: -r["sum"])]))
    if s["closed"] and not s["diffs"]:
        out.append(signal("info", "Все смены сошлись до рубля", "Во всех закрытых сменах (%d) сдано ровно столько, сколько "
                          "рассчитала касса. Значит, настоящий пересчёт денег в iiko не записан: если пересчитанная сумма не "
                          "вносится, недостачу эти цифры не покажут." % s["closed"]))
    order = {"bad": 0, "warn": 1, "info": 2}
    return sorted(out, key=lambda x: order[x["level"]])


WEEKDAYS = ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")


def rub(v):
    return f"{round(v):,} ₽".replace(",", " ")


def pct(part, whole):
    return round(part / whole * 100, 1) if whole > 0 else 0.0


def daily_revenue(raw):
    """{день: выручка за вычетом скидок} и {день: скидки} по статьям доходов."""
    rev, disc = {}, {}
    for r in raw["articles_daily"]:
        if r.get("Account.Type") != "INCOME":
            continue
        d = day(r.get("DateTime.DateTyped"))
        net = num(r.get("Sum.Incoming")) - num(r.get("Sum.Outgoing"))
        rev[d] = rev.get(d, 0.0) - net
        if "скидк" in label(r.get("Account.Name")).lower():
            disc[d] = disc.get(d, 0.0) + net
    return rev, disc


def orders_daily(raw):
    """{день: [чеков, оплачено]} по оплатам наличными и картой. Отменённый чек даёт ноль и не считается:
    перебитый чек iiko пишет новым номером, он и посчитается."""
    per = {}
    for r in raw["receipts"]:
        k = (day(r.get("DateTime.DateTyped")), r.get("OrderNum"))
        per[k] = per.get(k, 0.0) + num(r.get("Sum.Incoming")) - num(r.get("Sum.Outgoing"))
    out = {}
    for (d, _), s in per.items():
        if s >= 1:
            o = out.setdefault(d, [0, 0.0])
            o[0] += 1
            o[1] += s
    return out


def weekday_profile(rev, d_to):
    """Средняя выручка по дням недели за WEEKDAY_WEEKS недель до d_to: [(день недели, средняя)]."""
    sums = [[0.0, 0] for _ in range(7)]
    for i in range(WEEKDAY_WEEKS * 7):
        d = d_to - datetime.timedelta(days=i)
        sums[d.weekday()][0] += rev.get(d.isoformat(), 0.0)
        sums[d.weekday()][1] += 1
    return [s / n if n else 0.0 for s, n in sums]


def summary_of(rep, raw, d_from, d_to, today):
    """Коротко: как прошёл период, на что обратить внимание и что можно сделать лучше. Только правила по цифрам iiko,
    никакой модели: финансовые цифры не уходят наружу."""
    length = rep["period"]["days"]
    rev, base = rep["revenue"], rep["revenue_base"]
    blocks = {b["name"]: b for b in rep["blocks"]}
    by_day, disc_by_day = daily_revenue(raw)
    in_period = lambda d: d_from.isoformat() <= d <= d_to.isoformat()      # noqa: E731
    discounts = sum(v for d, v in disc_by_day.items() if in_period(d))
    orders = {d: v for d, v in orders_daily(raw).items() if in_period(d)}
    checks, paid = sum(v[0] for v in orders.values()), sum(v[1] for v in orders.values())
    full = rep["compare"]          # от 28 дней: аренда, налоги и оклады уже попали в период
    goods = blocks.get(BLOCK_GOODS, {}).get("sum", 0.0)
    staff = blocks.get("Зарплата и персонал", {}).get("sum", 0.0) + rep["earned"]["salary"]
    place = blocks.get("Помещение", {}).get("sum", 0.0)
    earned = rep["earned"]["value"]
    k = {"revenue": rev, "revenue_base": base, "revenue_delta": round((rev - base) / base * 100) if base >= 1 else None,
         "food": pct(goods, rev), "staff": pct(staff, rev) if full else None, "place": pct(place, rev) if full else None,
         "margin": pct(earned, rev) if full and rev > 0 else None, "earned": earned if full else None,
         "discounts": pct(discounts, rev + discounts), "checks": checks, "avg_check": money(paid / checks) if checks else 0}
    t = {n: str(v).replace(".", ",").removesuffix(",0") for n, v in k.items() if isinstance(v, float)}     # для текста: 25,6 и 41
    lines, advice = [], []

    def line(level, text):
        lines.append({"level": level, "text": text})
    d = k["revenue_delta"]
    if d is None:
        line("info", "Выручка %s. Сравнить не с чем: раньше данных нет." % rub(rev))
    else:
        line("good" if d >= 3 else "bad" if d <= -REVENUE_DROP else "info",
             "Выручка %s: %s (в среднем %s за такой же срок раньше)." %
             (rub(rev), "на %d%% выше обычного" % d if d >= 3 else "на %d%% ниже обычного" % -d if d <= -3 else "на уровне обычного", rub(base)))
    if full:
        past = [m["earned"] for m in rep["months"][1:] if not m["open"]]
        was = " В среднем за прошлые месяцы: %s." % rub(sum(past) / len(past)) if past else ""
        line("bad" if earned < 0 else "warn" if k["margin"] < MARGIN_LOW else "good",
             "Заработали %s%s, это %s%% выручки.%s" % ("≈ " if rep["earned"]["salary"] else "", rub(earned), t["margin"], was))
    else:
        line("info", "Сколько заработали, за %d дн. не считаю: аренда, налоги и оклады приходят раз в месяц и исказят цифру." % length)
    line("good" if k["food"] <= FOOD_OK else "warn" if k["food"] <= FOOD_HIGH else "bad",
         "Продукты: %s%% выручки (хорошо — до %d%%)." % (t["food"], FOOD_OK))
    if full:
        line("good" if k["staff"] <= STAFF_OK else "warn" if k["staff"] <= STAFF_HIGH else "bad",
             "Зарплата и персонал: %s%% выручки (хорошо — до %d%%)." % (t["staff"], STAFF_OK))
        line("warn" if k["place"] > PLACE_HIGH else "good", "Помещение (аренда, коммунальные): %s%% выручки." % t["place"])
    if discounts >= 1:
        line("warn" if k["discounts"] > DISCOUNT_HIGH else "info", "Скидки: %s, %s%% от выручки до скидок." % (rub(discounts), t["discounts"]))
    if checks:
        line("info", "Чеков: %d, в среднем %s в день; средний чек %s (наличные и карты)." % (checks, str(round(checks / length, 1)).replace(".", ",").removesuffix(",0"), rub(k["avg_check"])))

    if d is not None and d <= -REVENUE_DROP:
        advice.append("Выручка ниже обычного на %d%%. Посмотрите по дням, когда именно просела: если в одни и те же дни недели, "
                      "нужен повод прийти именно в эти дни (бизнес-ланч, мероприятие, предложение для компаний)." % -d)
    if k["food"] > FOOD_HIGH:
        advice.append("Продукты съедают %s%% выручки, а хорошо — %d–%d%%. Попросите шефа сверить техкарты и выход блюд, проверьте "
                      "рост цен у поставщиков (в «Накладной по фото» он виден красным) и поднимите цены на блюда с самой "
                      "низкой наценкой." % (t["food"], FOOD_OK - 4, FOOD_OK))
    elif k["food"] > FOOD_OK:
        advice.append("Продукты %s%% выручки: чуть выше хорошего (%d%%). Обычно хватает пересмотреть цены 5–10 самых "
                      "продаваемых блюд и проверить порции." % (t["food"], FOOD_OK))
    if full and k["staff"] > STAFF_HIGH:
        advice.append("Зарплата и персонал — %s%% выручки, хорошо — до %d%%. Сравните график смен с выручкой по дням недели: "
                      "в слабые дни можно ставить меньше людей." % (t["staff"], STAFF_OK))
    if full and k["place"] > PLACE_HIGH:
        advice.append("Помещение — %s%% выручки, обычно до %d%%. Это решается ростом выручки или пересмотром договора аренды."
                      % (t["place"], PLACE_HIGH))
    if k["discounts"] > DISCOUNT_HIGH:
        advice.append("Скидки — %s%% выручки. Посмотрите, кто и кому их даёт: обычно хватает 2–3%%." % t["discounts"])
    if full and rev > 0 and earned < 0:
        advice.append("Период в минусе на %s. Начните с самых крупных статей ниже, в «Расходах по статьям»." % rub(-earned))
    elif full and k["margin"] is not None and k["margin"] < MARGIN_LOW:
        advice.append("Остаётся только %s%% выручки (хорошо — от %d%%). Первое, куда смотреть: продукты и зарплата, "
                      "это две самые большие статьи." % (t["margin"], MARGIN_LOW))
    profile = weekday_profile(by_day, min(d_to, today - datetime.timedelta(days=1)))     # сегодня ещё не закончился
    open_days = [v for v in profile if v > 0]
    if len(open_days) >= 5:
        avg = sum(open_days) / len(open_days)
        weak = min(range(7), key=lambda i: profile[i] if profile[i] > 0 else float("inf"))
        if profile[weak] < avg * WEAK_DAY:
            advice.append("Самый слабый день — %s: в среднем %s против %s в обычный день (за %d недель). Поводом прийти в этот "
                          "день станет акция или бизнес-ланч; а если и он не поможет, ставьте в смену меньше людей."
                          % (WEEKDAYS[weak], rub(profile[weak]), rub(avg), WEEKDAY_WEEKS))
    days = []
    if length <= DAYS_SHOWN:
        cur = d_from
        while cur <= d_to:
            iso = cur.isoformat()
            usual = [by_day.get((cur - datetime.timedelta(days=7 * w)).isoformat(), 0.0) for w in range(1, 5)]
            usual = sum(usual) / len(usual)
            o = orders.get(iso, [0, 0.0])
            v = by_day.get(iso, 0.0)
            days.append({"date": iso, "weekday": WEEKDAYS[cur.weekday()], "revenue": money(v), "usual": money(usual),
                         "delta": round((v - usual) / usual * 100) if usual >= 1 else None,
                         "checks": o[0], "avg_check": money(o[1] / o[0]) if o[0] else 0})
            cur += datetime.timedelta(days=1)
    attention = [{"level": s["level"], "title": s["title"], "sum": s["sum"]} for s in rep["signals"] if s["level"] != "info"][:ATTENTION_SHOWN]
    return {"kpi": k, "lines": lines, "advice": advice, "attention": attention, "days": days}


def build(raw, d_from, d_to, today, personal=()):
    """Отчёт из данных iiko. Ничего не запрашивает и не сохраняет."""
    accounts = money_accounts(raw, d_from, d_to, today)
    flows, internal = flows_of(raw)
    blocks, revenue, revenue_base = articles_of(raw, d_from, d_to, set(personal))
    rows = money_rows(raw)
    expenses = money(sum(b["sum"] for b in blocks))
    change = sum(a["end"] - a["start"] for a in accounts)
    length = (d_to - d_from).days + 1
    owners = sorted((op_row(r) for r in raw["owner_ops"]), key=lambda o: o["date"])
    lumps = lumps_of(raw)
    salary_now = unaccrued(lumps, d_from, d_to)
    rep = {
        "position": position_of(raw, sum(a["end"] for a in accounts), lumps, d_to),
        "earned": {"value": money(revenue - expenses - salary_now), "book": money(revenue - expenses), "salary": salary_now,
                   "month_open": d_to == today},
        "months": months_of(raw, lumps, d_from, d_to),
        "period": {"from": d_from.isoformat(), "to": d_to.isoformat(), "days": length},
        "today": today.isoformat(),
        "money": {"total": money(sum(a["end"] for a in accounts)),
                  "cash": money(sum(a["end"] for a in accounts if a["kind"] == "cash")),
                  "bank": money(sum(a["end"] for a in accounts if a["kind"] != "cash")),
                  "change": money(change)},
        "accounts": accounts,
        "reconciled": all(abs(a["diff"]) < 1 for a in accounts) and abs(sum(f["net"] for f in flows) - change) < 1,
        "flows": flows, "internal": internal,
        "revenue": revenue, "revenue_base": revenue_base,
        "expenses": expenses, "result": money(revenue - expenses),
        "expenses_base": money(sum(b["base"] for b in blocks)),
        "blocks": blocks,
        "compare": length >= COMPARE_MIN_DAYS,
        "salary": salary_gap(raw, d_to, today),
        "cancels": cancels_of(raw),
        "shifts": shifts_of(raw, d_from, d_to, today),
        "advance": advance_of(raw, d_from, d_to, today),
        "owners": {"sum": money(sum(o["sum"] for o in owners)), "ops": owners[:OPS_LIMIT]},
        "top_payments": sorted(rows, key=lambda r: -r["sum"])[:15],
    }
    rep["signals"] = signals_of(rep, raw, rows, d_from, d_to, today)
    rep["summary"] = summary_of(rep, raw, d_from, d_to, today)
    return rep


# ---------------------------------------------------------------- кухня: цеха по продажам iiko (только чтение)
# Продажи без удалённых блюд, удалённых заказов и возвратов чеков — так же, как в кабинете управляющего.
SOLD = {"DeletedWithWriteoff": inc("NOT_DELETED"), "OrderDeleted": inc("NOT_DELETED"), "Storned": inc("FALSE")}
PLACE_FIELDS = ("CookingPlaceType", "CookingPlace")          # цех: тип места приготовления, иначе само место
COST_FIELD = "ProductCostBase.ProductCost"                   # себестоимость по техкарте
TIME_FIELDS = (("Cooking.CookingDuration.Avg", "готовка"), ("Cooking.KitchenTime.Avg", "на кухне"),
               ("Cooking.Cook1Duration.Avg", "готовка"), ("Cooking.ServeTime.Avg", "до подачи"))
KITCHEN_SMALL = 7            # цех даёт меньше стольких процентов выручки...
KITCHEN_SLOW = 4             # ...и в рабочий час готовит меньше стольких блюд: повод подумать о слиянии
KITCHEN_IDLE = 2             # час, когда цех в среднем готовит меньше стольких блюд, — простой
KITCHEN_FOOD_HIGH = 35       # себестоимость цеха выше стольких процентов его выручки
KITCHEN_DISH_MIN = 10        # блюда реже стольких порций за период в «дорогие блюда» не берём
KITCHEN_DISHES = 8           # блюд в списках цеха
NO_PLACE = "Без цеха"


def sales_olap(server, key, d_from, d_to, fields, aggs, flt=None):
    filters = {"OpenDate.Typed": {"filterType": "DateRange", "periodType": "CUSTOM", "from": d_from.isoformat(),
                                  "to": d_to.isoformat(), "includeLow": True, "includeHigh": True}}
    filters.update(flt or SOLD)
    res = server.call("POST", "/v2/reports/olap", {"key": key},
                      {"reportType": "SALES", "buildSummary": "false", "groupByRowFields": fields,
                       "groupByColFields": [], "aggregateFields": aggs, "filters": filters})
    try:
        return json.loads(res)["data"]
    except (ValueError, KeyError, TypeError):
        raise FinanceError("iiko вернула непонятный отчёт по кухне.")


def fetch_kitchen(server, key, d_from, d_to):
    """Продажи по цехам одним входом. Поля берём только те, что есть на этом сервере iiko."""
    try:
        cols = server.json("/v2/reports/olap/columns", {"key": key, "reportType": "SALES"})
    except FinanceError:
        cols = {}
    have = set(cols) if isinstance(cols, dict) else set()
    place = next((f for f in PLACE_FIELDS if f in have), PLACE_FIELDS[0]) if have else PLACE_FIELDS[0]
    cost = COST_FIELD if not have or COST_FIELD in have else None
    timing = next(((f, n) for f, n in TIME_FIELDS if f in have), None)
    sums = ["DishAmountInt", "DishDiscountSumInt"] + ([cost] if cost else [])
    raw = {"place_field": place, "has_cost": bool(cost), "timing": timing[1] if timing else None,
           "hours": sales_olap(server, key, d_from, d_to, [place, "OpenDate.Typed", "HourOpen"], ["DishAmountInt"]),
           "dishes": sales_olap(server, key, d_from, d_to, [place, "DishName"], sums),
           "times": sales_olap(server, key, d_from, d_to, [place], [timing[0]]) if timing else []}
    raw["time_field"] = timing[0] if timing else None
    return raw


def kitchen_of(raw, d_from, d_to):
    """Цеха: сколько готовят, какую выручку и себестоимость дают, как загружены по часам, и что из этого следует."""
    pf = raw["place_field"]
    name = lambda r: label(r.get(pf)) or NO_PLACE      # noqa: E731
    places = {}

    def get(n):
        return places.setdefault(n, {"name": n, "qty": 0.0, "revenue": 0.0, "cost": 0.0, "dishes": [],
                                     "slots": {}, "days": set(), "time": None})
    for r in raw["dishes"]:
        p = get(name(r))
        q, v, c = num(r.get("DishAmountInt")), num(r.get("DishDiscountSumInt")), num(r.get(COST_FIELD))
        p["qty"] += q
        p["revenue"] += v
        p["cost"] += c
        if q > 0:
            p["dishes"].append({"name": label(r.get("DishName")) or "Без названия", "qty": round(q, 1), "revenue": money(v),
                                "cost": money(c), "food": pct(c, v) if raw["has_cost"] else None})
    for r in raw["hours"]:
        q = num(r.get("DishAmountInt"))
        if q <= 0:
            continue
        p = get(name(r))
        d, h = day(r.get("OpenDate.Typed")), int(num(r.get("HourOpen")))
        p["days"].add(d)
        p["slots"][(d, h)] = p["slots"].get((d, h), 0.0) + q
    for r in raw["times"]:
        if name(r) in places and raw["time_field"]:
            v = num(r.get(raw["time_field"]))
            places[name(r)]["time"] = round(v / 60, 1) if v > 600 else round(v, 1)    # iiko отдаёт секунды или минуты
    total_rev = sum(p["revenue"] for p in places.values())
    total_qty = sum(p["qty"] for p in places.values())
    biggest = max(places.values(), key=lambda p: p["revenue"])["name"] if places else ""
    out, advice = [], []
    for p in sorted(places.values(), key=lambda x: -x["revenue"]):
        work_days = len(p["days"]) or 1
        by_hour = {}
        for (_, h), q in p["slots"].items():
            by_hour[h] = by_hour.get(h, 0.0) + q
        hours = [{"hour": h, "avg": round(by_hour[h] / work_days, 1)} for h in sorted(by_hour)]
        peak = max(hours, key=lambda x: x["avg"]) if hours else None
        idle = [x["hour"] for x in hours if x["avg"] < KITCHEN_IDLE]
        per_hour = round(sum(p["slots"].values()) / len(p["slots"]), 1) if p["slots"] else 0
        food = pct(p["cost"], p["revenue"]) if raw["has_cost"] else None
        frequent = [x for x in p["dishes"] if x["qty"] >= KITCHEN_DISH_MIN]
        row = {"name": p["name"], "qty": round(p["qty"]), "qty_share": pct(p["qty"], total_qty), "revenue": money(p["revenue"]),
               "share": pct(p["revenue"], total_rev), "cost": money(p["cost"]) if raw["has_cost"] else None, "food": food,
               "margin": money(p["revenue"] - p["cost"]) if raw["has_cost"] else None,
               "per_day": round(p["qty"] / work_days), "per_hour": per_hour, "work_days": len(p["days"]),
               "peak": peak, "idle": idle, "hours": hours, "time": p["time"],
               "top": sorted(p["dishes"], key=lambda x: -x["revenue"])[:KITCHEN_DISHES],
               "costly": sorted((x for x in frequent if x["food"] is not None), key=lambda x: -x["food"])[:KITCHEN_DISHES]
               if raw["has_cost"] else []}
        out.append(row)
        pretty = lambda v: str(v).replace(".", ",").removesuffix(",0")      # noqa: E731
        if p["name"] != biggest and row["share"] < KITCHEN_SMALL and per_hour < KITCHEN_SLOW and p["name"] != NO_PLACE:
            advice.append("«%s» даёт %s%% выручки и в рабочий час готовит в среднем %s блюда. Повар здесь больше ждёт, чем "
                          "готовит. Стоит посчитать, во сколько обходится смена этого цеха: если дороже его наценки, блюда можно "
                          "передать в «%s», а меню цеха сократить до того, что продаётся." % (p["name"], pretty(row["share"]),
                                                                                              pretty(per_hour), biggest))
        if food is not None and food > KITCHEN_FOOD_HIGH and p["revenue"] > 0:
            worst = ", ".join("%s (%s%%)" % (x["name"], pretty(x["food"])) for x in row["costly"][:3])
            advice.append("«%s»: продукты — %s%% выручки цеха, хорошо — до %d%%. Дороже всего выходят: %s. Проверьте техкарты "
                          "и цены этих блюд." % (p["name"], pretty(food), FOOD_OK, worst or "нет частых блюд"))
        if len(idle) >= 3 and peak:
            advice.append("«%s» почти стоит в %s (меньше %d блюд в час), а в пик, к %d:00, готовит %s в час. Под такой профиль "
                          "лучше короткие смены или заготовки в тихие часы, чем полный штат весь день."
                          % (p["name"], hours_text(idle), KITCHEN_IDLE, peak["hour"], pretty(peak["avg"])))
    return {"places": out, "advice": advice, "field": pf, "has_cost": raw["has_cost"], "timing": raw["timing"],
            "period": {"from": d_from.isoformat(), "to": d_to.isoformat(), "days": (d_to - d_from).days + 1},
            "revenue": money(total_rev), "qty": round(total_qty)}


# ---------------------------------------------------------------- нормы цехов для Кати: среднее время готовки из iiko
COOK_FIELDS = ("Cooking.CookingDuration.Avg", "Cooking.KitchenTime.Avg", "Cooking.Cook1Duration.Avg")
COOK_DAYS = 60               # за сколько последних дней берём среднее
COOK_MIN_QTY = 30            # меньше стольких порций со временем — по цеху мало данных, норму не трогаем


def minutes_of(v, seconds):
    """Время из OLAP: число (секунды или минуты) или строка «Ч:ММ:СС». None — времени нет."""
    if isinstance(v, str) and ":" in v:
        try:
            parts = [float(x) for x in v.split(":")]
        except ValueError:
            return None
        while len(parts) < 3:
            parts.insert(0, 0.0)
        m = parts[0] * 60 + parts[1] + parts[2] / 60
    else:
        m = num(v) / 60 if seconds else num(v)
    return m if 0 < m <= 180 else None


def fetch_cook_times(server, key, d_from, d_to):
    """Среднее время готовки по каждому блюду (с группой меню) и сколько порций продано. Только чтение."""
    try:
        cols = server.json("/v2/reports/olap/columns", {"key": key, "reportType": "SALES"})
    except FinanceError:
        cols = {}
    have = set(cols) if isinstance(cols, dict) else set()
    field = next((f for f in COOK_FIELDS if f in have), None) if have else COOK_FIELDS[0]
    if not field:
        return {"field": None, "rows": []}
    group = next((f for f in MENU_GROUP_FIELDS if f in have), MENU_GROUP_FIELDS[0]) if have else MENU_GROUP_FIELDS[0]
    rows = sales_olap(server, key, d_from, d_to, [group, "DishName"], ["DishAmountInt", field])
    return {"field": field, "group": group, "rows": rows}


def cook_norms_of(raw, shop_of, min_qty=COOK_MIN_QTY):
    """Средние минуты по цехам Кати: {цех: {"min": минут, "qty": порций}}. Цех блюда решает shop_of(группа, название)
    (те же слова, что у Кати). Среднее взвешено по порциям; блюда без времени (нет кухонного экрана) не считаются."""
    if not raw.get("field"):
        return {}
    vals = [num(r.get(raw["field"])) for r in raw["rows"] if not isinstance(r.get(raw["field"]), str)]
    vals = sorted(v for v in vals if v > 0)
    seconds = bool(vals) and vals[len(vals) // 2] > 60          # медиана больше часа в минутах не бывает: это секунды
    acc = {}
    for r in raw["rows"]:
        q = num(r.get("DishAmountInt"))
        m = minutes_of(r.get(raw["field"]), seconds)
        if q <= 0 or m is None:
            continue
        shop = shop_of(label(r.get(raw["group"])) or "", label(r.get("DishName")) or "")
        a = acc.setdefault(shop, [0.0, 0.0])
        a[0] += m * q
        a[1] += q
    return {k: {"min": max(1, min(180, int(round(s / q)))), "qty": int(round(q))} for k, (s, q) in acc.items() if q >= min_qty}


def hours_text(hours):
    """[10, 11, 12, 15, 16] -> «10–13 ч и 15–17 ч»."""
    spans, start = [], None
    for i, h in enumerate(hours):
        if start is None:
            start = h
        if i + 1 == len(hours) or hours[i + 1] != h + 1:
            spans.append("%d–%d ч" % (start, h + 1))
            start = None
    return " и ".join(spans)


# ---------------------------------------------------------------- явки сотрудников (только чтение)
STAFF_LATE_MIN = 15          # опоздание: пришёл позже графика на столько минут
STAFF_LONG_HOURS = 14        # смена длиннее: скорее всего, уход забыли отметить
STAFF_SHORT_MIN = 30         # смена короче: отметился и ушёл или ошибка
STAFF_ROWS = 60              # строк в списках
STAFF_BACKDATED_HOURS = 12   # явку внесли позже её начала на столько часов: задним числом, не отметкой на кассе
STAFF_ROUND_MIN = 3          # ровных явок (10:00–22:00 до секунды) у человека от стольких: похоже на ручной ввод
STAFF_PAY_HIGH = 1.5         # начислено за час в столько раз больше, чем у коллег по должности
PAY_FIELDS = ["Counteragent.Id", "Counteragent.Name", "TransactionType"]
COOK_WORDS = ("повар", "шеф", "кондитер", "пекар", "заготов", "пицц", "суши", "мангал")     # кухня: по названию должности
COOK_LOW = 0.6               # блюд на час повара меньше обычного в столько раз
ACCRUAL_TYPES = {"EMPLOYEE_PAYMENT", "TARIFF_HOUR", "BONUS", "INCENTIVE_PAYMENT", "PENALTY"}    # остальное — выплаты


def xml_rows(text, what):
    """Список словарей из ответа iiko в XML: по словарю на каждый элемент второго уровня."""
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        raise FinanceError("iiko вернула непонятный ответ (%s)." % what)
    return [{c.tag: (c.text or "").strip() for c in item} for item in root]


def staff_call(server, key, path, params, what):
    try:
        return xml_rows(server.call("GET", path, dict(params, key=key)), what)
    except FinanceError as e:
        if "ошибкой 403" in str(e) or "ошибкой 401" in str(e):
            raise FinanceError("У учётки отчётов iiko нет права смотреть %s. Дайте сотруднику api_reports право на просмотр "
                               "сотрудников и явок в iikoOffice (только просмотр)." % what)
        raise


def fetch_staff(server, key, d_from, d_to):
    """Явки, график и имена одним входом. График и должности не обязательны: без них отчёт проще."""
    span = {"from": d_from.isoformat(), "to": d_to.isoformat()}
    raw = {"employees": staff_call(server, key, "/employees", {}, "сотрудников"),
           "attendance": staff_call(server, key, "/employees/attendance", span, "явки"),
           "roles": [], "schedule": [], "has_schedule": True}
    try:
        raw["roles"] = staff_call(server, key, "/employees/roles", {}, "должности")
    except FinanceError:
        pass
    try:
        raw["schedule"] = staff_call(server, key, "/employees/schedule", span, "график")
    except FinanceError:
        raw["has_schedule"] = False
    raw["revenue"] = sales_olap(server, key, d_from, d_to, ["OpenDate.Typed"], ["DishDiscountSumInt", "DishAmountInt"])
    try:      # кто в какие дни вёл заказы: явка без единого заказа у официанта — повод посмотреть
        raw["orders"] = sales_olap(server, key, d_from, d_to, ["OpenDate.Typed", "OrderWaiter.Name"], ["UniqOrderId.OrdersCount"])
    except FinanceError:
        raw["orders"] = []
    filters = {"DateTime.DateTyped": {"filterType": "DateRange", "periodType": "CUSTOM", "from": d_from.isoformat(),
                                      "to": (d_to + datetime.timedelta(days=1)).isoformat(), "includeLow": True, "includeHigh": False},
               "Account.Type": inc("EMPLOYEES_LIABILITY")}
    res = server.call("POST", "/v2/reports/olap", {"key": key},
                      {"reportType": "TRANSACTIONS", "buildSummary": "false", "groupByRowFields": PAY_FIELDS,
                       "groupByColFields": [], "aggregateFields": IO, "filters": filters})
    try:
        raw["pay"] = json.loads(res)["data"]
    except (ValueError, KeyError, TypeError):
        raise FinanceError("iiko вернула непонятный отчёт по зарплате.")
    return raw


def stamp(v, tz):
    """Время из iiko («2026-10-05T10:00:00+03:00» или без пояса) в часовом поясе ресторана, без пояса."""
    if not v:
        return None
    try:
        t = datetime.datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t.astimezone(tz).replace(tzinfo=None) if t.tzinfo else t


def staff_of(raw, d_from, d_to, now, tz):
    """Явки по дням и по людям: кто пришёл, сколько отработал, опоздания против графика, часы против выручки."""
    names = {e.get("id"): person(e.get("name")) for e in raw["employees"]}
    main_role = {e.get("id"): e.get("mainRoleId") or e.get("mainRoleCode") for e in raw["employees"]}
    roles = {}
    for r in raw["roles"]:
        roles[r.get("id")] = roles[r.get("code")] = label(r.get("name"))
    plan = {}
    for r in raw["schedule"]:
        t0, t1 = stamp(r.get("dateFrom"), tz), stamp(r.get("dateTo"), tz)
        if t0:
            plan.setdefault((r.get("employeeId"), t0.date().isoformat()), []).append((t0, t1))
    revenue = {day(r.get("OpenDate.Typed")): num(r.get("DishDiscountSumInt")) for r in raw["revenue"]}
    dishes = {day(r.get("OpenDate.Typed")): num(r.get("DishAmountInt")) for r in raw["revenue"]}
    days, people, seen = {}, {}, set()
    cur = d_from
    while cur <= d_to:
        days[cur.isoformat()] = {"date": cur.isoformat(), "weekday": WEEKDAYS[cur.weekday()], "people": set(), "hours": 0.0, "cooks": set(), "cook_hours": 0.0,
                                 "late": 0, "open": 0, "rows": []}
        cur += datetime.timedelta(days=1)
    late_rows, open_rows, long_rows, short_rows, back_rows, round_rows, total_records = [], [], [], [], [], {}, 0
    for r in raw["attendance"]:
        t0, t1 = stamp(r.get("personalDateFrom") or r.get("dateFrom"), tz), stamp(r.get("personalDateTo") or r.get("dateTo"), tz)
        if not t0 or t0.date().isoformat() not in days:
            continue
        eid, d = r.get("employeeId"), t0.date().isoformat()
        name = names.get(eid, "Без имени")
        role = roles.get(r.get("roleId")) or roles.get(main_role.get(eid)) or ""
        on_shift = t1 is None and (now - t0).total_seconds() < STAFF_LONG_HOURS * 3600
        hours = round((t1 - t0).total_seconds() / 3600, 2) if t1 else 0.0
        late = None
        slots = plan.get((eid, d))
        if slots:
            start = min(slots, key=lambda x: abs((x[0] - t0).total_seconds()))[0]
            late = round((t0 - start).total_seconds() / 60)
        seen.add((eid, d))
        row = {"date": d, "name": name, "role": role, "in": t0.strftime("%H:%M"),
               "out": t1.strftime("%H:%M") if t1 else "", "hours": hours, "late": late,
               "state": "на смене" if on_shift else "уход не отмечен" if t1 is None else "", "comment": label(r.get("comment"))}
        dd = days[d]
        dd["people"].add(eid)
        dd["hours"] += hours
        if any(w in role.lower() for w in COOK_WORDS):
            dd["cooks"].add(eid)
            dd["cook_hours"] += hours
        dd["rows"].append(row)
        p = people.setdefault(eid, {"name": name, "role": role, "days": set(), "hours": 0.0, "late": 0, "late_min": 0, "open": 0, "long": 0})
        p["days"].add(d)
        p["hours"] += hours
        if late is not None and late >= STAFF_LATE_MIN:
            p["late"] += 1
            p["late_min"] += late
            dd["late"] += 1
            late_rows.append([d, name, role, t0.strftime("%H:%M"), late])
        if t1 is None and not on_shift:
            p["open"] += 1
            dd["open"] += 1
            open_rows.append([d, name, role, t0.strftime("%H:%M")])
        if hours > STAFF_LONG_HOURS:
            p["long"] += 1
            long_rows.append([d, name, role, row["in"], row["out"], hours])
        if t1 is not None and hours * 60 < STAFF_SHORT_MIN:
            short_rows.append([d, name, role, row["in"], row["out"]])
        made = stamp(r.get("created"), tz)
        if made and (made - t0).total_seconds() > STAFF_BACKDATED_HOURS * 3600:
            back_rows.append([d, name, role, row["in"], row["out"], made.strftime("%d.%m %H:%M")])
        total_records += 1
        if t1 and not (t0.second or t1.second or t0.minute % 30 or t1.minute % 30):
            round_rows.setdefault(eid, []).append([d, name, role, row["in"], row["out"]])
    absent = sorted([d, names.get(eid, "Без имени"), slots[0][0].strftime("%H:%M")] for (eid, d), slots in plan.items()
                    if d in days and (eid, d) not in seen and slots[0][0] < now)
    out_days = []
    for d in sorted(days):
        x = days[d]
        rev = revenue.get(d, 0.0)
        out_days.append({"date": d, "weekday": x["weekday"], "people": len(x["people"]), "hours": round(x["hours"], 1),
                         "late": x["late"], "open": x["open"], "revenue": money(rev),
                         "per_hour": money(rev / x["hours"]) if x["hours"] >= 1 else None,
                         "cooks": len(x["cooks"]), "cook_hours": round(x["cook_hours"], 1), "dishes": round(dishes.get(d, 0.0)),
                         "per_cook_hour": round(dishes.get(d, 0.0) / x["cook_hours"], 1) if x["cook_hours"] >= 1 else None,
                         "rows": sorted(x["rows"], key=lambda r: (r["in"], r["name"]))})
    # зарплата: начислено и выдано за период по каждому человеку
    pay, by_name = {}, {v: k for k, v in names.items()}
    for r in raw["pay"]:
        i, o = num(r.get("Sum.Incoming")), num(r.get("Sum.Outgoing"))
        eid = str(r.get("Counteragent.Id") or "")
        if eid not in names:
            eid = by_name.get(person(r.get("Counteragent.Name")), eid)
        x = pay.setdefault(eid, {"name": person(r.get("Counteragent.Name")), "accrued": 0.0, "paid": 0.0})
        if r.get("TransactionType") in ACCRUAL_TYPES:
            x["accrued"] += o - i
        else:
            x["paid"] += i - o
    for eid, x in pay.items():
        if eid not in people and (abs(x["accrued"]) >= 1 or abs(x["paid"]) >= 1):
            people[eid] = {"name": names.get(eid, x["name"]), "role": roles.get(main_role.get(eid)) or "", "days": set(), "hours": 0.0,
                           "late": 0, "late_min": 0, "open": 0, "long": 0}
    out_people = []
    for eid, p in people.items():
        x, n = pay.get(eid, {"accrued": 0.0, "paid": 0.0}), len(p["days"])
        out_people.append({"name": p["name"], "role": p["role"], "days": n, "hours": round(p["hours"], 1),
                           "avg": round(p["hours"] / n, 1) if n else 0, "late": p["late"], "late_min": p["late_min"],
                           "open": p["open"], "long": p["long"], "accrued": money(x["accrued"]), "paid": money(x["paid"]),
                           "per_day": money(x["accrued"] / n) if n else None,
                           "per_hour": money(x["accrued"] / p["hours"]) if p["hours"] >= 1 else None})
    out_people.sort(key=lambda p: (-p["accrued"], -p["hours"]))
    signals = []
    ghosts = [[p["name"], p["role"], p["accrued"], p["paid"]] for p in out_people if not p["days"] and max(p["accrued"], p["paid"]) >= 1]
    if ghosts and raw["attendance"]:
        signals.append(signal("bad", "Зарплата есть, а явок нет", "Человеку за период начислили или выдали деньги, а на работу он "
                              "по iiko не приходил ни разу. Честные причины: оклад без отметок (управляющий, бухгалтер), отпускные, "
                              "расчёт уволенного. Но так же выглядит и «мёртвая душа»: проверьте каждого.",
                              money(sum(max(g[2], g[3]) for g in ghosts)),
                              [["Кто", "text"], ["Должность", "text"], ["Начислено", "rub"], ["Выдано", "rub"]],
                              sorted(ghosts, key=lambda g: -max(g[2], g[3]))[:STAFF_ROWS]))
    if back_rows:
        signals.append(signal("bad", "Явки внесены задним числом", "Явка записана в iiko позже чем через %d часов после её начала: "
                              "это не отметка на кассе, её внёс кто-то вручную. Спросите, кто и почему." % STAFF_BACKDATED_HOURS, None,
                              [["Дата", "date"], ["Кто", "text"], ["Должность", "text"], ["Пришёл", "text"], ["Ушёл", "text"], ["Когда внесли", "text"]],
                              sorted(back_rows)[:STAFF_ROWS]))
    rounded = [r for rows in round_rows.values() if len(rows) >= STAFF_ROUND_MIN for r in rows]
    if rounded and len(rounded) < total_records / 2:       # если ровные почти все, iiko просто не хранит секунды
        signals.append(signal("warn", "Время явок ровное до секунды", "Приход и уход ровно в :00 или :30, без секунд, и так от %d раз "
                              "у одного человека. Отметка на кассе такой не бывает: похоже, явки вписаны вручную." % STAFF_ROUND_MIN, None,
                              [["Дата", "date"], ["Кто", "text"], ["Должность", "text"], ["Пришёл", "text"], ["Ушёл", "text"]],
                              sorted(rounded, key=lambda r: (r[1], r[0]))[:STAFF_ROWS]))
    sold = {}
    for r in raw["orders"]:
        if num(r.get("UniqOrderId.OrdersCount")) > 0:
            sold.setdefault(person(r.get("OrderWaiter.Name")), set()).add(day(r.get("OpenDate.Typed")))
    idle_rows = []
    for p in people.values():
        days_sold = sold.get(p["name"])
        if days_sold and len(days_sold) >= 3:           # человек обычно ведёт заказы: день с явкой и без заказов заметен
            for d in sorted(p["days"] - days_sold):
                h = sum(r["hours"] for r in days[d]["rows"] if r["name"] == p["name"])
                if h >= 2:
                    idle_rows.append([d, p["name"], p["role"], round(h, 1)])
    if idle_rows:
        signals.append(signal("warn", "Явка есть, а заказов нет", "Сотрудник обычно ведёт заказы, а в эти дни отметился на смене, "
                              "но не открыл ни одного. Бывает честно (стажировка, банкет, работа на раздаче), но так же выглядит "
                              "смена, на которой человека не было.", None,
                              [["Дата", "date"], ["Кто", "text"], ["Должность", "text"], ["Часов", "text"]], idle_rows[:STAFF_ROWS]))
    by_role = {}
    for p in out_people:
        if p["per_hour"] and p["role"] and p["hours"] >= 20:
            by_role.setdefault(p["role"], []).append(p)
    costly = []
    for role, ps in by_role.items():
        if len(ps) >= 3:
            mid = sorted(x["per_hour"] for x in ps)[len(ps) // 2]
            costly += [[p["name"], role, p["hours"], p["accrued"], p["per_hour"], money(mid)] for p in ps if p["per_hour"] > mid * STAFF_PAY_HIGH]
    if costly:
        signals.append(signal("warn", "Начислено за час заметно больше, чем коллегам", "У человека на час работы начислено от %s раза "
                              "больше, чем обычно у той же должности. Либо часов отмечено мало (работал без отметки), либо "
                              "начислено лишнее." % str(STAFF_PAY_HIGH).replace(".", ","), None,
                              [["Кто", "text"], ["Должность", "text"], ["Часов", "text"], ["Начислено", "rub"], ["За час", "rub"], ["Обычно за час", "rub"]],
                              sorted(costly, key=lambda r: -r[4])[:STAFF_ROWS]))
    unpaid = [[p["name"], p["role"], p["days"], p["hours"]] for p in out_people if p["days"] >= 3 and p["accrued"] < 1 and p["paid"] < 1]
    if unpaid and any(p["accrued"] >= 1 for p in out_people):
        signals.append(signal("info", "Ходит на работу, а зарплаты в iiko нет", "Явки есть, а начислений и выплат за период нет: "
                              "зарплату платят мимо iiko или её ещё не начислили.", None,
                              [["Кто", "text"], ["Должность", "text"], ["Дней", "text"], ["Часов", "text"]], unpaid[:STAFF_ROWS]))
    if open_rows:
        signals.append(signal("bad", "Уход не отмечен", "Сотрудник отметил приход, а ухода нет. Часы такой смены не посчитаны, "
                              "и зарплата по часам за неё будет неверной, пока смену не закроют вручную.", None,
                              [["Дата", "date"], ["Кто", "text"], ["Должность", "text"], ["Пришёл", "text"]], sorted(open_rows)[:STAFF_ROWS]))
    if long_rows:
        signals.append(signal("warn", "Смены длиннее %d часов" % STAFF_LONG_HOURS, "Скорее всего, уход отметили не вовремя или "
                              "смену закрыли на следующий день. Если оплата по часам, лишние часы оплачиваются.", None,
                              [["Дата", "date"], ["Кто", "text"], ["Должность", "text"], ["Пришёл", "text"], ["Ушёл", "text"], ["Часов", "text"]],
                              sorted(long_rows, key=lambda r: -r[5])[:STAFF_ROWS]))
    if late_rows:
        signals.append(signal("warn", "Опоздания от %d минут" % STAFF_LATE_MIN, "Приход позже начала смены по графику iiko.", None,
                              [["Дата", "date"], ["Кто", "text"], ["Должность", "text"], ["Пришёл", "text"], ["Минут", "text"]],
                              sorted(late_rows, key=lambda r: -r[4])[:STAFF_ROWS]))
    if absent:
        signals.append(signal("warn", "По графику должен быть, а явки нет", "Смена в графике есть, а отметки о приходе нет: "
                              "не вышел или не отметился.", None, [["Дата", "date"], ["Кто", "text"], ["Начало по графику", "text"]],
                              absent[:STAFF_ROWS]))
    if short_rows:
        signals.append(signal("info", "Смены короче %d минут" % STAFF_SHORT_MIN, "Отметился и почти сразу ушёл: обычно ошибка "
                              "или проба отметки.", None,
                              [["Дата", "date"], ["Кто", "text"], ["Должность", "text"], ["Пришёл", "text"], ["Ушёл", "text"]],
                              sorted(short_rows)[:STAFF_ROWS]))
    loads = sorted(x["per_cook_hour"] for x in out_days if x["per_cook_hour"] is not None and x["dishes"] > 0)
    cook_usual = loads[len(loads) // 2] if len(loads) >= 5 else None
    if cook_usual:
        slack = [[x["date"], x["weekday"], x["cooks"], x["cook_hours"], x["dishes"], str(x["per_cook_hour"]).replace(".", ",")]
                 for x in out_days if x["per_cook_hour"] is not None and x["per_cook_hour"] < cook_usual * COOK_LOW]
        if slack:
            signals.append(signal("warn", "Поваров много, а блюд мало", "В эти дни на час работы повара кухня отдала заметно меньше блюд, "
                                  "чем обычно (%s). Либо день был пустой и людей вышло слишком много, либо кто-то из отмеченных "
                                  "не работал: сверьте с камерами, кто был на кухне." % str(cook_usual).replace(".", ","), None,
                                  [["Дата", "date"], ["День", "text"], ["Поваров", "text"], ["Часов поваров", "text"], ["Блюд", "text"], ["Блюд на час повара", "text"]],
                                  slack[:STAFF_ROWS]))
    signals.sort(key=lambda x: {"bad": 0, "warn": 1, "info": 2}[x["level"]])
    total_hours = sum(x["hours"] for x in out_days)
    total_rev = sum(x["revenue"] for x in out_days if x["hours"] >= 1)
    worked = [x for x in out_days if x["per_hour"] is not None and x["revenue"] > 0]
    advice = []
    if len(worked) >= 5:
        avg = total_rev / total_hours
        low = min(worked, key=lambda x: x["per_hour"])
        if low["per_hour"] < avg * WEAK_DAY:
            advice.append("%s (%s): на час работы пришлось %s выручки при обычных %s. В такие дни людей в смене больше, чем "
                          "нужно: сверьте график с выручкой по дням недели." %
                          (datetime.date.fromisoformat(low["date"]).strftime("%d.%m"), low["weekday"], rub(low["per_hour"]), rub(avg)))
    if not raw["attendance"]:
        advice.append("За период в iiko нет ни одной явки. Похоже, сотрудники не отмечают приход и уход: проверьте, что в "
                      "настройках iiko включено открытие личной смены и что на кассе это делают.")
    return {"days": out_days, "people": out_people, "signals": signals, "advice": advice, "has_schedule": bool(raw["schedule"]), "cook_usual": cook_usual,
            "period": {"from": d_from.isoformat(), "to": d_to.isoformat(), "days": len(out_days)},
            "total": {"people": sum(1 for p in out_people if p["days"]), "accrued": money(sum(p["accrued"] for p in out_people)),
                      "paid": money(sum(p["paid"] for p in out_people)), "hours": round(total_hours, 1), "shifts": sum(len(x["rows"]) for x in out_days),
                      "per_hour": money(total_rev / total_hours) if total_hours >= 1 else None}}


# ---------------------------------------------------------------- блюда: что держать в меню (только чтение)
MENU_GROUP_FIELDS = ("DishGroup", "DishCategory")     # раздел меню: группа блюда, иначе категория
MENU_POPULAR = 0.7           # популярное: продаётся не реже 70% от среднего по своему разделу (правило меню-анализа)
MENU_RARE_WEEK = 2           # меньше стольких порций в неделю: почти не продаётся
MENU_FALL = 0.5              # продажи упали вдвое против прошлого такого же периода
MENU_FALL_MIN = 10           # ...и раньше продавалось хотя бы столько порций
MENU_ROWS = 200              # строк в списках
VERDICTS = {
    "star": ("Оставить", "Хорошо продаётся и хорошо зарабатывает. Не трогать, следить за качеством."),
    "horse": ("Поднять цену или удешевить", "Продаётся хорошо, а зарабатывает на порции меньше соседей по разделу."),
    "puzzle": ("Продвигать", "Зарабатывает на порции хорошо, а берут редко: пусть официанты и Катя предлагают, поднять в меню выше."),
    "dog": ("Убрать или переделать", "Берут редко и зарабатывает мало: занимает место в меню и продукты на складе."),
}


def fetch_menu(server, key, d_from, d_to):
    """Продажи по блюдам за период и за такой же период до него, плюс номенклатура (если iiko её отдаёт)."""
    try:
        cols = server.json("/v2/reports/olap/columns", {"key": key, "reportType": "SALES"})
    except FinanceError:
        cols = {}
    have = set(cols) if isinstance(cols, dict) else set()
    group = next((f for f in MENU_GROUP_FIELDS if f in have), MENU_GROUP_FIELDS[0])
    cost = COST_FIELD if not have or COST_FIELD in have else None
    sums = ["DishAmountInt", "DishDiscountSumInt"] + ([cost] if cost else [])
    length = (d_to - d_from).days + 1
    p_to = d_from - datetime.timedelta(days=1)
    raw = {"group_field": group, "has_cost": bool(cost),
           "now": sales_olap(server, key, d_from, d_to, [group, "DishName"], sums),
           "before": sales_olap(server, key, p_to - datetime.timedelta(days=length - 1), p_to, [group, "DishName"], ["DishAmountInt"]),
           "products": None}
    try:
        raw["products"] = server.json("/v2/entities/products/list", {"key": key, "includeDeleted": "false"})
    except FinanceError:
        pass          # нет права на номенклатуру: обойдёмся продажами
    return raw


def menu_of(raw, d_from, d_to):
    """Меню-анализ: по каждому блюду продажи и заработок на порции против среднего по его разделу. Четыре вывода:
    оставить, поднять цену, продвигать, убрать."""
    gf, length = raw["group_field"], (d_to - d_from).days + 1
    before = {}
    for r in raw["before"]:
        n = label(r.get("DishName"))
        before[n] = before.get(n, 0.0) + num(r.get("DishAmountInt"))
    dishes = {}
    for r in raw["now"]:
        n = label(r.get("DishName")) or "Без названия"
        x = dishes.setdefault(n, {"name": n, "group": label(r.get(gf)) or "Без раздела", "qty": 0.0, "revenue": 0.0, "cost": 0.0})
        x["qty"] += num(r.get("DishAmountInt"))
        x["revenue"] += num(r.get("DishDiscountSumInt"))
        x["cost"] += num(r.get(COST_FIELD))
    sold = [x for x in dishes.values() if x["qty"] > 0 and x["revenue"] >= 1]       # без модификаторов и бесплатного
    groups = {}
    for x in sold:
        x["margin"] = x["revenue"] - x["cost"]           # без себестоимости в iiko заработок = выручка
        groups.setdefault(x["group"], []).append(x)
    total_rev = sum(x["revenue"] for x in sold)
    total_margin = sum(x["margin"] for x in sold)
    rare_qty = MENU_RARE_WEEK * length / 7
    rows = []
    for g, items in groups.items():
        qty = sum(x["qty"] for x in items)
        avg_margin = sum(x["margin"] for x in items) / qty
        popular_from = qty / len(items) * MENU_POPULAR
        for x in items:
            per = x["margin"] / x["qty"]
            popular, rich = x["qty"] >= popular_from, per >= avg_margin
            kind = "star" if popular and rich else "horse" if popular else "puzzle" if rich else "dog"
            was = before.get(x["name"], 0.0)
            rows.append({"name": x["name"], "group": g, "kind": kind, "qty": round(x["qty"], 1), "per_week": round(x["qty"] / length * 7, 1),
                         "revenue": money(x["revenue"]), "share": pct(x["revenue"], total_rev),
                         "price": money(x["revenue"] / x["qty"]), "food": pct(x["cost"], x["revenue"]) if raw["has_cost"] else None,
                         "margin_one": money(per), "margin_avg": money(avg_margin), "margin": money(x["margin"]),
                         "margin_share": pct(x["margin"], total_margin), "was": round(was, 1),
                         "delta": round((x["qty"] - was) / was * 100) if was >= 1 else None,
                         "rare": x["qty"] < rare_qty,
                         "fell": was >= MENU_FALL_MIN and x["qty"] <= was * MENU_FALL})
    rows.sort(key=lambda r: -r["margin"])
    names = set(dishes)
    gone = sorted(([n, round(q, 1)] for n, q in before.items() if q >= 1 and n and n not in names), key=lambda r: -r[1])
    never = None
    if isinstance(raw["products"], list):
        known = names | set(before)
        never = sorted({label(p.get("name")) for p in raw["products"] if isinstance(p, dict)
                        and str(p.get("type") or "").upper() == "DISH" and not p.get("deleted") and label(p.get("name"))} - known)
    kinds = {}
    for k, (verdict, why) in VERDICTS.items():
        part = [r for r in rows if r["kind"] == k]
        kinds[k] = {"verdict": verdict, "why": why, "count": len(part), "revenue": money(sum(r["revenue"] for r in part)),
                    "share": pct(sum(r["revenue"] for r in part), total_rev),
                    "margin_share": pct(sum(r["margin"] for r in part), total_margin)}
    word = "заработка" if raw["has_cost"] else "выручки"
    t = lambda v: str(v).replace(".", ",").removesuffix(",0")      # noqa: E731
    advice = []
    dogs = [r for r in rows if r["kind"] == "dog"]
    dead = [r for r in dogs if r["rare"]]
    if dead:
        advice.append("Берут реже %d раз в неделю и зарабатывают меньше соседей по разделу — блюд: %d. Вместе это %s%% %s. "
                      "Первые кандидаты убрать: %s." % (MENU_RARE_WEEK, len(dead), t(pct(sum(r["margin"] for r in dead), total_margin)), word,
                                                         ", ".join(r["name"] for r in sorted(dead, key=lambda r: r["margin"])[:5])))
    elif dogs:
        advice.append("В «Убрать или переделать» блюд: %d, они дают %s%% %s. Убирать лучше по одному-два из раздела и смотреть, "
                      "не упадут ли продажи соседних." % (len(dogs), t(kinds["dog"]["margin_share"]), word))
    horses = sorted((r for r in rows if r["kind"] == "horse"), key=lambda r: -r["qty"])
    if horses:
        h = horses[0]
        advice.append("«%s» — самое продаваемое из тех, что зарабатывают мало: %s с порции при средних %s по разделу. "
                      "Поднять цену на 5–7%% здесь даст больше всего: блюдо берут и так." % (h["name"], rub(h["margin_one"]), rub(h["margin_avg"])))
    puzzles = sorted((r for r in rows if r["kind"] == "puzzle"), key=lambda r: -r["margin_one"])
    if puzzles:
        advice.append("Продвигать в первую очередь: %s. С порции они приносят больше всех в своих разделах, а берут их редко."
                      % ", ".join("«%s»" % r["name"] for r in puzzles[:3]))
    fell = sorted((r for r in rows if r["fell"]), key=lambda r: r["delta"])
    if fell:
        advice.append("Продажи упали вдвое и больше: %s. Проверьте, не было ли блюдо в стоп-листе и не изменился ли вкус или подача."
                      % ", ".join("«%s» (%s → %s)" % (r["name"], t(r["was"]), t(r["qty"])) for r in fell[:5]))
    if not raw["has_cost"]:
        advice.append("iiko не отдала себестоимость, поэтому «зарабатывает» здесь значит «даёт выручку». Заполните техкарты: "
                      "тогда будет видно, на чём ресторан зарабатывает на самом деле.")
    return {"rows": rows[:MENU_ROWS], "rows_total": len(rows), "kinds": kinds, "advice": advice, "has_cost": raw["has_cost"],
            "gone": gone[:MENU_ROWS], "never": never[:MENU_ROWS] if never is not None else None,
            "never_total": len(never) if never is not None else None,
            "period": {"from": d_from.isoformat(), "to": d_to.isoformat(), "days": length},
            "revenue": money(total_rev), "margin": money(total_margin), "rare_week": MENU_RARE_WEEK}


# ---------------------------------------------------------------- анализ: работает ли модель ресторана (только чтение)
REV, ORD, GUESTS = "DishDiscountSumInt", "UniqOrderId.OrdersCount", "GuestNum"
DELETED_ITEMS = {"DeletedWithWriteoff": {"filterType": "ExcludeValues", "values": ["NOT_DELETED"]},
                 "OrderDeleted": inc("NOT_DELETED"), "Storned": inc("FALSE")}
BUY_FIELDS = ["Product.Name"]
BAR_WORDS = ("напит", "бар", "вин", "пив", "коктейл", "чай", "кофе", "алкогол", "десерт", "лимонад", "сок")
LOSS_WORDS = ("недостач", "списан", "порч", "бой ", "потер")       # статьи расходов, которые считаем потерями
QUIET_HOUR = 0.25            # тихий час: гостей меньше четверти от пикового часа
PRICE_UP = 10                # закупочная цена выросла на столько процентов
FOOD_UP = 3                  # себестоимость блюда выросла на столько пунктов, а цена в меню прежняя
PRICE_SAME = 2               # цена в меню изменилась меньше чем на столько процентов
FORECAST_DAYS = 30
WAITER_MIN_SHARE = 5         # официантов с долей выручки меньше стольких процентов в советы не берём
AN_ROWS = 15


def fetch_analysis(server, key, d_from, d_to):
    """Всё для «Анализа» одним входом: финансовый отчёт плюс продажи по залу, официантам, блюдам и закупочные цены."""
    raw = fetch_raw(server, key, d_from, d_to)
    try:
        cols = server.json("/v2/reports/olap/columns", {"key": key, "reportType": "SALES"})
    except FinanceError:
        cols = {}
    have = set(cols) if isinstance(cols, dict) else set()
    group = next((f for f in MENU_GROUP_FIELDS if f in have), MENU_GROUP_FIELDS[0])
    cost = COST_FIELD if not have or COST_FIELD in have else None
    length = (d_to - d_from).days + 1
    p_to = d_from - datetime.timedelta(days=1)
    p_from = p_to - datetime.timedelta(days=length - 1)
    dish = ["DishAmountInt", REV] + ([cost] if cost else [])

    def sales(*a, **k):
        return sales_olap(server, key, d_from, d_to, *a, **k)

    def bought(lo, hi):
        filters = {"DateTime.DateTyped": {"filterType": "DateRange", "periodType": "CUSTOM", "from": lo.isoformat(),
                                          "to": (hi + datetime.timedelta(days=1)).isoformat(), "includeLow": True, "includeHigh": False},
                   "TransactionType": inc("INVOICE")}
        try:
            res = server.call("POST", "/v2/reports/olap", {"key": key},
                              {"reportType": "TRANSACTIONS", "buildSummary": "false", "groupByRowFields": BUY_FIELDS,
                               "groupByColFields": [], "aggregateFields": ["Amount.In", "Sum.Incoming"], "filters": filters})
            return json.loads(res)["data"]
        except (FinanceError, ValueError, KeyError, TypeError):
            return []         # закупочные цены не обязательны
    x = {"group_field": group, "has_cost": bool(cost),
         "hall": sales(["OpenDate.Typed", "HourOpen"], [REV, ORD, GUESTS]),
         "tables": sales(["TableNum"], [REV, ORD, GUESTS]),
         "waiters": sales(["OrderWaiter.Name"], [REV, ORD, GUESTS, "DiscountSum", "DishAmountInt"]),
         "waiter_groups": sales(["OrderWaiter.Name", group], [REV]),
         "deleted": sales(["OrderWaiter.Name", "DeletedWithWriteoff"], ["DishSumInt"], flt=DELETED_ITEMS),
         "dish_now": sales(["DishName"], dish),
         "dish_before": sales_olap(server, key, p_from, p_to, ["DishName"], dish) if cost else [],
         "buy_now": bought(d_from, d_to), "buy_before": bought(p_from, p_to)}
    return raw, x


def analysis_of(rep, raw, x, d_from, d_to, today):
    """Шесть разборов одним экраном: безубыточность, зал, потери, официанты, цены закупки, прогноз денег."""
    length = rep["period"]["days"]
    rev = rep["revenue"]
    t = lambda v: str(v).replace(".", ",").removesuffix(",0")      # noqa: E731
    main = []
    by_day, _ = daily_revenue(raw)
    period_days = [(d_from + datetime.timedelta(days=i)).isoformat() for i in range(length)]

    # 1. точка безубыточности: переменные расходы — продукты, остальное считаем постоянным
    blocks = {b["name"]: b for b in rep["blocks"]}
    variable = blocks.get(BLOCK_GOODS, {}).get("sum", 0.0)
    fixed = rep["expenses"] - variable + rep["earned"]["salary"]
    be = {"full": rep["compare"], "revenue": rev, "variable": money(variable), "fixed": money(fixed), "point": None, "per_day": None,
          "day": None, "safety": None, "left": pct(rev - variable, rev), "revenue_per_day": money(rev / length)}
    if rep["compare"] and rev > 0 and rev > variable:
        point = fixed / (1 - variable / rev)
        be.update(point=money(point), per_day=money(point / length), safety=pct(rev - point, rev))
        total = 0.0
        for d in period_days:
            total += by_day.get(d, 0.0)
            if total >= point:
                be["day"] = d
                break
        if point > rev:
            main.append("Ресторан не дошёл до безубыточности: нужно %s выручки за период, а было %s. Не хватает %s в день."
                        % (rub(point), rub(rev), rub((point - rev) / length)))
        else:
            main.append("Безубыточность — %s в день, выручка — %s в день. Запас прочности %s%%: на столько может упасть выручка, "
                        "прежде чем ресторан уйдёт в минус." % (rub(point / length), rub(rev / length), t(be["safety"])))

    # 2. загрузка зала
    hours, wdays, open_days, guests_all, orders_all = {}, [[0.0, 0.0, set()] for _ in range(7)], set(), 0.0, 0.0
    sold = sum(num(r.get(REV)) for r in x["hall"])          # выручка по продажам: с ней сходятся гости, столы и официанты
    for r in x["hall"]:
        d, h = day(r.get("OpenDate.Typed")), int(num(r.get("HourOpen")))
        v, o, g = num(r.get(REV)), num(r.get(ORD)), num(r.get(GUESTS))
        if not (v or o):
            continue
        open_days.add(d)
        guests_all += g
        orders_all += o
        hh = hours.setdefault(h, [0.0, 0.0, 0.0])
        hh[0] += v
        hh[1] += o
        hh[2] += g
        w = wdays[datetime.date.fromisoformat(d).weekday()]
        w[0] += v
        w[1] += g
        w[2].add(d)
    n_days = len(open_days) or 1
    hour_rows = [{"hour": h, "revenue": money(v[0] / n_days), "orders": round(v[1] / n_days, 1), "guests": round(v[2] / n_days, 1)}
                 for h, v in sorted(hours.items())]
    peak = max(hour_rows, key=lambda r: r["guests"]) if hour_rows else None
    quiet = [r["hour"] for r in hour_rows if peak and peak["guests"] > 0 and r["guests"] < peak["guests"] * QUIET_HOUR]
    week_rows = [{"weekday": WEEKDAYS[i], "revenue": money(w[0] / len(w[2])), "guests": round(w[1] / len(w[2]))}
                 for i, w in enumerate(wdays) if w[2]]
    tables = sorted(({"table": str(r.get("TableNum") or "—"), "revenue": money(num(r.get(REV))), "orders": round(num(r.get(ORD))),
                      "guests": round(num(r.get(GUESTS)))} for r in x["tables"] if num(r.get(ORD)) > 0), key=lambda r: -r["revenue"])
    hall = {"days": len(open_days), "guests": round(guests_all), "orders": round(orders_all),
            "per_guest": money(sold / guests_all) if guests_all else None, "per_order": money(sold / orders_all) if orders_all else None,
            "guests_per_order": round(guests_all / orders_all, 1) if orders_all else None,
            "tables": len(tables), "turnover": round(orders_all / len(tables) / n_days, 1) if tables else None,
            "per_table_day": money(sold / len(tables) / n_days) if tables else None,
            "hours": hour_rows, "peak": peak, "quiet": quiet, "weekdays": week_rows,
            "top": tables[:5], "bottom": tables[-5:] if len(tables) > 10 else []}
    if hall["turnover"] is not None:
        main.append("Зал: стол в среднем занимают %s раза в день, с гостя %s.%s" % (
            t(hall["turnover"]), rub(hall["per_guest"] or 0),
            " Почти пусто в %s: сюда нужен повод прийти (завтрак, ланч, акция) или короче смены." % hours_text(quiet) if quiet else ""))

    # 3. сколько теряем
    discounts = sum(num(r.get("DiscountSum")) for r in x["waiters"])
    after = sum(num(r.get("DishSumInt")) for r in x["deleted"] if "WITHOUT" not in str(r.get("DeletedWithWriteoff")))
    before_kitchen = sum(num(r.get("DishSumInt")) for r in x["deleted"] if "WITHOUT" in str(r.get("DeletedWithWriteoff")))
    arts = [a for b in rep["blocks"] for a in b["articles"] if any(w in a["name"].lower() + " " for w in LOSS_WORDS)]
    shift_minus = -sum(d["sum"] for d in rep["shifts"]["diffs"] if d["sum"] < 0)
    items = [["Скидки гостям", discounts, "Не всё здесь потеря, но это деньги, которые не получили."],
             ["Блюда удалены после кухни (со списанием)", after, "Продукты потрачены, денег нет."],
             ["Отмены чеков без новой оплаты", rep["cancels"]["unpaid_sum"], "Чек отменён, похожей оплаты после него нет."],
             ["Заказы закрыты без оплаты", rep["shifts"]["writeoff"], "Списаны за счёт заведения."],
             ["Недостача по кассовым сменам", shift_minus, "Сдано меньше, чем рассчитала касса."]]
    items += [[a["name"], a["sum"], "Статья расходов iiko."] for a in arts if a["sum"] >= 1]
    items = [{"name": n, "sum": money(v), "share": pct(v, rev), "note": note} for n, v, note in items if v >= 1]
    items.sort(key=lambda i: -i["sum"])
    loss_total = sum(i["sum"] for i in items)
    losses = {"items": items, "total": money(loss_total), "share": pct(loss_total, rev), "before_kitchen": money(before_kitchen),
              "no_discounts": money(loss_total - discounts), "no_discounts_share": pct(loss_total - discounts, rev)}
    if items:
        main.append("Потери и скидки за период: %s, это %s%% выручки. Без скидок: %s. Самое крупное: %s."
                    % (rub(loss_total), t(losses["share"]), rub(loss_total - discounts), items[0]["name"].lower()))

    # 4. официанты
    bar, removed = {}, {}
    for r in x["waiter_groups"]:
        if any(w in label(r.get(x["group_field"])).lower() for w in BAR_WORDS):
            n = person(r.get("OrderWaiter.Name"))
            bar[n] = bar.get(n, 0.0) + num(r.get(REV))
    for r in x["deleted"]:
        n = person(r.get("OrderWaiter.Name"))
        removed[n] = removed.get(n, 0.0) + num(r.get("DishSumInt"))
    waiters = []
    for r in x["waiters"]:
        n, v, o, g = person(r.get("OrderWaiter.Name")), num(r.get(REV)), num(r.get(ORD)), num(r.get(GUESTS))
        if v < 1:
            continue
        disc = num(r.get("DiscountSum"))
        waiters.append({"name": n, "revenue": money(v), "share": pct(v, sold), "orders": round(o), "guests": round(g),
                        "per_guest": money(v / g) if g else None, "per_order": money(v / o) if o else None,
                        "dishes_per_guest": round(num(r.get("DishAmountInt")) / g, 1) if g else None,
                        "bar": pct(bar.get(n, 0.0), v), "discount": pct(disc, v + disc), "deleted": money(removed.get(n, 0.0))})
    waiters.sort(key=lambda w: -w["revenue"])
    w_rev, w_guests = sum(w["revenue"] for w in waiters), sum(w["guests"] for w in waiters)
    avg_guest = w_rev / w_guests if w_guests else 0
    gain = 0.0
    for w in waiters:
        w["gain"] = money((avg_guest - w["per_guest"]) * w["guests"]) if w["per_guest"] and w["per_guest"] < avg_guest and w["share"] >= WAITER_MIN_SHARE else 0
        gain += w["gain"]
    staff = {"rows": waiters[:AN_ROWS * 2], "avg_guest": money(avg_guest), "gain": money(gain)}
    weak = sorted((w for w in waiters if w["gain"]), key=lambda w: -w["gain"])
    if weak:
        main.append("Официанты: в среднем с гостя %s. Ниже среднего: %s. Дотянуть их до среднего — это плюс %s за такой же период."
                    % (rub(avg_guest), ", ".join(w["name"] for w in weak[:3]), rub(gain)))

    # 5. цены закупки против цен меню
    def dish_map(rows):
        out = {}
        for r in rows:
            q, v, c = num(r.get("DishAmountInt")), num(r.get(REV)), num(r.get(COST_FIELD))
            if q >= KITCHEN_DISH_MIN and v >= 1:
                out[label(r.get("DishName"))] = (q, v / q, c / q)
        return out
    now_d, was_d = dish_map(x["dish_now"]), dish_map(x["dish_before"])
    dishes = []
    for n, (q, price, cost_one) in now_d.items():
        if n in was_d and x["has_cost"]:
            _, price0, cost0 = was_d[n]
            food, food0 = pct(cost_one, price), pct(cost0, price0)
            if food - food0 >= FOOD_UP and abs(price - price0) <= price0 * PRICE_SAME / 100:
                dishes.append({"name": n, "qty": round(q), "price": money(price), "cost_was": money(cost0), "cost": money(cost_one),
                               "food_was": food0, "food": food, "lost": money((cost_one - cost0) * q)})
    dishes.sort(key=lambda r: -r["lost"])

    def buy_map(rows):
        out = {}
        for r in rows:
            a, v = num(r.get("Amount.In")), num(r.get("Sum.Incoming"))
            if a > 0 and v > 0:
                n = label(r.get("Product.Name"))
                o = out.setdefault(n, [0.0, 0.0])
                o[0] += a
                o[1] += v
        return out
    now_b, was_b = buy_map(x["buy_now"]), buy_map(x["buy_before"])
    goods = []
    for n, (a, v) in now_b.items():
        if n in was_b:
            p1, p0 = v / a, was_b[n][1] / was_b[n][0]
            if p0 > 0 and (p1 - p0) / p0 * 100 >= PRICE_UP:
                goods.append({"name": n, "was": money(p0), "now": money(p1), "delta": round((p1 - p0) / p0 * 100),
                              "spent": money(v), "over": money((p1 - p0) * a)})
    goods.sort(key=lambda r: -r["over"])
    prices = {"dishes": dishes[:AN_ROWS], "dishes_total": len(dishes), "dishes_lost": money(sum(r["lost"] for r in dishes)),
              "goods": goods[:AN_ROWS], "goods_total": len(goods), "goods_over": money(sum(r["over"] for r in goods)),
              "has_cost": x["has_cost"], "has_buy": bool(now_b)}
    if dishes:
        main.append("Себестоимость выросла, а цена в меню прежняя — блюд: %d. На них за период недозаработали %s. Первые: %s."
                    % (len(dishes), rub(prices["dishes_lost"]), ", ".join("«%s»" % r["name"] for r in dishes[:3])))
    elif goods:
        main.append("Закупочные цены выросли от %d%% — товаров: %d, переплата к прошлому периоду %s. Первые: %s."
                    % (PRICE_UP, len(goods), rub(prices["goods_over"]), ", ".join(r["name"] for r in goods[:3])))

    # 6. прогноз денег на FORECAST_DAYS дней после конца периода
    last = min(d_to, today - datetime.timedelta(days=1))
    profile = weekday_profile(by_day, last)
    income = sum(profile[(d_to + datetime.timedelta(days=i)).weekday()] for i in range(1, FORECAST_DAYS + 1))
    scale = FORECAST_DAYS / length
    outs = [{"name": f["name"], "sum": money(-f["net"] * scale)} for f in rep["flows"]
            if f["net"] < 0 and f["name"] != FLOW_NAMES["EQUITY"]]
    out_total = sum(o["sum"] for o in outs)
    owners = -sum(f["net"] for f in rep["flows"] if f["name"] == FLOW_NAMES["EQUITY"]) * scale
    p = rep["position"]
    end = p["money"] + income - out_total
    forecast = {"days": FORECAST_DAYS, "from": d_to.isoformat(), "money": p["money"], "income": money(income), "outs": outs,
                "out_total": money(out_total), "end": money(end), "owners": money(max(owners, 0.0)),
                "owe": p["we_owe_total"], "after_debts": money(end - p["we_owe_total"]), "short_period": length < COMPARE_MIN_DAYS}
    if end < 0:
        main.append("Прогноз денег: через %d дней при обычных платежах не хватит %s. Ищите, что отложить, заранее."
                    % (FORECAST_DAYS, rub(-end)))
    elif end < p["we_owe_total"]:
        main.append("Прогноз денег: через %d дней останется %s, а долгов сейчас %s. На всё сразу не хватит: расставьте очередь платежей."
                    % (FORECAST_DAYS, rub(end), rub(p["we_owe_total"])))
    else:
        main.append("Прогноз денег: через %d дней при обычных платежах останется около %s." % (FORECAST_DAYS, rub(end)))
    return {"main": main, "breakeven": be, "hall": hall, "losses": losses, "waiters": staff, "prices": prices, "forecast": forecast,
            "period": rep["period"], "reconciled": rep["reconciled"]}


class Finance:
    """Отчёты держим только в памяти: на диск финансы не попадают."""

    def __init__(self, server):
        self.server = server
        self.cache = {}
        self.lock = threading.Lock()

    def today(self):
        return datetime.datetime.now(self.server.tz).date()

    def report(self, d_from, d_to, refresh=False):
        if d_from > d_to:
            d_from, d_to = d_to, d_from
        today = self.today()
        d_to = min(d_to, today)
        d_from = min(d_from, d_to)
        if (d_to - d_from).days + 1 > MAX_DAYS:
            raise FinanceError("Слишком длинный период: не больше %d дней." % MAX_DAYS)
        return self.cached(("finance", d_from, d_to), refresh,
                           lambda: build(self.server.session(lambda k: fetch_raw(self.server, k, d_from, d_to)),
                                         d_from, d_to, today, self.server.personal))

    def kitchen(self, d_from, d_to, refresh=False):
        """Кухня по цехам: продажи iiko за период (не длиннее MAX_DAYS)."""
        if d_from > d_to:
            d_from, d_to = d_to, d_from
        d_to = min(d_to, self.today())
        d_from = min(d_from, d_to)
        if (d_to - d_from).days + 1 > MAX_DAYS:
            raise FinanceError("Слишком длинный период: не больше %d дней." % MAX_DAYS)
        return self.cached(("kitchen", d_from, d_to), refresh,
                           lambda: kitchen_of(self.server.session(lambda k: fetch_kitchen(self.server, k, d_from, d_to)), d_from, d_to))

    def staff(self, d_from, d_to, refresh=False):
        """Явки сотрудников по дням (не длиннее MAX_DAYS)."""
        if d_from > d_to:
            d_from, d_to = d_to, d_from
        d_to = min(d_to, self.today())
        d_from = min(d_from, d_to)
        if (d_to - d_from).days + 1 > MAX_DAYS:
            raise FinanceError("Слишком длинный период: не больше %d дней." % MAX_DAYS)
        now = datetime.datetime.now(self.server.tz).replace(tzinfo=None)
        return self.cached(("staff", d_from, d_to), refresh,
                           lambda: staff_of(self.server.session(lambda k: fetch_staff(self.server, k, d_from, d_to)),
                                            d_from, d_to, now, self.server.tz))

    def menu(self, d_from, d_to, refresh=False):
        """Блюда: что держать в меню (не длиннее MAX_DAYS)."""
        if d_from > d_to:
            d_from, d_to = d_to, d_from
        d_to = min(d_to, self.today())
        d_from = min(d_from, d_to)
        if (d_to - d_from).days + 1 > MAX_DAYS:
            raise FinanceError("Слишком длинный период: не больше %d дней." % MAX_DAYS)
        return self.cached(("menu", d_from, d_to), refresh,
                           lambda: menu_of(self.server.session(lambda k: fetch_menu(self.server, k, d_from, d_to)), d_from, d_to))

    def analysis(self, d_from, d_to, refresh=False):
        """Анализ: безубыточность, зал, потери, официанты, цены, прогноз (не длиннее MAX_DAYS)."""
        if d_from > d_to:
            d_from, d_to = d_to, d_from
        today = self.today()
        d_to = min(d_to, today)
        d_from = min(d_from, d_to)
        if (d_to - d_from).days + 1 > MAX_DAYS:
            raise FinanceError("Слишком длинный период: не больше %d дней." % MAX_DAYS)

        def make():
            raw, x = self.server.session(lambda k: fetch_analysis(self.server, k, d_from, d_to))
            return analysis_of(build(raw, d_from, d_to, today, self.server.personal), raw, x, d_from, d_to, today)
        return self.cached(("analysis", d_from, d_to), refresh, make)

    def cook_norms(self, shop_of, days=COOK_DAYS):
        """Нормы цехов для Кати: среднее время готовки за последние days дней (один вход в iiko)."""
        d_to = self.today()
        d_from = d_to - datetime.timedelta(days=days - 1)
        raw = self.server.session(lambda k: fetch_cook_times(self.server, k, d_from, d_to))
        return {"norms": cook_norms_of(raw, shop_of), "field": raw.get("field"), "days": days}

    def cached(self, key, refresh, make):
        with self.lock:
            saved = self.cache.get(key)
            if saved and not refresh and time.time() - saved["updated"] <= CACHE_TTL:
                return saved
        rep = make()
        rep["updated"] = int(time.time())
        with self.lock:
            self.cache[key] = rep
            for old in sorted(self.cache, key=lambda k: self.cache[k]["updated"])[:-CACHE_SIZE]:
                del self.cache[old]
        return rep

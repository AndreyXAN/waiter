"""
Проверка кабинета управляющего без интернета: поднимает кабинет на свободном порту с временной базой
и подставной iiko и проходит сценарии через API (приглашение, вход, отчёты, удаления, контроль, обновление).
Автообновление ставит новую версию кабинета управляющего, только если эта проверка прошла.

Запуск:  python3 check_manager.py
"""
import datetime
import hashlib
import http.client
import io
import json
import os
import secrets
import shutil
import sys
import tempfile
import threading
import urllib.error
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import manager          # noqa: E402
import reports          # noqa: E402

failed = []
total = 0


def check(cond, what):
    global total
    total += 1
    if not cond:
        failed.append(what)
        print("  НЕ ПРОЙДЕНО:", what)


class Client:
    def __init__(self, port):
        self.port = port
        self.cookie = ""

    def call(self, method, path, body=None, csrf=True):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        h = {}
        if self.cookie:
            h["Cookie"] = self.cookie
        if csrf and method != "GET":
            h["X-Manager"] = "1"
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        c.request(method, "/manager/api/" + path, body=data, headers=h)
        r = c.getresponse()
        payload = r.read()
        sc = r.getheader("Set-Cookie")
        if sc:
            val = sc.split(";")[0]
            self.cookie = "" if val.endswith("=") else val
        try:
            payload = json.loads(payload)
        except ValueError:
            pass
        c.close()
        return r.status, payload


# Каждый день одинаковый: строки разделов (без даты), как их вернула бы iiko.
DAY = {
    "totals": [{"DishDiscountSumInt": 1000, "DishSumInt": 1300, "DiscountSum": 300, "UniqOrderId.OrdersCount": 4, "GuestNum": 5}],
    "hours": [{"HourOpen": "12", "DishDiscountSumInt": 600, "UniqOrderId.OrdersCount": 2, "GuestNum": 3},
              {"HourOpen": "19", "DishDiscountSumInt": 400, "UniqOrderId.OrdersCount": 2, "GuestNum": 2}],
    "dishes": [{"DishName": "Чай", "DishDiscountSumInt": 300, "DishAmountInt": 6},
               {"DishName": "Борщ", "DishDiscountSumInt": 700, "DishAmountInt": 3}],
    "waiters": [{"OrderWaiter.Name": "Мария", "DishDiscountSumInt": 600, "UniqOrderId.OrdersCount": 2, "GuestNum": 3, "DiscountSum": 0},
                {"OrderWaiter.Name": "Вика_1000041747", "DishDiscountSumInt": 400, "UniqOrderId.OrdersCount": 2, "GuestNum": 2, "DiscountSum": 300}],
    "pay": [{"PayTypes": "Наличные", "DishDiscountSumInt": 400, "UniqOrderId.OrdersCount": 2},
            {"PayTypes": "Банковские карты", "DishDiscountSumInt": 600, "UniqOrderId.OrdersCount": 2}],
    "pay_waiter": [{"OrderWaiter.Name": "Мария", "PayTypes": "Наличные", "DishDiscountSumInt": 150},
                   {"OrderWaiter.Name": "Мария", "PayTypes": "Банковские карты", "DishDiscountSumInt": 450},
                   {"OrderWaiter.Name": "Вика_1000041747", "PayTypes": "Наличные", "DishDiscountSumInt": 250},
                   {"OrderWaiter.Name": "Вика_1000041747", "PayTypes": "Банковские карты", "DishDiscountSumInt": 150}],
    "discounts": [{"OrderDiscount.Type": "Скидка 99%", "DiscountSum": 300, "UniqOrderId.OrdersCount": 1},
                  {"OrderDiscount.Type": "Пустая", "DiscountSum": 0, "UniqOrderId.OrdersCount": 0}],
    "orders": [
        {"OrderNum": 1, "TableNum": 5, "OrderWaiter.Name": "Мария", "AuthUser": None, "Cashier": "Мария",
         "OrderDiscount.Type": None, "PayTypes": "Наличные", "OrderTime.PrechequeLength": 20,
         "DishDiscountSumInt": 600, "DishSumInt": 600, "DiscountSum": 0},
        {"OrderNum": 2, "TableNum": 7, "OrderWaiter.Name": "Вика_1000041747", "AuthUser": "Вика_1000041747",
         "Cashier": "Вика_1000041747", "OrderDiscount.Type": "Скидка 99%", "PayTypes": "(без оплаты)",
         "OrderTime.PrechequeLength": 5, "DishDiscountSumInt": 0, "DishSumInt": 300, "DiscountSum": 300},
        {"OrderNum": 3, "TableNum": 8, "OrderWaiter.Name": "Мария", "AuthUser": None, "Cashier": "Мария",
         "OrderDiscount.Type": None, "PayTypes": "Наличные", "OrderTime.PrechequeLength": 240,
         "DishDiscountSumInt": 400, "DishSumInt": 400, "DiscountSum": 0}],
    "deleted": [
        {"OrderNum": 1, "TableNum": 5, "OrderWaiter.Name": "Мария", "WaiterName": "Мария", "AuthUser": "Вика_1000041747",
         "RemovalType": "Без списания", "DeletionComment": "гость передумал", "DishName": "Стейк",
         "DishServicePrintTime": "2026-10-01T19:05:00", "DeletedWithWriteoff": "DELETED_WITHOUT_WRITEOFF",
         "DishSumInt": 2000, "DishAmountInt": 1},
        {"OrderNum": 2, "TableNum": 7, "OrderWaiter.Name": "Вика_1000041747", "WaiterName": "Вика_1000041747",
         "AuthUser": "Вика_1000041747", "RemovalType": None, "DeletionComment": None, "DishName": "Виски 50 мл",
         "DishServicePrintTime": None, "DeletedWithWriteoff": "DELETED_WITHOUT_WRITEOFF", "DishSumInt": 500, "DishAmountInt": 2},
        {"OrderNum": 2, "TableNum": 7, "OrderWaiter.Name": "Вика_1000041747", "WaiterName": "Вика_1000041747",
         "AuthUser": "Вика_1000041747", "RemovalType": "Со списанием", "DeletionComment": None, "DishName": "Суп",
         "DishServicePrintTime": "2026-10-01T13:00:00", "DeletedWithWriteoff": "DELETED_WITH_WRITEOFF",
         "DishSumInt": 100, "DishAmountInt": 1}],
    "deleted_orders": [{"OrderNum": 9, "TableNum": 1, "OrderWaiter.Name": "Мария", "Cashier": "Мария", "RemovalType": None,
                        "PrechequeTime": "2026-10-01T20:00:00", "DishSumInt": 700}],
    "storno": [{"OrderNum": 4, "TableNum": 3, "OrderWaiter.Name": "Мария", "Cashier": "Вика_1000041747",
                "AuthUser": "Вика_1000041747", "PayTypes": "Наличные", "DishDiscountSumInt": 0},
               {"OrderNum": 4, "TableNum": 3, "OrderWaiter.Name": "Мария", "Cashier": "Вика_1000041747",
                "AuthUser": "Вика_1000041747", "PayTypes": "Банковские карты", "DishDiscountSumInt": 0}],
}


class FakeIikoServer:
    """Подставной сервер iiko (resto API): вход, OLAP-отчёт, выход; записывает, что у него спрашивали."""

    def __init__(self):
        self.paths = []
        self.password_ok = True

    def __call__(self, req, timeout=None):
        u = urlparse(req.full_url)
        path = u.path.split("/resto/api", 1)[1]
        q = parse_qs(u.query)
        self.paths.append(path)
        if path == "/auth":
            if not self.password_ok:
                raise urllib.error.HTTPError(req.full_url, 401, "err", {}, io.BytesIO(b"Wrong login or password"))
            assert q.get("pass") == [hashlib.sha1("пароль".encode()).hexdigest()], "пароль не как SHA1"
            return io.BytesIO(b"key-1")
        assert q.get("key") == ["key-1"], "запрос без ключа сессии"
        if path == "/logout":
            return io.BytesIO(b"")
        body = json.loads(req.data)
        rows, aggs, flt = body["groupByRowFields"], body["aggregateFields"], body["filters"]
        section = next(s for s, (fields, a, f) in reports.QUERIES.items()
                       if ["OpenDate.Typed"] + fields == rows and a == aggs and all(flt.get(k) == v for k, v in f.items()))
        d = datetime.date.fromisoformat(flt["OpenDate.Typed"]["from"])
        end = datetime.date.fromisoformat(flt["OpenDate.Typed"]["to"])
        data = []
        while d <= end:
            data += [dict(r, **{"OpenDate.Typed": d.isoformat() + "T00:00:00"}) for r in DAY[section]]
            d += datetime.timedelta(days=1)
        return io.BytesIO(json.dumps({"data": data}).encode())


def main():
    tmp = tempfile.mkdtemp(prefix="manager-check-")
    try:
        srv = manager.make_server("127.0.0.1", 0, tmp)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        run(srv.server_address[1])
        srv.shutdown()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("Пройдено: %d из %d" % (total - len(failed), total))
    sys.exit(1 if failed else 0)


def internal(port, method, what, body=None, token="wrong-token", fwd=False):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    h = {"Content-Type": "application/json", "X-Access-Internal": token}
    if fwd:
        h["X-Forwarded-For"] = "1.2.3.4"
    c.request(method, "/manager/internal/" + what, body=json.dumps(body).encode() if body is not None else None, headers=h)
    r = c.getresponse()
    data = r.read()
    c.close()
    try:
        return r.status, json.loads(data)
    except ValueError:
        return r.status, data


def check_internal(port):
    """Кабинет ресторана управляет входом сюда: /internal/ только с этой машины и с общим секретом."""
    print("Доступ из кабинета ресторана")
    manager.ACCESS_TOKEN = ""
    check(internal(port, "GET", "users")[0] == 404, "без настроенного секрета адреса /internal/ нет")
    manager.ACCESS_TOKEN = tok = "access-token-1"
    check(internal(port, "GET", "users")[0] == 404 and internal(port, "GET", "users", token=tok, fwd=True)[0] == 404,
          "чужой секрет и запрос через Caddy не пускают")
    st, r = internal(port, "GET", "users", token=tok)
    check(st == 200 and [u["email"] for u in r["users"]] == ["boss@example.com"] and r["users"][0]["seen"]
          and "pw_hash" not in json.dumps(r), "список: кто входит и когда входил, без паролей")
    st, r = internal(port, "POST", "invite", {"email": "boss@example.com", "base": "https://embiant.ru"}, token=tok)
    check(st == 200 and r["link"].startswith("https://embiant.ru/manager/#invite="), "новая ссылка входа")
    who = Client(port)
    st, _ = who.call("POST", "invite/accept", {"token": r["link"].split("#invite=")[1], "name": "Андрей", "password": "новый-пароль-упр"})
    st2, _ = who.call("POST", "login", {"email": "boss@example.com", "password": "очень-надёжный-1"})
    check(st == 200 and st2 == 401, "по новой ссылке задан новый пароль, старый не подходит")
    st, r = internal(port, "POST", "invite", {"email": "deputy@example.com"}, token=tok)
    internal(port, "POST", "cancel", {"email": "deputy@example.com"}, token=tok)
    check(not internal(port, "GET", "users", token=tok)[1]["invites"], "приглашение отменено")
    st, r = internal(port, "POST", "invite", {"email": "deputy@example.com"}, token=tok)
    dep = Client(port)
    dep.call("POST", "invite/accept", {"token": r["link"].split("#invite=")[1], "name": "Зам", "password": "пароль-зама-1"})
    check(dep.call("GET", "me")[0] == 200, "приглашённый вошёл")
    st, r = internal(port, "POST", "remove", {"email": "deputy@example.com"}, token=tok)
    check(st == 200 and r["user"] and dep.call("GET", "me")[0] == 401, "убрать доступ: вход закрыт сразу")


def run(port):
    db = manager.db
    boss, stranger = Client(port), Client(port)

    print("Вход по приглашению")
    st, _ = boss.call("GET", "me")
    check(st == 401, "без входа кабинет закрыт")
    st, _ = stranger.call("GET", "report?from=2026-10-01&to=2026-10-02")
    check(st == 401, "без входа отчёты не отдаются")
    token = db.invite("boss@example.com", "Андрей")
    st, inv = boss.call("GET", "invite?token=" + token)
    check(st == 200 and inv == {"email": "boss@example.com", "name": "Андрей"}, "приглашение читается")
    st, _ = boss.call("POST", "invite/accept", {"token": token, "name": "Андрей", "password": "короткий"})
    check(st == 400, "короткий пароль не принимается")
    st, _ = boss.call("POST", "invite/accept", {"token": token, "name": "Андрей", "password": "очень-надёжный-1"}, csrf=False)
    check(st == 403, "без заголовка X-Manager запрос отклонён")
    st, _ = boss.call("POST", "invite/accept", {"token": token, "name": "Андрей", "password": "очень-надёжный-1"})
    check(st == 200 and boss.cookie, "приглашение принято, вход выполнен")
    st, _ = stranger.call("POST", "invite/accept", {"token": token, "name": "Чужой", "password": "очень-надёжный-2"})
    check(st == 404, "приглашение одноразовое")
    st, me = boss.call("GET", "me")
    check(st == 200 and me["name"] == "Андрей" and not me["iiko"], "кабинет знает, что iiko не настроена")
    st, _ = boss.call("POST", "logout")
    st, _ = boss.call("GET", "me")
    check(st == 401, "после выхода сессия закрыта")
    st, _ = boss.call("POST", "login", {"email": "boss@example.com", "password": "неверный"})
    check(st == 401, "неверный пароль не пускает")
    st, _ = boss.call("POST", "login", {"email": "BOSS@example.com ", "password": "очень-надёжный-1"})
    check(st == 200, "вход по почте и паролю")
    st, _ = boss.call("POST", "login", {"email": "boss@example.com", "password": " очень-надёжный-1 "})
    check(st == 200, "пробелы по краям пароля (клавиатура телефона) не мешают входу")

    check_internal(port)
    st, _ = boss.call("POST", "login", {"email": "boss@example.com", "password": "новый-пароль-упр"})

    print("Отчёты из iiko: только чтение")
    check(reports.from_env({"IIKO_SERVER_URL": "https://x/resto"}) is None, "без логина iiko отчёты выключены")
    srv = reports.from_env({"IIKO_SERVER_URL": "https://iiko.test/resto/", "IIKO_SERVER_LOGIN": "api_reports",
                            "IIKO_SERVER_PASSWORD": "пароль"})
    check(srv and srv.url == "https://iiko.test/resto/api", "настройки iiko читаются из окружения")
    fake = FakeIikoServer()
    srv.opener = fake
    for path in ("/v2/entities/products/update", "/documents/import/incomingInvoice", "/employees/save"):
        try:
            srv.call("POST", path, {})
            refused = False
        except reports.WriteRefused:
            refused = True
        check(refused, "запрос %s в iiko не отправляется" % path)
    check(fake.paths == [], "отказанные запросы до iiko не дошли")
    write_words = ("import", "update", "save", "create", "delete", "remove", "edit", "add", "set", "close", "change")
    check(not [p for p in reports.READ_ONLY_PATHS if any(w in p.lower() for w in write_words)],
          "в списке адресов iiko только чтение")
    manager.IIKO = srv

    print("Сводка")
    st, r = boss.call("GET", "report?from=2026-10-01&to=2026-10-02")
    t = r.get("totals", {}) if st == 200 else {}
    check(st == 200 and t == {"revenue": 2000, "full": 2600, "discount": 600, "orders": 8, "guests": 10,
                              "avg_check": 250, "per_guest": 200}, "итоги: средний чек как в iiko (выручка / заказы)")
    check(st == 200 and r["prev_period"] == {"from": "2026-09-29", "to": "2026-09-30"} and r["prev_totals"]["revenue"] == 2000,
          "итоги прошлого периода той же длины")
    check(st == 200 and [d["date"] for d in r["daily"]] == ["2026-10-01", "2026-10-02"], "выручка по дням")
    check(st == 200 and r["hours"] == [{"hour": 12, "revenue": 1200, "orders": 4, "guests": 6},
                                       {"hour": 19, "revenue": 800, "orders": 4, "guests": 4}], "загрузка по часам")
    check(st == 200 and [(d["name"], d["qty"]) for d in r["dishes"]] == [("Борщ", 6), ("Чай", 12)], "блюда по выручке")
    w = {x["name"]: x for x in r.get("waiters", [])}
    check(st == 200 and set(w) == {"Мария", "Вика"} and w["Мария"]["avg_check"] == 300 and w["Мария"]["cash_share"] == 25
          and w["Вика"]["cash_share"] == 62.5, "официанты: имя без номера карты, средний чек, доля наличных")
    check(st == 200 and [x["name"] for x in r["discounts"]] == ["Скидка 99%"], "скидки по типам, пустые не показываются")

    print("Удаления")
    d = r.get("deleted", {})
    check(st == 200 and d["items_total"] == 6 and d["sum"] == 5200 and d["kitchen_sum"] == 4000 and d["writeoff_sum"] == 200,
          "удалённые блюда: всего, после кухни без списания, со списанием")
    first = d["items"][0] if st == 200 else {}
    check(first == {"date": "2026-10-01", "num": 1, "table": 5, "waiter": "Мария", "auth": "Вика", "reason": "Без списания",
                    "comment": "гость передумал", "dish": "Стейк", "qty": 1, "sum": 2000, "kitchen": True, "writeoff": False},
          "у удаления видно заказ, стол, кто удалил, кто подтвердил, причину и был ли на кухне")
    check(st == 200 and len(d["orders"]) == 2 and d["orders_sum"] == 1400 and d["orders"][0]["precheque"],
          "удалённые заказы целиком, с отметкой о пречеке")

    print("Контроль")
    c = r.get("control", {})
    a = {x["name"]: x for x in c.get("approvers", [])}
    check(st == 200 and a["Вика"]["count"] == 6 and a["Вика"]["share"] == 100 and a["Вика"]["self"] == 4
          and a["Вика"]["self_sum"] == 1200, "видно, кто подтверждает удаления и сколько «сам себе»")
    check(st == 200 and c["storno_count"] == 2 and c["storno_by_cashier"] == [{"name": "Вика", "count": 2}]
          and c["storno"][0]["pay"] == "Банковские карты, Наличные", "возвраты чеков по кассирам, видно смену оплаты")
    check(st == 200 and c["comps_count"] == 2 and c["comps_sum"] == 600 and c["comps"][0]["num"] == 2,
          "заказы без оплаты и с большой скидкой")
    check(st == 200 and c["long_open_count"] == 2 and c["long_open"][0]["minutes"] == 240 and c["orders_total"] == 6,
          "заказы, долго открытые после пречека")
    check(st == 200 and len(c["kitchen"]) == 2 and c["kitchen_sum"] == 4000, "удалённые после кухни без списания")

    print("Хранение дней и «Обновить данные»")
    check(fake.paths == ["/auth"] + ["/v2/reports/olap"] * len(reports.QUERIES) + ["/logout"],
          "один вход в iiko на весь отчёт и выход после него (лицензия освобождается)")
    st, _ = boss.call("GET", "report?from=2026-10-01&to=2026-10-02")
    check(st == 200 and fake.paths.count("/auth") == 1, "прошедшие дни берутся из кабинета, в iiko повторно не ходим")
    st, _ = boss.call("GET", "report?from=2026-10-01&to=2026-10-02&refresh=1")
    check(st == 200 and fake.paths.count("/auth") == 2, "«Обновить данные» забирает период из iiko заново")
    st, r = boss.call("GET", "report?from=2026-10-01&to=2026-10-02&refresh=1")
    check(st == 429 and "Повторите" in r.get("error", ""), "обновлять можно не чаще раза в минуту (лицензия iiko)")
    manager.last_refresh[0] = 0
    check(all(p in reports.READ_ONLY_PATHS for p in fake.paths), "в iiko ушли только вход, отчёты и выход")

    st, _ = boss.call("GET", "report?from=yesterday&to=2026-10-02")
    check(st == 400, "неверная дата отклоняется")
    st, _ = boss.call("GET", "report?from=2025-01-01&to=2026-10-02")
    check(st == 400, "слишком длинный период отклоняется")
    fake.password_ok = False
    st, r = boss.call("GET", "report?from=2026-08-01&to=2026-08-01")
    check(st == 502 and "не пустила" in r.get("error", ""), "неверный пароль iiko показывается понятным текстом")

    print("Игра-тренажёр (база игры, только чтение)")
    check_quiz(boss)

    print("Доступ")
    check(db.remove("boss@example.com"), "доступ убирается")
    st, _ = boss.call("GET", "me")
    check(st == 401, "убранный пользователь выходит на всех устройствах")
    manager.IIKO = None


def check_quiz(boss):
    """Вкладка «Игра»: таблица месяца, прошлые месяцы и разбор игры из базы игры (quiz/)."""
    manager.QUIZ_DB = os.path.join(tempfile.gettempdir(), "нет-игры", "quiz.db")
    st, r = boss.call("GET", "quiz")
    check(st == 404 and "не установлена" in r.get("error", ""), "игра не установлена — понятное сообщение")
    folder = next((f for f in (os.environ.get("QUIZ_DIR"), os.path.join(HERE, "..", "quiz"),
                                    "/var/lib/waiter-deploy/repo/quiz", "/opt/waiter/quiz")
                   if f and os.path.exists(os.path.join(f, "rating.py"))), None)
    if not folder:
        print("  (папки игры рядом нет — остальное про игру проверяет quiz/check_quiz.py)")
        return
    manager.QUIZ_DIR = folder
    sys.path.insert(0, folder)
    import quiz
    tmp = tempfile.mkdtemp(prefix="mgr-quiz-")
    try:
        q = quiz.Db(os.path.join(tmp, "quiz.db"))
        anna, oleg = q.player_for("e-anna", "Анна"), q.player_for("e-oleg", "Олег")
        now = datetime.datetime.now()
        month = now.strftime("%Y-%m")
        for pid, score, mon, status in ((anna, 70, month, "done"), (anna, 90, month, "done"), (oleg, 80, month, "done"),
                                        (oleg, 100, "2026-01", "done"), (oleg, 0, "", "active")):
            gid = q.run("INSERT INTO games (player_id, status, month, started, finished, score) VALUES (?, ?, ?, ?, ?, ?)",
                        pid, status, mon, 1, 2, score).lastrowid
            q.run("INSERT INTO answers (game_id, n, kind, dish, question, card, keys, example, heard, graded, score, review) "
                  "VALUES (?, 1, 'price', 'Борщ', 'Сколько стоит «Борщ»?', '', '[]', '', 'Четыреста', 1, ?, ?)",
                  gid, score // 10, json.dumps({"missed": "Цена 450 рублей.", "example": "Борщ стоит 450 рублей."}))
        q.conn.close()
        manager.QUIZ_DB = os.path.join(tmp, "quiz.db")
        st, r = boss.call("GET", "quiz")
        check(st == 200 and [(x["name"], x["best"], x["avg"], x["games"]) for x in r["table"]] == [("Анна", 90, 80, 2), ("Олег", 80, 80, 1)],
              "таблица месяца: лучший, средний, число игр")
        check(r["months"][0] == month and "2026-01" in r["months"] and len(r["games"]) == 3, "прошлые месяцы и игры месяца")
        st, r = boss.call("GET", "quiz?month=2026-01")
        check(st == 200 and [x["name"] for x in r["table"]] == ["Олег"], "прошлый месяц открывается")
        gid = r["games"][0]["id"]
        st, r = boss.call("GET", "quiz?game=%d" % gid)
        check(st == 200 and r["answers"][0]["review"]["example"].startswith("Борщ"), "разбор игры открывается")
        st, r = boss.call("GET", "quiz?game=5")
        check(st == 404, "незаконченная игра не показывается")
        st, _ = boss.call("GET", "quiz?month=2026-1x")
        check(st == 400, "неверный месяц отклоняется")
        st, _ = Client(boss.port).call("GET", "quiz")
        check(st == 401, "результаты игры — только после входа")

        if not hasattr(quiz, "INTERNAL_TOKEN"):
            print("  (игра в %s старее приглашений из кабинета — их проверяет quiz/check_quiz.py)" % folder)
            return
        manager.QUIZ_TOKEN = ""
        st, r = boss.call("GET", "quiz/staff")
        check(st == 503 and "установку игры" in r.get("error", ""), "приглашения без секрета — понятное сообщение")
        quiz.STAFF = [{"id": "e-anna", "name": "Смирнова Анна", "role": "Официант"}]
        quiz.INTERNAL_TOKEN = manager.QUIZ_TOKEN = secrets.token_hex(16)
        srv = quiz.make_server("127.0.0.1", 0, data=os.path.join(tmp, "game"), start_worker=False)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        manager.QUIZ_URL = "http://127.0.0.1:%d" % srv.server_address[1]
        try:
            st, r = boss.call("GET", "quiz/staff")
            check(st == 200 and r["staff"] == [{"id": "e-anna", "name": "Смирнова Анна", "role": "Официант", "state": ""}],
                  "сотрудники iiko для приглашения")
            st, _ = boss.call("POST", "quiz/invite", {"id": "e-anna"}, csrf=False)
            check(st == 403, "приглашение без заголовка X-Manager отклоняется")
            st, r = boss.call("POST", "quiz/invite", {"id": "e-anna"})
            check(st == 200 and "/quiz/#invite=" in r["link"], "управляющий получает ссылку-приглашение")
            st, r = boss.call("POST", "quiz/invite", {"id": "нет"})
            check(st == 404, "приглашение только сотруднику из iiko")
            st, r = boss.call("POST", "quiz/remove", {"id": "e-anna"})
            check(st == 200, "игрока можно убрать")
            if hasattr(quiz, "GOLD_MIN"):
                check_gold(boss, quiz)
            else:
                print("  (игра в %s старее образцов для Кати — их проверяет quiz/check_quiz.py)" % folder)
        finally:
            srv.shutdown()
            srv.server_close()
            quiz.db.conn.close()
            quiz.STAFF = None
            quiz.INTERNAL_TOKEN = manager.QUIZ_TOKEN = ""
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def check_gold(boss, quiz):
    """Образцы для Кати: управляющий подтверждает хороший ответ официанта (через службу игры)."""
    pid = quiz.db.player_for("e-anna", "Смирнова Анна")
    gid = quiz.db.run("INSERT INTO games (player_id, status, month, started, finished, score) VALUES (?, 'done', ?, 1, 2, 90)",
                      pid, datetime.datetime.now().strftime("%Y-%m")).lastrowid
    quiz.db.run("INSERT INTO answers (game_id, n, kind, dish, question, card, keys, example, heard, graded, score, review) "
                "VALUES (?, 1, 'price', 'Борщ', 'Сколько стоит «Борщ»?', 'Борщ, цена 450 рублей', '[]', '', "
                "'ну борщ стоит 450 рублей, советую со сметаной', 1, 9, '{}')", gid)
    st, r = boss.call("GET", "quiz/gold")
    check(st == 200 and [(c["dish"], c["score"]) for c in r["candidates"]] == [("Борщ", 9)] and r["gold"] == [],
          "образцы для Кати: хороший ответ ждёт решения управляющего")
    st, _ = boss.call("POST", "quiz/gold/add", {"game_id": gid, "n": 1, "text": "Борщ стоит 450 рублей."}, csrf=False)
    check(st == 403, "«В эталон» без заголовка X-Manager отклоняется")
    st, r = boss.call("POST", "quiz/gold/add", {"game_id": gid, "n": 1, "text": "Борщ стоит 500 рублей."})
    check(st == 400 and "карточк" in r.get("error", ""), "образец с неверной ценой не принимается")
    st, _ = boss.call("POST", "quiz/gold/add", {"game_id": gid, "n": 1, "text": "Борщ стоит 450 рублей, советую со сметаной."})
    st2, r = boss.call("GET", "quiz/gold")
    check(st == st2 == 200 and r["candidates"] == [] and [g["text"] for g in r["gold"]] ==
          ["Борщ стоит 450 рублей, советую со сметаной."], "«В эталон» с поправленным текстом")
    st, _ = boss.call("POST", "quiz/gold/remove", {"id": r["gold"][0]["id"]})
    st2, r = boss.call("GET", "quiz/gold")
    check(st == 200 and r["gold"] == [], "образец можно убрать")


if __name__ == "__main__":
    main()

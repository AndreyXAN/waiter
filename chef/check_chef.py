"""
Проверка кабинета шефа без интернета: поднимает кабинет на свободном порту с временной базой, подставной iiko,
подставным ИИ и подставным распознаванием речи и проходит сценарии через API (приглашение, вход, остатки,
вопросы текстом и голосом, разметка, поправка шефа). Автообновление ставит новую версию, только если проверка прошла.

Запуск:  python3 check_chef.py
"""
import hashlib
import http.client
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import urllib.error
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import brain            # noqa: E402
import chef             # noqa: E402
import speech           # noqa: E402
import stock            # noqa: E402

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

    def call(self, method, path, body=None, csrf=True, raw=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        h = {}
        if self.cookie:
            h["Cookie"] = self.cookie
        if csrf and method != "GET":
            h["X-Chef"] = "1"
        data = None
        if raw is not None:
            data = raw
            h["Content-Type"] = "application/octet-stream"
        elif body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        c.request(method, "/chef/api/" + path, body=data, headers=h)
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


KITCHEN, BAR = "st-kitchen", "st-bar"
PRODUCTS = [  # id, название (с двойным пробелом, как в iiko), тип, единица (iiko пишет её названием)
    ("p-salmon", "Лосось филе  ОХ 1,8-2,5 кг", "GOODS", "кг"),
    ("p-salmon2", "Серое филе лосося", "GOODS", "кг"),
    ("p-sudak", "Судак", "GOODS", "кг"),
    ("p-ribeye", "Рибай прайм", "GOODS", "кг"),
    ("p-wing", "Крыло куриное", "GOODS", "кг"),
    ("p-cream", "Сливки кулинарные", "GOODS", "л"),
    ("p-water", "Вода питьевая", "GOODS", "л"),
    ("p-sugar", "Сахар - песок", "GOODS", "кг"),
    ("p-pf", "Лосось для роллов ПФ", "PREPARED", "кг"),
    ("p-dish", "Тирамису", "DISH", "порц"),
    ("p-bar", "Лайм", "GOODS", "кг"),
]
BALANCE = [{"store": KITCHEN, "product": "p-salmon", "amount": 123.344, "sum": 1},
           {"store": KITCHEN, "product": "p-salmon2", "amount": 7.876, "sum": 1},
           {"store": KITCHEN, "product": "p-sudak", "amount": 2.0, "sum": 1},
           {"store": KITCHEN, "product": "p-ribeye", "amount": 15.844, "sum": 1},
           {"store": KITCHEN, "product": "p-wing", "amount": 14.81, "sum": 1},
           {"store": KITCHEN, "product": "p-cream", "amount": 78.769, "sum": 1},
           {"store": KITCHEN, "product": "p-water", "amount": -32.095, "sum": 1},
           {"store": KITCHEN, "product": "p-pf", "amount": 8.94, "sum": 1},
           {"store": KITCHEN, "product": "p-dish", "amount": -3, "sum": 1},
           {"store": BAR, "product": "p-bar", "amount": 7.792, "sum": 1}]
MOVES = [{"Product.Id": "p-sudak", "TransactionType": "SESSION_WRITEOFF", "Amount.Out": 14.0},   # 1 кг в день: 2 дня
         {"Product.Id": "p-salmon", "TransactionType": "SESSION_WRITEOFF", "Amount.Out": 28.0},
         {"Product.Id": "p-salmon", "TransactionType": "INVOICE", "Amount.Out": 0},
         {"Product.Id": "p-sugar", "TransactionType": "WRITEOFF", "Amount.Out": 1.0}]       # остатка нет, но расходуется


class FakeIiko:
    """Подставной сервер iiko (resto API); записывает, что у него спрашивали."""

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
        if path == "/corporation/stores":
            return io.BytesIO(("<corporateItemDtoes><corporateItemDto><id>%s</id><name>Склад кухня</name><type>STORE</type>"
                               "</corporateItemDto><corporateItemDto><id>%s</id><name>Склад Бар</name><type>STORE</type>"
                               "</corporateItemDto></corporateItemDtoes>" % (KITCHEN, BAR)).encode())
        if path == "/products":
            xml = "".join("<productDto><id>%s</id><parentId>g</parentId><name>%s</name><productType>%s</productType>"
                          "<mainUnit>%s</mainUnit></productDto>" % p for p in PRODUCTS)
            return io.BytesIO(("<productDtoes>%s</productDtoes>" % xml).encode())
        if path == "/v2/reports/balance/stores":
            assert q.get("timestamp"), "остатки без времени"
            return io.BytesIO(json.dumps(BALANCE).encode())
        if path == "/v2/reports/olap":
            body = json.loads(req.data)
            assert body["reportType"] == "TRANSACTIONS" and body["filters"]["Account.Name"]["values"] == ["Склад кухня"]
            return io.BytesIO(json.dumps({"data": MOVES}).encode())
        raise AssertionError("неизвестный адрес " + path)


class FakeLLM:
    """Подставная модель: отвечает по заготовкам; можно «сломать», чтобы проверить запасную."""

    def __init__(self, broken=False):
        self.broken = broken
        self.calls = []

    def _call_sync(self, system, user, max_tokens, temperature, model=None, timeout=None):
        self.calls.append(system[:20])
        if self.broken:
            raise OSError("нет связи")
        if system == brain.CLASSIFY_SYSTEM:
            kinds = {"Лосось": "рыба", "Серое": "рыба", "Судак": "рыба", "Рибай": "мясо", "Крыло": "птица",
                     "Сливки": "молочные и яйца", "Вода": "напитки", "Сахар": "кондитерское и сладкое"}
            out = []
            for line in user.splitlines():
                n, _, name = line.partition(". ")
                kind = next((v for k, v in kinds.items() if name.startswith(k)), None)
                if kind:
                    out.append("%s: %s" % (n, kind))
            return "\n".join(out)
        q = user.rsplit("ВОПРОС ШЕФА: ", 1)[1]
        ans = {"Что по рыбе?": {"виды": ["рыба"]},
               "Сколько сёмги?": {"товары": ["лосось филе ох 1,8-2,5 кг", "Серое филе лосося", "Лосось копчёный"]},
               "Есть утка?": {"не_найдено": ["утка"]},
               "Что в минусе?": {"фильтр": "минус"},
               "Что заканчивается?": {"фильтр": "мало"},
               "Чего мало из рыбы?": {"виды": ["рыба"], "фильтр": "мало"},
               "Какая погода?": {"непонятно": True},
               "Сколько рибая": {"товары": ["Рибай прайм"]}}.get(q, {})
        return "Вот запрос:\n```json\n" + json.dumps(ans, ensure_ascii=False) + "\n```"


def main():
    tmp = tempfile.mkdtemp(prefix="chef-check-")
    try:
        srv = chef.make_server("127.0.0.1", 0, tmp)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        run(srv.server_address[1])
        srv.shutdown()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("Пройдено: %d из %d" % (total - len(failed), total))
    sys.exit(1 if failed else 0)


def names_of(r):
    return [i["name"] for g in r.get("groups", []) for i in g["items"]]


def run(port):
    db = chef.db
    boss, stranger = Client(port), Client(port)
    chef.CACHE = False                      # iiko пока «не настроена»
    chef.BRAIN = brain.Brain([], log=lambda *a: None)

    print("Вход по приглашению")
    st, _ = boss.call("GET", "me")
    check(st == 401, "без входа кабинет закрыт")
    st, _ = stranger.call("GET", "stock")
    check(st == 401, "без входа остатки не отдаются")
    token = db.invite("chef@example.com", "Ольга")
    st, inv = boss.call("GET", "invite?token=" + token)
    check(st == 200 and inv == {"email": "chef@example.com", "name": "Ольга"}, "приглашение читается")
    st, _ = boss.call("POST", "invite/accept", {"token": token, "name": "Ольга", "password": "короткий"})
    check(st == 400, "короткий пароль не принимается")
    st, _ = boss.call("POST", "invite/accept", {"token": token, "name": "Ольга", "password": "очень-надёжный-1"}, csrf=False)
    check(st == 403, "без заголовка X-Chef запрос отклонён")
    st, _ = boss.call("POST", "invite/accept", {"token": token, "name": "Ольга", "password": "очень-надёжный-1"})
    check(st == 200 and boss.cookie, "приглашение принято, вход выполнен")
    st, _ = stranger.call("POST", "invite/accept", {"token": token, "name": "Чужой", "password": "очень-надёжный-2"})
    check(st == 404, "приглашение одноразовое")
    st, me = boss.call("GET", "me")
    check(st == 200 and me["name"] == "Ольга" and not me["iiko"] and me["kinds"] == brain.KINDS,
          "кабинет знает, что iiko не настроена, и отдаёт список видов")
    st, _ = boss.call("POST", "logout")
    st, _ = boss.call("GET", "me")
    check(st == 401, "после выхода сессия закрыта")
    st, _ = boss.call("POST", "login", {"email": "chef@example.com", "password": "неверный"})
    check(st == 401, "неверный пароль не пускает")
    st, _ = boss.call("POST", "login", {"email": "CHEF@example.com ", "password": " очень-надёжный-1 "})
    check(st == 200, "вход по почте и паролю, пробелы по краям не мешают")

    print("iiko: только чтение")
    check(stock.from_env({"IIKO_SERVER_URL": "https://x/resto"}) is None, "без логина iiko остатки выключены")
    srv = stock.from_env({"IIKO_SERVER_URL": "https://iiko.test/resto/", "IIKO_SERVER_LOGIN": "api_reports",
                          "IIKO_SERVER_PASSWORD": "пароль"})
    check(srv and srv.url == "https://iiko.test/resto/api" and srv.store == "Склад кухня", "настройки iiko из окружения")
    fake = FakeIiko()
    srv.opener = fake
    for path in ("/v2/entities/products/update", "/documents/import/incomingInvoice", "/v2/documents/writeoff"):
        try:
            srv.call("POST", path, {})
            refused = False
        except stock.WriteRefused:
            refused = True
        check(refused, "запрос %s в iiko не отправляется" % path)
    check(fake.paths == [], "отказанные запросы до iiko не дошли")
    write_words = ("import", "update", "save", "create", "delete", "remove", "edit", "add", "set", "close", "change")
    check(not [p for p in stock.READ_ONLY_PATHS if any(w in p.lower() for w in write_words)],
          "в списке адресов iiko только чтение")
    chef.CACHE = stock.Cache(srv)
    llm = FakeLLM()
    chef.BRAIN = brain.Brain([("Подставная", llm, "m")], log=lambda *a: None)

    print("Остатки склада кухни")
    st, r = boss.call("GET", "stock")
    items = {i["name"]: i for i in r.get("items", [])} if st == 200 else {}
    check(st == 200 and r["store"] == "Склад кухня", "остатки отдаются по складу кухни")
    check("Лайм" not in items, "товары бара в кабинет шефа не попадают")
    check("Тирамису" not in items, "блюда меню (учётные остатки) не показываются")
    check("Лосось филе ОХ 1,8-2,5 кг" in items, "двойные пробелы в названиях iiko убраны")
    check("Лосось для роллов ПФ" in items, "заготовки (ПФ) показываются")
    check(items.get("Сахар - песок", {}).get("state") == "zero", "товар без остатка, но с расходом виден как «нет»")
    check(items.get("Вода питьевая", {}).get("state") == "minus", "минус в учёте помечен")
    s = items.get("Судак", {})
    check(s.get("days") == 2.0 and s.get("state") == "low" and s.get("unit") == "кг", "судак: хватит на 2 дня — «мало», в кг")
    check(items.get("Рибай прайм", {}).get("days") is None and items["Рибай прайм"]["state"] == "ok",
          "без расхода за 14 дней «хватит на» не считается")
    check(items.get("Лосось филе ОХ 1,8-2,5 кг", {}).get("days") == 61.7, "лосось: 123,3 кг при 2 кг в день")
    check(fake.paths == ["/auth", "/corporation/stores", "/products", "/v2/reports/balance/stores",
                         "/v2/reports/olap", "/logout"], "один вход в iiko на всё и выход после него (лицензия)")
    check(all(p in stock.READ_ONLY_PATHS for p in fake.paths), "в iiko ушли только запросы на чтение")

    print("Разметка по видам")
    for _ in range(50):                      # разметка идёт в фоне: ждём, пока закончится
        if chef.classifying.acquire(timeout=0.1):
            chef.classifying.release()
            if db.kinds():
                break
    kinds = db.kinds()
    check(kinds.get("p-sudak") == "рыба" and kinds.get("p-ribeye") == "мясо" and kinds.get("p-wing") == "птица",
          "ИИ разложил товары по видам")
    check(kinds.get("p-cream") == "молочное и яйца", "«молочные и яйца» от модели приведено к своему виду")
    st, r = boss.call("GET", "stock")
    check(st == 200 and len(fake.paths) == 6, "повторный показ в течение 5 минут — без похода в iiko")
    check(st == 200 and {i["name"]: i["kind"] for i in r["items"]}.get("Судак") == "рыба", "вид товара в остатках")
    calls = len(llm.calls)
    st, _ = boss.call("GET", "stock")
    check(len(llm.calls) == calls, "размеченные товары повторно в ИИ не отправляются")

    print("Вопросы шефа")
    st, r = boss.call("POST", "ask", {"question": "Что по рыбе?"})
    check(st == 200 and set(names_of(r)) == {"Лосось филе ОХ 1,8-2,5 кг", "Серое филе лосося", "Судак", "Лосось для роллов ПФ"}
          and r["groups"][0]["kind"] == "рыба", "«что по рыбе?» — вся рыба склада")
    st, r = boss.call("POST", "ask", {"question": "Сколько сёмги?"})
    check(st == 200 and names_of(r) == ["Лосось филе ОХ 1,8-2,5 кг", "Серое филе лосося"],
          "сёмга = лосось; название с другим регистром и пробелами узнаётся")
    check(st == 200 and r["missing"] == ["Лосось копчёный"], "придуманный моделью товар не показан, а назван отсутствующим")
    amounts = [i["amount"] for g in r.get("groups", []) for i in g["items"]]
    check(amounts == [123.344, 7.876], "количество — из iiko")
    st, r = boss.call("POST", "ask", {"question": "Есть утка?"})
    check(st == 200 and r["count"] == 0 and r["missing"] == ["утка"], "утки нет — так и сказано")
    st, r = boss.call("POST", "ask", {"question": "Что в минусе?"})
    check(st == 200 and set(names_of(r)) == {"Вода питьевая", "Сахар - песок"}, "что в минусе — по всему складу")
    st, r = boss.call("POST", "ask", {"question": "Чего мало из рыбы?"})
    check(st == 200 and names_of(r) == ["Судак"], "чего мало из рыбы — только судак")
    st, r = boss.call("POST", "ask", {"question": "Что заканчивается?"})
    check(st == 200 and set(names_of(r)) == {"Судак", "Сахар - песок"} and "Ещё 1 в минусе" in r["note"],
          "«что заканчивается» — мало и закончилось; минус в учёте отдельно, с подсказкой")
    st, r = boss.call("POST", "ask", {"question": "Какая погода?"})
    check(st == 200 and r["count"] == 0 and "только про остатки" in r["note"], "посторонний вопрос — вежливый отказ")
    st, _ = boss.call("POST", "ask", {"question": "  "})
    check(st == 400, "пустой вопрос не принимается")
    asked = db.all("SELECT question, found FROM asks ORDER BY id")
    check(len(asked) == 7 and asked[0]["question"] == "Что по рыбе?", "вопросы сохраняются в журнале кабинета")

    print("Запасная модель и работа без ИИ")
    good = FakeLLM()
    chef.BRAIN = brain.Brain([("Сломанная", FakeLLM(broken=True), "a"), ("Запасная", good, "b")], log=lambda *a: None)
    st, r = boss.call("POST", "ask", {"question": "Сколько рибая"})
    check(st == 200 and names_of(r) == ["Рибай прайм"] and r["model"] == "Запасная", "первая модель молчит — отвечает вторая")
    chef.BRAIN = brain.Brain([("Сломанная", FakeLLM(broken=True), "a")], log=lambda *a: None)
    st, r = boss.call("POST", "ask", {"question": "сколько осталось сливок"})
    check(st == 200 and names_of(r) == ["Сливки кулинарные"] and r["model"] == "", "без ИИ — поиск по словам вопроса")
    st, r = boss.call("POST", "ask", {"question": "сколько сёмги"})
    check(st == 200 and "Серое филе лосося" in names_of(r), "без ИИ сёмга тоже находится как лосось")
    st, r = boss.call("POST", "ask", {"question": "что у нас в минусе"})
    check(st == 200 and set(names_of(r)) == {"Вода питьевая", "Сахар - песок"}, "без ИИ «в минусе» тоже работает")
    chef.BRAIN = brain.Brain([("Подставная", llm, "m")], log=lambda *a: None)

    print("Голос")
    heard = []
    chef.RECOGNIZE = lambda pcm, rate: heard.append((len(pcm), rate)) or "Что по рыбе?"
    old = os.environ.get("YC_API_KEY")
    os.environ["YC_API_KEY"] = "тест"
    pcm = b"\x00\x01" * chef.RATE                       # 1 секунда звука
    st, r = boss.call("POST", "ask-voice", raw=pcm)
    check(st == 200 and r["heard"] == "Что по рыбе?" and "Судак" in names_of(r), "вопрос голосом распознан и отвечен")
    check(heard == [(len(pcm), 16000)], "в распознавание ушёл весь звук, 16 кГц")
    st, _ = boss.call("POST", "ask-voice", raw=b"\x00\x00" * 100)
    check(st == 400, "слишком короткая запись отклоняется")
    st, r = boss.call("POST", "ask-voice", raw=b"\x00" * (chef.MAX_AUDIO + 2))
    check(st == 413, "слишком длинная запись отклоняется")
    chef.RECOGNIZE = lambda pcm, rate: ""
    st, r = boss.call("POST", "ask-voice", raw=pcm)
    check(st == 422 and "расслышал" in r.get("error", ""), "тишина — просьба повторить")

    def fail(pcm, rate):
        raise speech.SpeechError("Распознавание речи не ответило: нет связи")
    chef.RECOGNIZE = fail
    st, r = boss.call("POST", "ask-voice", raw=pcm)
    check(st == 502 and "не ответило" in r.get("error", ""), "ошибка распознавания показывается понятно")
    os.environ.pop("YC_API_KEY")
    st, me = boss.call("GET", "me")
    check(st == 200 and me["voice"] is False, "без ключа Яндекса голос выключен")
    st, r = boss.call("POST", "ask-voice", raw=pcm)
    check(st == 400 and "текстом" in r.get("error", ""), "без ключа — просьба спросить текстом")
    if old is not None:
        os.environ["YC_API_KEY"] = old
    chef.RECOGNIZE = speech.recognize

    print("Поправка вида шефом")
    st, _ = boss.call("POST", "kind", {"id": "p-water", "kind": "нет такого"})
    check(st == 400, "неизвестный вид не принимается")
    st, _ = boss.call("POST", "kind", {"id": "p-nope", "kind": "рыба"})
    check(st == 404, "товара не со склада кухни поправить нельзя")
    st, _ = boss.call("POST", "kind", {"id": "p-salmon2", "kind": "заморозка и полуфабрикаты"})
    check(st == 200 and db.kinds()["p-salmon2"] == "заморозка и полуфабрикаты", "шеф поправил вид")
    db.set_kind("p-salmon2", "Серое филе лосося", "рыба", False)
    check(db.kinds()["p-salmon2"] == "заморозка и полуфабрикаты", "ИИ не перетирает поправку шефа")
    st, r = boss.call("POST", "ask", {"question": "Что по рыбе?"})
    check(st == 200 and "Серое филе лосося" not in names_of(r), "после поправки ответ учитывает вид от шефа")

    print("Обновление и ошибки iiko")
    st, _ = boss.call("GET", "stock?refresh=1")
    check(st == 200 and fake.paths.count("/auth") == 2, "«Обновить» забирает остатки из iiko заново")
    st, r = boss.call("GET", "stock?refresh=1")
    check(st == 429 and "Повторите" in r.get("error", ""), "обновлять можно не чаще раза в минуту (лицензия iiko)")
    chef.last_refresh[0] = 0
    fake.password_ok = False
    st, r = boss.call("GET", "stock?refresh=1")
    check(st == 502 and "не пустила" in r.get("error", ""), "неверный пароль iiko показывается понятным текстом")
    fake.password_ok = True
    chef.last_refresh[0] = 0

    print("Страница и доступ")
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request("GET", "/chef/")
    r = c.getresponse()
    page = r.read().decode()
    check(r.status == 200 and "Кабинет шефа" in page and "ask-voice" in page, "страница кабинета открывается")
    c.request("GET", "/chef/manifest.json")
    r = c.getresponse()
    check(r.status == 200 and json.loads(r.read())["start_url"] == "/chef/", "кабинет ставится на телефон (манифест)")
    c.close()
    check(db.remove("chef@example.com"), "доступ убирается")
    st, _ = boss.call("GET", "me")
    check(st == 401, "убранный пользователь выходит на всех устройствах")
    chef.CACHE = None
    chef.BRAIN = None


if __name__ == "__main__":
    main()

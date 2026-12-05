"""
Проверка кабинета шефа без интернета: поднимает кабинет на свободном порту с временной базой, подставной iiko,
подставным ИИ и подставным распознаванием речи и проходит сценарии через API (приглашение, вход, остатки,
вопросы текстом и голосом, разметка, поправка шефа). Автообновление ставит новую версию, только если проверка прошла.

Запуск:  python3 check_chef.py          (сам запускает и вторую часть — кабинет бармена: check_chef.py --bar)
"""
import datetime
import re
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
BAR_RUN = "--bar" in sys.argv          # кабинет бармена: тот же код с CHEF_ROLE=bar, роль читается при загрузке
os.environ["CHEF_ROLE"] = "bar" if BAR_RUN else "chef"
import brain            # noqa: E402
import chef             # noqa: E402
import invoice          # noqa: E402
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
        try:
            c.request(method, chef.PREFIX + "/api/" + path, body=data, headers=h)
        except (BrokenPipeError, ConnectionResetError):
            pass          # сервер отказал большому запросу, не дочитав его: ответ уже отправлен, читаем его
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
STORE_NAME = "Склад Бар" if BAR_RUN else "Склад кухня"      # по какому складу кабинет обязан спрашивать iiko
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
    ("p-old", "Киноа давняя", "GOODS", "кг"),
    ("p-ghost", "Цукини ПФ", "PREPARED", "кг"),
    ("p-dish", "Тирамису", "DISH", "порц"),
    ("p-bar", "Лайм", "GOODS", "кг"),
]
WATER_LEFT = 30      # вода: минус 32,095 начался 3 дня назад
BALANCE = [{"store": KITCHEN, "product": "p-salmon", "amount": 123.344, "sum": 1},
           {"store": KITCHEN, "product": "p-salmon2", "amount": 7.876, "sum": 1},
           {"store": KITCHEN, "product": "p-sudak", "amount": 2.0, "sum": 1},
           {"store": KITCHEN, "product": "p-ribeye", "amount": 15.844, "sum": 1},
           {"store": KITCHEN, "product": "p-wing", "amount": 14.81, "sum": 1},
           {"store": KITCHEN, "product": "p-cream", "amount": 78.769, "sum": 1},
           {"store": KITCHEN, "product": "p-water", "amount": -32.095, "sum": 1},
           {"store": KITCHEN, "product": "p-pf", "amount": 8.94, "sum": 1},
           {"store": KITCHEN, "product": "p-old", "amount": 7.2, "sum": 1},
           {"store": KITCHEN, "product": "p-dish", "amount": -3, "sum": 1},
           {"store": BAR, "product": "p-bar", "amount": 7.792, "sum": 1}]


def ago(n):
    return (datetime.date.today() - datetime.timedelta(days=n)).isoformat() + "T00:00:00"


def olap_row(pid, days, kind, inn=0, out=0):
    return {"Product.Id": pid, "DateTime.DateTyped": ago(days), "TransactionType": kind, "Amount.In": inn, "Amount.Out": out}


MOVES = [olap_row("p-sudak", 3, "SESSION_WRITEOFF", out=14.0),   # 1 кг в день: 2 дня
         olap_row("p-sudak", 30, "SESSION_WRITEOFF", out=100.0),  # старше 14 дней: в «хватит на» не идёт
         olap_row("p-sudak", 0, "SESSION_WRITEOFF", out=50.0),    # сегодняшний день неполный: тоже не идёт
         olap_row("p-salmon", 3, "SESSION_WRITEOFF", out=28.0),
         olap_row("p-salmon", 3, "INVOICE", inn=5),
         olap_row("p-sugar", 3, "WRITEOFF", out=1.0),             # остатка нет, но расходуется
         olap_row("p-salmon2", 40, "INVOICE", inn=8), olap_row("p-ribeye", 59, "INVOICE", inn=16),
         olap_row("p-wing", 40, "INVOICE", inn=15), olap_row("p-cream", 40, "INVOICE", inn=80),
         olap_row("p-water", 40, "WRITEOFF", out=3), olap_row("p-pf", 40, "WRITEOFF", out=1),
         olap_row("p-old", 40, "INVENTORY_CORRECTION", inn=7.2),   # только пересчёт: не движение
         olap_row("p-ghost", 3, "WRITEOFF")]                       # нулевая строка iiko: не движение


def move(name, days, kind, doc="", who=None, to=None, inn=0, out=0):
    return {"Product.Name": name, "DateTime.DateTyped": ago(days), "TransactionType": kind, "Document": doc,
            "Counteragent.Name": who, "Contr-Product.Name": to, "Contr-Account.Name": "Расход продуктов", "Comment": None,
            "Amount.In": inn, "Amount.Out": out}


def product_moves():
    """Судак (остаток 2 кг): 5 кг пришло неделю назад и 40 дней назад. Вода (минус): приходов нет, ушла в минус 3 дня назад."""
    water = [p[1] for p in PRODUCTS if p[0] == "p-water"][0]
    return [move("Судак", 40, "INVOICE", "11", "ООО Старый", inn=3), move("Судак", 7, "INVOICE", "12", "ИП Рыбак.", inn=5),
            move("Судак", 3, "SESSION_WRITEOFF", "7", to="Судак на гриле", out=2),
            move("Судак", 3, "SESSION_WRITEOFF", "7", to="Уха", out=1),
            move("Судак", 1, "WRITEOFF", "20", to="Суп ШТАТ", out=1),
            move(water, 3, "WRITEOFF", "30", to="Компот ШТАТ", out=3), move(water, 1, "SESSION_WRITEOFF", "31", to="Чай", out=WATER_LEFT)]


def purchase_moves():
    """Судак: 1 кг в день, последний поставщик ИП Рыбак. Сливки — другой поставщик. Вода — в минусе, покупают.
    Лосось ПФ — своя заготовка, приходов нет. Рибай не расходуется, Сахар — со склада бара."""
    def row(pid, days, kind, who=None, inn=0, out=0):
        return {"Product.Id": pid, "DateTime.DateTyped": ago(days), "TransactionType": kind, "Counteragent.Name": who,
                "Amount.In": inn, "Amount.Out": out}
    return [row("p-sudak", 40, "INVOICE", "ООО Старый", inn=3), row("p-sudak", 7, "INVOICE", "ИП Рыбак", inn=5),
            row("p-sudak", 2, "SESSION_WRITEOFF", out=7), row("p-sudak", 30, "SESSION_WRITEOFF", out=100),
            row("p-cream", 20, "INVOICE", "ООО Молоко", inn=10), row("p-cream", 10, "INVOICE", "ООО Молоко", inn=10),
            row("p-cream", 1, "WRITEOFF", out=70),
            row("p-water", 15, "INVOICE", "ООО Молоко", inn=1), row("p-water", 1, "SESSION_WRITEOFF", out=7),
            row("p-pf", 1, "SESSION_WRITEOFF", out=9),
            row("p-ribeye", 9, "INVOICE", "ООО Мясо", inn=9), row("p-sugar", 30, "TRANSFER", inn=5), row("p-sugar", 1, "WRITEOFF", out=7)]


class FakeIiko:
    """Подставной сервер iiko (resto API); записывает, что у него спрашивали."""

    def __init__(self):
        self.paths = []
        self.password_ok = True
        self.write = ""            # как «iiko» встретит накладную: "", timeout, denied, invalid
        self.docs = []             # накладные, которые «iiko» приняла
        self.inventories = []      # акты инвентаризации, которые «iiko» приняла

    def __call__(self, req, timeout=None):
        u = urlparse(req.full_url)
        path = u.path.split("/resto/api", 1)[1]
        q = parse_qs(u.query)
        self.paths.append(path)
        if path == "/auth" and q.get("login") == ["api_invoices"]:      # отдельная учётка для записи накладных
            if q.get("pass") != [hashlib.sha1("секрет".encode()).hexdigest()]:
                raise urllib.error.HTTPError(req.full_url, 401, "err", {}, io.BytesIO(b"Wrong login or password"))
            return io.BytesIO(b"key-1")
        if path == "/suppliers":
            return io.BytesIO("<employees><employee><id>s-old</id><name>ИП Рыбак</name><deleted>true</deleted></employee><employee><id>s-fish</id><name>ИП  рыбак</name><deleted>false</deleted></employee></employees>".encode())
        if path == "/documents/import/incomingInventory":
            assert req.get_method() == "POST" and req.get_header("Content-type") == "application/xml"
            if self.write == "timeout":
                raise OSError("timed out")
            self.inventories.append(req.data.decode("utf-8"))
            return io.BytesIO(b"<incomingInventoryValidationResultDto><valid>true</valid><documentNumber>INV-3</documentNumber></incomingInventoryValidationResultDto>")
        if path == "/documents/import/incomingInvoice":
            assert req.get_method() == "POST" and req.get_header("Content-type") == "application/xml"
            if self.write == "timeout":
                raise OSError("timed out")
            if self.write == "denied":
                raise urllib.error.HTTPError(req.full_url, 403, "err", {}, io.BytesIO(b"Permission denied"))
            if self.write == "invalid":
                return io.BytesIO("<documentValidationResult><valid>false</valid><errorMessage>Период закрыт</errorMessage></documentValidationResult>".encode())
            self.docs.append(req.data.decode("utf-8"))
            return io.BytesIO(b"<documentValidationResult><valid>true</valid><warning>false</warning><documentNumber>IN-7</documentNumber></documentValidationResult>")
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
            self.stamp = q["timestamp"][0]
            return io.BytesIO(json.dumps(BALANCE).encode())
        if path == "/v2/reports/olap":
            body = json.loads(req.data)
            assert body["reportType"] == "TRANSACTIONS" and body["filters"]["Account.Name"]["values"] == [STORE_NAME]
            rows = body["groupByRowFields"]
            if "Sum.Incoming" in body["aggregateFields"]:      # прошлые цены: только для приёма накладных
                assert body["filters"]["TransactionType"]["values"] == ["INVOICE"] and "Document" in rows
                return io.BytesIO(json.dumps({"data": PRICES}).encode())
            assert not any("sum" in f.lower() for f in body["aggregateFields"]), "шефу суммы не нужны"
            if "Document" in rows:
                want = body["filters"]["Product.Name"]["values"]
                return io.BytesIO(json.dumps({"data": [r for r in product_moves() if r["Product.Name"] in want]}).encode())
            if rows == ["DateTime.DateTyped"]:
                assert body["filters"]["TransactionType"]["values"] == ["INVENTORY_CORRECTION"]
                return io.BytesIO(json.dumps({"data": [{"DateTime.DateTyped": ago(40)}, {"DateTime.DateTyped": ago(70)}]}).encode())
            if "Counteragent.Name" in rows:
                return io.BytesIO(json.dumps({"data": purchase_moves()}).encode())
            return io.BytesIO(json.dumps({"data": MOVES}).encode())
        raise AssertionError("неизвестный адрес " + path)


def price(pid, days, who, doc, qty, total):
    return {"Product.Id": pid, "DateTime.DateTyped": ago(days), "Counteragent.Name": who, "Document": doc,
            "Amount.In": qty, "Sum.Incoming": total}


# прошлые приходы с суммами (данные выдуманные): судак у ИП Рыбак был по 500 за кг, сливки у ООО Молоко по 150 за литр
PRICES = [price("p-sudak", 40, "ООО Старый", "11", 3, 1200), price("p-sudak", 7, "ИП Рыбак", "12", 5, 2500),
          price("p-cream", 10, "ООО Молоко", "5", 10, 1500)]
BILL = """ВИД: счёт
ПОСТАВЩИК: ИП Рыбак Иван Иванович
ИНН: 123456789012
НОМЕР: 77
ДАТА: 9 ноября 2026 г.
ИТОГО: 4 460,00
СТРОКИ:
1 | 501 | Судак охл ВЕС | 5,000 | кг | 550,00 | | 2 750,00 |
2 | 502 | Сливки кулинарные 33% 1л/шт | 6 | шт | 160,00 | | 960,00 | 5 шт
3 | 503 | Соус неведомый 500гр/уп | 3 | шт | 250,00 | | 750,00 |"""
UPD = """ВИД: УПД
ПОСТАВЩИК: ИП Рыбак Иван Иванович
ИНН: 123456789012
НОМЕР: УПД-9
ДАТА: 08.11.2026
ИТОГО: 4 460,00
СТРОКИ:
1 | 501 | Судак охл ВЕС | 5,000 | кг | 500,00 | 2 500,00 | 2 750,00 |
2 | 502 | Сливки кулинарные 33% 1л/шт | 6,000 | шт | 145,45 | 872,73 | 960,00 | 5 шт
3 | 503 | Соус неведомый 500гр/уп | 3,000 | шт | 227,27 | 681,82 | 750,00 |"""
UPD_HEAD = BILL.replace("ВИД: счёт", "ВИД: УПД").replace("НОМЕР: 77", "НОМЕР: УПД-9").rsplit("\n", 1)[0]
UPD_TAIL = """ВИД: упд
ПОСТАВЩИК:
ИНН:
НОМЕР: УПД-9
ДАТА: 08.11.2026
ИТОГО: 4 460,00
СТРОКИ:
3 | 503 | Соус неведомый 500гр/уп | 3,000 | шт | 227,27 | 681,82 | 750,00 |"""


def photo(text):
    """«Фото» листа для проверки: заголовок JPEG и текст, который вернёт подставной OCR."""
    return b"\xff\xd8\xff" + text.encode()


class FakeOcr:
    """Подставной Yandex Vision OCR: отдаёт текст, зашитый в «фото», и таблицу (номера строк строками, как в ответе)."""

    def __init__(self):
        self.models = []
        self.down = False

    def __call__(self, req, timeout=None, **kw):
        assert req.full_url == invoice.OCR_URL and req.get_header("Authorization") == "Api-Key ключ"
        if self.down:
            raise urllib.error.HTTPError(req.full_url, 403, "err", {}, io.BytesIO(b"Permission denied"))
        body = json.loads(req.data)
        self.models.append(body["model"])
        import base64
        text = base64.b64decode(body["content"])[3:].decode()
        cells = [{"rowIndex": str(r), "columnIndex": str(c), "text": t.strip()}
                 for r, line in enumerate(text.splitlines()) for c, t in enumerate(line.split("|")) if "|" in line]
        return io.BytesIO(json.dumps({"result": {"textAnnotation": {"fullText": text, "tables": [{"cells": cells}]}}}).encode())


class FakeInvoiceLLM:
    """Подставная модель для накладных: «переписывает» лист — отдаёт то, что было на «фото»."""

    def __init__(self):
        self.broken = False
        self.limit = 100000        # самый длинный ответ, который модель согласна дать
        self.asked = []
        self.reply = None          # что модель скажет вместо ответа (отказ, болтовня)

    def _call_sync(self, system, user, max_tokens, temperature, model=None, timeout=None):
        assert system == invoice.SYSTEM
        self.asked.append(max_tokens)
        if self.reply is not None:
            return self.reply
        if self.broken:
            raise OSError("нет связи")
        if max_tokens > self.limit:
            raise urllib.error.HTTPError("https://модель", 400, "err", {}, io.BytesIO("max_tokens слишком велик".encode()))
        return "<think>читаю</think>\n" + user.split("ТЕКСТ ЛИСТА:\n", 1)[1].split("\n\nТАБЛИЦА:", 1)[0]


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
               "Сколько рибая": {"товары": ["Рибай прайм"]},
               "Судак: когда последний приход?": {"действие": "движение", "товары": ["Судак"], "период_дней": 7},
               "Почему вода в минусе?": {"действие": "почему", "товары": ["Вода питьевая"]},
               "Почему судака мало?": {"действие": "почему", "товары": ["Судак"]},
               "Приход лосося?": {"действие": "движение", "товары": [i[1] for i in PRODUCTS if i[3] != "DISH"]},
               "Приход неизвестно чего": {"действие": "движение"},
               "Приход утки": {"действие": "движение", "не_найдено": ["утка"]},
               "Давай напишем закупку": {"действие": "закупка"},
               "Закупка на 3 дня с прошлой закупки": {"действие": "закупка", "на_дней": 3, "с_прошлой_закупки": True},
               "Закупка на 1000 дней": {"действие": "закупка", "на_дней": 1000},
               "Судак убери, сливок поставь 12, рибая 3": {"действие": "правка", "убрать": ["Судак"], "поставить": [
                   {"товар": "Сливки кулинарные", "количество": 12}, {"товар": "Рибай прайм", "количество": 3},
                   {"товар": "Выдуманный", "количество": 1}]}}.get(q, {})
        return "Вот запрос:\n```json\n" + json.dumps(ans, ensure_ascii=False) + "\n```"


def main():
    global total
    tmp = tempfile.mkdtemp(prefix="chef-check-")
    try:
        srv = chef.make_server("127.0.0.1", 0, os.path.join(tmp, "data"))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        (run_bar if BAR_RUN else run)(srv.server_address[1], tmp)
        srv.shutdown()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if not BAR_RUN:                 # вторая часть — кабинет бармена, отдельным процессом (роль задаётся при запуске)
        import subprocess
        print("Кабинет бармена")
        out = subprocess.run([sys.executable, os.path.abspath(__file__), "--bar"], capture_output=True, text=True, timeout=300)
        m = re.search(r"Пройдено: (\d+) из (\d+)", out.stdout)
        for line in out.stdout.splitlines():
            if "НЕ ПРОЙДЕНО" in line or line.startswith("  "):
                print(line)
        if m:
            total += int(m.group(2))
            failed.extend(["бармен"] * (int(m.group(2)) - int(m.group(1))))
        if not m or (out.returncode and m.group(1) == m.group(2)):
            failed.append("кабинет бармена")
            print("  НЕ ПРОЙДЕНО: кабинет бармена (%s)" % (out.stderr.strip()[-800:] or "код %d" % out.returncode))
            total += 1
    print("Пройдено: %d из %d" % (total - len(failed), total))
    sys.exit(1 if failed else 0)


def run_bar(port, tmp):
    """Кабинет старшего бармена: тот же код, склад бара, адрес /bar/, первый вход — учёткой владельца кабинета шефа."""
    print("Роль и адрес")
    check(chef.PREFIX == "/bar" and chef.COOKIE == "bar_session" and chef.TITLE == "Кабинет бармена", "адрес /bar/, своя кука")
    check(brain.KINDS == brain.BAR_KINDS and "виски" in brain.KINDS and "рыба" not in brain.KINDS, "виды товаров — барные")
    check("бармен" in brain.QUERY_SYSTEM and "кухн" not in brain.QUERY_SYSTEM and "кухн" not in brain.CLASSIFY_SYSTEM, "ИИ спрашивают про бар")
    check(stock.PROFILE["port"] == 8791 and stock.from_env({"IIKO_SERVER_URL": "https://x/resto", "IIKO_SERVER_LOGIN": "a",
                                                           "CHEF_STORE": "Склад кухня"}).store == "Склад бар",
          "склад бара по умолчанию, CHEF_STORE кухни не действует")
    check(stock.from_env({"IIKO_SERVER_URL": "https://x/resto", "IIKO_SERVER_LOGIN": "a", "BAR_STORE": "Бар 2"}).store == "Бар 2",
          "склад бара можно задать строкой BAR_STORE")
    check(stock.pick_store({"k": "Склад кухня", "b": "Бар основной"}, "Склад бар", "бар") == "b", "склад «…бар…» находится сам")
    check(stock.pick_store({"k": "Склад кухня", "b": "Бар 1", "c": "Бар 2"}, "Склад бар", "бар") is None, "два бара — не угадываем")
    check(stock.pick_store({"k": "Склад кухня", "b": "Бар основной"}, "Склад бар", None) is None, "выбранный склад — без догадок")
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    pages = {}
    for path in ("/bar/", "/bar/manifest.json", "/bar/sw.js", "/chef/"):
        c.request("GET", path)
        r = c.getresponse()
        pages[path] = (r.status, r.read().decode())
    html = pages["/bar/"][1]
    with open(os.path.join(HERE, "chef.html"), encoding="utf-8") as f:
        orig = f.read()
    lost = [a for a, _ in chef.PAGE_SUBS["bar"] if a not in orig]
    check(not lost, "все замены слов для бармена нашлись на странице шефа: %s" % lost)
    check(pages["/bar/"][0] == 200 and "Кабинет бармена" in html and 'const API = "/bar/api/"' in html and "Склад бара" in html,
          "страница кабинета бармена")
    check("/chef/" not in html and not re.search(r"шеф|кухн|рыб|сёмг", html, re.I), "на странице бармена нет шефа и кухни")
    check(json.loads(pages["/bar/manifest.json"][1])["name"] == "Кабинет бармена", "приложение на телефоне — «Кабинет бармена»")
    check("/bar/" in pages["/bar/sw.js"][1] and "/chef/" not in pages["/bar/sw.js"][1], "уведомления открывают кабинет бармена")
    check(pages["/chef/"][0] == 404, "адрес шефа служба бармена не отдаёт")

    print("Первый вход — учёткой владельца кабинета шефа")
    chef_db = chef.Db(os.path.join(tmp, "chef", "chef.db"))
    for email, pw in (("owner@example.com", "пароль-владельца"), ("cook@example.com", "пароль-повара")):
        chef_db.run("INSERT INTO users (email, name, pw_hash, created) VALUES (?, ?, ?, 1)", email, "Андрей" if "owner" in email else "Повар",
                    chef.hash_password(pw))
    chef.CHEF_DB = chef_db.path
    boss, barman, cook = Client(port), Client(port), Client(port)
    st, _ = cook.call("POST", "login", {"email": "cook@example.com", "password": "пароль-повара"})
    check(st == 401, "повар из кабинета шефа в кабинет бармена не входит")
    st, _ = boss.call("POST", "login", {"email": "owner@example.com", "password": "не тот"})
    check(st == 401 and not chef.db.all("SELECT * FROM users"), "чужой пароль не пускает")
    st, _ = boss.call("POST", "login", {"email": "owner@example.com", "password": "пароль-владельца"})
    st2, me = boss.call("GET", "me")
    check(st == 200 and st2 == 200 and me["owner"] and me["name"] == "Андрей" and me["role"] == "bar", "владелец кабинета шефа вошёл и стал владельцем")
    check(me["kinds"] == brain.BAR_KINDS, "кабинет отдаёт барные виды")

    print("Доступ: приглашение бармена")
    st, r = boss.call("POST", "users/invite", {"email": "Bar@Example.com", "name": "Игорь"})
    check(st == 200 and "/bar/#invite=" in r["link"], "владелец получил ссылку-приглашение в кабинет бармена")
    token = r["link"].split("#invite=")[1]
    st, _ = barman.call("POST", "invite/accept", {"token": token, "name": "Игорь", "password": "барный-пароль-1"})
    st2, me2 = barman.call("GET", "me")
    check(st == 200 and st2 == 200 and not me2["owner"] and me2["email"] == "bar@example.com", "бармен вошёл по приглашению")
    st, _ = barman.call("GET", "users")
    st2, _ = barman.call("POST", "users/invite", {"email": "x@example.com"})
    st3, _ = barman.call("POST", "store", {"name": "Склад кухня"})
    check(st == st2 == st3 == 403, "доступ и склад меняет только владелец")
    st, r = boss.call("GET", "users")
    check(st == 200 and [u["email"] for u in r["users"]] == ["owner@example.com", "bar@example.com"] and r["users"][0]["me"], "список доступа")
    st, _ = boss.call("POST", "users/remove", {"email": "owner@example.com"})
    check(st == 400, "себя убрать нельзя")
    chef.CHEF_DB = os.path.join(tmp, "нет.db")
    st, _ = cook.call("POST", "login", {"email": "bar@example.com", "password": "барный-пароль-1"})
    check(st == 200, "бармен входит своим паролем")

    print("Остатки склада бара")
    MOVES[:] = [olap_row("p-bar", 3, "SESSION_WRITEOFF", out=2.8)]      # подставная iiko: движения только склада бара
    fake = FakeIiko()
    chef.CACHE = stock.Cache(stock.Server("https://iiko.test/resto", "api_reports", "пароль", store=stock.PROFILE["store"],
                                          hint=stock.PROFILE["hint"], opener=fake))
    st, r = barman.call("GET", "stock")
    check(st == 200 and r["store"] == "Склад Бар" and [i["name"] for i in r["items"]] == ["Лайм"] and r["items"][0]["amount"] == 7.792,
          "остатки — со склада бара")
    st, r = boss.call("GET", "stores")
    check(st == 200 and r["stores"] == ["Склад Бар", "Склад кухня"] and r["current"] == "Склад Бар" and not r["chosen"], "владелец видит склады iiko")
    fake_cache = chef.CACHE
    st, _ = boss.call("POST", "store", {"name": "Склад Бар"})
    check(st == 200 and chef.db.setting("store") == "Склад Бар" and chef.CACHE is None, "владелец выбрал склад")
    real_from_env = stock.from_env
    stock.from_env = lambda env=None: stock.Server("https://iiko.test/resto", "api_reports", "пароль", store=stock.PROFILE["store"],
                                                   hint=stock.PROFILE["hint"], opener=fake)
    check(chef.cache().server.store == "Склад Бар" and chef.cache().server.chosen, "выбранный склад держится после перезапуска")
    stock.from_env = real_from_env
    boss.call("POST", "store", {"name": ""})
    check(chef.db.setting("store") is None, "склад по умолчанию — снова сам")
    chef.CACHE = fake_cache

    print("Учётка iiko для накладных — та же, что у шефа")
    os.environ.pop("IIKO_INVOICE_LOGIN", None)
    check(chef.account() is None, "без учётки — ничего")
    chef.CHEF_DB = chef_db.path
    with open(os.path.join(tmp, "chef", "iiko-invoice.json"), "w", encoding="utf-8") as f:
        json.dump({"login": "api_invoices", "password": "секрет"}, f)
    check(chef.account() == ("api_invoices", "секрет"), "кабинет бармена берёт учётку кабинета шефа")
    check("кабинета бармена" == stock.PROFILE["of"], "акт пересчёта подписан «из кабинета бармена»")


def names_of(r):
    return [i["name"] for g in r.get("groups", []) for i in g["items"]]


def internal(port, method, what, body=None, token="wrong-token", fwd=False):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    h = {"Content-Type": "application/json"}
    if token:
        h["X-Access-Internal"] = token
    if fwd:
        h["X-Forwarded-For"] = "1.2.3.4"
    c.request(method, chef.PREFIX + "/internal/" + what, body=json.dumps(body).encode() if body is not None else None, headers=h)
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
    chef.ACCESS_TOKEN = ""
    st, _ = internal(port, "GET", "users")
    check(st == 404, "без настроенного секрета адреса /internal/ нет")
    chef.ACCESS_TOKEN = "секрет-доступа".encode().hex()
    tok = chef.ACCESS_TOKEN
    st, _ = internal(port, "GET", "users", token="other-token")
    st2, _ = internal(port, "GET", "users", token=tok, fwd=True)
    check(st == 404 and st2 == 404, "чужой секрет и запрос через Caddy (X-Forwarded-For) не пускают")
    st, r = internal(port, "GET", "users", token=tok)
    check(st == 200 and [(u["email"], u["owner"]) for u in r["users"]] == [("chef@example.com", True)] and r["users"][0]["seen"]
          and "pw_hash" not in json.dumps(r), "список: кто входит, владелец, когда входил; без паролей")
    st, r = internal(port, "POST", "invite", {"email": "Sous@Example.com", "name": "Су-шеф", "base": "https://embiant.ru"}, token=tok)
    check(st == 200 and r["link"].startswith("https://embiant.ru" + chef.PREFIX + "/#invite=") and r["days"] == chef.INVITE_DAYS,
          "приглашение нового человека")
    st, r2 = internal(port, "GET", "users", token=tok)
    check([(i["email"], i["user"]) for i in r2["invites"]] == [("sous@example.com", False)], "приглашение ждёт ответа")
    st, _ = internal(port, "POST", "cancel", {"email": "sous@example.com"}, token=tok)
    st2, r2 = internal(port, "GET", "users", token=tok)
    check(st == 200 and not r2["invites"] and Client(port).call("GET", "invite?token=" + r["link"].split("=")[1])[0] == 404,
          "приглашение отменено")
    st, r = internal(port, "POST", "invite", {"email": "chef@example.com"}, token=tok)
    token = r["link"].split("#invite=")[1]
    who = Client(port)
    st, _ = who.call("POST", "invite/accept", {"token": token, "name": "Ольга", "password": "новый-пароль-шефа"})
    st2, me = who.call("GET", "me")
    check(st == 200 and st2 == 200 and me["owner"], "владелец забыл пароль: новая ссылка входа, он остаётся владельцем")
    st, _ = who.call("POST", "logout")
    st, _ = who.call("POST", "login", {"email": "chef@example.com", "password": "очень-надёжный-1"})
    st2, _ = who.call("POST", "login", {"email": "chef@example.com", "password": "новый-пароль-шефа"})
    check(st == 401 and st2 == 200, "старый пароль больше не подходит, новый подходит")
    st, r = internal(port, "POST", "remove", {"email": "chef@example.com"}, token=tok)
    check(st == 400 and chef.db.one("SELECT 1 FROM users WHERE email = 'chef@example.com'"), "доступ владельца не убирается")
    st, r = internal(port, "POST", "invite", {"email": "cook2@example.com"}, token=tok)
    other = Client(port)
    other.call("POST", "invite/accept", {"token": r["link"].split("#invite=")[1], "name": "Повар", "password": "пароль-повара-2"})
    check(other.call("GET", "me")[0] == 200, "приглашённый вошёл")
    st, r = internal(port, "POST", "remove", {"email": "cook2@example.com"}, token=tok)
    check(st == 200 and r["user"] and other.call("GET", "me")[0] == 401, "убрать доступ: вход закрыт сразу")
    st, _ = internal(port, "POST", "invite", {"email": "не почта"}, token=tok)
    check(st == 400, "кривая почта не принимается")


def run(port, tmp=None):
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

    check_internal(port)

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
    check("Киноа давняя" not in items, "только пересчёт за 60 дней — товар скрыт, хотя остаток есть")
    check("Цукини ПФ" not in items, "нулевые строки iiko — не движение, товар скрыт")
    check(r.get("idle") == 2 and r.get("idle_days") == 60, "кабинет говорит, сколько товаров скрыто")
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
    msk = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=3))).replace(tzinfo=None)
    sent = datetime.datetime.strptime(getattr(fake, "stamp", "2000-01-01T00:00:00"), "%Y-%m-%dT%H:%M:%S")
    check(abs((sent - msk).total_seconds()) < 600,
          "остатки просим на московское время, а не на время сервера (UTC): иначе iiko отдаёт их на 3 часа назад")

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

    check_moves(boss, stranger, fake)
    check_count(boss, stranger, fake)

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


def check_moves(boss, stranger, fake):
    print("Движения товара")
    st, r = boss.call("POST", "ask", {"question": "Судак: когда последний приход?"})
    x = (r.get("reports") or [{}])[0]
    check(st == 200 and r["type"] == "moves" and x["name"] == "Судак" and x["days"] == 7, "движение: товар и срок поняты")
    li = x.get("last_income") or {}
    check(li.get("amount") == 5 and li.get("who") == "ИП Рыбак." and li.get("doc") == "12", "последний приход: сколько, кто, накладная")
    tot = {t["type"]: (t["in"], t["out"]) for t in x.get("totals", [])}
    check(tot == {"INVOICE": (5, 0), "SESSION_WRITEOFF": (0, 3), "WRITEOFF": (0, 1)}, "итоги за неделю; приход 40 дней назад не считается")
    check([w["name"] for w in x.get("where", [])][:1] == ["Судак на гриле"], "на что ушло: блюда из проводок")
    check([l["balance"] for l in x.get("lines", [])][:1] == [2.0] and x["lines"][-1]["balance"] == 6.0,
          "остаток по дням считается назад от сегодняшнего")
    sold = [l for l in x["lines"] if l["type"] == "SESSION_WRITEOFF"]
    check(len(sold) == 1 and sold[0]["out"] == 3, "продажи за день — одной строкой")
    check(not any("sum" in str(k).lower() for k in x), "сумм в ответе нет")
    calls = fake.paths.count("/auth")
    st, r = boss.call("POST", "ask", {"question": "Судак: когда последний приход?"})
    check(st == 200 and fake.paths.count("/auth") == calls, "повторный вопрос в течение 5 минут — без похода в iiko")
    st, r = boss.call("POST", "ask", {"question": "Приход неизвестно чего"})
    check(st == 200 and r["type"] == "note" and "Назовите товар" in r["note"], "товар не назван — просим назвать")
    st, r = boss.call("POST", "ask", {"question": "Приход утки"})
    check(st == 200 and "утка" in r["note"], "товара нет на складе — так и сказано")
    st, r = boss.call("POST", "ask", {"question": "Приход лосося?"})
    check(st == 200 and r["type"] == "choose" and len(r["options"]) > 4, "слишком много товаров — просим выбрать")
    st, _ = boss.call("GET", "moves?id=p-sudak&days=1000")
    check(st == 400, "неверный срок отклонён")
    st, _ = boss.call("GET", "moves?id=p-nope")
    check(st == 404, "товар не со склада кухни не показывается")
    st, r = boss.call("GET", "moves?id=p-sudak")
    check(st == 200 and r["reports"][0]["days"] == 30 and len(r["reports"][0]["totals"]) == 3, "нажатие на товар в списке: движения за 30 дней")
    st, _ = stranger.call("GET", "moves?id=p-sudak")
    check(st == 401, "без входа движения не отдаются")

    print("Почему минус")
    st, r = boss.call("POST", "ask", {"question": "Почему вода в минусе?"})
    w = (r.get("reports") or [{}])[0].get("why") or {}
    codes = [c["code"] for c in w.get("causes", [])]
    check(st == 200 and r["type"] == "why" and w.get("since") == ago(3)[:10], "день, когда ушло в минус")
    check(codes[:1] == ["no_income"] and "inventory_old" in codes, "причины: нет прихода, давно нет инвентаризации")
    check("пересчёт" in w.get("advice", ""), "честно: точно покажет только пересчёт")
    st, r = boss.call("POST", "ask", {"question": "Почему судака мало?"})
    check(st == 200 and "why" not in r["reports"][0], "товар не в минусе — разбора минуса нет")
    items = [{"id": "a", "name": "Лосось филе с/м", "amount": -5, "unit": "кг"}, {"id": "b", "name": "Лосось филе ОХ", "amount": 9, "unit": "кг"},
             {"id": "c", "name": "Лосось для роллов", "amount": 9, "unit": "кг"}, {"id": "d", "name": "Лосось филе шт", "amount": 9, "unit": "шт"},
             {"id": "e", "name": "Лук зелёный", "amount": 9, "unit": "кг"}]
    check([t["name"] for t in stock.similar(items[0], items)] == ["Лосось филе ОХ"], "похожие карточки: то же название, та же единица, с плюсом")
    item = {"id": "f", "name": "Лук синий", "amount": -2, "unit": "кг", "others": {"Склад Бар": 4}, "state": "minus"}
    rows = stock.clean([move("Лук синий", 2, "INVOICE", "1", "ИП", inn=1), move("Лук синий", 2, "SESSION_WRITEOFF", "2", to="Суп", out=3)])
    w = stock.why(item, rows, [item], [], datetime.date.today())
    check({"norm", "other_store", "inventory_old"} <= {c["code"] for c in w["causes"]} and w["long"] is False and w["since"] == ago(2)[:10],
          "расход больше прихода и товар на другом складе; инвентаризаций нет")
    item["amount"] = -5
    w = stock.why(item, stock.clean([move("Лук синий", 2, "SESSION_WRITEOFF", "2", out=1)]), [item], [], datetime.date.today())
    check(w["long"] is True, "минус старше истории iiko — так и сказано")

    print("Закупка")
    st, r = boss.call("POST", "ask", {"question": "Давай напишем закупку"})
    p = r.get("purchase") or {}
    groups = {g["supplier"]: {i["name"]: i for i in g["items"]} for g in p.get("groups", [])}
    check(st == 200 and r["type"] == "purchase" and p["cover"] == 7 and p["window"] == 7, "закупка: на 7 дней по расходу за 7 дней")
    check(set(groups) == {"ИП Рыбак", "ООО Молоко", stock.OTHER_STORE}, "разложено по поставщикам; нерасходуемого рибая нет")
    s = groups.get("ИП Рыбак", {}).get("Судак", {})
    check(s.get("qty") == 5 and s.get("per_day") == 1 and s.get("alt") == ["ООО Старый"], "судак: 7 кг расхода − 2 на складе = 5, последний поставщик и другой")
    check(p.get("own") == 1, "заготовка без прихода в закупку не идёт")
    w = groups.get("ООО Молоко", {}).get("Вода питьевая", {})
    check(w.get("qty") == 7 and any("минус" in f for f in w.get("flags", [])) and any("редко" in f for f in w.get("flags", [])),
          "минус считается как 0 и помечен; редкая покупка помечена")
    check("Сахар - песок" in groups.get(stock.OTHER_STORE, {}), "товар с другого склада — отдельной группой")
    check("suppliers" not in p, "служебное на экран не уходит")
    st, r = boss.call("POST", "ask", {"question": "Закупка на 3 дня с прошлой закупки"})
    s = {i["name"]: i for g in r["purchase"]["groups"] for i in g["items"]}.get("Судак", {})
    check(r["purchase"]["since_last"] and r["purchase"]["cover"] == 3 and s.get("days") == 7 and s.get("qty") == 1, "срок и «с прошлой закупки» учтены")
    st, r = boss.call("POST", "ask", {"question": "Закупка на 1000 дней"})
    check(r["purchase"]["cover"] == 7, "невозможный срок от модели не принят")
    st, r = boss.call("POST", "ask", {"question": "Давай напишем закупку"})
    st, r = boss.call("POST", "ask", {"question": "Судак убери, сливок поставь 12, рибая 3"})
    p = r.get("purchase") or {}
    groups = {g["supplier"]: {i["name"]: i for i in g["items"]} for g in p.get("groups", [])}
    check(st == 200 and "ИП Рыбак" not in groups, "правка голосом: убрано, пустой поставщик исчез")
    check(groups.get("ООО Молоко", {}).get("Сливки кулинарные", {}).get("qty") == 12, "правка голосом: количество")
    check(groups.get("ООО Мясо", {}).get("Рибай прайм", {}).get("qty") == 3, "добавленный товар — к его поставщику")
    check("Выдуманный" not in json.dumps(p, ensure_ascii=False), "придуманный моделью товар в закупку не попал")
    st, r = boss.call("POST", "purchase/item", {"id": "p-cream", "qty": 20})
    check(st == 200 and {i["name"]: i["qty"] for g in r["purchase"]["groups"] for i in g["items"]}["Сливки кулинарные"] == 20, "правка руками: количество")
    st, r = boss.call("POST", "purchase/item", {"id": "p-cream", "qty": 0})
    check(st == 200 and "Сливки кулинарные" not in json.dumps(r["purchase"], ensure_ascii=False), "правка руками: убрать")
    st, _ = boss.call("POST", "purchase/item", {"id": "p-cream", "qty": -1})
    check(st == 400, "отрицательное количество отклонено")
    st, r = boss.call("GET", "purchase")
    check(st == 200 and r["purchase"]["groups"], "закупка сохраняется и открывается снова")
    check(r["purchase"]["fresh"] and {"ИП Рыбак", "ООО Молоко"} <= set(r["purchase"]["vendors"]), "экран знает всех поставщиков, даже без строк")
    check("Киноа давняя" not in json.dumps(r["purchase"], ensure_ascii=False), "скрытый товар в закупку не идёт")

    print("Экран закупки")
    rows_of = lambda r, s: {i["name"]: i for g in r["purchase"]["groups"] if g["supplier"] == s for i in g["items"]}
    st, r = boss.call("POST", "purchase/new", {})
    check(st == 200 and rows_of(r, "ИП Рыбак")["Судак"]["qty"] == 5, "закупка считается кнопкой")
    st, r = boss.call("POST", "purchase/add", {"supplier": "ИП Рыбак", "name": "рибай  прайм", "qty": 4})
    check(st == 200 and rows_of(r, "ИП Рыбак")["Рибай прайм"]["unit"] == "кг", "шеф добавил товар со склада к выбранному поставщику, единица его")
    st, r = boss.call("POST", "purchase/add", {"supplier": "ИП Рыбак", "name": "Киноа новая", "qty": 2.5, "unit": "уп"})
    x = rows_of(r, "ИП Рыбак").get("Киноа новая", {})
    check(st == 200 and x.get("stock") is None and x.get("unit") == "уп" and x["id"].startswith("x:"), "позиция, которой нет на складе, добавляется")
    st, r = boss.call("POST", "purchase/item", {"id": x["id"], "qty": 3})
    check(st == 200 and rows_of(r, "ИП Рыбак")["Киноа новая"]["qty"] == 3, "количество своей позиции правится")
    for body, why in (({"supplier": "Чужой", "name": "Соль", "qty": 1}, "незнакомый поставщик"),
                      ({"supplier": "ИП Рыбак", "name": " ", "qty": 1}, "пустое название"),
                      ({"supplier": "ИП Рыбак", "name": "Соль", "qty": 0}, "нулевое количество")):
        st, _ = boss.call("POST", "purchase/add", body)
        check(st == 400, "добавление отклонено: " + why)
    st, _ = boss.call("POST", "purchase/item", {"id": "нет-такой", "qty": 1})
    check(st == 404, "правка несуществующей строки отклонена")
    st, r = boss.call("POST", "purchase/item", {"id": "p-water", "qty": 33})
    st, r = boss.call("POST", "purchase/new", {"supplier": "ИП Рыбак", "cover": 3})
    rb = rows_of(r, "ИП Рыбак")
    check(st == 200 and rb["Судак"]["qty"] == 1 and "Киноа новая" in rb, "пересчёт поставщика на 3 дня: своя позиция шефа осталась")
    check([g["cover"] for g in r["purchase"]["groups"] if g["supplier"] == "ИП Рыбак"] == [3], "у поставщика свой срок")
    check(rows_of(r, "ООО Молоко")["Вода питьевая"]["qty"] == 33, "другого поставщика пересчёт не тронул")
    st, r = boss.call("POST", "purchase/new", {"supplier": "Чужой"})
    check(st == 400, "пересчёт незнакомого поставщика отклонён")
    st, r = boss.call("POST", "purchase/new", {})
    check("Киноа новая" in rows_of(r, "ИП Рыбак") and rows_of(r, "ООО Молоко")["Вода питьевая"]["qty"] != 33, "полный пересчёт: своя позиция на месте, остальное заново")
    st, r2 = boss.call("POST", "purchase/add", {"supplier": "ООО Молоко", "name": "Киноа новая", "qty": 1})
    check("Киноа новая" not in rows_of(r2, "ИП Рыбак") and "Киноа новая" in rows_of(r2, "ООО Молоко"), "позиция у другого поставщика переносится, а не двоится")
    old = chef.db.purchase(1)
    chef.db.save_purchase(1, dict(old, made="2000-01-01"))
    st, r = boss.call("GET", "purchase")
    check(st == 200 and r["purchase"]["fresh"] is False, "вчерашняя закупка помечена как устаревшая")
    st, r = boss.call("POST", "purchase/new", {})
    check("Киноа новая" not in json.dumps(r, ensure_ascii=False), "новый день: своя позиция вчерашней закупки не переносится")
    check(stock.order_qty(1.01, "кг") == 1.1 and stock.order_qty(1.01, "шт") == 2 and stock.order_qty(2, "кг") == 2, "округление вверх: штуки целыми, вес до десятых")
    check(all(p in stock.READ_ONLY_PATHS for p in fake.paths), "и здесь в iiko ушли только запросы на чтение")
    print("Без ИИ")
    old = chef.BRAIN
    chef.BRAIN = brain.Brain([], log=lambda *a: None)
    st, r = boss.call("POST", "ask", {"question": "Судак когда последний приход"})
    check(st == 200 and r["type"] == "moves" and r["reports"][0]["name"] == "Судак", "без ИИ: движение товара")
    st, r = boss.call("POST", "ask", {"question": "почему судак"})
    check(st == 200 and r["type"] == "why", "без ИИ: почему")
    st, r = boss.call("POST", "ask", {"question": "давай напишем закупку на 5 дней"})
    check(st == 200 and r["type"] == "purchase" and r["purchase"]["cover"] == 5, "без ИИ: закупка и срок")
    chef.BRAIN = old
    check_invoices(boss, stranger, fake)


def wait_read(who, iid):
    import time
    for _ in range(100):
        st, r = who.call("GET", "invoice?id=%d" % iid)
        if st != 200 or r["state"] != "reading":
            return st, r
        time.sleep(0.05)
    return st, r


def shoot(who, pages):
    st, r = who.call("POST", "invoice/new", {})
    iid = r["id"]
    for n, text in enumerate(pages, 1):
        who.call("POST", "invoice/page?id=%d&n=%d&copy=orig" % (iid, n), raw=photo(text) + b"\x00" * 1200)
        who.call("POST", "invoice/page?id=%d&n=%d&copy=read" % (iid, n), raw=photo(text))
    who.call("POST", "invoice/read", {"id": iid})
    return iid, wait_read(who, iid)[1]


def check_invoices(boss, stranger, fake):
    print("Накладные по фото: разбор листа")
    check(invoice.number("1 240,00") == 1240.0 and invoice.number("2,968") == 2.968 and invoice.number("12.000") == 12.0
          and invoice.number("1.863,64") == 1863.64 and invoice.number("нет") is None, "числа с листа: пробелы, запятые, точки")
    check(invoice.iso_date("9 ноября 2026 г.") == "2026-11-09" and invoice.iso_date("06.11.26") == "2026-11-06"
          and invoice.iso_date("2026-11-08") == "2026-11-08" and invoice.iso_date("31.02.2026") == "", "даты: словами, коротко, из поля даты")
    check(invoice.factor_guess("Сыр тёртый 500гр/уп", "шт", "кг") == (0.5, True)
          and invoice.factor_guess("Жир фритюрный 7,5 л/уп", "шт", "л") == (7.5, True)
          and invoice.factor_guess("Яйцо куриное 180шт/кор", "кор", "шт") == (180.0, True)
          and invoice.factor_guess("Соус соевый 20л/уп", "кг", "л") == (1.0, False)
          and invoice.factor_guess("Судак", "кг", "кг") == (1.0, True), "единицы: фасовка из названия, литры и килограммы под вопросом")
    fg = invoice.factor_guess
    check(fg("Основа для рамена 1,2 л", "шт", "л") == (1.2, True) and fg("Основа для рамена 1,2 литра", "шт", "л") == (1.2, True)
          and fg("Сливки 33% 1л", "шт", "мл") == (1000.0, True) and fg("Вода 12шт*0,5л", "кор", "л") == (6.0, True)
          and fg("Сыр 200г х 10", "кор", "кг") == (2.0, True) and fg("Масло 2 килограмма", "бан", "кг") == (2.0, True),
          "единицы: 2 шт по 1,2 л = 2,4 л; литры словом; коробка из 12 по 0,5 л")
    check(fg("Основа для рамена", "шт", "л", "Основа для рамена 1,2л") == (1.2, True), "фасовка из названия товара iiko, если в накладной её нет")
    check(fg("Основа для рамена 1,2 л", "", "л") == (1.2, False) and fg("Креветка", "шт", "кг") == (1.0, False)
          and fg("Креветка", "шт", "") == (1.0, False) and fg("Молоко", "л", "кг") == (1.0, False),
          "единица не прочитана, фасовки нет или литры против кг: спросим шефа")
    cat = [{"id": "p-ram", "name": "Основа для рамена", "unit": "л"}, {"id": "p-shr", "name": "Креветка", "unit": "кг"}]
    row = lambda n, name, qty, unit, gross: {"n": n, "code": "", "name": name, "qty": qty, "unit": unit, "price": None, "net": None,  # noqa: E731
                                             "gross": gross, "note": "", "flags": []}
    data = {"doc": {"kind": "упд", "supplier": "ООО Выдумка", "inn": "", "number": "1", "date": "2026-11-18", "total": 900.0,
                    "rows": [row("1", "Основа для рамена 1,2 л", 2, "шт", 600.0), row("2", "Креветка", 3, "шт", 300.0)]},
            "edits": {"supplier": "ООО Выдумка"}}
    sv = invoice.screen(data, cat, {}, {}, {})
    check(sv["rows"][0]["iiko_qty"] == 2.4 and sv["rows"][0]["iiko_unit"] == "л" and sv["rows"][0]["price"] == 250.0
          and "unit" not in sv["rows"][0]["flags"], "2 шт по 1,2 л в iiko идут как 2,4 л, цена за литр")
    check("unit" in sv["rows"][1]["flags"] and any("единицах iiko" in b for b in sv["blockers"]),
          "шт против кг без фасовки: вопрос шефу, пока нет ответа — не передать")
    data["edits"]["rows"] = {"1": {"factor": 0.5}}
    sv = invoice.screen(data, cat, {}, {}, {})
    check(sv["rows"][1]["iiko_qty"] == 1.5 and not any("единицах iiko" in b for b in sv["blockers"]), "шеф сказал, сколько кг в 1 шт: пересчитано")
    data["edits"]["rows"] = {}
    key = invoice.supplier_key("", "ООО Выдумка")
    old = {(key, invoice.item_key(data["doc"]["rows"][0])): {"product_id": "p-ram", "factor": 1.0, "updated": invoice.UNITS_FIXED - 86400}}
    sv = invoice.screen(data, cat, old, {}, {})
    check(sv["rows"][0]["iiko_qty"] == 2.4, "старая связка с 1 при разных единицах пересчитана по фасовке")
    old[next(iter(old))]["updated"] = invoice.UNITS_FIXED + 60
    sv = invoice.screen(data, cat, old, {}, {})
    check(sv["rows"][0]["iiko_qty"] == 2 and sv["rows"][0]["how"] == "known", "связку, которую шеф подтвердил после исправления, не трогаем")
    sh = invoice.parse_sheet(UPD, UPD)
    check(sh["kind"] == "упд" and sh["inn"] == "123456789012" and sh["date"] == "2026-11-08" and sh["total"] == 4460.0
          and len(sh["rows"]) == 3 and not any(r["flags"] for r in sh["rows"]), "УПД: шапка и строки, арифметика сошлась")
    check(sh["rows"][1]["gross"] == 960.0 and sh["rows"][1]["net"] == 872.73 and sh["rows"][1]["note"] == "5 шт", "УПД: сумма с НДС и пометка от руки")
    bad = invoice.parse_sheet(BILL.replace("550,00", "560,00"), BILL)
    check(set(bad["rows"][0]["flags"]) == {"digits", "math"}, "цифра, которой нет на листе, и несошедшаяся строка помечены")
    one = invoice.merge([invoice.parse_sheet(UPD, UPD)])
    check(one["kind"] == "упд" and one["number"] == "УПД-9" and one["date"] == "2026-11-08" and len(one["rows"]) == 3
          and not one["warns"], "один лист УПД: приход с номером и датой")
    fancy = "Вот данные листа:\n\n" + "\n".join(
        "| " + ln + " |" if "|" in ln else "**%s:** %s" % tuple(ln.split(": ", 1)) if ": " in ln else "### " + ln
        for ln in UPD.splitlines()).replace("**СТРОКИ:**", "").replace("### СТРОКИ:", "| № | код | название | кол-во | ед | цена | без НДС | с НДС | пометка |\n|---|---|---|---|---|---|---|---|---|")
    sh2 = invoice.parse_sheet(fancy, UPD)
    check(sh2["kind"] == "упд" and sh2["number"] == "УПД-9" and sh2["total"] == 4460.0 and [r["gross"] for r in sh2["rows"]] == [2750.0, 960.0, 750.0]
          and not any(r["flags"] for r in sh2["rows"]), "ответ модели с оформлением (жирный, таблица, без слова «СТРОКИ») разобран")
    js = 'Вот результат:\n```json\n' + json.dumps({
        "вид": "счёт-фактура", "продавец": "ИП Рыбак", "инн": "123456789012", "номер": "УПД-9", "дата": "08.11.2026", "итого": "4 460,00",
        "строки": [{"номер": 1, "код": "501", "название": "Судак охл ВЕС", "количество": "5,000", "единица": "кг", "цена": "500,00",
                    "сумма без ндс": "2 500,00", "сумма с ндс": "2 750,00", "пометка": None},
                   [2, "502", "Сливки кулинарные 33% 1л/шт", "6,000", "шт", "145,45", "872,73", "960,00", "5 шт"]]}, ensure_ascii=False) + "\n```"
    sh3 = invoice.parse_sheet(js, UPD)
    check(sh3["kind"] == "упд" and sh3["supplier"] == "ИП Рыбак" and sh3["number"] == "УПД-9" and sh3["total"] == 4460.0
          and [r["gross"] for r in sh3["rows"]] == [2750.0, 960.0] and sh3["rows"][1]["note"] == "5 шт" and not any(r["flags"] for r in sh3["rows"]),
          "ответ модели в JSON разобран; счёт-фактура считается УПД")
    loose = UPD.replace("ВИД:", "Вид документа:").replace("ПОСТАВЩИК:", "Продавец:").replace("СТРОКИ:\n", "").replace(" | ", "\t")
    sh4 = invoice.parse_sheet(loose, UPD)
    check(sh4["kind"] == "упд" and sh4["supplier"] and len(sh4["rows"]) == 3 and not any(r["flags"] for r in sh4["rows"]),
          "другие названия полей, табуляция вместо черты, без слова «СТРОКИ»: разобрано")
    check(invoice.parse_sheet("Извините, я не могу обсуждать эту тему.", UPD)["rows"] == [], "отказ модели строками не считается")
    grid = ("ТЕКСТ ЛИСТА:\nСчет-фактура № УПД-9 от 08.11.2026\nПродавец ИП Рыбак ИНН/КПП 123456789012\n\nТАБЛИЦА:\n"
            "№ п/п | Код товара | Наименование товара | Единица измерения |  | Количество | Цена | Стоимость без налога | Налоговая ставка | Стоимость с налогом\n"
            " |  |  | код | условное обозначение |  |  |  |  | \n"
            "1 | 501 | Судак охл ВЕС | 166 | кг | 5,000 | 500,00 | 2 500,00 | 10% | 2 750,00\n"
            "2 | 502 | Сливки кулинарные 33% 1л/шт | 796 | шт | 6,000 | 145,45 | 872,73 | 10% | 960,00\n"
            " |  | Всего к оплате |  |  |  |  | 3 372,73 |  | 3 710,00")
    ts = invoice.table_sheet(grid)
    check(ts and ts["kind"] == "упд" and ts["number"] == "УПД-9" and ts["date"] == "2026-11-08" and ts["inn"] == "123456789012"
          and [(r["code"], r["qty"], r["unit"], r["net"], r["gross"]) for r in ts["rows"]] == [("501", 5.0, "кг", 2500.0, 2750.0), ("502", 6.0, "шт", 872.73, 960.0)]
          and not any(r["flags"] for r in ts["rows"]), "без модели: строки из таблицы распознавания по заголовкам колонок")
    check(invoice.table_sheet("ТЕКСТ ЛИСТА:\nпросто текст") is None, "нет таблицы с товарами: запасной разбор молчит")
    cont = ("ТЕКСТ ЛИСТА:\nЛист 2\n\nТАБЛИЦА:\n"
            "3 | 503 | Соус неведомый 500гр/уп | 796 | шт | 3,000 | 227,27 | 681,82 | 10% | 750,00\n"
            " |  | Всего к оплате |  |  |  |  | 4 054,55 |  | 4 460,00")
    hint = invoice.table_hint(grid)
    check(invoice.table_sheet(cont) is None and hint, "лист-продолжение без шапки таблицы сам по себе не читается")
    ts2 = invoice.table_sheet(cont, hint)
    check(ts2 and [(r["name"], r["qty"], r["gross"]) for r in ts2["rows"]] == [("Соус неведомый 500гр/уп", 3.0, 750.0)],
          "лист-продолжение прочитан по колонкам первого листа")

    class Said:
        def __init__(self, text):
            self.text = text

        def _call_sync(self, *a, **kw):
            return self.text
    head_only = UPD.split("СТРОКИ:")[0]
    rd = invoice.Reader([("первая", Said(head_only), "a"), ("вторая", Said(UPD), "b")], env={}, log=lambda *a: None)
    got, who = rd.ask("ТЕКСТ ЛИСТА:\n" + UPD)
    check(who == "вторая" and len(got["rows"]) == 3 and any("первая не нашла строк" in x for x in rd.reasons),
          "модель дала только шапку: спрашиваем следующую")
    rd = invoice.Reader([("первая", Said(head_only), "a")], env={}, log=lambda *a: None)
    got, who = rd.ask("ТЕКСТ ЛИСТА:\n" + UPD)
    check(who == "первая" and got["kind"] == "упд" and not got["rows"], "больше моделей нет: шапка хотя бы есть")
    twice = invoice.merge([invoice.parse_sheet(UPD, UPD), invoice.parse_sheet(UPD, UPD)])
    check(len(twice["rows"]) == 3, "один лист, снятый дважды, строки не двоит")
    head, tail = invoice.parse_sheet(UPD.replace("\n3 | 503 |", "\n#3 | 503 |"), UPD), invoice.parse_sheet(UPD_TAIL, UPD_TAIL)
    head["rows"] = head["rows"][:2]
    tail["kind"], tail["number"] = "счёт", "77"     # второй лист модель назвала «счётом» с другим номером
    two = invoice.merge([head, tail])
    check(len(two["rows"]) == 3 and two["kind"] == "упд" and two["number"] == "УПД-9" and not two["warns"],
          "все листы приёмки идут в одну накладную, лист-«счёт» не откладывается")
    bill_only = invoice.merge([invoice.parse_sheet(BILL, BILL)])
    check(bill_only and len(bill_only["rows"]) == len(invoice.parse_sheet(BILL, BILL)["rows"]), "лист-«счёт» без УПД: строки в накладной")
    check(invoice.merge([]) is None, "без листов накладной нет")

    print("Накладные по фото: суммы сходятся с листом")
    sub = UPD.replace("СТРОКИ:\n", "СТРОКИ:\n").rstrip() + "\nВсего НДС 10% |  |  |  |  |  | 4 054,55 | 4 460,00 |\n | Итого по листу |  |  |  |  | 4 054,55 | 4 460,00 |"
    sh = invoice.parse_sheet(sub, sub)
    check(len(sh["rows"]) == 3 and round(sum(r["gross"] for r in sh["rows"]), 2) == 4460.0, "строки «Всего НДС 10%», «Итого по листу» товаром не считаются")
    swap = UPD.replace("| 2 500,00 | 2 750,00 |", "| 2 500,00 | 250,00 |")
    sh = invoice.parse_sheet(swap, swap)
    check(sh["rows"][0]["gross"] == 2750.0 and not sh["rows"][0]["flags"], "в «с НДС» попала сумма налога: 2 500 + 250 = 2 750")
    odd = UPD.replace("| 2 500,00 | 2 750,00 |", "| 2 500,00 | 2 950,00 |")
    check("vat" in invoice.parse_sheet(odd, odd)["rows"][0]["flags"], "с НДС больше без НДС не на ставку: строка помечена")
    lost = UPD.replace("| 2 500,00 | 2 750,00 |", "| 2 500,00 |  |")
    one = invoice.merge([invoice.parse_sheet(lost, lost)])
    check(one["rows"][0]["gross"] == 2750.0 and "vat_calc" in one["rows"][0]["flags"],
          "«с НДС» не прочитана: досчитана по ставке других строк (а не сумма без НДС молча)")
    mixed = lost.replace("| 872,73 | 960,00 |", "| 872,73 | 1 064,73 |").replace("ИТОГО: 4 460,00", "ИТОГО: 4 564,73")
    one = invoice.merge([invoice.parse_sheet(mixed, mixed)])
    check(one["rows"][0]["gross"] == 2500.0 and "net" in one["rows"][0]["flags"], "ставки в листе разные (10% и 22%): строка без «с НДС» — вопрос шефу")
    ocr = UPD.replace("ИТОГО: 4 460,00", "ИТОГО: 4 054,55") + "\nВсего к оплате (9) | 4 054,55 | Х | 405,45 | 4 460,00"
    one = invoice.merge([invoice.parse_sheet(ocr, ocr)])
    check(one["total"] == 4460.0, "модель взяла итог без НДС: берём итог с листа, равный сумме строк")
    noit = UPD.replace("ИТОГО: 4 460,00", "ИТОГО:")
    check(invoice.merge([invoice.parse_sheet(noit, noit + "\nИтого: 4 460,00\nВ том числе НДС: 405,45")])["total"] == 4460.0,
          "модель не дала итог: он есть в тексте листа («В том числе НДС» не итог)")
    check(invoice.table_sheet(grid)["total"] == 3710.0, "без модели: итог из строки «Всего к оплате», а не пусто")
    check(invoice.totals_in("Всего НДС 22% | 6 101,34 | 1 342,29 | 7 443,63\nВсего к оплате (9) | 33 073,24 | 4 039,48 | 37 112,72") == [37112.72],
          "итог УПД: самое большое число строки «Всего к оплате», «Всего НДС 22%» не итог")
    data = {"doc": invoice.merge([invoice.parse_sheet(UPD, UPD)]), "edits": {"supplier": "ООО Выдумка"}}
    data["doc"]["rows"].append(dict(data["doc"]["rows"][2], n="4", flags=[]))      # строку прочитали дважды
    sv = invoice.screen(data, [], {}, {}, {})
    check(sv["gap"] == 750.0 and any("Соус неведомый" in w and "лишняя" in w for w in sv["warns"])
          and any("не сходится с итогом" in b for b in sv["blockers"]), "строк больше итога: подсказка, какая лишняя, и передать нельзя")
    data["edits"]["total_ok"] = True
    check(not any("итогом" in b for b in invoice.screen(data, [], {}, {}, {})["blockers"]), "шеф сверил с бумагой: можно передать")
    data["edits"] = {"supplier": "ООО Выдумка", "total": 5210.0}
    sv = invoice.screen(data, [], {}, {}, {})
    check(sv["gap"] is None and sv["total_doc"] == 5210.0, "шеф вписал итог с листа сам: сверяется с ним")
    data["doc"]["rows"].pop()
    data["doc"]["total"] = None
    data["edits"] = {}
    check(any("Итог на листе не прочитан" in w for w in invoice.screen(data, [], {}, {}, {})["warns"]), "итог не прочитан: шеф видит предупреждение")
    net = [dict(r, gross=r["net"]) for r in invoice.merge([invoice.parse_sheet(UPD, UPD)])["rows"]]
    check("без НДС" in invoice.why_gap(net, 4054.55, 4460.0), "строки без НДС против итога с НДС: так и сказано")
    check(invoice.number("24 924;72") == 24924.72 and invoice.number("1 854:55") == 1854.55 and invoice.number("12,218") == 12.218,
          "OCR написал копейки через «;» или «:»: число не раздувается в сто раз")
    check(invoice.totals_in("Всего к оплате (9) | 36 297,38 | 3 493;84 | 39 791;22") == [39791.22], "итог с «;» вместо запятой прочитан")
    blown = grid.replace("| 960,00", "| 96 000")
    ts = invoice.table_sheet(blown)
    check(ts["rows"][1]["gross"] == 960.0 and "shift" in ts["rows"][1]["flags"],
          "сумма без запятой (96 000 вместо 960,00) исправлена по сумме без НДС и ставке, строка помечена")
    semi = grid.replace("| 960,00", "| 960;00").replace("| 3 710,00", "| 3 710;00")
    ts = invoice.table_sheet(semi)
    check(ts["rows"][1]["gross"] == 960.0 and not ts["rows"][1]["flags"] and ts["total"] == 3710.0, "«;» вместо запятой в таблице без ИИ: суммы и итог верные")

    print("Накладные по фото: экран шефа")
    ocr, model = FakeOcr(), FakeInvoiceLLM()
    chef.READER = invoice.Reader([("модель", model, "m")], env={"YC_API_KEY": "ключ", "YC_FOLDER_ID": "папка"},
                                 log=lambda *a: None, opener=ocr)
    st, r = boss.call("GET", "me")
    check(st == 200 and r["invoices"] is True, "кабинет знает про накладные")
    st, _ = stranger.call("GET", "invoices")
    check(st == 401, "без входа накладные закрыты")
    st, r = boss.call("POST", "invoice/new", {})
    first = r["id"]
    st, r = boss.call("POST", "invoice/read", {"id": first})
    check(st == 400, "без фото читать нечего")
    st, r = boss.call("POST", "invoice/page?id=%d&n=2&copy=orig" % first, raw=photo(BILL) + b"\x00" * 1200)
    check(st == 400, "листы добавляются по порядку")
    st, r = boss.call("POST", "invoice/page?id=%d&n=1&copy=read" % first, raw=b"not a photo " * 300)
    check(st == 400, "не фото отклонено")
    boss.call("POST", "invoice/delete", {"id": first})
    fake.paths.clear()
    iid, r = shoot(boss, [UPD_HEAD, UPD_TAIL])
    v = r.get("view") or {}
    check(r["state"] == "draft" and r["pages"] == 2 and v.get("kind") == "УПД" and v.get("number") == "УПД-9"
          and len(v.get("rows") or []) == 3, "два листа прочитаны в один приход")
    check(ocr.models == ["table", "table"], "лист, где всё сошлось, читается одним проходом")
    check([(x["n"], x["rows"], x["kind"]) for x in r["sheets"]] == [(1, 2, "УПД"), (2, 1, "УПД")],
          "на экране видно, что дал каждый лист")
    check(v["supplier"] == "ИП Рыбак" and v["supplier_how"] == "guess" and "ООО Молоко" in v["vendors"], "поставщик iiko подобран по названию и помечен")
    rows = {x["i"]: x for x in v["rows"]}
    check(rows[0]["product"] == "Судак" and rows[0]["how"] == "guess" and rows[0]["price"] == 550.0, "товар подобран по названию, цена с НДС")
    check(rows[0]["cmp"] == {"old": 500.0, "date": ago(7)[:10], "pct": 10.0, "level": "red"} and v["red"] == 1, "цена выросла на 10% против прошлого прихода от этого поставщика: красным")
    check(rows[1]["product"] == "Сливки кулинарные" and rows[1]["iiko_qty"] == 6 and rows[1]["iiko_unit"] == "л" and "note" in rows[1]["flags"]
          and rows[1]["cmp"] is None, "штуки по литру пересчитаны в литры; пометка от руки спрошена; чужого поставщика не сравниваем")
    check(rows[2]["product"] == "" and v["blockers"] and v["total"] == 4460.0, "незнакомый товар: накладную передать нельзя")
    st, _ = boss.call("POST", "invoice/send", {"id": iid})
    check(st == 400, "без товара iiko в строке не отправить")
    st, r = boss.call("POST", "invoice/edit", {"id": iid, "row": {"i": 1, "product": "Сливки кулинарные", "qty": 5, "gross": 960, "ok": True}})
    x = r["view"]["rows"][1]
    check(st == 200 and x["qty"] == 5 and x["gross"] == 800.0 and x["iiko_qty"] == 5 and x["flags"] == [] and x["how"] == "chef",
          "пришло меньше: сумма пересчитана по цене листа, строка подтверждена")
    st, r = boss.call("POST", "invoice/edit", {"id": iid, "row": {"i": 2, "product": "Выдуманный товар"}})
    check(st == 400, "товара не из iiko выбрать нельзя")
    st, r = boss.call("POST", "invoice/edit", {"id": iid, "row": {"i": 2, "product": "сахар - песок", "qty": 3, "iiko_qty": 3, "gross": 750, "ok": True}})
    x = r["view"]["rows"][2]
    check(st == 200 and x["product"] == "Сахар - песок" and x["iiko_qty"] == 1.5 and x["price"] == 500.0, "товар выбран шефом, 3 уп по 500 г = 1,5 кг")
    st, r = boss.call("POST", "invoice/edit", {"id": iid, "row": {"i": 2, "iiko_qty": 3}})
    check(r["view"]["rows"][2]["iiko_qty"] == 3 and r["view"]["rows"][2]["price"] == 250.0, "количество в iiko шеф поправил сам")
    st, r = boss.call("POST", "invoice/edit", {"id": iid, "number": "12"})
    check(any("уже есть в iiko" in w for w in r["view"]["warns"]), "накладная с таким номером от поставщика уже в iiko: предупреждение")
    st, r = boss.call("POST", "invoice/edit", {"id": iid, "number": "УПД-9", "date": "2026-11-09", "supplier": "ИП Рыбак"})
    check(r["view"]["date"] == "2026-11-09" and r["view"]["supplier_how"] == "chef" and not r["view"]["blockers"], "шапка поправлена, поставщик подтверждён")
    st, r = boss.call("POST", "invoice/edit", {"id": iid, "add": {"name": "Лёд", "qty": 2, "unit": "кг", "gross": 100}})
    check(len(r["view"]["rows"]) == 4 and r["view"]["blockers"], "строка, добавленная шефом")
    st, r = boss.call("POST", "invoice/edit", {"id": iid, "row": {"i": 3, "skip": True}})
    check(r["view"]["rows"][3]["skip"] and r["view"]["total"] == 4300.0 and not r["view"]["blockers"], "строку можно не вносить")
    st, r = boss.call("POST", "invoice/send", {"id": iid})
    k = r.get("iiko") or {}
    check(st == 200 and r["state"] == "ready" and k["conducted"] is False and k["store"] == "Склад кухня" and k["supplier"] == "ИП Рыбак"
          and k["sum"] == 4300.0 and [(i["product_id"], i["amount"], i["sum"]) for i in k["items"]]
          == [("p-sudak", 5, 2750.0), ("p-cream", 5, 800.0), ("p-sugar", 3, 750.0)], "готовая накладная: что уйдёт в iiko, без проведения")
    check(fake.paths and all(p in stock.READ_ONLY_PATHS for p in fake.paths), "в iiko ничего не записано: только чтение")
    st, _ = boss.call("POST", "invoice/edit", {"id": iid, "number": "1"})
    check(st == 409, "готовую накладную править нельзя, пока её не вернули")
    st, _ = boss.call("POST", "invoice/delete", {"id": iid})
    check(st == 409, "готовую накладную не удалить")
    st, r = boss.call("GET", "invoices")
    check(st == 200 and [(i["id"], i["state"], i["supplier"], i["total"]) for i in r["invoices"]] == [(iid, "ready", "ИП Рыбак", 4300.0)], "история накладных")
    today = stock.venue_now().date()
    ids = lambda path: [i["id"] for i in boss.call("GET", path)[1]["invoices"]]
    far = (today - datetime.timedelta(days=40)).isoformat()
    check(ids("invoices?from=2026-11-09") == [iid] and ids("invoices?from=2026-11-01&to=2026-11-09") == [iid]
          and ids("invoices?to=2026-11-09&from=2026-11-10") == [iid], "история по датам: день документа, несколько дней, даты в любом порядке")
    check(ids("invoices?from=%s" % today.isoformat()) == [iid] and ids("invoices?from=%s&to=%s" % (far, far)) == []
          and ids("invoices?from=2026-11-07") == [] and ids("invoices?from=abc") == [iid],
          "история по датам: день, когда сняли, тоже подходит; пустой день пуст; кривая дата — вся история")
    c = http.client.HTTPConnection("127.0.0.1", boss.port, timeout=30)
    c.request("GET", "/chef/api/invoice/photo?id=%d&n=2" % iid, headers={"Cookie": boss.cookie})
    resp = c.getresponse()
    body = resp.read()
    c.close()
    check(resp.status == 200 and body == photo(UPD_TAIL) + b"\x00" * 1200 and resp.getheader("Content-Type") == "image/jpeg", "исходное фото хранится и открывается из истории")
    st, _ = stranger.call("GET", "invoice/photo?id=%d&n=1" % iid)
    check(st == 401, "фото без входа не отдаётся")
    st, r = boss.call("GET", "invoice/catalog")
    check(st == 200 and {"name": "Лайм", "unit": "кг"} in r["catalog"] and not any(p["name"] == "Тирамису" for p in r["catalog"]), "для выбора — вся номенклатура товаров, без блюд")

    print("Накладные по фото: память и сбои")
    iid2, r = shoot(boss, [UPD])
    v = r["view"]
    check(v["supplier"] == "ИП Рыбак" and v["supplier_how"] == "known", "поставщик запомнен по ИНН")
    check([x["how"] for x in v["rows"]] == ["guess", "known", "known"] and v["rows"][2]["iiko_qty"] == 3, "подтверждённые шефом товары и пересчёт запомнены, неподтверждённый — нет")
    st, r = boss.call("POST", "invoice/reopen", {"id": iid})
    check(st == 200 and r["state"] == "draft", "готовую накладную можно вернуть на правку")
    st, r = boss.call("POST", "invoice/delete", {"id": iid2})
    check(st == 200 and not os.path.exists(os.path.dirname(chef.photo_path(iid2, 1))), "черновик удаляется вместе с фото")
    model.broken = True
    iid3, r = shoot(boss, [BILL])
    check(r["state"] == "error" and "ИИ не ответил" in r["error"] and "модель: " in r["error"] and "нет связи" in r["error"],
          "ИИ не ответил: на экране причина по модели, фото на месте")
    with open(chef.photo_path(iid3, 1) + ".txt", encoding="utf-8") as f:
        check("ТЕКСТ table:" in f.read(), "что вернуло распознавание, сохранено рядом с фото для разбора сбоя")
    model.broken = False
    model.reply = "Извините, я не могу обсуждать эту тему. Давайте поговорим о чём-нибудь ещё."
    iid4, r = shoot(boss, [BILL])
    check(r["state"] == "error" and "не в том виде: «Извините, я не могу обсуждать" in r["error"], "модель ответила не по делу: начало её ответа видно на экране")
    st, t = boss.call("GET", "invoice/trace?id=%d" % iid4)
    check(st == 200 and t["text"].startswith("ЛИСТ 1\nОТВЕТ модель:\nИзвините") and "ТЕКСТ table:" in t["text"] and "ИП Рыбак" in t["text"],
          "«Что прочитал ИИ»: ответ модели и текст листа открываются с экрана")
    st, _ = stranger.call("GET", "invoice/trace?id=%d" % iid4)
    check(st == 401, "без входа записи о чтении закрыты")
    model.reply = None
    model.limit, model.asked = 3000, []
    iid5, r = shoot(boss, [UPD])
    check(r["state"] == "draft" and model.asked == [6000, 2000], "модель отказала в длинном ответе: повтор с коротким прошёл")
    model.limit = 100
    iid6, r = shoot(boss, [UPD])
    check(r["state"] == "error" and "ошибка 400" in r["error"] and "max_tokens" in r["error"], "отказ модели показан с её причиной")
    model.limit = 100000
    for x in (iid5, iid6):
        boss.call("POST", "invoice/delete", {"id": x})
    st, _ = boss.call("POST", "invoice/read", {"id": iid3})
    r = wait_read(boss, iid3)[1]
    check(r["state"] == "draft" and r["view"]["kind"] == "Счёт на оплату" and r["view"]["number"] == "77", "повторное чтение; один счёт без накладной тоже принимается")
    ocr.down = True
    iid4, r = shoot(boss, [BILL])
    check(r["state"] == "error" and "403" in r["error"], "распознавание текста недоступно: причина показана")
    ocr.down = False
    old, chef.CACHE = chef.CACHE, False
    st, r = boss.call("GET", "invoice?id=%d" % iid3)
    check(st == 200 and "iiko" in r["view"]["warns"][0] and r["view"]["rows"][0]["product"] == "", "без iiko лист всё равно прочитан, товары не подставлены")
    chef.CACHE = old
    print("Накладные по фото: запись в iiko отдельной учёткой")
    writes = lambda: [p for p in fake.paths if p not in stock.READ_ONLY_PATHS]
    check(writes() == [] and not os.path.exists(chef.account_path()), "пока учётки для накладных нет, в iiko ничего не писалось")
    os.environ["IIKO_SERVER_URL"], chef.WRITE_OPENER = "https://iiko.test/resto", fake
    st, r = boss.call("GET", "me")
    check(r["owner"] is True and not chef.is_owner({"id": 999}), "учётку задаёт только владелец кабинета (вошёл первым)")
    st, r = boss.call("POST", "invoice/account", {"login": "api_reports", "password": "пароль"})
    check(st == 400 and "отчётов" in r["error"], "учётку для отчётов под запись не принять")
    st, r = boss.call("POST", "invoice/account", {"login": "api_invoices", "password": "не тот"})
    check(st == 400 and "не пустила" in r["error"] and not os.path.exists(chef.account_path()), "неверный пароль: учётка не сохранена")
    st, r = boss.call("POST", "invoice/account", {"login": "api_invoices", "password": " секрет "})
    check(st == 200 and r == {"set": True, "login": "api_invoices"} and oct(os.stat(chef.account_path()).st_mode & 0o777) == "0o600",
          "учётка проверена входом в iiko и сохранена в закрытый файл")
    st, r = boss.call("POST", "invoice/account", {"check": True})
    check(r == {"set": True, "login": "api_invoices"} and "секрет" not in json.dumps(r, ensure_ascii=False), "экран показывает логин, пароль не отдаётся")
    fake.write = "timeout"
    st, r = boss.call("POST", "invoice/send", {"id": iid})
    check(st == 200 and r["state"] == "ready" and r["iiko_doc"]["ok"] is False and r["iiko_doc"]["unclear"] is True, "iiko не ответила: накладная готова, исход неизвестен")
    st, _ = boss.call("POST", "invoice/iiko", {"id": iid})
    st2, _ = boss.call("POST", "invoice/reopen", {"id": iid})
    check(st == 409 and st2 == 409, "после неясной отправки нет ни слепого повтора, ни правки")
    fake.write = "denied"
    st, r = boss.call("POST", "invoice/iiko", {"id": iid, "again": True})
    check(r["iiko_doc"]["ok"] is False and not r["iiko_doc"]["unclear"] and "нет права" in r["iiko_doc"]["error"], "у учётки нет права: причина на экране")
    fake.write = "invalid"
    st, r = boss.call("POST", "invoice/iiko", {"id": iid})
    check("Период закрыт" in r["iiko_doc"]["error"] and fake.docs == [], "iiko отклонила накладную: её слова на экране")
    fake.write = ""
    st, r = boss.call("POST", "invoice/iiko", {"id": iid})
    check(st == 200 and r["iiko_doc"]["ok"] is True and r["iiko_doc"]["number"] == "IN-7" and len(fake.docs) == 1, "накладная создана в iiko, номер показан")
    import xml.etree.ElementTree as ET
    d = ET.fromstring(fake.docs[0])
    check(d.findtext("status") == "NEW" and d.findtext("supplier") == "s-fish" and d.findtext("defaultStore") == KITCHEN
          and d.findtext("dateIncoming") == "09.11.2026" and d.findtext("documentNumber") == "ФОТО-%d" % iid,
          "в iiko ушла накладная БЕЗ проведения: статус NEW, действующий поставщик, склад кухни, дата документа")
    link = re.search(r"Фото: (https://\S+)", d.findtext("comment")).group(1)
    tail = link.split("/chef/p/")[1]
    c = http.client.HTTPConnection("127.0.0.1", boss.port, timeout=30)
    got = []
    for path in ("/chef/p/" + tail, "/chef/p/%s/2" % tail, "/chef/p/%s/9" % tail, "/chef/p/" + "x" * 24):
        c.request("GET", path)                      # без входа: как бухгалтер из iikoOffice
        resp = c.getresponse()
        got.append((resp.status, resp.read()))
    check(link.startswith("https://127.0.0.1") and got[0][0] == 200 and "ИП Рыбак" in got[0][1].decode() and got[1][0] == 200
          and got[1][1][:3] == b"\xff\xd8\xff" and got[2][0] == 404 and got[3][0] == 404,
          "в примечании iiko ссылка на фото: листы открываются без входа, чужая ссылка не открывает ничего")
    c.request("GET", "/chef/p/%s/2?dl=1" % tail)
    resp = c.getresponse()
    body, disp = resp.read(), resp.getheader("Content-Disposition") or ""
    check(resp.status == 200 and body[:3] == b"\xff\xd8\xff" and "attachment" in disp and "list-2.jpg" in disp
          and "Скачать все листы (2)" in got[0][1].decode() and "?dl=1" in got[0][1].decode() and not got[1][0] != 200,
          "«Скачать все листы»: каждый лист скачивается отдельным файлом, без архива")
    its = [(i.findtext("product"), float(i.findtext("amount")), float(i.findtext("sum")), float(i.findtext("price")), i.findtext("store")) for i in d.iter("item")]
    check(its == [("p-sudak", 5.0, 2750.0, 550.0, KITCHEN), ("p-cream", 5.0, 800.0, 160.0, KITCHEN), ("p-sugar", 3.0, 750.0, 250.0, KITCHEN)],
          "строки: товар iiko, количество в единицах iiko, сумма и цена с НДС")
    st, _ = boss.call("POST", "invoice/iiko", {"id": iid, "again": True})
    st2, _ = boss.call("POST", "invoice/reopen", {"id": iid})
    check(st == 409 and st2 == 409 and len(fake.docs) == 1, "вторую такую же накладную в iiko не создать, готовую в iiko не править")
    check(set(writes()) <= invoice.WRITE_PATHS and "PROCESSED" not in fake.docs[0], "запись в iiko: только создание приходной, проведения нет")
    try:
        invoice.Writer("https://iiko.test/resto", "api_invoices", "секрет", opener=fake).call("POST", "/documents/import/outgoingInvoice", {})
        check(False, "чужой адрес записи отклонён")
    except invoice.IikoRefused:
        check(True, "чужой адрес записи отклонён")
    st, r = boss.call("POST", "invoice/account", {"off": True})
    check(r["set"] is False and not os.path.exists(chef.account_path()), "учётку можно убрать: запись в iiko выключена")
    chef.WRITE_OPENER = None
    with open(os.path.join(HERE, "chef.html"), encoding="utf-8") as f:
        page = f.read()
    check("Накладная по фото" in page and 'capture="environment"' in page and "invoice/send" in page, "на странице есть экран накладных с камерой")
    gal = re.search(r'<input type="file" id="gal"[^>]*>', page)
    m = re.search(r"const MAX_INV_PAGES = (\d+)", page)
    check(gal and "multiple" in gal.group(0) and "capture" not in gal.group(0) and "Выбрать фото из телефона" in page
          and m and int(m.group(1)) == invoice.MAX_PAGES, "можно выбрать готовые фото из галереи телефона, сразу несколько листов")



class FakePush:
    """Подставная служба push: записывает, что ей прислали. gone — адреса отписавшихся телефонов (ответ 410)."""

    def __init__(self):
        self.sent, self.gone = [], set()

    def __call__(self, req, timeout=None):
        self.sent.append((req.full_url, dict(req.header_items()), req.data))
        if req.full_url in self.gone:
            raise urllib.error.HTTPError(req.full_url, 410, "gone", {}, io.BytesIO(b""))
        return type("R", (io.BytesIO,), {"status": 201})(b"")


def phone_sub(n):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    pub = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(serialization.Encoding.X962,
                                                                           serialization.PublicFormat.UncompressedPoint)
    return {"endpoint": "https://push.test/sub/%d" % n, "keys": {"p256dh": chef.b64u(pub), "auth": chef.b64u(os.urandom(16))}}


def check_count(boss, stranger, fake):
    print("Пересчёт склада раз в неделю")
    rows = [olap_row("p-a", 1, "SESSION_WRITEOFF", out=1), olap_row("p-a", 2, "SESSION_WRITEOFF", out=1),
            olap_row("p-a", 3, "INVOICE", inn=5), olap_row("p-b", 1, "WRITEOFF", out=1), olap_row("p-b", 9, "INVENTORY_CORRECTION", inn=3),
            olap_row("p-pf-own", 1, "PRODUCTION", inn=2), olap_row("p-pf-own", 2, "SESSION_WRITEOFF", out=2),
            olap_row("p-pf-raw", 1, "SESSION_WRITEOFF", out=4), olap_row("p-pf-raw", 2, "SESSION_WRITEOFF", out=4),
            olap_row("p-c", 1, "WRITEOFF")]
    its = [{"id": "p-a", "name": "А", "unit": "кг", "type": "GOODS"}, {"id": "p-b", "name": "Б", "unit": "кг", "type": "GOODS"},
           {"id": "p-c", "name": "В", "unit": "кг", "type": "GOODS"},
           {"id": "p-pf-own", "name": "Фарш ПФ", "unit": "кг", "type": "PREPARED"},
           {"id": "p-pf-raw", "name": "Соус ПФ", "unit": "кг", "type": "PREPARED"}]
    picked, skipped, stats = stock.count_pick(its, rows, 10)
    check([x["id"] for x in picked] == ["p-a", "p-pf-own", "p-b"] and skipped == 1,
          "выбор: чаще всего в движении — первым; инвентаризация и нулевые строки не движение; заготовка без своего прихода не берётся")
    check(picked[1]["prepared"] and stock.count_pick(its, rows, 1)[0][0]["id"] == "p-a", "заготовка со своим остатком считается как товар; список режется по числу")
    week = [olap_row("p-a", d, "SESSION_WRITEOFF", out=1) for d in range(1, 180, 7)]          # 26 недель подряд
    week += [olap_row("p-b", d, "SESSION_WRITEOFF", out=1) for d in range(1, 180, 2)]        # через день
    week += [olap_row("p-c", d, "SESSION_WRITEOFF", out=1) for d in range(1, 180, 30)]       # раз в месяц
    picked, _, stats = stock.count_pick(its, week, 0)
    check(stats["total"] == 3 and stats["weekly"] == 2 and [b["count"] for b in stats["bands"]] == [0, 1, 1, 1] and stats["auto"],
          "сводка по частоте движения за полгода: через день, раз в неделю, реже")
    check(len(picked) == 3 and stock.COUNT_MIN == 10, "авто: берём всё, что раз в неделю и чаще, но не меньше 10 (тут товаров меньше — все)")
    many_rows = [olap_row("m%d" % i, d, "WRITEOFF", out=1) for i in range(80) for d in range(1, 180, 3)]
    many_items = [{"id": "m%d" % i, "name": "М%d" % i, "unit": "кг", "type": "GOODS"} for i in range(80)]
    check(len(stock.count_pick(many_items, many_rows, 0)[0]) == stock.COUNT_MAX, "авто: не больше 60 товаров в неделю")
    many = [{"id": "x%d" % i, "name": "Товар %02d" % i} for i in range(9)]
    places = {"x0": "Морозилка", "x1": "Морозилка", "x2": "Морозилка", "x3": "Холодильник", "x4": "Холодильник", "x5": "Холодильник"}
    split = stock.count_split(many, [0, 2, 4], places)
    check(sorted(len(v) for v in split.values()) == [3, 3, 3] and sorted(sum(split.values(), [])) == sorted(x["id"] for x in many),
          "список делится на дни поровну, каждый товар один раз")
    check(any(set(v) == {"x0", "x1", "x2"} for v in split.values()) and any(set(v) == {"x3", "x4", "x5"} for v in split.values()),
          "одно место хранения — целиком в один день")
    split = stock.count_split(many, [1, 3], {"x8": "Сухой склад", "x7": "Морозилка"})
    check(sorted(len(v) for v in split.values()) == [4, 5], "два дня: 9 товаров как 5 + 4")

    st, r = boss.call("GET", "count")
    check(st == 200 and r["plan"] is None and r["default_days"] == [0, 2, 4], "плана пересчёта ещё нет, по умолчанию пн, ср, пт")
    st, _ = stranger.call("GET", "count")
    check(st == 401, "без входа пересчёт закрыт")
    st, r = boss.call("POST", "count/plan", {"days": [], "top": 6})
    check(st == 400, "без дней план не составить")
    st, r = boss.call("POST", "count/plan", {"days": [0, 2], "top": 0, "hour": 10})
    check(st == 200 and r["plan"]["stats"]["auto"] and r["plan"]["stats"]["total"] == 8 and r["plan"]["count"] == 8,
          "авто: в плане видно, сколько товаров было в движении за полгода")
    st, r = boss.call("POST", "count/plan", {"days": [0, 2], "top": 6, "hour": 10})
    plan = r.get("plan") or {}
    names = [i["name"] for d in plan.get("days", []) for i in d["items"]]
    check(st == 200 and len(names) == 6 and "Судак" in names and "Лосось для роллов ПФ" not in names and plan["skipped"] == 1,
          "план из iiko: 6 самых ходовых товаров, заготовка без прихода пропущена")
    check([len(d["items"]) for d in plan["days"]] == [3, 3] and [d["weekday"] for d in plan["days"]] == [0, 2], "по 3 товара в понедельник и среду")
    sudak = next(i for d in plan["days"] for i in d["items"] if i["name"] == "Судак")
    st, _ = boss.call("POST", "count/place", {"id": sudak["id"], "place": "  Морозилка   1 "})
    st2, _ = boss.call("POST", "count/place", {"id": "p-dish", "place": "Бар"})
    check(st == 200 and st2 == 404 and chef.db.places()[sudak["id"]] == "Морозилка 1", "место хранения сохраняется в кабинете, только для товаров пересчёта")
    st, r = boss.call("POST", "count/resplit", {})
    where = next(d for d in r["plan"]["days"] if any(i["name"] == "Судак" for i in d["items"]))
    check(st == 200 and where["items"][0]["name"] == "Судак" and where["places"][0] == "Морозилка 1", "товары с местом — первыми, по порядку обхода")
    wd = where["weekday"]
    st, c = boss.call("POST", "count/open", {"weekday": wd})
    st2, c2 = boss.call("POST", "count/open", {"weekday": wd})
    check(st == 200 and c["id"] == c2["id"] and c["done"] == 0 and all("book" not in i for i in c["items"]),
          "пересчёт дня открывается один на неделю; учётный остаток до ввода не показан")
    st, _ = boss.call("POST", "count/open", {"weekday": 5})
    check(st == 404, "дня не из плана нет")
    st, c = boss.call("POST", "count/item", {"count": c["id"], "id": sudak["id"], "qty": 1.5})
    it = next(i for i in c["items"] if i["id"] == sudak["id"])
    check(st == 200 and c["done"] == 1 and it["book"] == 2.0 and it["diff"] == -0.5, "после ввода видно: в iiko 2 кг, разница −0,5")
    st, _ = boss.call("POST", "count/item", {"count": c["id"], "id": sudak["id"], "qty": -1})
    check(st == 400, "отрицательное количество не принять")
    old_acc = os.environ.pop("IIKO_INVOICE_LOGIN", None)
    st, r = boss.call("POST", "count/send", {"count": c["id"]})
    check(st == 409 and not fake.inventories, "без учётки акт в iiko не уходит")
    chef.WRITE_OPENER = fake
    st, r = boss.call("POST", "invoice/account", {"login": "api_invoices", "password": "секрет"})
    check(st == 200, "учётка накладных задана: та же пишет акты (решение Андрея 18.11.2026)")
    fake.write = "timeout"
    st, r = boss.call("POST", "count/send", {"count": c["id"]})
    check(st == 200 and r["result"]["unclear"] and r["state"] == "draft", "iiko не ответила: исход неизвестен, пересчёт остаётся черновиком")
    st, r = boss.call("POST", "count/send", {"count": c["id"]})
    check(st == 409 and "iikoOffice" in r["error"], "повтор только после проверки в iikoOffice")
    fake.write = ""
    st, r = boss.call("POST", "count/send", {"count": c["id"], "again": True})
    check(st == 200 and r["state"] == "sent" and r["iiko_doc"]["number"] == "INV-3" and len(fake.inventories) == 1, "акт инвентаризации создан в iiko")
    import xml.etree.ElementTree as ET
    d = ET.fromstring(fake.inventories[0])
    lines = [(i.findtext("productId"), i.findtext("amountContainer")) for i in d.iter("item")]
    check(d.findtext("status") == "NEW" and "PROCESSED" not in fake.inventories[0] and d.findtext("storeId") == KITCHEN
          and lines == [(sudak["id"], "1.500")] and d.findtext("documentNumber") == "ПЕР-%d" % c["id"],
          "акт без проведения (NEW), склад кухни, только посчитанные товары")
    check(set(p for p in fake.paths if p not in stock.READ_ONLY_PATHS) <= invoice.WRITE_PATHS, "запись в iiko только по разрешённым адресам")
    st, _ = boss.call("POST", "count/send", {"count": c["id"], "again": True})
    st2, _ = boss.call("POST", "count/item", {"count": c["id"], "id": sudak["id"], "qty": 3})
    check(st == 409 and st2 == 409 and len(fake.inventories) == 1, "отправленный пересчёт второй раз не уходит и не правится")

    print("Напоминания push")
    fp = FakePush()
    chef.PUSH, chef.PUSH_OPENER = None, fp
    st, me = boss.call("GET", "me")
    check(st == 200 and len(chef.b64u_dec(me["vapid"])) == 65, "кабинет отдаёт открытый ключ VAPID")
    check(oct(os.stat(os.path.join(chef.DATA, "vapid.json")).st_mode & 0o777) == "0o600", "ключ VAPID закрыт от чужих (600)")
    st, _ = boss.call("POST", "push/subscribe", {"sub": {"endpoint": "http://evil", "keys": {}}})
    check(st == 400, "кривая подписка не принимается")
    s1, s2 = phone_sub(1), phone_sub(2)
    st, _ = boss.call("POST", "push/subscribe", {"sub": s1})
    st2, _ = boss.call("POST", "push/subscribe", {"sub": s2})
    check(st == 200 and st2 == 200 and len(chef.db.all("SELECT * FROM push_subs")) == 2, "телефоны подписаны")
    today = stock.venue_today()
    monday = datetime.datetime.combine(today - datetime.timedelta(days=today.weekday()), datetime.time(9, 0))
    other = 2 if wd == 0 else 0
    at = lambda w, h: monday + datetime.timedelta(days=w, hours=h - 9)       # noqa: E731
    check(chef.remind_tick(at(wd, 9)) == [] and not fp.sent, "до часа напоминания тихо")
    check(chef.remind_tick(at(1, 12)) == [], "в день без пересчёта тихо")
    fp.gone.add(s2["endpoint"])
    check(chef.remind_tick(at(other, 11)) == ["утро"] and len(fp.sent) == 2, "в день пересчёта утром — напоминание всем телефонам")
    url, heads, body = fp.sent[0]
    check(heads.get("Content-encoding") == "aes128gcm" and heads.get("Authorization", "").startswith("vapid t=") and "Сегодня пересчёт".encode() not in body,
          "уведомление зашифровано и подписано (Web Push)")
    check(len(chef.db.all("SELECT * FROM push_subs")) == 1, "отписавшийся телефон (410) убран")
    check(chef.remind_tick(at(other, 12)) == [], "утреннее напоминание — один раз")
    check(chef.remind_tick(at(other, 18)) == ["вечер"], "вечером ещё раз, если пересчёт не отправлен")
    check(chef.remind_tick(at(wd, 18)) == ["утро"], "отправленный пересчёт вечером не напоминает")
    st, r = boss.call("POST", "push/test", {})
    check(st == 200 and r["sent"] == 1, "кнопка «Проверить» шлёт пробное уведомление")
    c = http.client.HTTPConnection("127.0.0.1", boss.port, timeout=10)
    c.request("GET", "/chef/sw.js")
    resp = c.getresponse()
    js = resp.read().decode()
    check(resp.status == 200 and "javascript" in resp.getheader("Content-Type") and "showNotification" in js, "служба уведомлений отдаётся")
    with open(os.path.join(HERE, "chef.html"), encoding="utf-8") as f:
        page = f.read()
    check("Пересчёт склада" in page and "push/subscribe" in page and "count/send" in page, "на странице есть экран пересчёта и включение напоминаний")
    chef.PUSH, chef.PUSH_OPENER, chef.WRITE_OPENER = None, None, None
    boss.call("POST", "invoice/account", {"off": True})
    if old_acc:
        os.environ["IIKO_INVOICE_LOGIN"] = old_acc


if __name__ == "__main__":
    main()

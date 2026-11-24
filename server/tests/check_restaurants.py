"""
Проверка «Катя для нескольких ресторанов» (этап 2): сервер берёт меню, ключи плат и коды официантов из кабинета.
Без интернета и без ключа Яндекса: запускает server.py на свободном порту с временной базой кабинета
и разговаривает с ним текстом, как плата и приложение официанта.

Запуск (из папки server):  python3 tests/check_restaurants.py
Нужны библиотеки сервера (websockets, grpc ...) и папка cabinet рядом с server.
"""
import asyncio
import base64
import json
import re
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import websockets

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(SERVER, "..", "cabinet"))
from store import Store   # noqa: E402

failed = []
total = [0]


def check(cond, what):
    total[0] += 1
    print(("  ок  " if cond else "  НЕ ПРОЙДЕНО: ") + what)
    if not cond:
        failed.append(what)


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def make_cabinet(tmp):
    data = os.path.join(tmp, "cabinet")
    st = Store(os.path.join(data, "cabinet.db"))
    keys = {}
    for name, menu in (("Династия", "menu.xlsx"), ("Учебный", os.path.join("tests", "menu_test.xlsx"))):
        rid = st.create_restaurant(name)
        folder = os.path.join(data, "restaurants", str(rid))
        os.makedirs(folder)
        shutil.copy(os.path.join(SERVER, menu), os.path.join(folder, "m.xlsx"))
        mid = st.add_menu(rid, "m.xlsx", "m.xlsx", 1, True, {}, None)
        st.activate_menu(rid, mid)
        tid = st.add_table(rid, "5" if rid == 1 else "3")
        wid, code = st.add_waiter(rid, "Офик %d" % rid)
        keys[rid] = {"device": st.new_table_key(rid, tid), "waiter": code, "pin": st.new_waiter_pin(rid, wid)}
    st.update_restaurant(2, {"assistant": "Маша", "greeting": "Привет из учебного ресторана!"})
    return keys


class Client:
    def __init__(self, ws):
        self.ws = ws
        self.got = []

    async def pump(self):
        try:
            async for m in self.ws:
                if isinstance(m, str):
                    self.got.append(json.loads(m))
        except websockets.ConnectionClosed:
            pass

    async def send(self, obj):
        await self.ws.send(json.dumps(obj, ensure_ascii=False))

    async def wait(self, kind, timeout=10, pred=lambda m: True):
        for _ in range(int(timeout * 20)):
            for m in self.got:
                if m.get("type") == kind and pred(m):
                    self.got.remove(m)
                    return m
            await asyncio.sleep(0.05)
        return None

    def kinds(self, kind):
        return [m for m in self.got if m.get("type") == kind]


async def connect(port, token):
    ws = await websockets.connect(f"ws://127.0.0.1:{port}/?token={token}", max_size=2 ** 22)
    c = Client(ws)
    asyncio.create_task(c.pump())
    return c


async def run(port, keys):
    # официанты
    w1 = await connect(port, keys[1]["waiter"].lower().replace("-", ""))   # код можно ввести как угодно
    w2 = await connect(port, keys[2]["waiter"])
    wl = await connect(port, "wai-legacy")
    for w in (w1, w2, wl):
        await w.send({"type": "hello", "role": "waiter", "name": "x"})
    i1, i2, il = (await w1.wait("waiter_init")), (await w2.wait("waiter_init")), (await wl.wait("waiter_init"))
    check(i1 and i1.get("name") == "Офик 1", "официант 1 вошёл по коду из кабинета")
    check(i2 and i2.get("name") == "Офик 2", "официант 2 вошёл по коду из кабинета")
    check(il is not None, "общий пароль официанта работает как раньше")
    check(i1 and i1.get("all_tables") == ["5"] and i2.get("all_tables") == ["3"], "официант видит столы своего ресторана")
    check(i1 and len(i1.get("vapid", "")) > 80, "ключ для push-уведомлений приходит официанту")
    # подписка на push (служба push здесь ненастоящая: отправка не дойдёт, но сервер должен попытаться)
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    point = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    p256 = base64.urlsafe_b64encode(point).rstrip(b"=").decode()
    auth = base64.urlsafe_b64encode(bytes(16)).rstrip(b"=").decode()
    await w2.send({"type": "push_subscribe", "sub": {"endpoint": "https://127.0.0.1:9/push", "keys": {"p256dh": p256, "auth": auth}}})
    ps = await w2.wait("push_subscribed")
    check(ps and ps["ok"], "официант подписался на push-уведомления")
    d0 = await connect(port, keys[1]["device"])
    await d0.send({"type": "push_subscribe", "sub": {}})
    e = await d0.wait("error")
    check(e and e.get("where") == "auth", "плата не может подписаться на уведомления официанта")

    # плата ресторана 1 по ключу: стол всегда её, даже если прислала другой номер
    d1 = await connect(port, keys[1]["device"])
    await d1.send({"type": "text", "table": "99", "text": "Позовите официанта"})
    r = await d1.wait("reply")
    check(r and r["intent"] == "call_waiter", "плата ресторана 1 по ключу: ответ")
    q1 = await w1.wait("request")
    ql = await wl.wait("request")
    check(q1 and q1["table"] == "5", "заявка пришла официанту ресторана 1, стол 5 (а не 99)")
    check(ql and ql["table"] == "5", "и официанту с общим паролем (тот же ресторан)")
    await asyncio.sleep(0.3)
    check(not w2.kinds("request"), "официанту другого ресторана заявка не пришла")

    # меню ресторана 1 — из кабинета (настоящее меню «Династии»), меню по умолчанию — учебное
    await d1.send({"type": "text", "text": "Сколько стоит борщ?"})
    r = await d1.wait("reply")
    check(r and "390" not in r["text"], "ресторан 1 отвечает по своему меню из кабинета: " + (r or {}).get("text", "")[:60])

    # планшет с Катей (katya-app): блюдо в ответе для фото, «Нравится» копится в корзине,
    # «всё, я сделал весь заказ» отправляет корзину официанту одной заявкой
    await d1.send({"type": "text", "text": "Сколько стоит карбонара?"})
    r = await d1.wait("reply")
    ds = (r or {}).get("dishes") or []
    check(bool(ds) and "арбонар" in ds[0]["name"], "в ответе блюдо для фото на планшете: " + str(ds[:1]))
    await d1.send({"type": "cart", "items": [{"id": str(ds[0]["id"]) if ds else "0", "qty": 2}]})
    await d1.send({"type": "text", "text": "Всё, я сделал весь заказ"})
    r = await d1.wait("reply")
    check(r and r["intent"] == "cart_order" and "× 2" in r["text"], "корзина планшета ушла: " + (r or {}).get("text", "")[:70])
    q = await w1.wait("request")
    check(q and q["table"] == "5" and q["kind"] == "order" and "арбонар" in q["text"], "официант получил заказ из корзины")
    await d1.send({"type": "text", "text": "Всё, я сделал весь заказ"})
    r = await d1.wait("reply")
    check(r and r["intent"] != "cart_order", "пустая корзина второй раз не отправляется")
    for _ in range(10):
        await asyncio.sleep(0.05)
    w1.got = [m for m in w1.got if m.get("type") != "request"]
    wl.got = [m for m in wl.got if m.get("type") != "request"]

    # плата ресторана 2 по ключу: своё меню (учебное), своё имя помощника, свои официанты
    d2 = await connect(port, keys[2]["device"])
    await d2.send({"type": "text", "text": "Сколько стоит борщ?"})
    r = await d2.wait("reply")
    check(r and "390 рублей" in r["text"], "ресторан 2 отвечает по своему меню")
    await d2.send({"type": "text", "text": "Позовите официанта"})
    await d2.wait("reply")
    q2 = await w2.wait("request")
    check(q2 and q2["table"] == "3", "заявка стола 3 пришла официанту ресторана 2 (номер, не ключ)")
    check(q2 and abs(q2.get("ts", 0) - time.time()) < 60, "у заявки точное время (таймер «ждёт N мин»)")
    await asyncio.sleep(0.3)
    check(not w1.kinds("request") and not wl.kinds("request"), "официантам ресторана 1 заявка ресторана 2 не пришла")

    # чужую заявку закрыть нельзя, свою — можно
    await w2.send({"type": "request_done", "id": q1["id"]})
    await asyncio.sleep(0.3)
    check(not w1.kinds("request_done"), "официант ресторана 2 не закрывает заявку ресторана 1")
    await w1.send({"type": "request_done", "id": q1["id"]})
    dn = await wl.wait("request_done")
    check(dn is not None, "официант ресторана 1 закрыл свою заявку")
    done = (dn or {}).get("done") or {}
    check(done.get("how") == "выполнено" and done.get("by") == "Офик 1" and done.get("table") == "5",
          "закрытая заявка ушла в историю смены: %s" % done)

    # история и посадка гостей ресторана 2: номер стола своего ресторана
    await w2.send({"type": "history", "table": "3"})
    h = await w2.wait("history")
    check(h and h["table"] == "3" and len(h["items"]) == 2, "история стола 3 ресторана 2")
    await w2.send({"type": "seat", "table": "3"})
    s = await w2.wait("seat_done")
    check(s and s["table"] == "3" and s["announced"] and "учебного" in s["text"], "посадка: приветствие из кабинета")
    check(await d2.wait("announce") is not None, "плата ресторана 2 получила приветствие")
    await w1.send({"type": "history", "table": "3"})
    h = await w1.wait("history")
    check(h and not h["items"], "официант ресторана 1 не видит историю стола 3 ресторана 2")

    # история смены приходит при входе; только своего ресторана
    w2c = await connect(port, keys[2]["waiter"])
    await w2c.send({"type": "hello", "role": "waiter"})
    i2c = await w2c.wait("waiter_init")
    hist = {x["id"]: x for x in (i2c or {}).get("history", [])}
    check(q2 and hist.get(q2["id"], {}).get("how") == "посадили новых гостей" and hist[q2["id"]]["table"] == "3"
          and q1["id"] not in hist and abs(i2c.get("now", 0) - time.time()) < 60,
          "история смены при входе: заявка стола 3 закрыта посадкой гостей, чужих заявок нет")
    # заявку никто не принял: напоминание, потом всем (здесь сроки 1 и 2 с вместо 3 и 6 минут)
    await d2.send({"type": "text", "text": "Позовите официанта"})
    await d2.wait("reply")
    q3 = await w2c.wait("request")
    r1 = await w2c.wait("request_remind", 8, pred=lambda m: q3 and m["id"] == q3["id"] and m["level"] == 1)
    r2 = await w2c.wait("request_remind", 8, pred=lambda m: q3 and m["id"] == q3["id"] and m["level"] == 2)
    check(r1 and r2, "заявку не приняли: напоминание, затем «никто не подошёл» всем официантам")
    await w2c.send({"type": "request_take", "id": q3["id"]})
    await w2c.wait("request_taken")
    await w2c.send({"type": "request_done", "id": q3["id"]})
    await w2c.wait("request_done")

    # старая плата с общим паролем: ресторан 1 (первый в кабинете), стол как прислала
    dl = await connect(port, "dev-legacy")
    await dl.send({"type": "hello", "table": "7"})
    await dl.send({"type": "text", "table": "7", "text": "Позовите официанта"})
    await dl.wait("reply")
    q = await w1.wait("request")
    check(q and q["table"] == "7", "старая плата (общий пароль) — стол 7 ресторана 1")
    dv = await wl.wait("devices", pred=lambda m: "7" in m["tables"])
    check(dv and "5" in dv["tables"] and not any(t.startswith("r") for t in dv["tables"]),
          "список столов на связи: только свои, номерами")

    bad = await connect(port, "tbl_wrong")
    e = await bad.wait("error")
    check(e and e.get("where") == "auth", "неверный ключ платы не пускают")

    # общие часы ресторана 1 (общий пароль официанта): официант входит по PIN из кабинета
    wt = await connect(port, "wai-legacy")
    await wt.send({"type": "hello", "role": "waiter", "watch": "w1"})
    await wt.wait("waiter_init")
    wv = await wl.wait("watches", pred=lambda m: any(x["watch"] == "w1" for x in m["list"]))
    check(wv and wv["list"][0]["name"] == "", "страница официанта видит часы, в которые никто не вошёл")
    await wt.send({"type": "watch_login", "pin": keys[2]["pin"]})
    f = await wt.wait("login_fail")
    check(f and f["left"] == 4, "PIN официанта другого ресторана на этих часах не подходит")
    await wt.send({"type": "watch_login", "pin": keys[1]["pin"]})
    ok = await wt.wait("login_ok")
    check(ok and ok["name"] == "Офик 1", "вход на часах по PIN")
    wv = await wl.wait("watches", pred=lambda m: any(x["name"] == "Офик 1" for x in m["list"]))
    check(wv is not None, "страница официанта видит, кто носит часы")
    # второй вызов с того же стола не создаётся (официант уже идёт, 24.11.2026): часы проверяем вызовом со стола 8
    await dl.send({"type": "text", "table": "8", "text": "Позовите официанта"})
    q = await wt.wait("request")
    dl.got.clear()
    await wt.send({"type": "request_take", "id": q["id"], "name": "кто-то", "eta": "soon"})
    tk = await wl.wait("request_taken", pred=lambda m: m["id"] == q["id"])
    check(tk and tk["by"] == "Офик 1", "«Через пару минут» с часов — от имени вошедшего официанта")
    an = await dl.wait("announce")
    check(an and an["text"] == "Официант принял ваш вызов и подойдёт к вам через пару минут.",
          "светильник стола сам говорит гостям: " + str((an or {}).get("text")))
    await wt.send({"type": "request_take", "id": q["id"], "eta": "now"})
    await asyncio.sleep(0.5)
    check(not dl.kinds("announce"), "второе нажатие по той же заявке светильник не повторяет")
    await wt.send({"type": "watch_logout"})
    check(await wt.wait("logout_ok") is not None, "«Сдать часы»")
    wv = await wl.wait("watches", pred=lambda m: any(x["watch"] == "w1" and not x["name"] for x in m["list"]))
    check(wv is not None, "после «Сдать часы» в них снова никто не вошёл")
    wb = await connect(port, "wai-legacy")
    await wb.send({"type": "hello", "role": "waiter", "watch": "w2"})
    await wb.wait("waiter_init")
    last = None
    for _ in range(5):
        await wb.send({"type": "watch_login", "pin": "0000"})      # такой ПИН кабинет не выдаёт
        last = await wb.wait("login_fail")
    check(last and last["left"] == 0 and last["wait"] > 0, "после 5 неверных PIN часы ждут")
    await wb.send({"type": "watch_login", "pin": keys[1]["pin"]})
    f = await wb.wait("login_fail")
    check(f and f["wait"] > 0, "пока часы ждут, не подходит даже верный PIN")
    await d0.send({"type": "watch_login", "pin": keys[1]["pin"]})
    e = await d0.wait("error")
    check(e and e.get("where") == "auth", "плата не может входить по PIN")

    # вход на часах по QR: часы показывают ссылку, телефон официанта её открывает, часы получают билет
    await wt.send({"type": "watch_qr"})
    qr = await wt.wait("watch_qr")
    check(qr and "/waiter?watch=" in qr["url"], "часы без официанта получают QR со ссылкой на приложение")
    code = (qr or {}).get("url", "=").split("=")[-1]
    ph2 = await connect(port, keys[2]["waiter"])
    await ph2.send({"type": "hello", "role": "waiter"})
    await ph2.wait("waiter_init")
    await ph2.send({"type": "watch_claim", "code": code})
    c = await ph2.wait("watch_claim")
    check(c and not c["ok"], "официант другого ресторана часы по QR не берёт")
    ph = await connect(port, keys[1]["waiter"])
    await ph.send({"type": "hello", "role": "waiter"})
    await ph.wait("waiter_init")
    await ph.send({"type": "watch_claim", "code": "chuzhoy-kod"})
    c = await ph.wait("watch_claim")
    check(c and not c["ok"], "выдуманный код QR не подходит")
    await ph.send({"type": "watch_claim", "code": code})
    c = await ph.wait("watch_claim")
    t = await wt.wait("watch_ticket")
    check(c and c["ok"] and t and t.get("ticket"), "телефон отсканировал QR — часы получили билет входа")
    await wt.send({"type": "watch_login", "ticket": t["ticket"]})
    ok = await wt.wait("login_ok")
    check(ok and ok["name"] == "Офик 1", "часы вошли по QR от имени официанта с телефона")
    await ph.send({"type": "watch_claim", "code": code})
    c = await ph.wait("watch_claim")
    check(c and not c["ok"], "код QR годится один раз")
    wt2 = await connect(port, "wai-legacy")
    await wt2.send({"type": "hello", "role": "waiter", "watch": "w1"})
    await wt2.wait("waiter_init")
    await wt2.send({"type": "watch_login", "ticket": t["ticket"]})
    ok = await wt2.wait("login_ok")
    check(ok and ok["name"] == "Офик 1", "после обрыва связи часы входят снова тем же билетом")
    await wt2.send({"type": "watch_logout"})
    await wt2.wait("logout_ok")
    await wt2.send({"type": "watch_login", "ticket": t["ticket"]})
    f = await wt2.wait("login_fail")
    check(f and f.get("ticket"), "после «Сдать часы» билет больше не действует")
    await wt2.send({"type": "watch_login", "ticket": "vydumanny-bilet"})
    f = await wt2.wait("login_fail")
    check(f and f.get("ticket"), "выдуманный билет не подходит")


class FakeIiko(BaseHTTPRequestHandler):
    """Подставная iiko (iikoCloud API) для проверки заказа из приложения официанта."""
    dishes = []          # [(id, название)] — блюда внешнего меню
    calls = []           # [(адрес, тело)]
    test_orders = []     # открытые заказы стола «Тест 1» (стол открыл официант на кассе)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        FakeIiko.calls.append((self.path, body))
        res = {
            "/api/v2/access_token": {"token": "tok"},
            "/api/1/terminal_groups": {"terminalGroups": [{"items": [{"id": "tg-1"}]}]},
            "/api/1/reserve/available_restaurant_sections": {"restaurantSections": [
                {"id": "s-test", "name": "Тест", "terminalGroupId": "tg-1", "tables": [{"id": "t-test1", "number": 1}]},
                {"id": "s-it", "name": "Италия", "terminalGroupId": "tg-1", "tables": [{"id": "t-it5", "number": 5}]}]},
            "/api/1/nomenclature": {"products": []},
            "/api/2/menu": {"externalMenus": [{"id": "1", "name": "QR"}], "priceCategories": []},
            "/api/2/menu/by_id": {"itemCategories": [{"name": "Всё", "items": [
                {"itemId": i, "name": n, "itemSizes": [{"prices": [{"price": 100}]}]} for i, n in FakeIiko.dishes]}]},
            "/api/1/stop_lists": {"terminalGroupStopLists": [{"items": [{"items": [{"productId": "stop-1", "balance": 0}]}]}]},
            "/api/1/order/create": {"correlationId": "c-1", "orderInfo": {"id": "o-1"}},
            "/api/1/order/add_items": {"correlationId": "c-2"},
            "/api/1/commands/status": {"state": "Success"},
            "/api/employees/v1/positions/list": {"items": [{"id": "r-w", "name": "Официант"}]},
            "/api/employees/v1/employee/list": {"items": [
                {"id": "e-1", "name": "Офик 1", "mainRoleId": "r-w", "mainOrganizationId": "org-1"}], "totalCount": 1},
            "/api/1/order/by_table": {"orders": [
                {"id": "o-open", "order": {"tableIds": ["t-it5"], "status": "New", "sum": 500, "guestsInfo": {"count": 2},
                                           "whenCreated": "2026-10-30 12:12:00.000", "items": [
                    {"product": {"id": "x", "name": "Три шоколада"}, "amount": 1, "status": "CookingStarted"}]}},
                {"id": "o-closed", "order": {"tableIds": ["t-it5"], "status": "Closed", "items": []}}] + FakeIiko.test_orders},
        }.get(self.path)
        if self.path == "/api/1/order/by_table":
            res = {"orders": [o for o in res["orders"] if o["order"]["tableIds"][0] in body.get("tableIds", [])]}
        data = json.dumps(res if res is not None else {"errorDescription": "нет такого адреса"}).encode()
        self.send_response(200 if res is not None else 404)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def orders_sent():
    """Что ушло в iiko на запись: новые заказы и добавленные блюда."""
    return [b for p, b in FakeIiko.calls if p in ("/api/1/order/create", "/api/1/order/add_items")]


async def run_iiko(port, keys, db):
    """Заказ в iiko из приложения официанта: только столы зала «Тест» (IIKO_ORDER_HALLS)."""
    st = Store(db)
    st.set_iiko_org(1, "org-1", "Династия")
    st.import_iiko_tables(1, [{"id": "t-test1", "number": "Тест 1", "zone": "Тест", "seats": 2},
                              {"id": "t-it5", "number": "Италия 5", "zone": "Италия", "seats": 4}])
    tid = [t["id"] for t in st.tables(1) if t["number"] == "Тест 1"][0]
    dev_key = st.new_table_key(1, tid)
    w = await connect(port, keys[1]["waiter"])
    await w.send({"type": "hello", "role": "waiter"})
    await w.wait("waiter_init")
    # вход по ПИН, как в приложении кассы: первый раз ПИН задаёт сам официант (после входа по личному коду)
    await w.send({"type": "app_set_pin", "pin": "1111"})
    r = await w.wait("app_set_pin")
    check(r and not r["ok"], "ПИН из одинаковых цифр не принимается")
    await w.send({"type": "app_set_pin", "pin": "48261"})
    r = await w.wait("app_set_pin")
    check(r and not r["ok"], "ПИН не из 4 цифр не принимается")
    await w.send({"type": "app_set_pin", "pin": "4826"})
    r = await w.wait("app_set_pin")
    check(r and r["ok"], "официант задал себе ПИН: " + (r or {}).get("message", ""))
    wl = await connect(port, "wai-legacy")          # общий пароль ресторана, официант входит по ПИН
    await wl.send({"type": "hello", "role": "waiter"})
    il = await wl.wait("waiter_init")
    check(il and il.get("has_pin") is None and il.get("restaurant") == "Династия", "общий вход: ресторан виден, ПИН спрашивается")
    await wl.send({"type": "app_login", "pin": "0000"})
    r = await wl.wait("app_login")
    check(r and not r["ok"], "неверный ПИН не пускает")
    await wl.send({"type": "app_login", "pin": "4826"})
    r = await wl.wait("app_login")
    check(r and r["ok"] and r["name"] == "Офик 1", "вход по ПИН: официант узнан")
    w2b = await connect(port, keys[2]["waiter"])
    await w2b.send({"type": "hello", "role": "waiter"})
    await w2b.wait("waiter_init")
    await w2b.send({"type": "app_login", "pin": "4826"})
    r = await w2b.wait("app_login")
    check(r and not r["ok"], "ПИН официанта другого ресторана не подходит")
    await w.send({"type": "iiko_menu"})
    m = await w.wait("iiko_menu")
    check(m and m["on"] and m["tables"] == ["Тест 1"], "меню iiko в приложении; заказ можно только на «Тест 1»: %s"
          % ((m or {}).get("tables") or (m or {}).get("message")))
    halls = {h["name"]: [t["label"] for t in h["tables"]] for h in (m or {}).get("halls", [])}
    check(halls == {"Тест": ["Тест 1"], "Италия": ["Италия 5"]}, "залы и столы для экрана «Выберите стол»: %s" % halls)
    await w.send({"type": "iiko_orders"})
    o = await w.wait("iiko_orders")
    check(o and o["on"] and [x["table"] for x in o["orders"]] == ["Италия 5"] and o["orders"][0]["hall"] == "Италия"
          and o["orders"][0]["items"][0]["status"] == "CookingStarted" and o["orders"][0]["guests"] == 2,
          "открытые заказы столов из iiko (закрытые не показываются)")
    stop = [d for d in (m or {}).get("dishes", []) if d["id"] == "stop-1"]
    check(stop and stop[0]["stop"], "блюдо из стоп-листа помечено")

    await w.send({"type": "iiko_order", "table": "Италия 5", "items": [{"id": "stop-1", "qty": 1}]})
    r = await w.wait("iiko_order_result", 20)
    check(r and not r["ok"] and not orders_sent(), "заказ на стол обычного зала в iiko не уходит: " + (r or {}).get("message", ""))

    # Катя записала заказ за тестовым столом -> официант проверяет и отправляет его в iiko
    d = await connect(port, dev_key)
    await d.send({"type": "text", "text": "Сколько стоит карбонара?"})
    ds = ((await d.wait("reply")) or {}).get("dishes") or []
    await d.send({"type": "cart", "items": [{"id": str(ds[0]["id"]) if ds else "0", "qty": 2}]})
    await d.send({"type": "text", "text": "Всё, я сделал весь заказ"})
    await d.wait("reply")
    q = await w.wait("request")
    check(q and q["table"] == "Тест 1" and q.get("items") and q["items"][0]["qty"] == 2,
          "заявка Кати пришла официанту с блюдами: %s" % (q or {}).get("items"))
    carb = [i for i, n in FakeIiko.dishes if "арбонар" in n.lower()]
    await w.send({"type": "iiko_order", "table": "Тест 1", "items": [{"id": carb[0] if carb else "x", "qty": 1}]})
    r = await w.wait("iiko_order_result", 20)
    check(r and not r["ok"] and not orders_sent(), "официант, не связанный с сотрудником iiko, заказ не отправит: "
          + (r or {}).get("message", ""))
    st.import_iiko_waiters(1, [{"id": "e-1", "name": "Офик 1"}])          # кабинет: «Перенести официантов из iiko»
    await w.send({"type": "iiko_order", "table": "Тест 1", "items": [{"id": carb[0] if carb else "x", "qty": 1}]})
    r = await w.wait("iiko_order_result", 20)
    check(r and not r["ok"] and "не открыт" in r["message"] and not orders_sent(),
          "стол не открыт официантом на кассе: новый заказ от iikoTransport не создаётся")
    FakeIiko.test_orders[:] = [{"id": "o-t1", "order": {"tableIds": ["t-test1"], "status": "New", "number": 50,
                                                        "waiter": {"id": "e-2", "name": "Другой"}, "items": []}}]
    await w.send({"type": "iiko_order", "table": "Тест 1", "items": [{"id": carb[0] if carb else "x", "qty": 1}]})
    r = await w.wait("iiko_order_result", 20)
    check(r and not r["ok"] and "Другой" in r["message"] and not orders_sent(), "в заказ другого официанта блюда не идут")
    FakeIiko.test_orders[0]["order"]["waiter"] = {"id": "e-1", "name": "Офик 1"}     # стол открыл сам Офик 1
    await w.send({"type": "iiko_order", "table": "Тест 1", "items": [{"id": "nope", "qty": 1}]})
    r = await w.wait("iiko_order_result", 20)
    check(r and not r["ok"] and not orders_sent(), "блюдо не из меню iiko не отправляется")
    await w.send({"type": "iiko_order", "table": "Тест 1", "request_id": q["id"] if q else None,
                  "items": [{"id": carb[0] if carb else "x", "qty": 2, "comment": "без пармезана"},
                            {"id": carb[0] if carb else "x", "qty": 0.3}]})
    r = await w.wait("iiko_order_result", 20)
    sent = orders_sent()
    check(r and r["ok"] and len(sent) == 1, "блюда ушли в iiko: " + (r or {}).get("message", ""))
    check(sent and sent[0].get("orderId") == "o-t1" and sent[0]["items"][0]["amount"] == 2
          and sent[0]["items"][0]["comment"] == "без пармезана" and sent[0]["items"][1]["amount"] == 0.3,
          "блюда добавлены в заказ стола «Тест 1», открытый этим официантом: 2 порции с комментарием и 0,3 весового")
    check(not [p for p, _ in FakeIiko.calls if p == "/api/1/order/create"], "новых заказов в iiko не создано")
    dn = await w.wait("request_done")
    check(dn is not None and (dn.get("done") or {}).get("how") == "отправлено в iiko",
          "заявка Кати закрыта после отправки в iiko и записана в историю")
    await w.send({"type": "iiko_orders"})
    o = await w.wait("iiko_orders")
    mine = {x["table"]: x.get("me") for x in (o or {}).get("orders", [])}
    check(mine == {"Тест 1": True, "Италия 5": False} and [h["name"] for h in o.get("halls", [])] == ["Тест", "Италия"],
          "вкладка «Столы»: свой заказ отмечен, залы iiko переданы: %s" % mine)
    # стол открыт в iiko официантом Офик 1: новая заявка Кати знает, кто ведёт стол
    w.got = [m for m in w.got if m.get("type") != "request"]
    await d.send({"type": "cart", "items": [{"id": str(ds[0]["id"]) if ds else "0", "qty": 1}]})
    await d.send({"type": "text", "text": "Всё, я сделал весь заказ"})
    await d.wait("reply")
    q2 = await w.wait("request")
    check(q2 and q2.get("waiter") == "Офик 1" and q2.get("waiter_id"),
          "заявка Кати адресована официанту, который открыл стол в iiko: %s" % (q2 or {}).get("waiter"))

    # гости сели и коснулись светильника, стол в iiko свободен: всем официантам «гости сели»
    FakeIiko.test_orders[:] = []
    w.got = [m for m in w.got if m.get("type") not in ("request", "request_done")]
    await d.send({"type": "start", "greet": True, "rate": 16000})
    g = await w.wait("request")
    check(g and g["kind"] == "guests" and g["table"] == "Тест 1", "новые гости: официантам ушло «гости сели»")
    await d.send({"type": "start", "greet": True, "rate": 16000})
    await asyncio.sleep(0.5)
    check(not [m for m in w.got if m.get("type") == "request"], "повторное касание не зовёт официанта ещё раз")
    FakeIiko.test_orders[:] = [{"id": "o-t2", "order": {"tableIds": ["t-test1"], "status": "New", "number": 51,
                                                        "waiter": {"id": "e-1", "name": "Офик 1"}, "items": []}}]
    gd = await w.wait("request_done", 10, pred=lambda m: g and m.get("id") == g["id"])
    check(gd and gd.get("by") == "Офик 1", "официант открыл стол в iiko: «гости сели» снято у всех")
    w.got = [m for m in w.got if m.get("type") not in ("request", "request_done")]
    # решение Андрея 23.11.2026: касание — «Позвать официанта?»; «да» — вызов сразу, дозаказ прицепляется к нему
    await d.send({"type": "start", "greet": True, "rate": 16000})
    await asyncio.sleep(0.5)
    check(not [m for m in w.got if m.get("type") == "request"], "касание: Катя спрашивает «Позвать официанта?», вызова ещё нет")
    await d.send({"type": "text", "text": "Да"})
    a = await d.wait("reply")
    c = await w.wait("request")
    check(c and c["kind"] == "call_waiter" and "коснулся" in c["text"] and a and "Что ему передать" in a["text"],
          "«да» — вызов сразу уходит официанту: %s" % (a or {}).get("text"))
    await d.send({"type": "text", "text": "Посоветуй"})
    a = await d.wait("reply")
    check(a and "блюдо или напиток" in a["text"], "«посоветуй» на «Что ему передать?» — наводящий вопрос: %s" % (a or {}).get("text"))
    await d.send({"type": "text", "text": "И чизкейк"})
    a = await d.wait("reply")
    check(a and "Всё верно" in a["text"], "дозаказ после вызова — с «Всё верно?»: %s" % (a or {}).get("text"))
    await d.send({"type": "text", "text": "да"})
    a = await d.wait("reply")
    o = await w.wait("request", pred=lambda m: m.get("kind") == "order")
    cd = await w.wait("request_done", 5, pred=lambda m: c and m.get("id") == c["id"])
    check(o and o["text"].startswith("вызов + заказ") and "Чизкейк" in o["text"] and cd,
          "дозаказ прикреплён к вызову: одна заявка на часах: %s" % (o or {}).get("text"))

    # гость спрашивает, что уже заказано и на какую сумму (из заказа стола в iiko, только чтение)
    FakeIiko.test_orders[0]["order"].update(sum=1850, items=[
        {"product": {"name": "Портобелло"}, "amount": 1, "status": "Served"},
        {"product": {"name": "Карбонара"}, "amount": 2, "status": "CookingStarted"}])
    await d.send({"type": "text", "text": "Сколько у нас выходит по счёту?"})
    a = await d.wait("reply")
    check(a and a["intent"] == "bill_sum" and "1 850 рублей" in a["text"], "сумма заказа стола: %s" % (a or {}).get("text"))
    await d.send({"type": "text", "text": "Что мы уже заказали?"})
    a = await d.wait("reply")
    check(a and "Портобелло" in a["text"] and "Карбонара, 2" in a["text"] and "1 850" in a["text"],
          "что заказано за столом (и официантом, и Катей): %s" % (a or {}).get("text"))
    # «сколько ещё ждать?»: время с отправки на кухню + обычная норма по виду блюда + 5 минут вынести
    import datetime as _dt
    ago = lambda m: (_dt.datetime.now() - _dt.timedelta(minutes=m)).strftime("%Y-%m-%d %H:%M:%S.000")
    FakeIiko.test_orders[0]["order"]["items"] = [
        {"product": {"name": "Портобелло"}, "amount": 1, "status": "Served", "whenPrinted": ago(30)},
        {"product": {"name": "Карбонара"}, "amount": 2, "status": "PrintedNotCooking", "whenPrinted": ago(8)},
        {"product": {"name": "Салат Цезарь"}, "amount": 1, "status": "PrintedNotCooking", "whenPrinted": ago(10)},
        {"product": {"name": "Морс"}, "amount": 1, "status": "Added"}]
    await d.send({"type": "text", "text": "Сколько ещё ждать?"})
    a = await d.wait("reply")
    t = (a or {}).get("text", "")
    check(a and a["intent"] == "wait_time" and "«Карбонара» примерно через 17 минут" in t
          and "«Салат Цезарь» примерно через 7 минут" in t and "«Морс» официант ещё не отправил" in t
          and "Портобелло" not in t, "сколько ждать: " + t)
    # загрузка цеха: на другом столе 8 горячих позиций ушли на кухню раньше — карбонару ждать дольше; число заказов не называем
    FakeIiko.test_orders.append({"id": "o-busy", "order": {"tableIds": ["t-it5"], "status": "New", "items": [
        {"product": {"name": "Стейк Мачете"}, "amount": 8, "status": "PrintedNotCooking", "whenPrinted": ago(20)}]}})
    await d.send({"type": "text", "text": "Когда будет готово?"})
    a = await d.wait("reply")
    t = (a or {}).get("text", "")
    m = re.search(r"«Карбонара» примерно через (\d+)", t)
    check(m and int(m.group(1)) > 17 and "заказ" not in t.split("Карбонара")[1][:40] and "8" not in t,
          "сколько ждать с поправкой на загрузку горячего цеха: " + t)
    FakeIiko.test_orders.pop()
    await d.send({"type": "text", "text": "Позовите официанта"})
    a = await d.wait("reply")
    check(a and "вашего официанта Офика" in a["text"], "Катя называет официанта стола по имени: %s" % (a or {}).get("text"))
    await d.send({"type": "text", "text": "Принесите счёт"})
    await d.wait("reply")
    await d.send({"type": "text", "text": "Позовите официанта со счётом"})
    a = await d.wait("reply")
    check(a and "скажу сумму" in a["text"], "просят счёт: Катя предлагает назвать сумму: %s" % (a or {}).get("text"))
    await d.send({"type": "text", "text": "Да"})
    a = await d.wait("reply")
    check(a and a["intent"] == "bill_sum" and "1 850" in a["text"], "«да» — Катя называет сумму")
    # заказ закрыт на кассе: стол ждёт новых гостей, его заявки сняты
    bill = await w.wait("request", pred=lambda m: m.get("kind") == "bill")
    FakeIiko.test_orders[:] = []
    gone = await w.wait("request_done", 10, pred=lambda m: bill and m.get("id") == bill["id"])
    check(bill and gone, "заказ стола закрыт в iiko: заявки стола сняты, стол ждёт новых гостей")

    await d.send({"type": "iiko_order", "table": "Тест 1", "items": [{"id": "x", "qty": 1}]})
    e = await d.wait("error", pred=lambda m: m.get("where") == "auth")
    check(e and e.get("where") == "auth" and len(orders_sent()) == 1, "плата стола не может отправить заказ в iiko")
    w2 = await connect(port, keys[2]["waiter"])
    await w2.send({"type": "hello", "role": "waiter"})
    await w2.wait("waiter_init")
    await w2.send({"type": "iiko_menu"})
    m2 = await w2.wait("iiko_menu")
    check(m2 and not m2["on"], "ресторан без связи с iiko: меню iiko нет")
    await w2.send({"type": "iiko_order", "table": "Тест 1", "items": [{"id": carb[0] if carb else "x", "qty": 1}]})
    r = await w2.wait("iiko_order_result", 20)
    check(r and not r["ok"] and len(orders_sent()) == 1, "официант другого ресторана не отправит заказ на чужой стол")


async def run_without_cabinet(port, keys):
    """Кабинета нет: всё как раньше (один ресторан, общие пароли, меню из MENU_FILE)."""
    w = await connect(port, "wai-legacy")
    await w.send({"type": "hello", "role": "waiter"})
    check(await w.wait("waiter_init") is not None, "без кабинета: официант по общему паролю")
    d = await connect(port, "dev-legacy")
    await d.send({"type": "text", "table": "5", "text": "Сколько стоит борщ?"})
    r = await d.wait("reply")
    check(r and "390 рублей" in r["text"], "без кабинета: меню из MENU_FILE")
    await d.send({"type": "text", "table": "5", "text": "Позовите официанта"})
    q = await w.wait("request")
    check(q and q["table"] == "5", "без кабинета: заявка стола 5")
    bad = await connect(port, keys[1]["device"])
    check(await bad.wait("error") is not None, "без кабинета: ключ платы не действует")


async def run_lamp(port, db):
    """Светильник, привязанный с телефона: «Готово» при первом подключении; отвязали в кабинете — отключаем."""
    st = Store(db)
    tid = st.add_table(1, "Тест лампы")
    ticket = st.new_lamp_ticket(1, tid)
    res = st.claim_lamp(ticket, "4721")
    check(res and res["number"] == "Тест лампы", "билет привязки сменён на ключ стола")
    d = await connect(port, res["key"])
    await d.send({"type": "hello", "role": "device", "table": 0, "lamp": "4721", "paired": True, "fw": 5})
    await asyncio.sleep(0.5)
    check(not d.kinds("error"), "привязанный светильник подключился по своему ключу")
    st.unpair_lamp(1, tid)
    e = await d.wait("error", timeout=8)
    check(e and e.get("where") == "auth", "светильник отвязали в кабинете: сервер его отключил")


async def run_staff(port, keys, db):
    """Рация официантов: адресат по имени среди тех, кто в смене; тёзки; всем; голосовое; отмена; чужой ресторан."""
    st = Store(db)
    people = {}
    for name in ("Ковалёва Анна", "Смирнова Анна", "Смирнов Анатолий"):
        wid, code = st.add_waiter(1, name)
        c = await connect(port, code)
        await c.send({"type": "hello", "role": "waiter"})
        await c.wait("waiter_init")
        people[name] = (wid, c)
    (a1, ak), (a2, asm), (t, tl) = people["Ковалёва Анна"], people["Смирнова Анна"], people["Смирнов Анатолий"]
    other = await connect(port, keys[2]["waiter"])          # официант другого ресторана
    await other.send({"type": "hello", "role": "waiter"})
    await other.wait("waiter_init")

    await tl.send({"type": "staff_text", "text": "Аня Ковалёва, тебя ждут за пятым столом"})
    got = await ak.wait("staff_msg")
    sent = await tl.wait("staff_sent")
    check(got and got["to"] == [a1] and got["table"] == "5" and got["from"] == "Смирнов Анатолий",
          "рация: «Аня Ковалёва, …» пришло Ковалёвой, стол 5: %s" % got)
    check(sent and sent["to_names"] == ["Ковалёва Анна"] and sent["reached"] == 1, "отправитель видит, кому ушло")
    await asyncio.sleep(0.3)
    check(not asm.kinds("staff_msg") and not other.kinds("staff_msg"), "второй Ане и чужому ресторану не пришло")

    await tl.send({"type": "staff_text", "text": "Аня, подойди к бару"})
    ch = await tl.wait("staff_choose")
    check(ch and sorted(c["id"] for c in ch["candidates"]) == sorted([a1, a2]), "две Ани в смене: отправителя спросили, какой")
    await tl.send({"type": "staff_route", "id": ch["id"] if ch else 0, "to": a2})
    got = await asm.wait("staff_msg")
    check(got and got["to"] == [a2] and got["text"] == "Аня, подойди к бару", "выбрал Смирнову — пришло ей")

    await tl.send({"type": "staff_text", "text": "Кто свободен, заберите заказ с кухни"})
    g1, g2 = await ak.wait("staff_msg"), await asm.wait("staff_msg")
    await asyncio.sleep(0.3)
    check(g1 and g2 and g1["to"] == [] and not other.kinds("staff_msg"), "без имени — всем в смене своего ресторана")

    # голосовое: 1 с тишины (без ключа Яндекса текста нет — уходит всем со звуком)
    await ak.send({"type": "voice_start", "rate": 16000})
    await ak.ws.send(bytes(32000))
    await ak.send({"type": "voice_end"})
    v = await tl.wait("staff_msg", pred=lambda m: m.get("audio"))
    check(v is not None, "голосовое дошло до коллег")
    await tl.send({"type": "staff_audio", "id": v["id"] if v else 0})
    au = await tl.wait("staff_audio")
    check(au and len(base64.b64decode(au["pcm_b64"])) == 32000 and au["rate"] == 16000, "звук голосового по запросу")
    radio_dir = os.path.join(os.path.dirname(os.path.dirname(db)), "staff_radio")
    pcm_file = os.path.join(radio_dir, "%d.pcm" % (v["id"] if v else 0))
    check(os.path.getsize(pcm_file) == 32000 if os.path.exists(pcm_file) else False, "голосовое сохранено на диске")
    await other.send({"type": "staff_audio", "id": v["id"] if v else 0})
    e = await other.wait("staff_error")
    check(e is not None and not other.kinds("staff_audio"), "чужой ресторан звук не получит")
    await ak.send({"type": "staff_recall", "id": v["id"] if v else 0})
    check(await tl.wait("staff_recalled") is not None, "отправитель отменил голосовое — у коллег оно исчезло")
    check(not os.path.exists(pcm_file), "отменённое голосовое стёрто с диска")

    await asm.send({"type": "staff_history"})
    h = await asm.wait("staff_history")
    texts = [m["text"] for m in (h or {}).get("items", [])]
    check(texts == ["Аня, подойди к бару", "Кто свободен, заберите заказ с кухни"],
          "история рации: только свои и общие, без чужих личных и отменённых: %s" % texts)
    # адресат не на связи: сообщение ему (увидит при входе), а не всем
    vid, vcode = st.add_waiter(1, "Апостолов Вадим")
    await tl.send({"type": "staff_text", "text": "Вадим, забери с кухни тортик"})
    sent = await tl.wait("staff_sent", pred=lambda m: m["text"].startswith("Вадим"))
    await asyncio.sleep(0.3)
    check(sent and sent["to_names"] == ["Апостолов Вадим"] and sent["offline"] == ["Апостолов Вадим"]
          and not [m for m in ak.kinds("staff_msg") + asm.kinds("staff_msg") if m["text"].startswith("Вадим")],
          "Вадим не на связи: сообщение ему, а не всем; отправитель знает, что он получит позже: %s" % sent)
    vc = await connect(port, vcode)
    await vc.send({"type": "hello", "role": "waiter"})
    await vc.wait("waiter_init")
    await vc.send({"type": "staff_history"})
    vh = await vc.wait("staff_history")
    check(vh and any(m["text"] == "Вадим, забери с кухни тортик" for m in vh["items"]), "Вадим вошёл — сообщение у него")
    return vcode
    wl = await connect(port, "wai-legacy")                  # общий пароль, ПИН не введён
    await wl.send({"type": "hello", "role": "waiter"})
    await wl.wait("waiter_init")
    await wl.send({"type": "staff_text", "text": "Аня, привет"})
    check(await wl.wait("staff_error") is not None, "без входа по ПИН рацией пользоваться нельзя")


async def run_staff_restart(port, vcode):
    vc = await connect(port, vcode)
    await vc.send({"type": "hello", "role": "waiter"})
    await vc.wait("waiter_init")
    await vc.send({"type": "staff_history"})
    vh = await vc.wait("staff_history")
    check(vh and any(m["text"] == "Вадим, забери с кухни тортик" for m in vh["items"]),
          "после перезапуска сервера сообщения рации за сутки на месте")
    await vc.send({"type": "staff_text", "text": "Вадим проверяет номера"})
    s = await vc.wait("staff_sent")
    check(s and s["id"] > max(m["id"] for m in vh["items"]), "новые сообщения после перезапуска не путаются со старыми")


async def run_staff_expired(port, vcode, tmp):
    vc = await connect(port, vcode)
    await vc.send({"type": "hello", "role": "waiter"})
    await vc.wait("waiter_init")
    await vc.send({"type": "staff_history"})
    vh = await vc.wait("staff_history")
    left = [n for n in os.listdir(os.path.join(tmp, "staff_radio")) if n.endswith(".pcm")]
    check(vh is not None and not vh["items"] and not left, "сообщения рации старше срока хранения стёрты (и звук)")


def start_server(tmp, port, cabinet_db, log_name, **extra):
    env = dict(os.environ, **extra, HOST="127.0.0.1", PORT=str(port), YC_API_KEY="", LLM="0", LLM_CHAT="off",
               DEVICE_TOKEN="dev-legacy", WAITER_TOKEN="wai-legacy", ADMIN_TOKEN="", LOGS_TOKEN="",
               SESSIONS_FILE=os.path.join(tmp, log_name + "-sessions.json"), DIALOG_DAYS="0",
               MENU_FILE=os.path.join(SERVER, "tests", "menu_test.xlsx"),
               CABINET_DB=cabinet_db, CABINET_LEGACY_ID="")
    log = open(os.path.join(tmp, log_name + ".log"), "w")
    proc = subprocess.Popen([sys.executable, os.path.join(SERVER, "server.py")], cwd=tmp, env=env,
                            stdout=log, stderr=subprocess.STDOUT)
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), 0.2).close()
            break
        except OSError:
            if proc.poll() is not None:
                break
            time.sleep(0.1)
    return proc


def main():
    tmp = tempfile.mkdtemp(prefix="katya-restaurants-")
    procs = []
    try:
        keys = make_cabinet(tmp)
        print("Кабинет с двумя ресторанами")
        port = free_port()
        procs.append(start_server(tmp, port, os.path.join(tmp, "cabinet", "cabinet.db"), "server", LAMP_KEYS_WATCH_S="1",
                                  REQUEST_REMIND_S="1", REQUEST_ESCALATE_S="2", REMIND_CHECK_S="0.3"))
        asyncio.run(run(port, keys))
        print("Светильник, привязанный с телефона")
        asyncio.run(run_lamp(port, os.path.join(tmp, "cabinet", "cabinet.db")))
        print("Рация официантов")
        vcode = asyncio.run(run_staff(port, keys, os.path.join(tmp, "cabinet", "cabinet.db")))
        port = free_port()               # перезапуск: сообщения рации за сутки — с диска
        procs.append(start_server(tmp, port, os.path.join(tmp, "cabinet", "cabinet.db"), "server-restart"))
        asyncio.run(run_staff_restart(port, vcode))
        time.sleep(1.5)                  # срок хранения 1 с вместо суток: старое стирается
        port = free_port()
        procs.append(start_server(tmp, port, os.path.join(tmp, "cabinet", "cabinet.db"), "server-expired", STAFF_KEEP_S="1"))
        asyncio.run(run_staff_expired(port, vcode, tmp))
        print("Заказ в iiko из приложения официанта")
        sys.path.insert(0, SERVER)
        from menu_logic import load_menu
        FakeIiko.dishes = [("i-%d" % k, d.name) for k, d in enumerate(load_menu(os.path.join(SERVER, "menu.xlsx")))]
        FakeIiko.dishes.append(("stop-1", "Блюдо в стопе"))
        fake = ThreadingHTTPServer(("127.0.0.1", 0), FakeIiko)
        threading.Thread(target=fake.serve_forever, daemon=True).start()
        port = free_port()
        procs.append(start_server(tmp, port, os.path.join(tmp, "cabinet", "cabinet.db"), "server-iiko",
                                  IIKO_API_LOGIN="login", IIKO_APP_ID="app", IIKO_CLIENT_SECRET="secret",
                                  IIKO_BASE="http://127.0.0.1:%d" % fake.server_address[1], IIKO_ORDER_HALLS="Тест", IIKO_WATCH_S="1"))
        asyncio.run(run_iiko(port, keys, os.path.join(tmp, "cabinet", "cabinet.db")))
        fake.shutdown()
        print("Без кабинета")
        port = free_port()
        procs.append(start_server(tmp, port, os.path.join(tmp, "нет", "cabinet.db"), "server-old"))
        asyncio.run(run_without_cabinet(port, keys))
    finally:
        for proc in procs:
            proc.terminate()
            proc.wait(5)
        if failed:
            for name in ("server.log", "server-iiko.log", "server-old.log"):
                if os.path.exists(os.path.join(tmp, name)):
                    print("---- журнал", name, "----")
                    print(open(os.path.join(tmp, name)).read()[-3000:])
        shutil.rmtree(tmp, ignore_errors=True)
    print("Пройдено: %d из %d" % (total[0] - len(failed), total[0]))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()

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
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time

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
    await asyncio.sleep(0.3)
    check(not w1.kinds("request") and not wl.kinds("request"), "официантам ресторана 1 заявка ресторана 2 не пришла")

    # чужую заявку закрыть нельзя, свою — можно
    await w2.send({"type": "request_done", "id": q1["id"]})
    await asyncio.sleep(0.3)
    check(not w1.kinds("request_done"), "официант ресторана 2 не закрывает заявку ресторана 1")
    await w1.send({"type": "request_done", "id": q1["id"]})
    check(await wl.wait("request_done") is not None, "официант ресторана 1 закрыл свою заявку")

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
    await dl.send({"type": "text", "table": "7", "text": "Позовите официанта"})
    q = await wt.wait("request")
    await wt.send({"type": "request_take", "id": q["id"], "name": "кто-то"})
    tk = await wl.wait("request_taken", pred=lambda m: m["id"] == q["id"])
    check(tk and tk["by"] == "Офик 1", "«Принял» с часов — от имени вошедшего официанта")
    await wt.send({"type": "watch_logout"})
    check(await wt.wait("logout_ok") is not None, "«Сдать часы»")
    wv = await wl.wait("watches", pred=lambda m: any(x["watch"] == "w1" and not x["name"] for x in m["list"]))
    check(wv is not None, "после «Сдать часы» в них снова никто не вошёл")
    wb = await connect(port, "wai-legacy")
    await wb.send({"type": "hello", "role": "waiter", "watch": "w2"})
    await wb.wait("waiter_init")
    last = None
    for _ in range(5):
        await wb.send({"type": "watch_login", "pin": "00000"})      # такой PIN кабинет не выдаёт
        last = await wb.wait("login_fail")
    check(last and last["left"] == 0 and last["wait"] > 0, "после 5 неверных PIN часы ждут")
    await wb.send({"type": "watch_login", "pin": keys[1]["pin"]})
    f = await wb.wait("login_fail")
    check(f and f["wait"] > 0, "пока часы ждут, не подходит даже верный PIN")
    await d0.send({"type": "watch_login", "pin": keys[1]["pin"]})
    e = await d0.wait("error")
    check(e and e.get("where") == "auth", "плата не может входить по PIN")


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


def start_server(tmp, port, cabinet_db, log_name):
    env = dict(os.environ, HOST="127.0.0.1", PORT=str(port), YC_API_KEY="", LLM="0", LLM_CHAT="off",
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
        procs.append(start_server(tmp, port, os.path.join(tmp, "cabinet", "cabinet.db"), "server"))
        asyncio.run(run(port, keys))
        print("Без кабинета")
        port = free_port()
        procs.append(start_server(tmp, port, os.path.join(tmp, "нет", "cabinet.db"), "server-old"))
        asyncio.run(run_without_cabinet(port, keys))
    finally:
        for proc in procs:
            proc.terminate()
            proc.wait(5)
        if failed:
            for name in ("server.log", "server-old.log"):
                if os.path.exists(os.path.join(tmp, name)):
                    print("---- журнал", name, "----")
                    print(open(os.path.join(tmp, name)).read()[-3000:])
        shutil.rmtree(tmp, ignore_errors=True)
    print("Пройдено: %d из %d" % (total[0] - len(failed), total[0]))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()

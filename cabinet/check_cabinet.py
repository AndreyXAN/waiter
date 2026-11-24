"""
Проверка кабинета ресторанов без интернета: поднимает кабинет на свободном порту с временной базой
и проходит основные сценарии через API (приглашения, вход, права, столы, официанты, меню).
Автообновление ставит новую версию кабинета, только если эта проверка прошла.

Запуск:  python3 check_cabinet.py
"""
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
import cabinet          # noqa: E402
import finance          # noqa: E402
import iiko             # noqa: E402
import menu_check       # noqa: E402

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

    def call(self, method, path, body=None, raw=None, csrf=True, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        h = dict(headers or {})
        if self.cookie:
            h["Cookie"] = self.cookie
        if csrf and method != "GET":
            h["X-Cabinet"] = "1"
        data = raw
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        c.request(method, "/cabinet/api/" + path, body=data, headers=h)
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


def token_of(link):
    return link.split("#invite=")[1]


def main():
    tmp = tempfile.mkdtemp(prefix="cabinet-check-")
    try:
        srv = cabinet.make_server("127.0.0.1", 0, tmp)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        run(port)
        srv.shutdown()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("Пройдено: %d из %d" % (total - len(failed), total))
    sys.exit(1 if failed else 0)


def run(port):
    store = cabinet.store
    andrey, owner, admin, stranger = Client(port), Client(port), Client(port), Client(port)

    print("Вход и приглашения")
    st, _ = andrey.call("GET", "me")
    check(st == 401, "без входа кабинет закрыт")
    tok = store.create_invite("andrey@example.com", "super")
    st, inv = andrey.call("GET", "invite?token=" + tok)
    check(st == 200 and inv["role"] == "super" and not inv["user_exists"], "приглашение суперадминистратора читается")
    st, _ = andrey.call("POST", "invite/accept", {"token": tok, "name": "Андрей", "password": "short"})
    check(st == 400, "короткий пароль не принимается")
    st, _ = andrey.call("POST", "invite/accept", {"token": tok, "name": "Андрей", "password": "очень-надёжный-1"}, csrf=False)
    check(st == 403, "без заголовка X-Cabinet запрос отклонён")
    st, _ = andrey.call("POST", "invite/accept", {"token": tok, "name": "Андрей", "password": "очень-надёжный-1"})
    check(st == 200, "приглашение принято")
    st, me = andrey.call("GET", "me")
    check(st == 200 and me["user"]["is_super"], "суперадминистратор вошёл")
    st, _ = stranger.call("POST", "invite/accept", {"token": tok, "name": "X", "password": "12345678"})
    check(st == 404, "приглашение одноразовое")

    st, res = andrey.call("POST", "restaurants", {"name": "Династия", "owner_email": "Owner@Example.com"})
    check(st == 200 and "#invite=" in res.get("invite_link", ""), "ресторан создан, есть ссылка владельцу")
    rid = res["id"]
    st, _ = owner.call("POST", "invite/accept", {"token": token_of(res["invite_link"]), "name": "Ольга", "password": "пароль-владельца"})
    check(st == 200, "владелец принял приглашение")
    st, me = owner.call("GET", "me")
    check(st == 200 and [r["role"] for r in me["restaurants"]] == ["owner"] and not me["user"]["is_super"],
          "владелец видит свой ресторан")
    st, _ = owner.call("POST", "restaurants", {"name": "Чужой", "owner_email": "a@b.cd"})
    check(st == 403, "владелец не может создавать рестораны")

    st, res2 = andrey.call("POST", "restaurants", {"name": "Другой ресторан", "owner_email": "x@example.com"})
    rid2 = res2["id"]
    st, _ = owner.call("GET", "r/%d" % rid2)
    check(st == 403, "чужой ресторан закрыт")
    st, _ = owner.call("GET", "r/%d/tables" % rid2)
    check(st == 403, "столы чужого ресторана закрыты")

    st, inv = owner.call("POST", "r/%d/invites" % rid, {"email": "admin@example.com", "role": "admin"})
    check(st == 200, "владелец пригласил администратора")
    st, _ = admin.call("POST", "invite/accept", {"token": token_of(inv["invite_link"]), "name": "Иван", "password": "пароль-админа"})
    check(st == 200, "администратор принял приглашение")
    st, _ = admin.call("POST", "r/%d/invites" % rid, {"email": "z@example.com"})
    check(st == 403, "администратор не приглашает людей")

    print("Вход по паролю")
    st, _ = stranger.call("POST", "login", {"email": "owner@example.com", "password": "неверный"})
    check(st == 401, "неверный пароль")
    st, _ = stranger.call("POST", "login", {"email": "OWNER@example.com", "password": "пароль-владельца"})
    check(st == 200, "вход владельца (почта без учёта регистра)")
    st, _ = stranger.call("POST", "logout")
    st, _ = stranger.call("GET", "me")
    check(st == 401, "после выхода кабинет закрыт")

    print("Настройки и столы")
    st, _ = admin.call("PUT", "r/%d" % rid, {"address": "ул. Ленина, 1", "voice": "alena", "greeting": "Здравствуйте!"})
    check(st == 200, "администратор сохранил настройки")
    st, _ = admin.call("PUT", "r/%d" % rid, {"voice": "robot"})
    check(st == 400, "неизвестный голос не принимается")
    st, res = admin.call("POST", "r/%d/tables/count" % rid, {"count": 12})
    check(st == 200 and res["added"] == 12, "создано 12 столов")
    st, res = admin.call("POST", "r/%d/tables/count" % rid, {"count": 12})
    check(res["added"] == 0, "повторно столы не дублируются")
    st, _ = admin.call("POST", "r/%d/tables" % rid, {"number": "VIP-1", "zone": "веранда", "seats": 6})
    check(st == 200, "добавлен стол VIP-1")
    st, _ = admin.call("POST", "r/%d/tables" % rid, {"number": "5"})
    check(st == 400, "номер стола не повторяется")
    st, ts = admin.call("GET", "r/%d/tables" % rid)
    check([t["number"] for t in ts][:3] == ["1", "2", "3"] and len(ts) == 13, "столы по порядку номеров")
    t5 = next(t for t in ts if t["number"] == "5")
    st, key = admin.call("POST", "r/%d/tables/%d/key" % (rid, t5["id"]))
    check(st == 200 and key["device_key"].startswith("tbl_"), "выдан ключ платы")
    found = store.table_by_device_key(key["device_key"])
    check(found and found["restaurant_id"] == rid and found["number"] == "5", "по ключу платы находится ресторан и стол")
    st, key2 = admin.call("POST", "r/%d/tables/%d/key" % (rid, t5["id"]))
    check(store.table_by_device_key(key["device_key"]) is None and store.table_by_device_key(key2["device_key"]),
          "новый ключ отключает старый")
    st, _ = owner.call("DELETE", "r/%d/tables/%d" % (rid2, t5["id"]))
    check(st == 403, "чужой стол удалить нельзя")

    print("Светильники")
    st, _ = admin.call("POST", "r/%d/tables/%d/lamp" % (rid, t5["id"]))
    check(st == 400, "без Wi-Fi ресторана привязка не начинается")
    st, _ = admin.call("PUT", "r/%d" % rid, {"wifi_ssid": "Dynasty", "wifi_pass": "short"})
    check(st == 400, "короткий пароль Wi-Fi не принимается")
    st, _ = admin.call("PUT", "r/%d" % rid, {"wifi_ssid": "Dynasty", "wifi_pass": "secret-pass-1"})
    st, info = admin.call("GET", "r/%d" % rid)
    check(info["restaurant"]["wifi_ssid"] == "Dynasty" and info["restaurant"]["wifi_pass_set"]
          and "wifi_pass" not in info["restaurant"], "Wi-Fi сохранён, пароль наружу не отдаётся")
    st, _ = admin.call("PUT", "r/%d" % rid, {"wifi_ssid": "Dynasty", "wifi_pass": ""})
    check(store.restaurant(rid)["wifi_pass"] == "secret-pass-1", "пустое поле пароля его не стирает")
    # нормы цехов кухни: Катя отвечает «когда будет готово» (пусто — стандартная норма)
    st, _ = admin.call("PUT", "r/%d" % rid, {"norm_hot": "25", "norm_cold": "", "norm_bar": "500"})
    check(st == 400, "норма цеха больше 180 минут не принимается")
    st, _ = admin.call("PUT", "r/%d" % rid, {"norm_hot": "25", "norm_cold": "", "norm_bar": "5"})
    st, info = admin.call("GET", "r/%d" % rid)
    check(st == 200 and info["restaurant"]["kitchen_norms"]["hot"] == 25 and info["restaurant"]["kitchen_norms"]["cold"] == 12
          and json.loads(store.restaurant(rid)["kitchen_norms"]) == {"hot": 25}, "нормы цехов сохранены, пустое — стандарт")
    st, tk = admin.call("POST", "r/%d/tables/%d/lamp" % (rid, t5["id"]))
    check(st == 200 and tk["ssid"] == "Dynasty" and tk["pass"] == "secret-pass-1" and len(tk["ticket"]) == 10
          and tk["url"].startswith("http://192.168.4.1/"), "выдан билет привязки с Wi-Fi ресторана")
    st, _ = owner.call("POST", "r/%d/tables/%d/lamp" % (rid2, t5["id"]))
    check(st in (403, 404), "чужой стол не привязать")
    lamp = Client(port)
    st, _ = lamp.call("POST", "lamp/claim", {"ticket": "WRONGWRONG", "lamp": "4721"})
    check(st == 404, "чужой билет не подходит")
    st, _ = lamp.call("POST", "lamp/claim", {"ticket": tk["ticket"], "lamp": "47x"})
    check(st == 400, "неверный номер светильника не принимается")
    st, res = lamp.call("POST", "lamp/claim", {"ticket": tk["ticket"].lower(), "lamp": "4721"})
    check(st == 200 and res["table"] == "5" and res["key"].startswith("tbl_"), "светильник получил ключ стола")
    found = store.table_by_device_key(res["key"])
    check(found and found["restaurant_id"] == rid and found["number"] == "5", "по ключу светильника находится стол")
    check(store.table_by_device_key(key2["device_key"]) is None, "прежний ключ стола больше не работает")
    st, _ = lamp.call("POST", "lamp/claim", {"ticket": tk["ticket"], "lamp": "4721"})
    check(st == 404, "билет одноразовый")
    st, ts = admin.call("GET", "r/%d/tables" % rid)
    check(next(t for t in ts if t["id"] == t5["id"])["lamp"] == "4721", "в кабинете видно, какой светильник на столе")
    t6 = next(t for t in ts if t["number"] == "6")
    st, tk2 = admin.call("POST", "r/%d/tables/%d/lamp" % (rid, t6["id"]))
    st, res2 = lamp.call("POST", "lamp/claim", {"ticket": tk2["ticket"], "lamp": "4721"})
    check(st == 200 and res2["table"] == "6" and store.table_by_device_key(res["key"]) is None
          and store.table(rid, t5["id"])["lamp"] == "", "светильник переехал на другой стол, старый стол свободен")
    st, _ = admin.call("DELETE", "r/%d/tables/%d/lamp" % (rid, t6["id"]))
    check(st == 200 and store.table_by_device_key(res2["key"]) is None, "светильник отвязан")
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    c.request("GET", "/cabinet/manifest.webmanifest")
    r = c.getresponse()
    check(r.status == 200 and json.loads(r.read()).get("start_url") == "/cabinet/", "кабинет ставится как приложение")

    print("Официанты")
    st, w = admin.call("POST", "r/%d/waiters" % rid, {"name": "Мария", "phone": "+7 900 000-00-00",
                                                      "table_ids": [t5["id"], 999999]})
    check(st == 200 and len(w["code"]) == 9, "официант добавлен, выдан код")
    found = store.waiter_by_code(w["code"].lower().replace("-", " "))
    check(found and found["restaurant_id"] == rid and found["name"] == "Мария", "по коду находится официант")
    check(len(w["pin"]) == 4 and w["pin"].isdigit(), "выдан ПИН из 4 цифр")
    found = store.waiter_by_pin(rid, w["pin"])
    check(found and found["name"] == "Мария", "по PIN находится официант")
    check(store.waiter_by_pin(rid2, w["pin"]) is None, "PIN чужого ресторана не подходит")
    st, w2 = admin.call("POST", "r/%d/waiters" % rid, {"name": "Борис", "table_ids": []})
    check(w2["pin"] != w["pin"], "у официантов разные PIN")
    st, p2 = admin.call("POST", "r/%d/waiters/%d/pin" % (rid, w["id"]))
    check(st == 200 and store.waiter_by_pin(rid, w["pin"]) is None and store.waiter_by_pin(rid, p2["pin"]),
          "новый PIN отключает старый")
    # приложение часов из кабинета: только после входа; нет файла — версия 0
    wdir = tempfile.mkdtemp(prefix="cabinet-watch-")
    cabinet.WATCH_APK = os.path.join(wdir, "waiter-watch.apk")
    st, a = admin.call("GET", "watch-app")
    check(st == 200 and a == {"version": 0}, "нет приложения часов — кнопки нет")
    with open(cabinet.WATCH_APK, "wb") as f:
        f.write(b"PK\x03\x04 test apk")
    with open(os.path.join(wdir, "version.txt"), "w") as f:
        f.write("7\n")
    st, a = admin.call("GET", "watch-app")
    st2, apk = admin.call("GET", "watch-app/waiter-watch.apk")
    st3, _ = Client(port).call("GET", "watch-app/waiter-watch.apk")
    check(st == 200 and a["version"] == 7 and st2 == 200 and apk == b"PK\x03\x04 test apk" and st3 == 401,
          "приложение часов скачивается из кабинета только после входа")
    # свой ПИН от администратора (легко запомнить); занятый другим официантом или не 4 цифры — отказ
    st, p3 = admin.call("POST", "r/%d/waiters/%d/pin" % (rid, w["id"]), {"pin": "2580"})
    check(st == 200 and p3["pin"] == "2580" and store.waiter_by_pin(rid, "2580")["name"] == "Мария"
          and store.waiter_by_pin(rid, p2["pin"]) is None, "администратор задаёт свой ПИН, старый отключается")
    st, _ = admin.call("POST", "r/%d/waiters/%d/pin" % (rid, w2["id"]), {"pin": "2580"})
    check(st == 400 and store.waiter_by_pin(rid, "2580")["name"] == "Мария", "чужой ПИН в ресторане не выдаётся")
    st, _ = admin.call("POST", "r/%d/waiters/%d/pin" % (rid, w2["id"]), {"pin": "123"})
    check(st == 400, "ПИН не из 4 цифр не принимается")
    p2 = p3
    st, _ = owner.call("POST", "r/%d/waiters/%d/pin" % (rid2, w["id"]))
    check(st in (403, 404), "PIN чужого официанта не выдаётся")
    st, ws = admin.call("GET", "r/%d/waiters" % rid)
    check([x["has_pin"] for x in ws] == [1, 1], "в списке видно, что PIN выдан")
    # ПИН из 5–6 цифр (выдавались до 23.11.2026) стирается при запуске кабинета, ПИН из 4 цифр остаётся
    store.run("UPDATE waiters SET pin_hash = ? WHERE id = ?", sys.modules["store"].pin_hash(rid, "73914"), w2["id"])
    store.drop_long_pins()
    check(store.waiter_by_pin(rid, p2["pin"]) and not store.one("SELECT pin_hash FROM waiters WHERE id = ?", w2["id"])["pin_hash"],
          "ПИН не из 4 цифр стёрт, ПИН из 4 цифр остался")
    store.run("UPDATE waiters SET pin_hash = ? WHERE id = ?", sys.modules["store"].pin_hash(rid, "5820"), w2["id"])
    check(next(x for x in ws if x["name"] == "Мария")["table_ids"] == [t5["id"]],
          "чужие и несуществующие столы официанту не назначаются")
    admin.call("DELETE", "r/%d/waiters/%d" % (rid, w2["id"]))
    st, _ = admin.call("PUT", "r/%d/waiters/%d" % (rid, w["id"]), {"name": "Мария", "active": False, "table_ids": []})
    check(store.waiter_by_code(w["code"]) is None, "неработающий официант не входит")
    check(store.waiter_by_pin(rid, p2["pin"]) is None, "неработающий официант не входит и по PIN")

    print("Меню")
    template = menu_check.template_bytes()
    st, body = admin.call("GET", "menu-template")
    check(st == 200 and isinstance(body, bytes) and body[:2] == b"PK", "шаблон меню скачивается")
    st, res = admin.call("POST", "r/%d/menu" % rid, raw=b"not an excel file", headers={"X-File-Name": "x.xlsx"})
    check(st == 200 and not res["report"]["ok"] and res["report"]["errors"], "битый файл не принимается")
    st, _ = admin.call("POST", "r/%d/menu/%d/activate" % (rid, res["id"]))
    check(st == 400, "меню с ошибками не включается")
    st, res = admin.call("POST", "r/%d/menu" % rid, raw=template, headers={"X-File-Name": "menu.xlsx"})
    rep = res["report"]
    check(st == 200 and rep["ok"] and rep["dishes"] == 15 and len(rep["samples"]) == 3, "шаблон проходит проверку")
    st, _ = admin.call("POST", "r/%d/menu/%d/activate" % (rid, res["id"]))
    check(st == 200, "меню включено")
    st, ans = admin.call("POST", "r/%d/menu/%d/ask" % (rid, res["id"]), {"question": "Сколько стоит борщ?"})
    check(st == 200 and "390" in ans["a"], "Катя отвечает по загруженному меню")
    st, info = owner.call("GET", "r/%d" % rid)
    check(info["counts"] == {"tables": 13, "waiters": 1, "lamps": 0, "dishes": 15}, "обзор ресторана")
    real = os.path.join(menu_check.SERVER_DIR, "menu.xlsx")
    if os.path.exists(real):
        rep = menu_check.check_menu(real)
        check(rep["ok"] and rep["dishes"] > 50, "меню ресторана из репозитория проходит проверку")
    st, _ = owner.call("GET", "r/%d/menu/%d/file" % (rid2, res["id"]))
    check(st == 403, "чужое меню не скачать")
    check_wine_stories(admin, owner, rid, real, res["id"])

    check_iiko(andrey, owner, rid)
    check_iiko_order()

    print("Финансы: только владелец, только чтение")
    check_finance(port, andrey, owner, admin, stranger)

    print("Доступ")
    st, mem = owner.call("GET", "r/%d" % rid)
    owner_id = next(m["id"] for m in mem["members"] if m["role"] == "owner")
    st, _ = owner.call("DELETE", "r/%d/members/%d" % (rid, owner_id))
    check(st == 400, "единственного владельца не убрать")
    admin_id = next(m["id"] for m in mem["members"] if m["role"] == "admin")
    st, _ = admin.call("POST", "r/%d/members/%d/reset" % (rid, owner_id))
    check(st == 403, "администратор не выдаёт ссылки входа")
    st, rs = owner.call("POST", "r/%d/members/%d/reset" % (rid, admin_id))
    check(st == 200 and "#invite=" in rs["invite_link"], "владелец выдал администратору новую ссылку входа")
    st, inv = stranger.call("GET", "invite?token=" + token_of(rs["invite_link"]))
    check(st == 200 and inv["role"] == "reset" and inv["user_exists"], "ссылка входа читается как «новый пароль»")
    st, _ = stranger.call("POST", "invite/accept", {"token": token_of(rs["invite_link"]), "password": "short"})
    check(st == 400, "короткий новый пароль не принимается")
    st, _ = stranger.call("POST", "invite/accept", {"token": token_of(rs["invite_link"]), "password": "новый-пароль-админа"})
    st2, _ = admin.call("GET", "me")
    st3, _ = Client(port).call("POST", "login", {"email": "admin@example.com", "password": "пароль-админа"})
    check(st == 200 and st2 == 401 and st3 == 401, "новый пароль задан, старый не подходит, прежние входы закрыты")
    st, _ = admin.call("POST", "login", {"email": "admin@example.com", "password": "новый-пароль-админа"})
    st2, mem2 = owner.call("GET", "r/%d" % rid)
    check(st == 200 and [m["role"] for m in mem2["members"] if m["id"] == admin_id] == ["admin"], "роль в ресторане не изменилась")
    st, _ = owner.call("POST", "r/%d/members/%d/reset" % (rid2, admin_id))
    check(st == 403, "в чужом ресторане ссылки не выдать")
    andrey_id = me_id(andrey)
    store.run("INSERT INTO members (user_id, restaurant_id, role) VALUES (?, ?, 'admin')", andrey_id, rid)
    st, _ = owner.call("POST", "r/%d/members/%d/reset" % (rid, andrey_id))
    check(st == 403, "владелец не сбрасывает пароль администратору сервиса")
    store.run("DELETE FROM members WHERE user_id = ? AND restaurant_id = ?", andrey_id, rid)
    st, _ = owner.call("DELETE", "r/%d/members/%d" % (rid, admin_id))
    st, _ = admin.call("GET", "r/%d" % rid)
    check(st == 403, "убранный администратор теряет доступ")
    check_staff_access(andrey, owner)


def me_id(client):
    return client.call("GET", "me")[1]["user"]["id"]


class FakeStaff:
    """Подставная служба кабинета сотрудников (шеф, бармен, управляющий): адреса /internal/ с общим секретом."""
    def __init__(self, prefix):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        me = self
        self.prefix, self.calls = prefix, []
        self.users = [{"email": "chef@example.com", "name": "Шеф", "created": 1, "owner": True, "seen": 1700000000}]

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                self.go()

            def do_POST(self):
                self.go()

            def go(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n)) if n else None
                me.calls.append((self.command, self.path, body, self.headers.get("X-Access-Internal")))
                code, out = 200, {"ok": True}
                if self.headers.get("X-Access-Internal") != cabinet.ACCESS_TOKEN or not self.path.startswith(me.prefix + "/"):
                    code, out = 404, {"error": "Нет такой страницы."}
                elif self.path == me.prefix + "/internal/users":
                    out = {"users": me.users, "invites": []}
                elif self.path == me.prefix + "/internal/invite":
                    out = {"link": body["base"] + me.prefix + "/#invite=abc", "days": 7}
                elif self.path == me.prefix + "/internal/remove" and body["email"] == "chef@example.com":
                    code, out = 400, {"error": "Это владелец кабинета: его доступ не убирается."}
                data = json.dumps(out).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = "http://127.0.0.1:%d%s" % (self.srv.server_address[1], prefix)


def check_wine_stories(admin, owner, rid, real, template_id):
    """Истории о винах (Меню → «Истории о винах»): список вин включённого меню, своя правка, возврат исходной."""
    try:
        import wine_stories
    except ImportError:
        print("   (истории о винах: на сервере ещё нет wine_stories.py, проверка пропущена)")
        return
    print("Истории о винах")
    if not os.path.exists(real):
        return
    with open(real, "rb") as f:
        st, res = admin.call("POST", "r/%d/menu" % rid, raw=f.read(), headers={"X-File-Name": "dynasty.xlsx"})
    st, _ = admin.call("POST", "r/%d/menu/%d/activate" % (rid, res["id"]))
    st, w = owner.call("GET", "r/%d/menu/wines" % rid)
    check(st == 200 and len(w["wines"]) >= 20, "список вин включённого меню")
    lenz = next((x for x in w["wines"] if x["name"] == "Ленс Мозер"), None)
    check(lenz and "Рорендорф" in lenz["default"] and not lenz["own"] and "Из нашего меню" in lenz["default"],
          "исходная история вина с блюдами из меню")
    check(any(x["basis"] == "регион и сорт" and x["check"] for x in w["wines"]), "вина без данных о производителе помечены")
    st, w = owner.call("POST", "r/%d/menu/wines" % rid, {"name": "Ленс Мозер", "text": "Своя история о цвайгельте."})
    lenz = next(x for x in w["wines"] if x["name"] == "Ленс Мозер")
    check(st == 200 and lenz["own"] == "Своя история о цвайгельте.", "своя история сохраняется")
    own = os.path.join(cabinet.restaurant_dir(rid), wine_stories.OWN_NAME)
    import menu_logic
    texts = wine_stories.texts(menu_logic.load_menu(real), own)
    check(any(t == "Своя история о цвайгельте." for t in texts.values()), "Катя берёт свою историю ресторана")
    st, _ = owner.call("POST", "r/%d/menu/wines" % rid, {"name": "Ленс Мозер", "text": "Бокал всего 650 рублей."})
    check(st == 400, "цену в историю не записать")
    st, _ = owner.call("POST", "r/%d/menu/wines" % rid, {"name": "Борщ", "text": "Текст"})
    check(st == 400, "историю можно писать только вину из меню")
    st, w = owner.call("POST", "r/%d/menu/wines" % rid, {"name": "Ленс Мозер", "text": ""})
    check(st == 200 and not next(x for x in w["wines"] if x["name"] == "Ленс Мозер")["own"], "«Вернуть исходную»")
    st, _ = admin.call("POST", "r/%d/menu/%d/activate" % (rid, template_id))
    check(st == 200, "снова включено учебное меню")


def check_staff_access(andrey, owner):
    print("Доступ: кабинеты сотрудников (шеф, бармен, управляющий)")
    saved = (cabinet.ACCESS_TOKEN, list(cabinet.STAFF_CABINETS))
    chef_srv = FakeStaff("/chef")
    cabinet.ACCESS_TOKEN = ""
    cabinet.STAFF_CABINETS = [("chef", "Шеф-повар", "/chef/", chef_srv.url),
                              ("bar", "Старший бармен", "/bar/", "http://127.0.0.1:1/bar"),
                              ("manager", "Управляющий", "/manager/", chef_srv.url.replace("/chef", "/manager"))]
    st, _ = owner.call("GET", "access")
    check(st == 404, "владельцу ресторана раздел не виден (только администратору сервиса)")
    st, r = andrey.call("GET", "access")
    check(st == 200 and all(c["error"] for c in r["cabinets"]) and not chef_srv.calls, "без секрета на сервере — понятная надпись, никуда не ходим")
    cabinet.ACCESS_TOKEN = "access-test-token"
    st, r = andrey.call("GET", "access")
    cab = {c["key"]: c for c in r["cabinets"]}
    check(st == 200 and cab["chef"]["users"][0]["email"] == "chef@example.com" and not cab["chef"]["error"],
          "кабинет шефа: кто входит")
    check(cab["bar"]["error"] and "не отвечает" in cab["bar"]["error"], "кабинет бармена не отвечает — так и написано, остальное работает")
    check(cab["manager"]["error"] and "обновился" in cab["manager"]["error"], "старая служба без /internal/ — «ещё не обновился»")
    check(all(c[3] == "access-test-token" for c in chef_srv.calls), "к службе ходим с общим секретом")
    st, r = andrey.call("POST", "access/chef/invite", {"email": "Sous@Example.com", "name": "Су-шеф"})
    check(st == 200 and "/chef/#invite=" in r["link"], "приглашение в кабинет шефа")
    last = chef_srv.calls[-1]
    check(last[1] == "/chef/internal/invite" and last[2]["email"] == "sous@example.com" and last[2]["by"] == "andrey@example.com",
          "служба шефа получила почту и кто выдал")
    st, r = andrey.call("POST", "access/chef/remove", {"email": "chef@example.com"})
    check(st == 400 and "владелец" in r["error"], "ответ службы («владельца не убрать») виден в кабинете")
    st, _ = andrey.call("POST", "access/chef/remove", {"email": "cook@example.com"}, csrf=False)
    check(st == 403, "без заголовка X-Cabinet не менять")
    st, _ = andrey.call("POST", "access/kassa/invite", {"email": "a@example.com"})
    st2, _ = andrey.call("POST", "access/chef/drop", {"email": "a@example.com"})
    check(st == 404 and st2 == 404, "только известные кабинеты и действия")
    st, _ = owner.call("POST", "access/chef/invite", {"email": "a@example.com"})
    check(st == 404, "владелец ресторана доступы сотрудников не меняет")
    chef_srv.srv.shutdown()
    cabinet.ACCESS_TOKEN, cabinet.STAFF_CABINETS = saved[0], saved[1]


class FakeIiko:
    """Подставная iiko: отвечает как iikoCloud API и записывает, какие адреса у неё спрашивали."""
    ORG = "org-dynasty"
    BORSCH = "p-borsch"

    def __init__(self):
        self.paths = []
        self.bodies = {}
        self.fail = None
        self.hall2 = '"Веранда"'         # в настоящей iiko названия залов в кавычках, номера в залах повторяются
        self.empty_nomenclature = False  # блюда только во внешнем меню (как у «Династии»)
        self.staff = [
            {"id": "e-maria", "name": "Мария", "mainRoleId": "r-w", "isFired": False, "mainOrganizationId": self.ORG},
            {"id": "e-ivan", "firstName": "Иван", "lastName": "Иванов", "mainRoleId": "r-w", "isFired": False,
             "organizationIds": [self.ORG]},
            {"id": "e-anna", "name": "Анна", "mainRoleId": "r-cook", "isFired": False},
            {"id": "e-fired", "name": "Уволенный", "mainRoleId": "r-w", "isFired": True, "mainOrganizationId": self.ORG},
            {"id": "e-other", "name": "Из другого ресторана", "mainRoleId": "r-w", "mainOrganizationId": "org-2"},
            {"id": "e-sys", "name": "iikoTransport", "isSystem": True, "mainOrganizationId": self.ORG}]

    def __call__(self, req, timeout=None):
        import io
        import urllib.error
        path = req.full_url.split("iiko.services", 1)[1]
        self.paths.append(path)
        self.bodies[path] = json.loads(req.data or b"{}")
        if self.fail:
            raise urllib.error.HTTPError(req.full_url, self.fail, "err", {},
                                         io.BytesIO(b'{"errorDescription": "License expired"}'))
        if path != "/api/v2/access_token":
            assert req.headers.get("Authorization") == "Bearer tok-1", "запрос без токена"
        res = {
            "/api/v2/access_token": {"token": "tok-1"},
            "/api/1/organizations": {"organizations": [{"id": self.ORG, "name": "Династия"}]},
            "/api/1/terminal_groups": {"terminalGroups": [{"items": [{"id": "tg-1", "name": "Касса 1"}]}]},
            "/api/1/reserve/available_restaurant_sections": {"restaurantSections": [
                {"id": "s1", "name": "Основной зал", "tables": [
                    {"id": "t1", "number": 1, "seatingCapacity": 4}, {"id": "t5", "number": 5},
                    {"id": "t20", "number": 20, "seatingCapacity": 6}, {"id": "tx", "number": 21, "isDeleted": True}]},
                {"id": "s2", "name": self.hall2, "tables": [{"id": "t30", "number": 30}, {"id": "t5b", "number": 5}]}]},
            "/api/1/nomenclature": {"groups": [{"id": "g1", "name": "Супы"}], "products": [
                {"id": self.BORSCH, "name": "Борщ  с говядиной", "type": "Dish", "parentGroup": "g1",
                 "sizePrices": [{"price": {"currentPrice": 420, "isIncludedInMenu": True}}]},
                {"id": "p-pelm", "name": "Пельмени", "type": "Dish", "sizePrices": [{"price": {"currentPrice": 500}}]},
                {"id": "p-mod", "name": "Сметана", "type": "Modifier"},
                {"id": "p-old", "name": "Старое блюдо", "type": "Dish", "isDeleted": True}]},
            "/api/1/stop_lists": {"terminalGroupStopLists": [{"items": [{"items": [
                {"productId": self.BORSCH, "balance": 0}, {"productId": "p-ingredient", "balance": 0}]}]}]},
            "/api/1/order/create": {"correlationId": "corr-1", "orderInfo": {"id": "ord-1", "creationStatus": "InProgress"}},
            "/api/1/commands/status": {"state": "Success"},
            "/api/1/order/add_items": {"correlationId": "corr-2"},
            "/api/1/order/by_table": {"orders": [
                {"id": "o-30", "order": {"tableIds": ["t30"], "status": "New", "number": 7,
                                         "waiter": {"id": "e-maria", "name": "Мария"}, "items": []}},
                {"id": "o-bill", "order": {"tableIds": ["t30"], "status": "Bill", "number": 8, "items": []}},
                {"id": "o-5", "order": {"tableIds": ["t5"], "status": "New", "number": 9, "items": []}}]},
            "/api/employees/v1/positions/list": {"items": [{"id": "r-w", "name": "Официант"},
                                                           {"id": "r-cook", "name": "Повар"}], "totalCount": 2},
            "/api/employees/v1/employee/list": {"items": self.staff, "totalCount": len(self.staff)},
            "/api/2/menu": {"externalMenus": [{"id": "55409", "name": "QR МЕНЮ"}], "priceCategories": [{"id": "pc1"}]},
            "/api/2/menu/by_id": {"itemCategories": [
                {"name": "Супы", "items": [
                    {"itemId": self.BORSCH, "name": "Борщ с говядиной", "description": "Свекла, говядина",
                     "itemSizes": [{"isDefault": True, "portionWeightGrams": 300.0,
                                    "prices": [{"organizationId": self.ORG, "price": 390.0}]}]},
                    {"itemId": "p-hidden", "name": "Скрытое", "isHidden": True}]},
                {"name": "Скрытый раздел", "isHidden": True, "items": [{"itemId": "p-x", "name": "Икс"}]}]},
        }[path]
        if path == "/api/1/nomenclature" and self.empty_nomenclature:
            res = {"groups": [], "products": [], "productCategories": [{"id": "c1"}]}
        if path == "/api/employees/v1/employee/list":
            assert json.loads(req.data)["filters"] == [{"field": "isFired", "value": "false"}], "сотрудники без фильтра"
        if path == "/api/2/menu/by_id":
            assert json.loads(req.data) == {"externalMenuId": "55409", "organizationIds": [self.ORG],
                                            "priceCategoryId": "pc1"}, "неверный запрос внешнего меню"
        return io.BytesIO(json.dumps(res).encode())


class FakeFinanceIiko:
    """Подставной сервер iiko (resto API) для финансов. Все имена и суммы выдуманные; записывает все запросы."""
    MARK = "Секретный-поставщик-для-проверки"
    CANCEL = "Отмена чека заказа № %d от 05.10.2026 20:00, кассир: Тестовый Кассир_1000041, авторизовал: Тестовый Кассир"
    CANCEL_OTHER = "Отмена чека заказа № %d от 07.10.2026 12:00, кассир: Тестовый Кассир_1000041, авторизовал: Старший Смены"

    COLUMNS = {f: {"name": f} for f in ("DishGroup", "CookingPlaceType", "CookingPlace", "OpenDate.Typed", "HourOpen", "DishName", "DishAmountInt",
                                        "DishDiscountSumInt", "ProductCostBase.ProductCost", "Cooking.CookingDuration.Avg")}

    @staticmethod
    def kitchen():
        """Продажи по цехам за 01.10–02.10: горячий цех загружен, кондитерский почти стоит. Блюда и суммы выдуманные."""
        hours, dishes = [], []
        for d in ("2026-10-01", "2026-10-02"):
            for h in range(12, 23):
                hours.append({"CookingPlaceType": "Горячий цех", "OpenDate.Typed": d, "HourOpen": h, "DishAmountInt": 20 if h == 19 else 8})
                hours.append({"CookingPlaceType": "Кондитерский цех", "OpenDate.Typed": d, "HourOpen": h, "DishAmountInt": 4 if h == 19 else 1})
        dishes += [{"CookingPlaceType": "Горячий цех", "DishName": "Тестовое рагу", "DishAmountInt": 150, "DishDiscountSumInt": 150000,
                    "ProductCostBase.ProductCost": 40000},
                   {"CookingPlaceType": "Горячий цех", "DishName": "Тестовый стейк", "DishAmountInt": 46, "DishDiscountSumInt": 92000,
                    "ProductCostBase.ProductCost": 46000},
                   {"CookingPlaceType": "Кондитерский цех", "DishName": "Тестовый торт", "DishAmountInt": 30, "DishDiscountSumInt": 9000,
                    "ProductCostBase.ProductCost": 4000},
                   {"CookingPlaceType": "Кондитерский цех", "DishName": "Редкий десерт", "DishAmountInt": 2, "DishDiscountSumInt": 600,
                    "ProductCostBase.ProductCost": 500}]
        return {"hours": hours, "dishes": dishes,
                "times": [{"CookingPlaceType": "Горячий цех", "Cooking.CookingDuration.Avg": 900}, {"CookingPlaceType": "Кондитерский цех",
                                                                                                    "Cooking.CookingDuration.Avg": 6}]}

    @staticmethod
    def xml(root, item, rows):
        return ("<%s>%s</%s>" % (root, "".join("<%s>%s</%s>" % (item, "".join("<%s>%s</%s>" % (k, v, k) for k, v in r.items()), item) for r in rows), root)).encode()

    @staticmethod
    def menu(now):
        """Продажи блюд за 01.10–28.10 и за 28 дней до того. Блюда и суммы выдуманные."""
        def row(group, name, qty, price=0, cost=0):
            return {"DishGroup": group, "DishName": name, "DishAmountInt": qty, "DishDiscountSumInt": qty * price,
                    "ProductCostBase.ProductCost": qty * cost}
        if not now:
            return [row("Супы", "Тестовый борщ", 190), row("Супы", "Тестовая уха", 30), row("Супы", "Снятый суп", 12)]
        return [row("Супы", "Тестовый борщ", 200, 400, 100), row("Супы", "Тестовая солянка", 150, 450, 250),
                row("Супы", "Тестовый крем-суп", 20, 600, 150), row("Супы", "Тестовая уха", 6, 350, 200),
                row("Супы", "Сметана", 40, 0, 10)]

    @staticmethod
    def analysis(fields, body):
        """Продажи для «Анализа» (зал, официанты, удаления, блюда, закупка). Всё выдуманное."""
        first = body["filters"].get("OpenDate.Typed", body["filters"].get("DateTime.DateTyped"))["from"] >= "2026-10-01"
        if fields == ["OpenDate.Typed", "HourOpen"]:
            return [{"OpenDate.Typed": d, "HourOpen": h, "DishDiscountSumInt": v, "UniqOrderId.OrdersCount": o, "GuestNum": g}
                    for d in ("2026-10-05", "2026-10-06") for h, v, o, g in ((12, 20000, 10, 20), (15, 2000, 1, 2), (19, 60000, 20, 60))]
        if fields == ["TableNum"]:
            return [{"TableNum": 1, "DishDiscountSumInt": 100000, "UniqOrderId.OrdersCount": 40, "GuestNum": 100},
                    {"TableNum": 2, "DishDiscountSumInt": 64000, "UniqOrderId.OrdersCount": 22, "GuestNum": 64}]
        if fields == ["OrderWaiter.Name"]:
            return [{"OrderWaiter.Name": "Сильный Официант_1000051", "DishDiscountSumInt": 100000, "UniqOrderId.OrdersCount": 30, "GuestNum": 80,
                     "DiscountSum": 5000, "DishAmountInt": 200},
                    {"OrderWaiter.Name": "Слабый Официант", "DishDiscountSumInt": 64000, "UniqOrderId.OrdersCount": 32, "GuestNum": 84,
                     "DiscountSum": 0, "DishAmountInt": 150}]
        if fields == ["OrderWaiter.Name", "DishGroup"]:
            return [{"OrderWaiter.Name": "Сильный Официант_1000051", "DishGroup": "Бар", "DishDiscountSumInt": 30000},
                    {"OrderWaiter.Name": "Сильный Официант_1000051", "DishGroup": "Супы", "DishDiscountSumInt": 70000},
                    {"OrderWaiter.Name": "Слабый Официант", "DishGroup": "Бар", "DishDiscountSumInt": 6400}]
        if fields == ["OrderWaiter.Name", "DeletedWithWriteoff"]:
            assert body["filters"]["DeletedWithWriteoff"]["filterType"] == "ExcludeValues", "удаления без фильтра удалённых"
            return [{"OrderWaiter.Name": "Сильный Официант_1000051", "DeletedWithWriteoff": "DELETED_WITH_WRITEOFF", "DishSumInt": 3000},
                    {"OrderWaiter.Name": "Слабый Официант", "DeletedWithWriteoff": "DELETED_WITHOUT_WRITEOFF", "DishSumInt": 1000}]
        if fields == ["DishName"]:
            return [{"DishName": "Тестовый борщ", "DishAmountInt": 100 if first else 90, "DishDiscountSumInt": 40000 if first else 36000,
                     "ProductCostBase.ProductCost": 16000 if first else 10800},
                    {"DishName": "Тестовая солянка", "DishAmountInt": 50, "DishDiscountSumInt": 22500, "ProductCostBase.ProductCost": 9000}]
        if fields == finance.BUY_FIELDS:
            return [{"Product.Name": "Тестовая свёкла", "Amount.In": 100, "Sum.Incoming": 6000 if first else 5000},
                    {"Product.Name": "Тестовая мука", "Amount.In": 50, "Sum.Incoming": 2000},
                    {"Product.Name": "Тестовая свёкла", "Amount.In": 0, "Sum.Incoming": 0}]
        return None

    @classmethod
    def staff(cls):
        """Явки за 01.10–07.10. Люди и суммы выдуманные: повар с ровными явками, явка задним числом, «мёртвая душа»."""
        def att(eid, d, t0, t1, **more):
            r = {"employeeId": eid, "roleId": "r-wait" if eid == "w1" else "r-cook", "dateFrom": "2026-10-%02dT%s+03:00" % (d, t0)}
            if t1:
                r["dateTo"] = "2026-10-%02dT%s+03:00" % (d, t1)
            return dict(r, **more)
        rows = [att("c1", d, "10:03:17", "22:05:41") for d in range(1, 8)]
        rows += [att("c2", d, "10:00:00", "22:00:00") for d in range(1, 6)]
        rows += [att("c3", 6, "09:58:12", "21:40:03", created="2026-10-09T12:00:00+03:00"), att("c3", 7, "10:01:44", None)]
        rows += [att("w1", d, "11:02:11", "23:01:05") for d in range(1, 5)]
        people = [("w1", "Официант Один_1000050", "r-wait"), ("c1", "Повар Один", "r-cook"), ("c2", "Повар Два", "r-cook"),
                  ("c3", "Повар Три", "r-cook"), ("g1", "Мёртвая Душа", "r-cook")]
        return {"/employees": cls.xml("employees", "employee", [{"id": i, "name": n, "mainRoleId": r} for i, n, r in people]),
                "/employees/roles": cls.xml("employeeRoles", "role", [{"id": "r-wait", "name": "Официант"}, {"id": "r-cook", "name": "Повар"}]),
                "/employees/attendance": cls.xml("attendances", "attendance", rows),
                "/employees/schedule": cls.xml("schedules", "schedule", [
                    {"employeeId": "w1", "dateFrom": "2026-10-01T10:00:00+03:00", "dateTo": "2026-10-01T23:00:00+03:00"},
                    {"employeeId": "g1", "dateFrom": "2026-10-02T10:00:00+03:00", "dateTo": "2026-10-02T22:00:00+03:00"}]),
                "revenue": [{"OpenDate.Typed": "2026-10-%02d" % d, "DishDiscountSumInt": 100000, "DishAmountInt": 100 if d == 6 else 240 if d < 6 else 120}
                            for d in range(1, 8)],
                "orders": [{"OpenDate.Typed": "2026-10-%02d" % d, "OrderWaiter.Name": "Официант Один_1000050", "UniqOrderId.OrdersCount": 12}
                           for d in range(1, 4)],
                "pay": [{"Counteragent.Id": i, "Counteragent.Name": n, "TransactionType": t, "Sum.Incoming": a, "Sum.Outgoing": b} for i, n, t, a, b in (
                    ("c1", "Повар Один", "EMPLOYEE_PAYMENT", 0, 60000), ("c1", "Повар Один", "PAYOUT", 50000, 0), ("c1", "Повар Один", "PENALTY", 1000, 0),
                    ("c2", "Повар Два", "EMPLOYEE_PAYMENT", 0, 40000), ("g1", "Мёртвая Душа", "EMPLOYEE_PAYMENT", 0, 30000),
                    ("g1", "Мёртвая Душа", "PAYOUT", 30000, 0), ("w1", "Официант Один_1000050", "TARIFF_HOUR", 0, 20000))]}

    def __init__(self):
        self.calls = []
        acc = [("a-bank", "Банк Тест ", "CASH"), ("a-cash", "Касса резерва", "CASH"), ("a-acq", "Денежные средства, эквайринг", "CASH"),
               ("a-neg", "Касса остатков", "CASH"), ("a-empty", "Денежные средства, наличные", "CASH"),
               ("a-debt", "Деньги, выданные под отчет", "DEBTS_OF_EMPLOYEES"), ("a-rent", "Арендная плата", "EXPENSES"),
               ("a-pay", "Задолженность перед поставщиками", "ACCOUNTS_PAYABLE"), ("a-adv", "Авансы поставщиков", "ACCOUNTS_PAYABLE"),
               ("a-emp", "Текущие расчеты с сотрудниками", "EMPLOYEES_LIABILITY"), ("a-guest", "Депозиты гостей", "CLIENTS_LIABILITY"),
               ("a-pre", "Предоплата за заказы", "OTHER_CURRENT_LIABILITY"), ("a-loan", "Полученные кредиты", "LONG_TERM_LIABILITY"),
               ("a-vat", "НДС", "OTHER_CURRENT_LIABILITY"), ("a-transit", "Нераспределенная выручка", "OTHER_CURRENT_LIABILITY")]
        self.accounts = [{"id": i, "name": n, "type": t} for i, n, t in acc]
        self.start = [{"account": "a-bank", "sum": 100000}, {"account": "a-cash", "sum": 50000}, {"account": "a-acq", "sum": 10000},
                      {"account": "a-neg", "sum": -500}, {"account": "a-rent", "sum": 999999},
                      {"account": "a-pay", "counteragent": "s1", "sum": -7000}, {"account": "a-emp", "counteragent": "e1", "sum": -1000}]
        self.end = [{"account": "a-bank", "sum": 200000}, {"account": "a-cash", "sum": 95000}, {"account": "a-acq", "sum": 20000},
                    {"account": "a-neg", "sum": -500}, {"account": "a-debt", "counteragent": "c1", "sum": 10000},
                    {"account": "a-debt", "counteragent": "c2", "sum": 700}, {"account": "a-rent", "sum": 999999},
                    {"account": "a-pay", "counteragent": "s1", "sum": -40000}, {"account": "a-adv", "counteragent": "s2", "sum": 15000},
                    {"account": "a-pay", "counteragent": "s3", "sum": -1000}, {"account": "a-adv", "counteragent": "s3", "sum": 400},
                    {"account": "a-emp", "counteragent": "e1", "sum": -8000}, {"account": "a-emp", "counteragent": "e2", "sum": 3000},
                    {"account": "a-guest", "sum": -2000}, {"account": "a-pre", "sum": -300}, {"account": "a-loan", "sum": -50000},
                    {"account": "a-vat", "sum": -700}, {"account": "a-transit", "sum": -123456}]
        self.shifts = [
            {"openDate": "2026-10-05T10:00:00", "sessionStatus": "ACCEPTED", "cashRegNumber": 1, "sessionNumber": 11, "sessionStartCash": 0,
             "salesCash": 1000, "salesCard": 3000, "payIn": 100, "payOut": 100, "payIncome": -1000, "cashDiff": -1000, "cashRemain": 0,
             "sumWriteoffOrders": 40},
            {"openDate": "2026-10-06T10:00:00", "sessionStatus": "ACCEPTED", "cashRegNumber": 2, "sessionNumber": 12, "sessionStartCash": 0,
             "salesCash": 3000, "salesCard": 1000, "payIn": 0, "payOut": 0, "payIncome": -2500, "cashDiff": -2500, "cashRemain": 0,
             "sumWriteoffOrders": 0},
            {"openDate": "2026-10-07T10:00:00", "sessionStatus": "OPEN", "cashRegNumber": 2, "sessionNumber": 13, "cashRemain": None}]
        bank_days = ["2026-09-%02d" % d for d in range(20, 31)] + ["2026-10-%02d" % d for d in range(1, 11)]
        self.olap = {
            "cash_daily": [{"DateTime.DateTyped": d, "Account.Name": "Банк Тест ", "Sum.Incoming": 0, "Sum.Outgoing": 1} for d in bank_days[:11]]
            + [{"DateTime.DateTyped": "2026-10-01T00:00:00", "Account.Name": "Банк Тест ", "Sum.Incoming": 290000, "Sum.Outgoing": 190000},
               {"DateTime.DateTyped": "2026-10-10T00:00:00", "Account.Name": "Банк Тест ", "Sum.Incoming": 0, "Sum.Outgoing": 0.0},
               {"DateTime.DateTyped": "2026-10-20T00:00:00", "Account.Name": "Касса резерва", "Sum.Incoming": 121000, "Sum.Outgoing": 76000},
               {"DateTime.DateTyped": "2026-10-29T00:00:00", "Account.Name": "Денежные средства, эквайринг", "Sum.Incoming": 300000, "Sum.Outgoing": 290000}],
            "articles_daily": self.articles(),
            "accruals": [{"DateTime.DateTyped": d + "T00:00:00", "Sum.Outgoing": v} for d, v in
                         (("2026-07-31", 300000), ("2026-08-31", 330000), ("2026-09-30", 360000), ("2026-10-02", 3500))],
            "flows": [self.flow("Касса резерва", "OTHER_CURRENT_LIABILITY", "CASH", 120000, 5000),
                      self.flow("Денежные средства, эквайринг", "OTHER_CURRENT_LIABILITY", "CARD", 300000, 0),
                      self.flow("Денежные средства, эквайринг", "CASH", "IMPORTED_BANK_STATEMENT", 0, 290000),
                      self.flow("Банк Тест ", "CASH", "IMPORTED_BANK_STATEMENT", 290000, 0),
                      self.flow("Банк Тест ", "ACCOUNTS_PAYABLE", "INVOICE_PAYMENT", 0, 100000),
                      self.flow("Банк Тест ", "OTHER_EXPENSES", "IMPORTED_BANK_STATEMENT", 0, 40000),
                      self.flow("Банк Тест ", "EQUITY", "IMPORTED_BANK_STATEMENT", 0, 50000),
                      self.flow("Касса резерва", "EMPLOYEES_LIABILITY", "PAYOUT", 0, 60000),
                      self.flow("Касса резерва", "DEBTS_OF_EMPLOYEES", "PAYOUT", 1000, 11000)],
            "receipts": [
                self.pay("2026-10-05", "19:00", 1, "CASH", 3000, 0, ""),
                self.pay("2026-10-05", "20:30", 1, "CASH", 0, 3000, self.CANCEL % 1),     # спустя полтора часа...
                self.pay("2026-10-05", "20:31", 2, "CARD", 3000, 0, ""),                  # ...и перебит на карту той же суммой
                self.pay("2026-10-06", "20:00", 3, "CASH", 2000, 0, ""),
                self.pay("2026-10-06", "20:10", 3, "CASH", 0, 2000, self.CANCEL % 3),     # новой оплаты нет
                self.pay("2026-10-07", "12:00", 4, "CASH", 1000, 0, ""),
                self.pay("2026-10-07", "12:05", 4, "CASH", 0, 1000, self.CANCEL_OTHER % 4),
                self.pay("2026-10-07", "12:08", 5, "CASH", 1100, 0, ""),                  # перебит: добавили блюдо
                self.pay("2026-10-08", "12:30", 6, "CASH", 5000, 0, ""),
                self.pay("2026-10-08", "13:00", 6, "CASH", 0, 5000, self.CANCEL % 6),
                self.pay("2026-10-08", "13:40", 7, "CASH", 5000, 0, "")],                 # слишком поздно: другой гость
            "money_ops": [
                self.op("2026-10-10", "Банк Тест ", "ACCOUNTS_PAYABLE", "Поставщики", self.MARK, "оплата", "1", "IMPORTED_BANK_STATEMENT", 30000),
                self.op("2026-10-12", "Банк Тест ", "ACCOUNTS_PAYABLE", "Поставщики", self.MARK, "оплата", "2", "IMPORTED_BANK_STATEMENT", 30000),
                self.op("2026-10-25", "Банк Тест ", "ACCOUNTS_PAYABLE", "Поставщики", self.MARK, "оплата", "3", "IMPORTED_BANK_STATEMENT", 30000),
                self.op("2026-10-11", "Банк Тест ", "ACCOUNTS_PAYABLE", "Поставщики", "ООО Вторая", "часть", "9", "INVOICE_PAYMENT", 5000),
                self.op("2026-10-11", "Банк Тест ", "ACCOUNTS_PAYABLE", "Поставщики", "ООО Вторая", "часть", "9", "INVOICE_PAYMENT", 5000),
                *[self.op("2026-10-%02d" % d, "Банк Тест ", "OTHER_EXPENSES", "Развоз персонала", "ООО Такси", "развоз", str(d), "INCOMING_SERVICE_PAYMENT", 5400)
                  for d in (20, 21, 22, 23)],     # одна сумма снова и снова — регулярный платёж, а не двойной
                self.op("2026-10-15", "Касса резерва", "EXPENSES", "Прочее", None, None, None, "CUSTOM", 7000),
                self.op("2026-10-16", "Касса резерва", "EXPENSES", "Прочее", None, "мелочь", None, "CUSTOM", 800),
                self.op("2026-10-17", "Касса резерва", "DEBTS_OF_EMPLOYEES", "Выручка", "Кассир", "выемка", None, "PAY_COLLECTION", 90000),
                self.op("2026-10-18", "Банк Тест ", "CASH", "Касса резерва", None, "между счетами", None, "CUSTOM", 11111),
                self.op("2026-10-19", "Касса резерва", "OTHER_CURRENT_LIABILITY", "Нераспределенная выручка", None, "отмена", None, "CASH", 5000)],
            "article_ops": [{"DateTime.DateTyped": "2026-10-20T00:00:00", "Account.Name": "Арендная плата", "Counteragent.Name": "ООО Аренда",
                             "Comment": "за октябрь", "Document": "5", "TransactionType": "INCOMING_SERVICE", "Sum.Incoming": 60000, "Sum.Outgoing": 0}],
            "owner_ops": [{"DateTime.DateTyped": "2026-10-21T00:00:00", "Account.Name": "Изъятия капитала", "Counteragent.Name": None,
                           "Comment": "владельцу", "Document": "6", "TransactionType": "IMPORTED_BANK_STATEMENT", "Sum.Incoming": 50000, "Sum.Outgoing": 0}],
            "advance": [{"Counteragent.Id": "c1", "Counteragent.Name": "Петров Пётр_1000040", "DateTime.DateTyped": "2026-10-02T00:00:00",
                         "Sum.Incoming": 10000, "Sum.Outgoing": 0}],
            "names": [{"Counteragent.Id": i, "Counteragent.Name": n} for i, n in
                      (("s1", "ООО Долг"), ("s2", "ООО Аванс"), ("s3", "ООО Смешанный"), ("e1", "Иванов Иван_1000042"))],
        }

    @staticmethod
    def flow(account, contr, kind, i, o):
        return {"Account.Name": account, "Contr-Account.Type": contr, "TransactionType": kind, "Sum.Incoming": i, "Sum.Outgoing": o}

    @staticmethod
    def pay(date, time, num, kind, i, o, comment):
        return {"DateTime.DateTyped": date + "T00:00:00", "DateSecondary.DateTimeTyped": "%sT%s:00.123" % (date, time), "OrderNum": num,
                "TransactionType": kind, "Comment": comment, "Sum.Incoming": i, "Sum.Outgoing": o}

    @staticmethod
    def op(date, account, ctype, cname, who, comment, doc, kind, out):
        return {"DateTime.DateTyped": date + "T00:00:00", "Account.Name": account, "Contr-Account.Type": ctype, "Contr-Account.Name": cname,
                "Counteragent.Name": who, "Comment": comment, "Document": doc, "TransactionType": kind, "Sum.Incoming": 0, "Sum.Outgoing": out}

    @staticmethod
    def articles():
        """Период 01.10–30.10 и три прошлых периода по 30 дней: 01.09, 02.08, 03.07."""
        rows = []

        def add(date, name, kind, i, o=0):
            rows.append({"DateTime.DateTyped": date + "T00:00:00", "Account.Name": name, "Account.Type": kind, "Sum.Incoming": i, "Sum.Outgoing": o})
        for start, chem, rent in (("2026-10-05", 50000, 60000), ("2026-09-05", 20000, 60000), ("2026-08-05", 20000, 60000), ("2026-07-05", 20000, 60000)):
            add(start, "Торговая выручка", "INCOME", 0, 400000)
            add(start, "Арендная плата", "EXPENSES", rent)
            add(start, "Расходы на бытовую химию", "EXPENSES", chem)
            add(start, "Расход продуктов", "COST_OF_GOODS_SOLD", 100000)
            add(start, "Иван Петрович", "OTHER_EXPENSES", 1000)
            add(start, "Зарплата", "EXPENSES", 500 if start.startswith("2026-10") else 300000)
        add("2026-10-06", "Новая статья", "OTHER_EXPENSES", 25000)
        add("2026-10-07", "Предоставленные скидки", "INCOME", 10000)
        add("2026-09-15", "Недостача инвентаризации", "COST_OF_GOODS_SOLD", 4000)
        return rows

    def __call__(self, req, timeout=None):
        u = urlparse(req.full_url)
        path = u.path.split("/resto/api", 1)[1]
        q = parse_qs(u.query)
        self.calls.append((req.get_method(), path))

        def ok(data):
            return io.BytesIO(json.dumps(data).encode() if not isinstance(data, bytes) else data)
        if path == "/auth":
            return ok(b"fin-key")
        assert q.get("key") == ["fin-key"], "запрос без ключа сессии"
        if path == "/logout":
            return ok(b"")
        if path == "/v2/entities/list":
            return ok(self.accounts)
        if path == "/v2/reports/balance/counteragents":
            return ok(self.end if q["timestamp"][0].endswith("T23:59:59") else self.start)
        if path == "/v2/cashshifts/list":
            return ok(self.shifts)
        if path == "/v2/reports/olap/columns":
            return ok(self.COLUMNS if q.get("reportType") == ["SALES"] else {})
        if path == "/v2/entities/products/list":
            return ok([{"name": n, "type": t, "deleted": d} for n, t, d in (
                ("Тестовый борщ", "DISH", False), ("Забытое блюдо", "DISH", False), ("Удалённое блюдо", "DISH", True), ("Мука", "GOODS", False))])
        if path.startswith("/employees"):
            return ok(self.staff()[path])
        body = json.loads(req.data)
        special = self.analysis(body["groupByRowFields"], body)
        if special is not None:
            return ok({"data": special})
        if body["groupByRowFields"] == finance.PAY_FIELDS:
            return ok({"data": self.staff()["pay"]})
        if body["reportType"] == "SALES" and "Cooking.CookingDuration.Avg" in body["aggregateFields"] and "DishName" in body["groupByRowFields"]:
            # время готовки по блюдам (секунды): салаты ~9 мин, горячее ~22 мин, десертов мало, у бара времени нет
            return ok({"data": [
                {"DishGroup": "Салаты", "DishName": "Тестовый салат", "DishAmountInt": 40, "Cooking.CookingDuration.Avg": 500},
                {"DishGroup": "Холодные закуски", "DishName": "Тестовая нарезка", "DishAmountInt": 20, "Cooking.CookingDuration.Avg": 600},
                {"DishGroup": "Горячие блюда", "DishName": "Тестовое рагу", "DishAmountInt": 100, "Cooking.CookingDuration.Avg": 1320},
                {"DishGroup": "Десерты", "DishName": "Тестовый торт", "DishAmountInt": 5, "Cooking.CookingDuration.Avg": 300},
                {"DishGroup": "Напитки", "DishName": "Тестовый морс", "DishAmountInt": 80, "Cooking.CookingDuration.Avg": None}]})
        if body["reportType"] == "SALES" and body["groupByRowFields"][0] in finance.MENU_GROUP_FIELDS:
            return ok({"data": self.menu(body["filters"]["OpenDate.Typed"]["from"] >= "2026-10-01")})
        if body["reportType"] == "SALES" and body["groupByRowFields"][0] == "OpenDate.Typed":
            return ok({"data": self.staff()["orders" if "OrderWaiter.Name" in body["groupByRowFields"] else "revenue"]})
        if body["reportType"] == "SALES":
            assert body["filters"]["Storned"] == {"filterType": "IncludeValues", "values": ["FALSE"]}, "кухня считает и возвраты"
            k = self.kitchen()
            part = "hours" if "HourOpen" in body["groupByRowFields"] else "dishes" if "DishName" in body["groupByRowFields"] else "times"
            return ok({"data": k[part]})
        section = next(s for s, (fields, aggs, flt, _) in finance.QUERIES.items()
                       if fields == body["groupByRowFields"] and all(body["filters"].get(k) == v for k, v in flt.items()))
        rng = body["filters"]["DateTime.DateTyped"]
        return ok({"data": [r for r in self.olap[section]
                            if "DateTime.DateTyped" not in r or rng["from"] <= r["DateTime.DateTyped"][:10] < rng["to"]]})


def check_finance(port, andrey, owner, admin, stranger):
    """Финансы видит только один человек; цифры считаются верно, в iiko только чтение, на диск ничего не попадает."""
    import datetime as dt
    store = cabinet.store
    other_super = Client(port)
    tok = store.create_invite("second@example.com", "super")
    st, _ = other_super.call("POST", "invite/accept", {"token": tok, "name": "Второй", "password": "пароль-второго-1"})
    check(st == 200, "второй суперадминистратор вошёл")

    fake = FakeFinanceIiko()
    server = finance.from_env({"IIKO_SERVER_URL": "https://iiko.test/resto/", "IIKO_SERVER_LOGIN": "api_reports",
                               "IIKO_SERVER_PASSWORD": "пароль", "FINANCE_PERSONAL_ACCOUNTS": "Иван Петрович; "})
    check(server and server.personal == ["Иван Петрович"], "настройки финансов читаются из окружения")
    server.opener = fake
    cabinet.FINANCE = finance.Finance(server)
    url = "finance?from=2026-10-01&to=2026-10-30"
    was = os.environ.pop("FINANCE_OWNER_EMAIL", None)
    try:
        st, _ = andrey.call("GET", url)
        check(st == 404, "почта владельца не настроена: финансы закрыты даже суперадминистратору")
        check(fake.calls == [], "закрытый раздел не ходит в iiko")
        st, me = andrey.call("GET", "me")
        check(st == 200 and me["finance"] is False, "без настройки кнопки «Финансы» нет")

        os.environ["FINANCE_OWNER_EMAIL"] = " Andrey@Example.com "
        st, me = andrey.call("GET", "me")
        check(st == 200 and me["finance"] is True, "владельцу кнопка «Финансы» показывается")
        for who, client in (("второму суперадминистратору", other_super), ("владельцу ресторана", owner), ("администратору", admin)):
            st, body = client.call("GET", url)
            check(st == 404 and "error" in body and "money" not in body, "%s финансы не открываются" % who)
            st, me = client.call("GET", "me")
            check(st == 200 and me["finance"] is False, "%s кнопка не показывается" % who)
        st, _ = stranger.call("GET", url)
        check(st in (401, 404), "чужому финансы не открываются")
        anon = Client(port)
        st, _ = anon.call("GET", url)
        check(st == 401, "без входа финансы закрыты")
        check(fake.calls == [], "чужие запросы не дошли до iiko")
        fake_user = {"email": "andrey@example.com", "is_super": 0}
        check(not finance.allowed(fake_user, {"FINANCE_OWNER_EMAIL": "andrey@example.com"}), "почта без роли суперадминистратора не подходит")
        check(not finance.allowed({"email": "", "is_super": 1}, {"FINANCE_OWNER_EMAIL": ""}), "пустая почта не открывает раздел")

        st, r = andrey.call("GET", url)
        check(st == 200 and r["period"]["days"] == 30, "владелец открыл финансы")
        if st != 200:
            return
        check(r["reconciled"], "начало + приход − расход = конец, а движения сходятся с остатками")
        check(r["money"] == {"total": 314500, "cash": 94500, "bank": 220000, "change": 155000},
              "деньги: всего, в кассах, на счетах и эквайринге; статьи и пустые счета не считаются")
        names = {a["name"]: a for a in r["accounts"]}
        check("Денежные средства, наличные" not in names and "Арендная плата" not in names and "Банк Тест" in names,
              "пустые счета скрыты, расходные счета в деньги не попадают, пробелы в названии убраны")
        check(names["Банк Тест"]["kind"] == "bank" and names["Касса резерва"]["kind"] == "cash"
              and names["Денежные средства, эквайринг"]["kind"] == "acquiring", "счета разделены на кассы, банк и эквайринг")
        f = {x["name"]: x for x in r["flows"]}
        check(r["internal"] == 290000 and f["Собственникам и капитал"]["net"] == -50000 and f["Выручка (за вычетом отмен чеков)"]["net"] == 415000
              and f["Подотчёт (выдано минус возвращено)"]["net"] == -10000, "движение денег: перемещения между счетами отдельно")
        check(r["revenue"] == 390000 and r["revenue_base"] == 400000, "выручка за вычетом скидок и средняя за прошлые периоды")
        b = {x["name"]: x for x in r["blocks"]}
        check(set(b) == {"Продукты и склад", "Помещение", "Статьи на людей и собственников", "Зарплата и персонал", "Оборудование и хозяйство", "Прочее"},
              "статьи разбиты по блокам, имена — из настройки")
        a = {x["name"]: x for bl in r["blocks"] for x in bl["articles"]}
        check(a["Расходы на бытовую химию"]["grew"] and a["Расходы на бытовую химию"]["delta"] == 150, "рост статьи к среднему за прошлые периоды")
        check(a["Новая статья"]["grew"] and a["Новая статья"]["delta"] is None and not a["Арендная плата"]["grew"], "новая статья заметна, ровная нет")
        check(a["Арендная плата"]["ops"][0]["who"] == "ООО Аренда" and a["Арендная плата"]["share"] == 15.4, "у статьи видны операции и доля выручки")
        check("Недостача инвентаризации" in a and r["expenses"] == 236500 and r["result"] == 153500, "расходы и результат")
        c = r["cancels"]
        check(c["count"] == 4 and c["sum"] == 11000 and c["unpaid_count"] == 2 and c["unpaid_cash"] == 7000
              and [x["num"] for x in c["unpaid_items"]] == [6, 3], "перебитый чек не считается утечкой; без новой оплаты — считается, и поздняя оплата другого гостя не спасает")
        check(c["changed_count"] == 1 and c["changed_sum"] == 1000, "чек, перебитый с изменённой суммой, виден отдельно")
        check(c["late_count"] == 1 and c["late_sum"] == 3000 and c["late_items"][0]["gap"] == 90 and c["late_items"][0]["time"] == "05.10 20:30",
              "отмена спустя час и позже: видно дату, время и сколько минут прошло")
        check(c["self_count"] == 3 and c["late_items"][0]["auth"] == "Тестовый Кассир", "кассир и подтвердивший разделены, видно, кто подтвердил сам себе")
        next_day = dict(fake.pay("2026-10-09", "10:18", 9, "CASH", 0, 700, fake.CANCEL % 9), **{"DateSecondary.DateTimeTyped": "2026-10-10T10:18:00"})
        moved = finance.cancels_of({"receipts": [fake.pay("2026-10-09", "21:00", 9, "CASH", 700, 0, ""), next_day]})
        check(moved["unpaid_items"][0]["time"] == "10.10 10:18" and moved["unpaid_items"][0]["gap"] == 798,
              "чек вчерашней смены, отменённый утром: видна настоящая дата отмены")
        check(c["cash_to_card"] == {"count": 1, "sum": 3000} and c["card_to_cash"] == {"count": 0, "sum": 0}, "смена наличных на карту")
        check(c["by_cashier"] == [{"name": "Тестовый Кассир", "count": 4, "sum": 11000, "unpaid": 7000, "late": 1, "self": 3}], "отмены по кассирам, имя без номера карты и без «авторизовал»")
        s = r["shifts"]
        check(s["closed"] == 2 and [x["sum"] for x in s["diffs"]] == [500] and s["writeoff"] == 40, "cashDiff не принят за недостачу, настоящее расхождение найдено")
        check([x["cash_share"] for x in s["registers"]] == [25, 75], "наличные и карты по кассам")
        check([x["num"] for x in s["stuck"]] == [13], "незакрытая старая смена заметна")
        adv = {x["name"]: x for x in r["advance"]}
        check(adv["Петров Пётр"]["sum"] == 10000 and adv["Петров Пётр"]["issued"] == 10000 and "Без имени" in adv, "подотчёт: кто сколько держит")
        sig = {x["title"]: x for x in r["signals"]}
        check(r["signals"][0]["level"] == "bad" and "Все смены сошлись до рубля" not in sig, "сначала важные сигналы")
        for title in ("Отмены чеков без новой оплаты", "Кассир сам подтверждает свои отмены", "Чеки отменяют спустя час и позже", "Наличные перебиты на карту", "Расхождения по кассовым сменам", "Смены не приняты", "Минус на счёте",
                      "Выписка банка давно не загружалась", "Подотчётные деньги без отчёта", "Статьи выросли", "Давно не было инвентаризации",
                      "Возможные двойные платежи", "Деньги ушли без получателя и комментария", "Ручные проводки"):
            check(title in sig, "сигнал: " + title)
        check(sig["Минус на счёте"]["sum"] == -500 and len(sig["Минус на счёте"]["rows"]) == 1, "минус только у счёта, где он и был")
        dup = sig["Возможные двойные платежи"]["rows"]
        check(len(dup) == 1 and dup[0][0] == FakeFinanceIiko.MARK and dup[0][2:4] == ["2026-10-10", "2026-10-12"],
              "двойной платёж: рядом по датам, разные документы; один документ и далёкая дата не считаются")
        check(sig["Деньги ушли без получателя и комментария"]["sum"] == 7000, "без получателя и комментария")
        check(sig["Ручные проводки"]["sum"] == 7800 and len(sig["Ручные проводки"]["rows"]) == 1, "ручные проводки: перемещения между счетами не считаются")
        tops = [p["sum"] for p in r["top_payments"]]
        check(90000 not in tops and 11111 not in tops and max(tops) == 30000, "в крупных платежах нет выемок и перемещений")
        check(r["owners"]["sum"] == 50000 and r["salary"] is None, "собственникам отдельно; за сентябрь оклады начислены")

        print("  Есть денег, мы должны, заработали")
        p = r["position"]
        owe = {x["name"]: x for x in p["we_owe"]}
        check(owe["Поставщикам и за услуги"]["sum"] == 40600 and owe["Поставщикам и за услуги"]["start"] == 7000
              and [i["name"] for i in owe["Поставщикам и за услуги"]["items"]] == ["ООО Долг", "ООО Смешанный"],
              "поставщикам: минус — мы должны; аванс и долг одного поставщика гасят друг друга; видно на начало и кому")
        check(owe["Сотрудникам: начислено, но не выдано"]["sum"] == 5000, "сотрудникам: минус по всем вместе, пока оклады не начислены")
        check(owe["Гостям: депозиты и предоплаты"]["sum"] == 2300 and owe["Кредиты"]["sum"] == 50000 and owe["Налоги и прочие обязательства"]["sum"] == 700,
              "гости, кредиты, налоги; выручка в пути (нераспределённая) не считается долгом")
        est = owe["Оклады, которые iiko ещё не начислила (примерно)"]
        check(est["estimate"] and abs(est["sum"] - 325657.89) < 0.01 and p["pending_salary"] == est["sum"],
              "оценка окладов: дни после последнего начисления × среднее начисление за день")
        us = {x["name"]: x for x in p["to_us"]}
        check(us["Авансы поставщикам"]["sum"] == 15000 and us["Авансы поставщикам"]["items"] == [{"name": "ООО Аванс", "sum": 15000}]
              and us["Под отчётом у сотрудников"]["sum"] == 10700 and p["to_us_total"] == 25700, "нам должны: авансы и подотчёт")
        check(p["money"] == 314500 and abs(p["we_owe_total"] - 424257.89) < 0.01 and abs(p["net"] + 84057.89) < 0.01,
              "есть денег, мы должны и что останется, если все рассчитаются")
        e = r["earned"]
        check(e["book"] == 153500 and e["salary"] == est["sum"] and abs(e["value"] + 172157.89) < 0.01 and not e["month_open"],
              "заработали: видно и по учёту iiko, и с оценкой окладов")
        m = {x["month"]: x for x in r["months"]}
        check(list(m) == ["2026-10", "2026-09", "2026-08", "2026-07"] and m["2026-10"]["open"] and not m["2026-09"]["open"], "заработали по месяцам: месяц периода и три прошлых")
        check(m["2026-09"] == {"month": "2026-09", "revenue": 400000, "expenses": 485000, "salary": 0, "earned": -85000, "open": False},
              "месяц с начисленным окладом считается без оценки")

        print("  Только чтение и один вход в iiko")
        check(fake.calls.count(("GET", "/auth")) == 1 and fake.calls.count(("GET", "/logout")) == 1 and fake.calls[-1] == ("GET", "/logout"),
              "один вход в iiko на отчёт и выход после него")
        check(all(finance.ALLOWED.get(p) == m for m, p in fake.calls), "в iiko ушли только разрешённые адреса и методы")
        for method, path in (("POST", "/v2/entities/products/update"), ("POST", "/v2/cashshifts/list"), ("GET", "/employees/save"),
                             ("POST", "/documents/import/incomingInvoice"), ("PUT", "/v2/reports/olap")):
            try:
                server.call(method, path, {"key": "x"})
                refused = False
            except finance.WriteRefused:
                refused = True
            check(refused, "запрос %s %s в iiko не отправляется" % (method, path))
        write_words = ("import", "update", "save", "create", "delete", "remove", "edit", "add", "set", "close", "change")
        check(not [p for p in finance.ALLOWED if any(w in p.lower() for w in write_words)], "в списке адресов iiko только чтение")

        print("  Цифры нигде не сохраняются")
        leaked = []
        for folder, _, files in os.walk(cabinet.DATA):
            for name in files:
                with open(os.path.join(folder, name), "rb") as fh:
                    if FakeFinanceIiko.MARK.encode() in fh.read():
                        leaked.append(name)
        check(leaked == [], "данные финансов не попали в папку кабинета")
        n = len(fake.calls)
        st, _ = andrey.call("GET", url)
        check(st == 200 and len(fake.calls) == n, "повторный просмотр берётся из памяти, в iiko не ходит")
        st, _ = andrey.call("GET", url + "&refresh=1")
        check(st == 200 and len(fake.calls) > n, "«Обновить данные» забирает из iiko заново")
        st, body = andrey.call("GET", url + "&refresh=1")
        check(st == 429 and "Повторите" in body.get("error", ""), "обновлять можно не чаще раза в минуту")
        cabinet.finance_refreshed[0] = 0
        st, _ = andrey.call("GET", "finance?from=yesterday&to=2026-10-30")
        check(st == 400, "неверная дата отклоняется")
        st, _ = andrey.call("GET", "finance?from=2025-01-01&to=2026-10-30")
        check(st == 400, "слишком длинный период отклоняется")

        print("  Особые случаи")
        d1, d2 = dt.date(2026, 10, 1), dt.date(2026, 10, 31)
        raw = server.session(lambda k: finance.fetch_raw(server, k, d1, d2))
        rep = finance.build(raw, d1, d2, dt.date(2026, 11, 5))
        check(rep["salary"] == {"month_end": "2026-10-31", "last": "2026-09-30", "estimate": 330000},
              "оклад за закончившийся месяц не начислен: видно и примерно на сколько занижены расходы")
        check("Оклады за прошлый месяц ещё не начислены" in {x["title"] for x in rep["signals"]}, "об этом есть сигнал")
        oct_full = {x["month"]: x for x in rep["months"]}["2026-10"]
        check(not oct_full["open"] and abs(oct_full["salary"] - 336513.16) < 0.01 and abs(oct_full["earned"] + 183013.16) < 0.01,
              "законченный месяц без начисления: оклад вычтен по оценке за все его дни")
        now = finance.build(raw, dt.date(2026, 10, 1), dt.date(2026, 10, 5), dt.date(2026, 10, 5))
        check(now["earned"]["month_open"] and abs(now["earned"]["salary"] - 54276.32) < 0.01, "идущий месяц: оклад только за прошедшие дни, и видно, что период ещё идёт")
        none = dict(raw, accruals=[])
        none_rep = finance.build(none, d1, d2, dt.date(2026, 11, 5))
        check(none_rep["earned"]["salary"] == 0 and none_rep["position"]["pending_salary"] == 0 and none_rep["salary"] is None,
              "нет месячных начислений — и оценки нет")
        short_hist = finance.months_of(raw, [], dt.date(2026, 10, 1), dt.date(2026, 10, 31))
        check(short_hist and all(x["month"] >= "2026-06" for x in short_hist), "месяцы только те, что целиком есть в истории")
        check(finance.build(raw, d1, d2, dt.date(2026, 10, 31))["salary"] is None, "в последний день месяца ещё рано ждать начисление")
        week = finance.build(raw, dt.date(2026, 10, 1), dt.date(2026, 10, 7), dt.date(2026, 11, 5))
        check(not week["compare"] and not [a for b in week["blocks"] for a in b["articles"] if a["grew"]],
              "в коротком периоде статьи не сравниваются: аренда и налоги то попадают, то нет")
        same = dict(raw)
        same["flows"] = raw["flows"] + [fake.flow("Касса резерва", "ACCOUNTS_PAYABLE", "CUSTOM", 0, 100)]
        check(not finance.build(same, d1, d2, dt.date(2026, 11, 5))["reconciled"], "если обороты не сходятся с остатками, об этом сказано")
        acq = dict(raw)
        acq["balance_end"] = [dict(x, sum=70000) if x["account"] == "a-acq" else x for x in raw["balance_end"]]
        check("Деньги с карт не дошли до счёта" in {x["title"] for x in finance.build(acq, d1, d2, dt.date(2026, 11, 5))["signals"]},
              "эквайринг: денег больше, чем за 3 дня продаж по картам")
        clean = {**raw, "shifts": [raw["shifts"][0]]}
        check("Все смены сошлись до рубля" in {x["title"] for x in finance.build(clean, d1, d2, dt.date(2026, 11, 5))["signals"]},
              "если смены сходятся до рубля, сказано, что пересчёт в iiko не виден")

        print("  Коротко: итоги, на что обратить внимание, советы")
        sm = r["summary"]
        k = sm["kpi"]
        check(k["revenue_delta"] == -2 and k["food"] == 25.6 and k["place"] == 15.4 and k["discounts"] == 2.5,
              "доли выручки: продукты, помещение, скидки; сравнение выручки с обычной")
        check(k["checks"] == 3 and k["avg_check"] == 3033.33, "чеки: отменённый без новой оплаты не считается, перебитый — новым номером")
        check(k["margin"] == -44.1 and sm["lines"][1]["level"] == "bad" and "-44,1%" in sm["lines"][1]["text"], "месяц в минусе виден первым делом")
        check(any("Зарплата и персонал — 83,6%" in a for a in sm["advice"]) and any("Период в минусе" in a for a in sm["advice"])
              and not any("Продукты съедают" in a for a in sm["advice"]), "советы только по тому, что вышло за ориентиры")
        check(sm["attention"][0]["title"] == "Отмены чеков без новой оплаты" and len(sm["attention"]) <= finance.ATTENTION_SHOWN
              and all(a["level"] != "info" for a in sm["attention"]), "на что обратить внимание: сначала важные сигналы")
        check(len(sm["days"]) == 30 and sm["days"][4] == {"date": "2026-10-05", "weekday": "понедельник", "revenue": 400000, "usual": 0,
              "delta": None, "checks": 1, "avg_check": 3000}, "по дням: выручка, обычная выручка в этот день недели, чеки")
        ten = finance.build(raw, dt.date(2026, 10, 1), dt.date(2026, 10, 10), dt.date(2026, 11, 5))["summary"]
        check(ten["kpi"]["margin"] is None and ten["kpi"]["staff"] is None and "не считаю" in ten["lines"][1]["text"],
              "за 10 дней заработок, зарплату и аренду не считаем: они приходят раз в месяц")
        long_rep = finance.build(raw, dt.date(2026, 8, 1), dt.date(2026, 10, 30), dt.date(2026, 11, 5))["summary"]
        check(long_rep["days"] == [], "длинный период без таблицы по дням")
        food = dict(raw, articles_daily=raw["articles_daily"] + [{"DateTime.DateTyped": "2026-10-09T00:00:00", "Account.Name": "Расход продуктов",
                    "Account.Type": "COST_OF_GOODS_SOLD", "Sum.Incoming": 60000, "Sum.Outgoing": 0}])
        check(any("Продукты съедают 41%" in a for a in finance.build(food, d1, d2, dt.date(2026, 11, 5))["summary"]["advice"]),
              "продукты выше 35% — совет разобраться с техкартами и ценами")

        print("  Кухня по цехам")
        n = len(fake.calls)
        st, kr = andrey.call("GET", "finance/kitchen?from=2026-10-01&to=2026-10-02")
        check(st == 200 and len(kr.get("places", [])) == 2, "владелец открыл кухню по цехам")
        if st == 200:
            hot, sweet = kr["places"]
            check(hot["name"] == "Горячий цех" and hot["revenue"] == 242000 and hot["food"] == 35.5 and hot["margin"] == 156000,
                  "цех: выручка, себестоимость в процентах и наценка в рублях")
            check(hot["per_hour"] == 9.1 and hot["peak"] == {"hour": 19, "avg": 20} and hot["idle"] == [] and hot["time"] == 15,
                  "загрузка: блюд в рабочий час, пик, время готовки (секунды переведены в минуты)")
            check(sweet["idle"] == [12, 13, 14, 15, 16, 17, 18, 20, 21, 22] and sweet["share"] == 3.8 and sweet["time"] == 6,
                  "простой по часам и доля выручки маленького цеха")
            check([d["name"] for d in hot["costly"]] == ["Тестовый стейк", "Тестовое рагу"] and not any(d["name"] == "Редкий десерт" for d in sweet["costly"]),
                  "дорогие по себестоимости — только из частых блюд")
            adv = " ".join(kr["advice"])
            check("«Кондитерский цех» даёт 3,8% выручки" in adv and "передать в «Горячий цех»" in adv, "маленький и медленный цех: совет подумать о слиянии")
            check("«Горячий цех»: продукты — 35,5%" in adv and "Тестовый стейк (50%)" in adv, "дорогой по продуктам цех: какие блюда проверить")
            check("почти стоит в 12–19 ч и 20–23 ч" in adv, "часы простоя одной строкой")
            check(all(finance.ALLOWED.get(p) == m for m, p in fake.calls[n:]) and fake.calls[n:].count(("GET", "/auth")) == 1,
                  "кухня: один вход и только чтение")
        st, _ = owner.call("GET", "finance/kitchen?from=2026-10-01&to=2026-10-02")
        check(st == 404, "кухня по цехам закрыта для всех, кроме владельца финансов")
        bare = finance.kitchen_of({"place_field": "CookingPlace", "has_cost": False, "timing": None, "time_field": None, "times": [],
                                   "hours": [], "dishes": [{"CookingPlace": None, "DishName": "Блюдо", "DishAmountInt": 1, "DishDiscountSumInt": 100}]},
                                  dt.date(2026, 10, 1), dt.date(2026, 10, 1))
        check(bare["places"][0]["name"] == "Без цеха" and bare["places"][0]["food"] is None and bare["advice"] == [],
              "нет себестоимости и цехов на сервере — отчёт без них, без ложных советов")

        print("  Время кухни из iiko")
        rid_k = owner.call("GET", "me")[1]["restaurants"][0]["id"]
        store.update_restaurant(rid_k, {"kitchen_norms": json.dumps({"hot": 25, "bar": 7})})
        n = len(fake.calls)
        st, kn = andrey.call("POST", "r/%d/kitchen_iiko" % rid_k, {})
        saved = json.loads(store.restaurant(rid_k)["kitchen_norms"])
        check(st == 200 and {x["key"]: x["min"] for x in kn["shops"]} == {"cold": 9, "hot": 22} and saved == {"hot": 22, "cold": 9, "bar": 7},
              "нормы цехов: среднее из iiko (секунды в минуты, по порциям), цех без данных или с малым числом порций — прежняя норма")
        check("Десерты" in kn["missing"] and "Бар" in kn["missing"], "цеха без данных названы")
        check(all(finance.ALLOWED.get(p) == m for m, p in fake.calls[n:]) and fake.calls[n:].count(("GET", "/auth")) == 1,
              "время кухни: один вход и только чтение")
        st, _ = owner.call("POST", "r/%d/kitchen_iiko" % rid_k, {})
        check(st == 404, "время кухни из iiko — только владельцу финансов")
        check(finance.cook_norms_of({"field": "Cooking.CookingDuration.Avg", "group": "DishGroup", "rows": [
            {"DishGroup": "Салаты", "DishName": "А", "DishAmountInt": 50, "Cooking.CookingDuration.Avg": "0:11:30"}]},
            cabinet.kitchen_shop) == {"cold": {"min": 12, "qty": 50}}, "время строкой «Ч:ММ:СС» тоже читается")
        check(finance.cook_norms_of({"field": "Cooking.CookingDuration.Avg", "group": "DishGroup", "rows": [
            {"DishGroup": "Горячие", "DishName": "Б", "DishAmountInt": 50, "Cooking.CookingDuration.Avg": 18}]},
            cabinet.kitchen_shop) == {"hot": {"min": 18, "qty": 50}}, "время в минутах остаётся минутами")
        import ast
        # автообновление проверяет кабинет в отдельной папке: server.py — та, что работает (WAITER_SERVER_DIR)
        srv_py = next((f for f in (os.path.join(os.environ.get("WAITER_SERVER_DIR") or "-", "server.py"),
                                   os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server", "server.py"))
                       if os.path.isfile(f)), None)
        tree = ast.parse(open(srv_py, encoding="utf-8").read()) if srv_py else ast.parse("")
        srv = next((ast.literal_eval(n_.value) for n_ in tree.body if isinstance(n_, ast.Assign)
                    and getattr(n_.targets[0], "id", "") == "KITCHEN_SHOPS"), None)
        check(srv is None or [(k, w) for k, w, _, _ in srv] == [(k, w) for k, w in cabinet.KITCHEN_WORDS]
              and {k: m for k, _, m, _ in srv} == {k: m for k, _, m in cabinet.KITCHEN_SHOPS},
              "цеха и слова кабинета совпадают с Катей (server.py)")

        print("  Явки и зарплата")
        n = len(fake.calls)
        st, sr = andrey.call("GET", "finance/staff?from=2026-10-01&to=2026-10-07")
        check(st == 200 and len(sr.get("days", [])) == 7, "владелец открыл явки и зарплату")
        if st == 200:
            sg = {x["title"]: x for x in sr["signals"]}
            ppl = {x["name"]: x for x in sr["people"]}
            check(ppl["Повар Один"]["days"] == 7 and ppl["Повар Один"]["hours"] == 84.3 and ppl["Повар Один"]["accrued"] == 59000
                  and ppl["Повар Один"]["paid"] == 50000 and ppl["Повар Один"]["per_day"] == 8428.57,
                  "по человеку: выходы, часы, начислено (минус штраф), выдано, за выход")
            check(sg["Зарплата есть, а явок нет"]["rows"] == [["Мёртвая Душа", "Повар", 30000, 30000]] and sr["signals"][0]["level"] == "bad",
                  "зарплата без единой явки — первый сигнал")
            check(sg["Явки внесены задним числом"]["rows"][0][1] == "Повар Три" and sg["Явки внесены задним числом"]["rows"][0][5] == "09.10 12:00",
                  "явка, внесённая через три дня, видна")
            check({r[1] for r in sg["Время явок ровное до секунды"]["rows"]} == {"Повар Два"} and len(sg["Время явок ровное до секунды"]["rows"]) == 5,
                  "ровные до секунды явки: только у того, у кого их много")
            check(sg["Явка есть, а заказов нет"]["rows"] == [["2026-10-04", "Официант Один", "Официант", 12]],
                  "официант: явка есть, а заказов за день нет (имя без номера карты)")
            check(sg["Поваров много, а блюд мало"]["rows"] == [["2026-10-06", "вторник", 2, 23.7, 100, "4,2"]] and sr["cook_usual"] == 10,
                  "повара: день, когда на час повара блюд заметно меньше обычного")
            check(sg["Опоздания от 15 минут"]["rows"][0][4] == 62 and sg["По графику должен быть, а явки нет"]["rows"] == [["2026-10-02", "Мёртвая Душа", "10:00"]]
                  and sg["Уход не отмечен"]["rows"][0][1] == "Повар Три", "опоздание и прогул против графика, незакрытая смена")
            check(sr["total"] == {"people": 4, "accrued": 149000, "paid": 80000, "hours": 203.7, "shifts": 18, "per_hour": 3436.43}, "итоги периода")
            check(all(finance.ALLOWED.get(p) == m for m, p in fake.calls[n:]) and fake.calls[n:].count(("GET", "/auth")) == 1,
                  "явки: один вход и только чтение")
        st, _ = owner.call("GET", "finance/staff?from=2026-10-01&to=2026-10-07")
        check(st == 404, "явки и зарплата закрыты для всех, кроме владельца финансов")

        print("  Блюда: что держать в меню")
        n = len(fake.calls)
        st, mr = andrey.call("GET", "finance/menu?from=2026-10-01&to=2026-10-28")
        check(st == 200 and len(mr.get("rows", [])) == 4, "владелец открыл блюда; бесплатные добавки в разбор не попали")
        if st == 200:
            kind = {x["name"]: x for x in mr["rows"]}
            check([kind[n]["kind"] for n in ("Тестовый борщ", "Тестовая солянка", "Тестовый крем-суп", "Тестовая уха")] == ["star", "horse", "puzzle", "dog"],
                  "четыре вывода: оставить, поднять цену, продвигать, убрать — против соседей по разделу")
            uha = kind["Тестовая уха"]
            check(uha["rare"] and uha["fell"] and uha["delta"] == -80 and uha["per_week"] == 1.5 and uha["food"] == 57.1 and uha["margin_one"] == 150,
                  "по блюду: порций в неделю, падение к прошлому периоду, себестоимость, заработок с порции")
            check(mr["gone"] == [["Снятый суп", 12]] and mr["never"] == ["Забытое блюдо"], "перестали продаваться и не продавались вообще (без удалённых и товаров)")
            adv = " ".join(mr["advice"])
            check("Первые кандидаты убрать: Тестовая уха" in adv and "«Тестовая солянка» — самое продаваемое" in adv
                  and "Продвигать в первую очередь: «Тестовый крем-суп»" in adv and "(30 → 6)" in adv, "советы: что убрать, где поднять цену, что продвигать, что упало")
            check(mr["kinds"]["dog"]["margin_share"] == 0.9 and mr["margin"] == 99900, "видно, какую долю заработка дают кандидаты убрать")
            check(all(finance.ALLOWED.get(p) == m for m, p in fake.calls[n:]) and fake.calls[n:].count(("GET", "/auth")) == 1, "блюда: один вход и только чтение")
        st, _ = owner.call("GET", "finance/menu?from=2026-10-01&to=2026-10-28")
        check(st == 404, "блюда закрыты для всех, кроме владельца финансов")
        plain = finance.menu_of({"group_field": "DishGroup", "has_cost": False, "products": None, "before": [],
                                 "now": [{"DishGroup": "Супы", "DishName": "Суп", "DishAmountInt": 5, "DishDiscountSumInt": 1000}]},
                                dt.date(2026, 10, 1), dt.date(2026, 10, 28))
        check(plain["never"] is None and plain["rows"][0]["food"] is None and any("не отдала себестоимость" in a for a in plain["advice"]),
              "нет себестоимости и номенклатуры — разбор по выручке, и об этом сказано")

        print("  Анализ: безубыточность, зал, потери, официанты, цены, прогноз")
        n = len(fake.calls)
        st, ar = andrey.call("GET", "finance/analysis?from=2026-10-01&to=2026-10-30")
        check(st == 200 and len(ar.get("main", [])) == 6, "владелец открыл анализ: шесть выводов в «Главном»")
        if st == 200:
            be = ar["breakeven"]
            check(be["variable"] == 100000 and abs(be["fixed"] - 462157.89) < 0.01 and abs(be["point"] - 621522.68) < 0.01 and be["day"] is None
                  and be["safety"] == -59.4 and "не дошёл до безубыточности" in ar["main"][0],
                  "безубыточность: постоянные расходы / доля, остающаяся после продуктов; не дошли — так и сказано")
            hl = ar["hall"]
            check(hl["turnover"] == 15.5 and hl["per_guest"] == 1000 and hl["quiet"] == [15] and hl["peak"]["hour"] == 19 and hl["guests_per_order"] == 2.6,
                  "зал: оборот стола, с гостя, пик и тихие часы")
            ls = ar["losses"]
            check(ls["total"] == 15040 and ls["no_discounts"] == 10040 and ls["before_kitchen"] == 1000
                  and [i["name"] for i in ls["items"]][:3] == ["Отмены чеков без новой оплаты", "Скидки гостям", "Блюда удалены после кухни (со списанием)"],
                  "потери одной суммой; удалённое до кухни отдельно")
            ws = {x["name"]: x for x in ar["waiters"]["rows"]}
            check(ws["Слабый Официант"]["gain"] == 20000.4 and ws["Сильный Официант"]["gain"] == 0 and ws["Сильный Официант"]["bar"] == 30
                  and ws["Сильный Официант"]["discount"] == 4.8 and ws["Сильный Официант"]["deleted"] == 3000,
                  "официанты: с гостя, доля бара, скидки, удаления и сколько мог бы добавить")
            pr = ar["prices"]
            check(pr["dishes"] == [{"name": "Тестовый борщ", "qty": 100, "price": 400, "cost_was": 120, "cost": 160, "food_was": 30, "food": 40, "lost": 4000}]
                  and pr["goods"][0]["name"] == "Тестовая свёкла" and pr["goods"][0]["delta"] == 20 and pr["goods"][0]["over"] == 1000 and pr["goods_total"] == 1,
                  "цены: блюдо подорожало в себестоимости при прежней цене; товар подорожал в закупке")
            fc = ar["forecast"]
            check(fc["money"] == 314500 and fc["out_total"] == 210000 and fc["owners"] == 50000 and fc["end"] == fc["money"] + fc["income"] - 210000
                  and abs(fc["after_debts"] - (fc["end"] - 424257.89)) < 0.01, "прогноз: деньги + выручка − обычные платежи; собственники отдельно")
            check(all(finance.ALLOWED.get(p) == m for m, p in fake.calls[n:]) and fake.calls[n:].count(("GET", "/auth")) == 1, "анализ: один вход и только чтение")
        st, _ = owner.call("GET", "finance/analysis?from=2026-10-01&to=2026-10-30")
        check(st == 404, "анализ закрыт для всех, кроме владельца финансов")
        st, short = andrey.call("GET", "finance/analysis?from=2026-10-01&to=2026-10-10")
        check(st == 200 and short["breakeven"]["point"] is None and short["forecast"]["short_period"], "короткий период: безубыточность не считаем, прогноз помечен грубым")

        def deny(req, timeout=None):
            if "/employees" in req.full_url:
                raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, io.BytesIO(b"no rights"))
            return fake(req, timeout)
        server.opener = deny
        try:
            server.session(lambda k: finance.fetch_staff(server, k, dt.date(2026, 10, 1), dt.date(2026, 10, 7)))
            said = ""
        except finance.FinanceError as e:
            said = str(e)
        server.opener = fake
        check("нет права смотреть" in said and "api_reports" in said, "нет прав на явки — понятно, какое право дать")

        cabinet.FINANCE = False
        st, body = andrey.call("GET", url)
        check(st == 503 and "не настроена" in body.get("error", ""), "нет ключей iiko — понятное сообщение")
    finally:
        os.environ.pop("FINANCE_OWNER_EMAIL", None)
        if was is not None:
            os.environ["FINANCE_OWNER_EMAIL"] = was
        cabinet.FINANCE = None
        cabinet.finance_refreshed[0] = 0


def check_iiko_order():
    print("iiko: заказ из приложения официанта (только разрешённые залы)")
    fake = FakeIiko()
    off = iiko.Client("login", "app", "secret", opener=fake)
    items = [{"product_id": FakeIiko.BORSCH, "amount": 2, "comment": "без сметаны"}]
    try:
        off.create_table_order(FakeIiko.ORG, "t30", items)
        refused = False
    except iiko.WriteRefused:
        refused = True
    check(refused and "/api/1/order/create" not in fake.paths, "без IIKO_ORDER_HALLS заказ в iiko не отправляется")
    check(iiko.from_env({"IIKO_API_LOGIN": "x"}).order_halls == frozenset(), "по умолчанию залов для заказов нет")
    on = iiko.from_env({"IIKO_API_LOGIN": "x", "IIKO_APP_ID": "a", "IIKO_CLIENT_SECRET": "s",
                        "IIKO_ORDER_HALLS": " веранда , "})
    on.opener = fake
    check(on.order_halls == frozenset({"веранда"}), "залы для заказов читаются из IIKO_ORDER_HALLS")
    for table in ("t5", "t-нет"):
        try:
            on.create_table_order(FakeIiko.ORG, table, items)
            refused = False
        except iiko.WriteRefused:
            refused = True
        check(refused and "/api/1/order/create" not in fake.paths, "стол %s не в разрешённом зале: заказ не отправлен" % table)
    try:
        on.post("/api/1/order/create", {})
        refused = False
    except iiko.WriteRefused:
        refused = True
    check(refused, "post() по-прежнему не отправляет создание заказа")
    res = on.create_table_order(FakeIiko.ORG, "t30", items + [{"product_id": "p-pelm", "amount": 1, "size_id": "sz"}], "тест")
    body = fake.bodies.get("/api/1/order/create")
    check(res["order_id"] == "ord-1" and res["hall"] == '"Веранда"' and res["table"] == "30", "заказ на стол зала «Веранда» создан")
    check(body == {"organizationId": FakeIiko.ORG, "terminalGroupId": "tg-1", "order": {
        "tableIds": ["t30"], "comment": "тест", "items": [
            {"type": "Product", "productId": FakeIiko.BORSCH, "amount": 2, "comment": "без сметаны"},
            {"type": "Product", "productId": "p-pelm", "amount": 1, "productSizeId": "sz"}]},
        "createOrderSettings": {"checkStopList": True}},
          "в iiko уходит только стол, блюда, количество и комментарии (без цен); касса проверяет стоп-лист")
    qr = {"menu_id": "55409", "price_category_id": "pc1"}
    on.create_table_order(FakeIiko.ORG, "t30", [dict(items[0], **qr), dict(product_id="p-pelm", amount=1, **qr)])
    o = fake.bodies["/api/1/order/create"]["order"]
    check(o.get("menuId") == "55409" and o.get("priceCategoryId") == "pc1", "блюда из меню «QR МЕНЮ»: id меню уходит в заказ")
    on.create_table_order(FakeIiko.ORG, "t30", [dict(items[0], **qr), dict(product_id="p-pelm", amount=1)])
    o = fake.bodies["/api/1/order/create"]["order"]
    check("menuId" not in o and "priceCategoryId" not in o, "блюда из разных меню: id меню не передаётся")
    check(on.command_status(FakeIiko.ORG, res["correlation_id"]) == ("Success", ""), "статус заказа читается")

    # блюда в открытый заказ официанта (стол открыт на кассе, заказ за официантом)
    check([(o["id"], o["waiter_id"]) for o in on.table_orders(FakeIiko.ORG, ["t30"])][:1] == [("o-30", "e-maria")],
          "у открытого заказа виден id официанта")
    res = on.add_to_table_order(FakeIiko.ORG, "t30", "o-30", items)
    check(res["number"] == 7 and res["correlation_id"] == "corr-2" and fake.bodies["/api/1/order/add_items"] == {
        "organizationId": FakeIiko.ORG, "orderId": "o-30",
        "items": [{"type": "Product", "productId": FakeIiko.BORSCH, "amount": 2, "comment": "без сметаны"}]},
          "блюда добавлены в открытый заказ (только заказ и блюда, без цен)")
    for table, order, why in (("t5", "o-5", "стол не в разрешённом зале"), ("t30", "o-bill", "по заказу пречек"),
                              ("t30", "o-нет", "заказа нет"), ("t30", "o-5", "заказ другого стола")):
        n = fake.paths.count("/api/1/order/add_items")
        try:
            on.add_to_table_order(FakeIiko.ORG, table, order, items)
            ok = False
        except iiko.IikoError:
            ok = True
        check(ok and fake.paths.count("/api/1/order/add_items") == n, "блюда не добавляются: " + why)
    try:
        on.post("/api/1/order/add_items", {})
        refused = False
    except iiko.WriteRefused:
        refused = True
    check(refused, "post() не отправляет добавление блюд")
    on.create_table_order(FakeIiko.ORG, "t30", [{"product_id": FakeIiko.BORSCH, "amount": 0.3}])
    check(fake.bodies["/api/1/order/create"]["order"]["items"][0]["amount"] == 0.3, "дробное количество (весовое блюдо)")
    check("/api/1/order/by_table" in iiko.READ_ONLY_PATHS and on.table_orders(FakeIiko.ORG, []) == [],
          "открытые заказы столов — только чтение")
    for bad in ([], [{"product_id": FakeIiko.BORSCH, "amount": 0}], [{"product_id": "", "amount": 1}],
                [{"product_id": FakeIiko.BORSCH, "amount": 500}]):
        n = fake.paths.count("/api/1/order/create")
        try:
            on.create_table_order(FakeIiko.ORG, "t30", bad)
            ok = False
        except iiko.IikoError:
            ok = True
        check(ok and fake.paths.count("/api/1/order/create") == n, "неверный заказ %s не отправлен" % bad)
    lines, missing = iiko.match_items([{"name": "Борщ с говядиной", "qty": 2, "notes": ["без сметаны"]},
                                       {"name": "Уха", "qty": 1}],
                                      [{"id": FakeIiko.BORSCH, "name": "Борщ  с Говядиной", "size_id": None}])
    check(lines == [{"product_id": FakeIiko.BORSCH, "size_id": None, "amount": 2, "comment": "без сметаны",
                     "menu_id": None, "price_category_id": None}]
          and missing == ["Уха"], "блюда Кати находятся в меню iiko по названию")


def check_iiko(andrey, owner, rid):
    print("iiko: только чтение")
    fake = FakeIiko()
    client = iiko.Client("login", "app", "secret", opener=fake)
    for path in ("/api/1/order/create", "/api/1/webhooks/update_settings", "/api/1/stop_lists/add"):
        try:
            client.post(path, {})
            refused = False
        except iiko.WriteRefused:
            refused = True
        check(refused, "запрос %s в iiko не отправляется" % path)
    check(fake.paths == [], "отказанные запросы до iiko не дошли")
    write_words = ("create", "add", "close", "update", "change", "cancel", "delete", "remove", "set", "init",
                   "send", "clock", "confirm", "print", "assign", "edit", "pay", "settings")
    bad = [p for p in iiko.READ_ONLY_PATHS if any(w in p.lower() for w in write_words)]
    check(not bad, "в списке адресов iiko только чтение (лишние: %s)" % bad)

    cabinet.IIKO = False        # ключей iiko нет
    st, res = owner.call("GET", "r/%d/iiko" % rid)
    check(st == 200 and not res["configured"], "без ключей iiko кабинет так и говорит")
    cabinet.IIKO = client
    st, res = owner.call("GET", "r/%d/iiko" % rid)
    check(st == 200 and res["configured"] and not res["can_link"] and not res["org_id"] and res["orgs"] == [],
          "владелец видит, что iiko не связана, но списка ресторанов iiko не видит")
    st, _ = owner.call("POST", "r/%d/iiko/link" % rid, {"org_id": fake.ORG})
    check(st == 403, "владелец не связывает ресторан с iiko (ключ общий на сервер)")
    st, res = andrey.call("GET", "r/%d/iiko" % rid)
    check(st == 200 and [o["name"] for o in res["orgs"]] == ["Династия"], "администратор сервиса видит рестораны iiko")
    st, _ = andrey.call("POST", "r/%d/iiko/link" % rid, {"org_id": "чужой"})
    check(st == 400, "нельзя связать с рестораном, которого ключ не видит")
    st, _ = owner.call("GET", "r/%d/iiko/tables" % rid)
    check(st == 400, "без связи столы iiko не читаются")
    st, _ = andrey.call("POST", "r/%d/iiko/link" % rid, {"org_id": fake.ORG})
    check(st == 200, "ресторан связан с iiko")

    st, res = owner.call("GET", "r/%d/iiko/tables" % rid)
    nums = {s["name"]: [(t["label"], t["in_cabinet"]) for t in s["tables"]] for s in res.get("sections", [])}
    check(st == 200 and nums == {"Основной зал": [("Основной зал 1", False), ("Основной зал 5", False), ("Основной зал 20", False)],
                                 '"Веранда"': [("Веранда 30", False), ("Веранда 5", False)]},
          "столы iiko называются «зал номер», кавычки из названия зала убраны, удалённые не показываются")
    check(len(res.get("only_cabinet", [])) == 13, "видно столы кабинета, которых нет в iiko")
    st, res = owner.call("POST", "r/%d/iiko/tables/import" % rid)
    check(st == 200 and res["added"] == 5 and res["linked"] == 0 and not res["skipped"],
          "столы с одинаковыми номерами в разных залах добавлены как разные столы")
    t20 = cabinet.store.one("SELECT * FROM tables WHERE restaurant_id = ? AND number = 'Основной зал 20'", rid)
    v5 = cabinet.store.one("SELECT * FROM tables WHERE restaurant_id = ? AND number = 'Веранда 5'", rid)
    check(t20 and t20["zone"] == "Основной зал" and t20["seats"] == 6 and t20["iiko_id"] == "t20"
          and v5 and v5["zone"] == "Веранда" and v5["iiko_id"] == "t5b", "у столов запомнены зал и стол iiko")
    st, res = owner.call("POST", "r/%d/iiko/tables/import" % rid)
    check(res["added"] == 0 and res["linked"] == 5, "повторный импорт столы не дублирует")
    fake.hall2 = "Летняя веранда"
    st, res = owner.call("POST", "r/%d/iiko/tables/import" % rid)
    v5b = cabinet.store.one("SELECT * FROM tables WHERE id = ?", v5["id"])
    check(res["added"] == 0 and v5b["number"] == "Летняя веранда 5", "зал переименовали в iiko — стол переименован, а не задвоен")
    st, ts = owner.call("GET", "r/%d/tables" % rid)
    names = [t["number"] for t in ts]
    check(names.index("Основной зал 5") < names.index("Основной зал 20"), "столы по порядку: 5 раньше 20")

    st, res = owner.call("GET", "r/%d/iiko/menu" % rid)
    check(st == 200 and res["iiko_count"] == 2 and res["katya_count"] == 15 and res["matched"] == 1,
          "меню iiko сравнивается с меню Кати (модификаторы и удалённые не считаются)")
    check(res.get("price_diff") == [{"name": "Борщ с говядиной", "iiko": 420, "katya": 390}], "видна разница в цене")
    check([d["name"] for d in res.get("only_iiko", [])] == ["Пельмени"] and len(res.get("only_katya", [])) == 14,
          "видно, чего нет у Кати и чего нет в iiko")
    check(res.get("stop") == [{"name": "Борщ  с говядиной", "balance": 0}] and res.get("stop_other") == 1,
          "виден стоп-лист iiko; позиции не из меню только считаются")
    fake.empty_nomenclature = True
    st, res = owner.call("GET", "r/%d/iiko/menu" % rid)
    check(st == 200 and res.get("source") == "внешнее меню «QR МЕНЮ»" and res["iiko_count"] == 1 and res["matched"] == 1
          and res["price_diff"] == [], "пустая номенклатура: меню берётся из внешнего меню, скрытое пропускается")
    check(res.get("stop") == [{"name": "Борщ с говядиной", "balance": 0}], "стоп-лист по внешнему меню")
    _src, ext = cabinet.IIKO.menu(fake.ORG)
    check(ext[0].get("menu_id") == "55409" and ext[0].get("price_category_id") == "pc1",
          "у блюд внешнего меню запомнены id меню и категория цен (для заказа)")

    print("iiko: официанты")
    store = cabinet.store
    st, res = owner.call("GET", "r/%d/iiko/waiters" % rid)
    ppl = {p["id"]: p for p in res.get("people", [])}
    check(st == 200 and sorted(ppl) == ["e-anna", "e-ivan", "e-maria"],
          "сотрудники ресторана из iiko: без уволенных, системных и чужих ресторанов")
    check(ppl["e-ivan"]["name"] == "Иван Иванов" and ppl["e-ivan"]["role"] == "Официант" and ppl["e-ivan"]["waiter"]
          and not ppl["e-anna"]["waiter"], "видны имя и должность, официанты отмечены")
    check(ppl["e-maria"]["in_cabinet"] and not ppl["e-ivan"]["in_cabinet"], "видно, кто уже есть в кабинете")
    before = len(store.waiters(rid))
    st, res = owner.call("POST", "r/%d/iiko/waiters/import" % rid, {"ids": ["e-maria", "e-ivan", "e-чужой"]})
    check(st == 200 and res["linked"] == 1 and [a["name"] for a in res["added"]] == ["Иван Иванов"]
          and len(res["added"][0]["code"]) == 9, "официант добавлен с кодом первого входа, Мария связана по имени")
    ws = {w["name"]: w for w in store.waiters(rid)}
    check(len(ws) == before + 1 and ws["Мария"]["iiko_id"] == "e-maria" and ws["Иван Иванов"]["iiko_id"] == "e-ivan"
          and not ws["Иван Иванов"]["has_pin"], "в кабинете запомнен сотрудник iiko; ПИН официант задаст сам")
    found = store.waiter_by_code(res["added"][0]["code"])
    check(found and found["name"] == "Иван Иванов", "новый официант входит по коду")
    fake.staff[0]["name"] = "Мария Петрова"
    fake.staff.pop(1)
    st, res = owner.call("GET", "r/%d/iiko/waiters" % rid)
    check(res.get("gone") == ["Иван Иванов"], "видно, кого в iiko больше нет среди работающих")
    st, res = owner.call("POST", "r/%d/iiko/waiters/import" % rid, {"ids": ["e-maria"]})
    ws = {w["name"]: w for w in store.waiters(rid)}
    check(st == 200 and not res["added"] and res["off"] == 1 and "Мария Петрова" in ws and "Мария" not in ws
          and not ws["Иван Иванов"]["active"], "повторный перенос: имя как в iiko, ушедший выключен, никто не удалён")
    st, _ = owner.call("POST", "r/%d/iiko/waiters/import" % rid, {"ids": "e-maria"})
    check(st == 400, "неверный запрос переноса отклоняется")

    check(fake.paths.count("/api/v2/access_token") == 1, "токен iiko берётся один раз и переиспользуется")
    check(all(p in iiko.READ_ONLY_PATHS for p in fake.paths), "в iiko ушли только запросы на чтение")
    fake.fail = 403
    client.token = ""
    st, res = owner.call("GET", "r/%d/iiko/tables" % rid)
    check(st == 502 and "License expired" in res.get("error", ""), "ошибка iiko показывается понятным текстом")
    cabinet.IIKO = None


if __name__ == "__main__":
    main()

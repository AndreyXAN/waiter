"""
Проверка кабинета ресторанов без интернета: поднимает кабинет на свободном порту с временной базой
и проходит основные сценарии через API (приглашения, вход, права, столы, официанты, меню).
Автообновление ставит новую версию кабинета, только если эта проверка прошла.

Запуск:  python3 check_cabinet.py
"""
import http.client
import json
import os
import shutil
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import cabinet          # noqa: E402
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

    print("Официанты")
    st, w = admin.call("POST", "r/%d/waiters" % rid, {"name": "Мария", "phone": "+7 900 000-00-00",
                                                      "table_ids": [t5["id"], 999999]})
    check(st == 200 and len(w["code"]) == 9, "официант добавлен, выдан код")
    found = store.waiter_by_code(w["code"].lower().replace("-", " "))
    check(found and found["restaurant_id"] == rid and found["name"] == "Мария", "по коду находится официант")
    check(len(w["pin"]) == 5 and w["pin"].isdigit(), "выдан PIN часов из 5 цифр")
    found = store.waiter_by_pin(rid, w["pin"])
    check(found and found["name"] == "Мария", "по PIN находится официант")
    check(store.waiter_by_pin(rid2, w["pin"]) is None, "PIN чужого ресторана не подходит")
    st, w2 = admin.call("POST", "r/%d/waiters" % rid, {"name": "Борис", "table_ids": []})
    check(w2["pin"] != w["pin"], "у официантов разные PIN")
    st, p2 = admin.call("POST", "r/%d/waiters/%d/pin" % (rid, w["id"]))
    check(st == 200 and store.waiter_by_pin(rid, w["pin"]) is None and store.waiter_by_pin(rid, p2["pin"]),
          "новый PIN отключает старый")
    st, _ = owner.call("POST", "r/%d/waiters/%d/pin" % (rid2, w["id"]))
    check(st in (403, 404), "PIN чужого официанта не выдаётся")
    st, ws = admin.call("GET", "r/%d/waiters" % rid)
    check([x["has_pin"] for x in ws] == [1, 1], "в списке видно, что PIN выдан")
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
    check(info["counts"] == {"tables": 13, "waiters": 1, "dishes": 15}, "обзор ресторана")
    real = os.path.join(menu_check.SERVER_DIR, "menu.xlsx")
    if os.path.exists(real):
        rep = menu_check.check_menu(real)
        check(rep["ok"] and rep["dishes"] > 50, "меню ресторана из репозитория проходит проверку")
    st, _ = owner.call("GET", "r/%d/menu/%d/file" % (rid2, res["id"]))
    check(st == 403, "чужое меню не скачать")

    print("Доступ")
    st, mem = owner.call("GET", "r/%d" % rid)
    owner_id = next(m["id"] for m in mem["members"] if m["role"] == "owner")
    st, _ = owner.call("DELETE", "r/%d/members/%d" % (rid, owner_id))
    check(st == 400, "единственного владельца не убрать")
    admin_id = next(m["id"] for m in mem["members"] if m["role"] == "admin")
    st, _ = owner.call("DELETE", "r/%d/members/%d" % (rid, admin_id))
    st, _ = admin.call("GET", "r/%d" % rid)
    check(st == 403, "убранный администратор теряет доступ")


if __name__ == "__main__":
    main()

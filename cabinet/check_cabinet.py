"""
Проверка кабинета ресторанов без интернета: поднимает кабинет на свободном порту с временной базой
и проходит основные сценарии через API (приглашения, вход, права, столы, официанты, меню).
Автообновление ставит новую версию кабинета, только если эта проверка прошла.

Запуск:  python3 check_cabinet.py
"""
import http.client
import json
import os
import re
import shutil
import sys
import tempfile
import threading
from urllib.parse import quote

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import cabinet          # noqa: E402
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
    check(info["counts"] == {"tables": 13, "waiters": 1, "lamps": 0, "dishes": 15}, "обзор ресторана")
    real = os.path.join(menu_check.SERVER_DIR, "menu.xlsx")
    if os.path.exists(real):
        rep = menu_check.check_menu(real)
        check(rep["ok"] and rep["dishes"] > 50, "меню ресторана из репозитория проходит проверку")
    st, _ = owner.call("GET", "r/%d/menu/%d/file" % (rid2, res["id"]))
    check(st == 403, "чужое меню не скачать")

    check_iiko(andrey, owner, rid)
    check_iiko_order()
    check_photos(owner, stranger, rid, rid2, port)

    print("Доступ")
    st, mem = owner.call("GET", "r/%d" % rid)
    owner_id = next(m["id"] for m in mem["members"] if m["role"] == "owner")
    st, _ = owner.call("DELETE", "r/%d/members/%d" % (rid, owner_id))
    check(st == 400, "единственного владельца не убрать")
    admin_id = next(m["id"] for m in mem["members"] if m["role"] == "admin")
    st, _ = owner.call("DELETE", "r/%d/members/%d" % (rid, admin_id))
    st, _ = admin.call("GET", "r/%d" % rid)
    check(st == 403, "убранный администратор теряет доступ")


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
        self.photo = None                # ссылка на фото борща в QR-меню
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
                     "itemSizes": [{"isDefault": True, "portionWeightGrams": 300.0, "buttonImageUrl": self.photo,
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


def get_raw(port, path, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    c.request("GET", path, headers=headers or {})
    r = c.getresponse()
    body = r.read()
    c.close()
    return r.status, dict((k.lower(), v) for k, v in r.getheaders()), body


def check_photos(owner, stranger, rid, rid2, port):
    print("Фото и видео блюд, QR-коды столов")
    import struct
    import zlib
    png = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    png += struct.pack(">I", zlib.crc32(b"IHDR" + png[-13:]))
    jpg = b"\xff\xd8\xff\xe0" + b"j" * 2000
    mp4 = b"\x00\x00\x00\x18ftypmp42" + bytes(range(256)) * 40
    st, res = owner.call("GET", "r/%d/photos" % rid)
    ds = {d["name"]: d for d in res.get("dishes", [])}
    check(st == 200 and len(ds) == 15 and ds["Борщ с говядиной"]["photo"] is None, "список блюд включённого меню без фото")
    st, _ = owner.call("POST", "r/%d/photos?dish=%s" % (rid, quote("Нет такого")), raw=png)
    check(st == 400, "фото к блюду не из меню не принимается")
    st, _ = owner.call("POST", "r/%d/photos?dish=%s" % (rid, quote("Борщ с говядиной")), raw=b"<html>not a photo")
    check(st == 400, "не фото и не видео не принимается")
    st, _ = stranger.call("POST", "r/%d/photos?dish=%s" % (rid, quote("Борщ с говядиной")), raw=png)
    check(st in (401, 403), "чужой не загружает фото")
    st, res = owner.call("POST", "r/%d/photos?dish=%s" % (rid, quote("борщ  С говядиной")), raw=png)
    check(st == 200 and res.get("kind") == "photo", "фото блюда загружено (название без учёта регистра)")
    st, res = owner.call("POST", "r/%d/photos?dish=%s" % (rid, quote("Борщ с говядиной")), raw=mp4)
    check(st == 200 and res.get("kind") == "video", "видео блюда загружено")
    st, res = owner.call("GET", "r/%d/photos" % rid)
    b = {d["name"]: d for d in res["dishes"]}["Борщ с говядиной"]
    check(b["photo"] and b["photo"]["source"] == "upload" and b["video"] and b["video"]["url"].endswith(".mp4"),
          "у блюда есть фото и видео")
    st, h, body = get_raw(port, b["photo"]["url"])
    check(st == 200 and body == png and h.get("content-type") == "image/png" and "immutable" in h.get("cache-control", ""),
          "фото открывается без входа (для страницы стола)")
    st, h, body = get_raw(port, b["video"]["url"], {"Range": "bytes=100-199"})
    check(st == 206 and body == mp4[100:200] and h.get("content-range") == "bytes 100-199/%d" % len(mp4)
          and h.get("accept-ranges") == "bytes", "видео отдаётся кусками (iPhone)")
    st, h, body = get_raw(port, b["video"]["url"], {"Range": "bytes=-10"})
    check(st == 206 and body == mp4[-10:], "последние байты видео")
    st, _, _ = get_raw(port, "/cabinet/media/%d/..%%2Fcabinet.db" % rid)
    st2, _, _ = get_raw(port, "/cabinet/media/%d/nosuchfile12.jpg" % rid)
    check(st == 404 and st2 == 404, "чужие файлы по адресу фото не открываются")
    old = b["photo"]["url"]
    st, _ = owner.call("POST", "r/%d/photos?dish=%s" % (rid, quote("Борщ с говядиной")), raw=jpg)
    st, _, _ = get_raw(port, old)
    check(st == 404, "новое фото заменяет старое, старый файл удалён")

    # фото из меню iiko скачиваются сами
    fake = FakeIiko()
    fake.empty_nomenclature = True
    cabinet.IIKO = iiko.Client("login", "app", "secret", opener=fake)
    fake.photo = "https://img.iiko.example/borsch.jpg"
    got = []

    def fetch(url, limit=None):
        got.append(url)
        if "broken" in url:
            raise OSError("нет связи")
        return jpg
    real_fetch = cabinet.fetch_url
    cabinet.fetch_url = fetch
    try:
        _src, ext = cabinet.IIKO.menu(fake.ORG)
        check(ext[0].get("image") == fake.photo, "у блюда из QR-меню iiko видна ссылка на фото")
        res = cabinet.sync_iiko_photos(rid)
        check(res and res["iiko_photos"] == 1 and res["matched"] == 1 and res["new"] == 0 and got == [],
              "своё фото главнее фото из iiko")
        st, res = owner.call("GET", "r/%d/photos" % rid)
        bp = {d["name"]: d for d in res["dishes"]}["Борщ с говядиной"]["photo"]
        owner.call("DELETE", "r/%d/photos/%d" % (rid, bp["id"]))
        res = cabinet.sync_iiko_photos(rid)
        st, res2 = owner.call("GET", "r/%d/photos" % rid)
        bp = {d["name"]: d for d in res2["dishes"]}["Борщ с говядиной"]["photo"]
        check(res["new"] == 1 and got == [fake.photo] and bp["source"] == "iiko" and bp["url"],
              "своё фото убрали — подставилось фото из iiko")
        st, res2 = owner.call("GET", "r/%d/photos" % rid)
        check(res2.get("iiko", {}).get("matched") == 1, "в кабинете видно, сколько фото совпало с iiko")
        res = cabinet.sync_iiko_photos(rid)
        check(res["new"] == 0 and len(got) == 1, "то же фото повторно не скачивается")
        owner.call("DELETE", "r/%d/photos/%d" % (rid, bp["id"]))
        res = cabinet.sync_iiko_photos(rid)
        st, res2 = owner.call("GET", "r/%d/photos" % rid)
        bp = {d["name"]: d for d in res2["dishes"]}["Борщ с говядиной"]["photo"]
        check(res["new"] == 0 and len(got) == 1 and bp["source"] == "removed" and not bp["url"],
              "убранное вручную фото из iiko не скачивается снова")
        fake.fail = 500
        cabinet.IIKO.token = ""
        res = cabinet.sync_iiko_photos(rid)
        check(res and res["error"], "iiko недоступна: ошибка запоминается, кабинет работает")
        check(all(p in iiko.READ_ONLY_PATHS for p in fake.paths), "за фото в iiko ходили только на чтение")
    finally:
        cabinet.fetch_url = real_fetch
        cabinet.IIKO = None

    # QR-коды столов
    st, page = owner.call("GET", "r/%d/qr" % rid)
    page = page.decode() if isinstance(page, bytes) else str(page)
    ts = cabinet.store.tables(rid)
    check(st == 200 and page.count("<svg") == len(ts), "лист QR-кодов: по коду на каждый стол")
    rows = cabinet.store.q("SELECT guest_code FROM tables WHERE restaurant_id = ?", rid)
    gc = [r["guest_code"] for r in rows]
    check(all(len(c) >= 8 for c in gc) and len(set(gc)) == len(gc), "у каждого стола свой случайный код")
    st, page2 = owner.call("GET", "r/%d/qr" % rid)
    page2 = page2.decode() if isinstance(page2, bytes) else str(page2)
    check(page2 == page, "код стола не меняется (напечатанный QR остаётся рабочим)")
    t0 = ts[0]
    st, one = owner.call("GET", "r/%d/qr?table=%d" % (rid, t0["id"]))
    one = one.decode() if isinstance(one, bytes) else str(one)
    check(st == 200 and one.count("<svg") == 1 and "Стол " + t0["number"] in one, "QR-код одного стола")
    st, _ = owner.call("GET", "r/%d/qr" % rid2)
    check(st == 403, "QR-коды чужого ресторана закрыты")
    check(all(t["has_qr"] for t in cabinet.store.tables(rid)), "у столов отмечено, что QR напечатан")
    check_qr_codes()


def check_qr_codes():
    """QR-код, который рисует кабинет, читается: сверяем с эталонным декодером, если он установлен."""
    url = "https://81-26-176-15.sslip.io/m/aB3_x-Yz"
    m = cabinet.qr_matrix(url)
    check(len(m) == 29 and all(len(r) == 29 for r in m), "QR-код адреса стола: версия 3 (29×29)")
    finder = [[r in (0, 6) or c in (0, 6) or (2 <= r <= 4 and 2 <= c <= 4) for c in range(7)] for r in range(7)]
    check([row[:7] for row in m[:7]] == finder and [row[-7:] for row in m[:7]] == finder, "угловые квадраты на месте")
    try:
        import cv2
        import numpy
    except ImportError:
        return
    det = cv2.QRCodeDetector()
    bad = []
    for text in (url, "https://example.ru/m/" + "x" * 60, "https://example.ru/" + "y" * 150):
        a = numpy.pad(numpy.where(numpy.array(cabinet.qr_matrix(text)), 0, 255).astype(numpy.uint8), 4, constant_values=255)
        got, _, _ = det.detectAndDecode(cv2.resize(a, None, fx=8, fy=8, interpolation=cv2.INTER_NEAREST))
        if got != text:
            bad.append(len(text))
    check(not bad, "QR-коды читаются сканером (длины с ошибкой: %s)" % bad)


if __name__ == "__main__":
    main()

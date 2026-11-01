"""
Связь с iiko (касса ресторана) через iikoCloud API — только чтение, кроме одного исключения.

Рестораны работают по-настоящему, поэтому в iiko мы ничего не меняем: ни меню, ни броней, ни стоп-листа,
ни настроек вебхуков. Все запросы iikoCloud API — POST, поэтому по методу запроса чтение от записи
не отличить; вместо этого здесь жёсткий список адресов, которые только читают (READ_ONLY_PATHS).
Любой другой адрес post() отказывается вызывать ещё до отправки. check_cabinet.py проверяет, что в списке
нет ничего похожего на запись. Добавлять в список адрес, который что-то меняет в iiko, нельзя
без отдельного решения Андрея.

Единственное исключение (решение Андрея 30.10.2026): официант в приложении подтверждает заказ гостя, и он
создаётся в iiko на столе (create_table_order). Только создание заказа, только на столах залов из списка
IIKO_ORDER_HALLS (например «Тест»; пусто — запись выключена совсем), зал проверяется по самой iiko
перед каждой отправкой. Закрывать, менять или удалять заказы модуль не умеет.

Второе исключение (решение Андрея 30.10.2026, чтобы на кассе был виден настоящий официант): официант сам
открывает стол на кассе или в iikoWaiter, а приложение и Катя добавляют блюда в этот открытый заказ
(add_to_table_order). Только в заказ со статусом «New» (без пречека), только того же официанта, только
в залах из IIKO_ORDER_HALLS. Удалять блюда, менять заказ, печатать пречек и закрывать модуль не умеет.

Ключи (секреты) — только на сервере, в репозиторий не попадают. Кабинет читает их из /etc/waiter/iiko.env
(root, 600; служба подключает его строкой EnvironmentFile, остальные секреты Кати кабинету не нужны):
    IIKO_API_LOGIN       API-логин ресторана (iikoWeb → «Настройки Cloud API»)
    IIKO_APP_ID          ID нашего приложения на портале разработчика iiko (api.iiko.help/portal)
    IIKO_CLIENT_SECRET   секрет приложения оттуда же
    IIKO_ORDER_HALLS     залы iiko через запятую, где официант может подтвердить заказ в iiko (не секрет;
                         живёт в /etc/waiter/env у Кати). Пусто или нет — заказы в iiko не создаются.
Новые ключи iiko (с июня 2026) берут токен через /api/v2/access_token с appId и clientSecret.
"""
import base64
import json
import os
import threading
import time
import urllib.error
import urllib.request

BASE = "https://api-ru.iiko.services"
TIMEOUT = 30

# Адреса, которые только читают. Ничего другого модуль не вызывает.
READ_ONLY_PATHS = frozenset({
    "/api/v2/access_token",                         # токен (новые ключи)
    "/api/1/access_token",                          # токен (старые ключи)
    "/api/1/organizations",                         # рестораны, которые видит ключ
    "/api/1/terminal_groups",                       # кассы
    "/api/1/reserve/available_restaurant_sections",  # залы и столы
    "/api/1/nomenclature",                          # меню (номенклатура)
    "/api/2/menu",                                  # список внешних меню (например, QR-меню)
    "/api/2/menu/by_id",                            # одно внешнее меню
    "/api/1/stop_lists",                            # стоп-лист
    "/api/1/commands/status",                       # дошёл ли созданный заказ до кассы (только читает)
    "/api/1/order/by_table",                        # открытые заказы столов (только читает)
    "/api/employees/v1/employee/list",              # сотрудники (официанты)
    "/api/employees/v1/positions/list",             # должности сотрудников
})
ORDER_CREATE = "/api/1/order/create"                # запись: новый заказ, см. create_table_order
ORDER_ADD = "/api/1/order/add_items"                # запись: блюда в открытый заказ, см. add_to_table_order


class IikoError(Exception):
    """Ошибка связи с iiko; текст можно показать в кабинете."""


class WriteRefused(IikoError):
    """Попытка вызвать адрес не из списка чтения."""


def from_env(env=None):
    """Клиент по ключам из окружения или None, если ключей нет."""
    env = os.environ if env is None else env
    login = (env.get("IIKO_API_LOGIN") or "").strip()
    if not login:
        return None
    return Client(login, (env.get("IIKO_APP_ID") or "").strip(), (env.get("IIKO_CLIENT_SECRET") or "").strip(),
                  base=(env.get("IIKO_BASE") or "").strip() or BASE,      # другой адрес — только для проверок
                  order_halls=(env.get("IIKO_ORDER_HALLS") or "").split(","))


def norm(name):
    """Название (блюда, зала) для сравнения: без регистра, «ё», кавычек и лишних пробелов."""
    s = (name or "").lower().replace("ё", "е")
    s = "".join(ch if ch.isalnum() else " " for ch in s)
    return " ".join(s.split())


def _jwt_exp(token):
    """Срок действия токена (поле exp внутри JWT) или None."""
    try:
        part = token.split(".")[1]
        part += "=" * (-len(part) % 4)
        return int(json.loads(base64.urlsafe_b64decode(part))["exp"])
    except Exception:
        return None


class Client:
    def __init__(self, api_login, app_id="", client_secret="", base=BASE, opener=None, order_halls=()):
        self.api_login = api_login
        self.order_halls = frozenset(norm(h) for h in order_halls if norm(h))   # пусто — запись выключена
        self.app_id = app_id
        self.client_secret = client_secret
        self.base = base.rstrip("/")
        self.opener = opener or urllib.request.urlopen     # проверка подставляет свой
        self.lock = threading.Lock()
        self.token = ""
        self.token_until = 0

    # ---------------------------------------------------------------- запросы

    def post(self, path, body, auth=True):
        if path not in READ_ONLY_PATHS:
            raise WriteRefused("Адрес iiko %s не входит в список «только чтение»: такой запрос не отправляется." % path)
        return self._send(path, body, auth)

    def _send(self, path, body, auth=True):
        headers = {"Content-Type": "application/json"}
        if auth:
            headers["Authorization"] = "Bearer " + self._token()
        req = urllib.request.Request(self.base + path, json.dumps(body).encode(), headers, method="POST")
        try:
            with self.opener(req, timeout=TIMEOUT) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                info = json.loads(e.read() or b"{}")
            except ValueError:
                info = {}
            desc = info.get("errorDescription") or info.get("error") or ""
            raise IikoError("iiko ответила ошибкой %d%s" % (e.code, ": " + desc if desc else "")) from None
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise IikoError("Нет связи с iiko: %s" % getattr(e, "reason", e)) from None
        except ValueError:
            raise IikoError("iiko прислала непонятный ответ.") from None

    def _token(self):
        with self.lock:
            if self.token and time.time() < self.token_until:
                return self.token
            if self.app_id and self.client_secret:
                res = self.post("/api/v2/access_token", {"apiLogin": self.api_login, "appId": self.app_id,
                                                         "clientSecret": self.client_secret}, auth=False)
            else:
                res = self.post("/api/1/access_token", {"apiLogin": self.api_login}, auth=False)
            token = res.get("token") or ""
            if not token:
                raise IikoError("iiko не выдала токен.")
            exp = _jwt_exp(token)
            self.token = token
            self.token_until = (exp - 120) if exp else time.time() + 50 * 60
            return token

    # ---------------------------------------------------------------- данные

    def organizations(self):
        """[{"id", "name"}] — рестораны, которые видит ключ."""
        res = self.post("/api/1/organizations", {"returnAdditionalInfo": False, "includeDisabled": False})
        return [{"id": o["id"], "name": o.get("name") or ""} for o in res.get("organizations", [])]

    def terminal_groups(self, org_id):
        """[{"id", "name"}] — кассы ресторана."""
        res = self.post("/api/1/terminal_groups", {"organizationIds": [org_id]})
        return [{"id": t["id"], "name": t.get("name") or ""}
                for g in res.get("terminalGroups", []) for t in g.get("items", [])]

    def sections(self, org_id):
        """Залы и столы: [{"id", "name", "tables": [{"id", "number", "name", "seats"}]}]."""
        tids = [t["id"] for t in self.terminal_groups(org_id)]
        if not tids:
            return []
        res = self.post("/api/1/reserve/available_restaurant_sections", {"terminalGroupIds": tids, "returnSchema": False})
        out = []
        for s in res.get("restaurantSections", []):
            tables = [{"id": t["id"], "number": str(t.get("number", "")).strip(), "name": (t.get("name") or "").strip(),
                       "seats": int(t.get("seatingCapacity") or 0)}
                      for t in s.get("tables", []) if not t.get("isDeleted")]
            out.append({"id": s["id"], "name": (s.get("name") or "").strip(), "tables": tables,
                        "terminal_group_id": s.get("terminalGroupId") or (tids[0] if len(tids) == 1 else "")})
        return out

    def menu(self, org_id):
        """Меню ресторана: (откуда, [{"id", "name", "group", "price", ...}]). Сначала номенклатура; если она пуста
        (блюда не выгружены в облако), то внешние меню из iikoWeb (у «Династии» — «QR МЕНЮ»)."""
        dishes = self.dishes(org_id)
        if dishes:
            return "номенклатура iiko", dishes
        names, out, seen = [], [], set()
        lst = self.post("/api/2/menu", {})
        pcs = [p["id"] for p in lst.get("priceCategories", []) if p.get("id")]
        for em in lst.get("externalMenus", []):
            body = {"externalMenuId": em["id"], "organizationIds": [org_id]}
            if pcs:
                body["priceCategoryId"] = pcs[0]
            names.append(em.get("name") or em["id"])
            for d in self.external_items(self.post("/api/2/menu/by_id", body), org_id):
                if d["id"] not in seen:
                    seen.add(d["id"])
                    # из какого меню и по какой цене: это же уходит в заказ, чтобы касса взяла цену этого меню
                    d["menu_id"], d["price_category_id"] = str(em["id"]), body.get("priceCategoryId")
                    out.append(d)
        return ("внешнее меню " + ", ".join("«%s»" % n for n in names)) if names else "", out

    @staticmethod
    def external_items(menu, org_id):
        """Блюда внешнего меню: [{"id", "name", "group", "price", "weight", "description"}] (скрытые пропускаем)."""
        out = []
        for cat in menu.get("itemCategories", []):
            if cat.get("isHidden"):
                continue
            for it in cat.get("items", []):
                if it.get("isHidden"):
                    continue
                sizes = [z for z in it.get("itemSizes") or [] if not z.get("isHidden")]
                size = next((z for z in sizes if z.get("isDefault")), sizes[0] if sizes else {})
                prices = size.get("prices") or []
                price = next((p.get("price") for p in prices if p.get("organizationId") == org_id),
                             prices[0].get("price") if prices else None)
                out.append({"id": it.get("itemId") or "", "name": (it.get("name") or "").strip(),
                            "group": (cat.get("name") or "").strip(), "price": price, "size_id": size.get("sizeId"),
                            "weight": size.get("portionWeightGrams"), "description": (it.get("description") or "").strip(),
                            "image": image_url(size, it)})
        return out

    def dishes(self, org_id):
        """Блюда и товары номенклатуры: [{"id", "name", "group", "price"}] (без модификаторов и удалённых)."""
        res = self.post("/api/1/nomenclature", {"organizationId": org_id})
        groups = {g["id"]: (g.get("name") or "") for g in res.get("groups", [])}
        out = []
        for p in res.get("products", []):
            if p.get("isDeleted") or p.get("type") not in ("Dish", "Good"):
                continue
            price = None
            for sp in p.get("sizePrices") or []:
                pr = (sp or {}).get("price") or {}
                if pr.get("currentPrice") is not None and pr.get("isIncludedInMenu", True):
                    price = pr["currentPrice"]
                    break
            out.append({"id": p["id"], "name": (p.get("name") or "").strip(),
                        "group": groups.get(p.get("parentGroup"), ""), "price": price, "image": image_url(p)})
        return out

    def stop_list(self, org_id):
        """{id блюда: остаток} — что сейчас в стоп-листе (остаток 0 — закончилось совсем)."""
        res = self.post("/api/1/stop_lists", {"organizationIds": [org_id]})
        out = {}
        for org in res.get("terminalGroupStopLists", []):
            for tg in org.get("items", []):
                for it in tg.get("items", []):
                    pid = it.get("productId")
                    if pid:
                        out[pid] = min(out.get(pid, it.get("balance") or 0), it.get("balance") or 0)
        return out

    def employees(self, org_id):
        """Работающие сотрудники ресторана: [{"id", "name", "first_name", "code", "role_id", "role"}]. Только чтение.
        ПИН-кодов iiko не отдаёт: официант задаёт свой ПИН в приложении при первом входе."""
        roles = {}
        try:
            res = self.post("/api/employees/v1/positions/list", {"limit": 1000, "offset": 0})
            roles = {p["id"]: (p.get("name") or "").strip() for p in res.get("items") or [] if p.get("id")}
        except IikoError:
            pass        # без названий должностей список всё равно нужен
        fields = ["id", "name", "firstName", "lastName", "code", "mainRoleId", "isFired", "isSystem",
                  "mainOrganizationId", "organizationIds"]
        out, offset = [], 0
        while True:
            res = self.post("/api/employees/v1/employee/list", {"fields": fields, "limit": 500, "offset": offset,
                                                                "filters": [{"field": "isFired", "value": "false"}]})
            items = res.get("items") or []
            for e in items:
                orgs = set(e.get("organizationIds") or []) | {e.get("mainOrganizationId")}
                orgs.discard(None)
                orgs.discard("")
                # сотрудник другого ресторана сети не нужен; без ресторана вовсе — оставляем
                if not e.get("id") or e.get("isFired") or e.get("isSystem") or (orgs and org_id not in orgs):
                    continue
                name = (e.get("name") or " ".join(x for x in (e.get("firstName"), e.get("lastName")) if x) or "").strip()
                out.append({"id": e["id"], "name": name or "Без имени", "code": (e.get("code") or "").strip(),
                            "first_name": (e.get("firstName") or "").strip(),
                            "role_id": e.get("mainRoleId") or "", "role": roles.get(e.get("mainRoleId"), "")})
            offset += len(items)
            if not items or offset >= (res.get("totalCount") or 0) or offset >= 5000:
                break
        return sorted(out, key=lambda e: e["name"].lower())

    # ---------------------------------------------------------------- заказ (единственная запись)

    def order_table(self, org_id, table_id):
        """Стол iiko, на который можно создать заказ: {"table", "hall", "terminal_group_id"}.
        WriteRefused, если запись выключена или стол не в зале из IIKO_ORDER_HALLS."""
        if not self.order_halls:
            raise WriteRefused("Заказы в iiko выключены: на сервере не задан IIKO_ORDER_HALLS.")
        for s in self.sections(org_id):
            for t in s["tables"]:
                if t["id"] == table_id:
                    if norm(s["name"]) not in self.order_halls:
                        raise WriteRefused("Зал iiko «%s» не в списке разрешённых для заказов." % s["name"])
                    if not s["terminal_group_id"]:
                        raise IikoError("iiko не сказала, к какой кассе относится зал «%s»." % s["name"])
                    return {"table": t, "hall": s["name"], "terminal_group_id": s["terminal_group_id"]}
        raise WriteRefused("Стола нет в залах iiko (удалён или от другого ресторана).")

    def create_table_order(self, org_id, table_id, items, comment=""):
        """Создать заказ на столе iiko. items: [{"product_id", "amount", "size_id", "comment", "menu_id",
        "price_category_id"}]; если все блюда из одного внешнего меню, его id уходит в заказ (цены этого меню).
        Возвращает {"order_id", "correlation_id", "hall", "table"}. Зал проверяется по iiko перед отправкой."""
        target = self.order_table(org_id, table_id)
        lines = order_lines(items)
        order = {"tableIds": [table_id], "items": lines}
        menus = {(it.get("menu_id") or "", it.get("price_category_id") or "") for it in items}
        if len(menus) == 1:
            menu_id, pc_id = menus.pop()
            if menu_id:
                order["menuId"] = menu_id
            if pc_id:
                order["priceCategoryId"] = pc_id
        if comment:
            order["comment"] = str(comment)[:500]
        # checkStopList: касса сама откажет, если блюдо закончилось, пока официант собирал заказ
        res = self._send(ORDER_CREATE, {"organizationId": org_id, "terminalGroupId": target["terminal_group_id"],
                                        "order": order, "createOrderSettings": {"checkStopList": True}})
        info = res.get("orderInfo") or {}
        return {"order_id": info.get("id") or "", "correlation_id": res.get("correlationId") or "",
                "hall": target["hall"], "table": target["table"]["number"]}

    def add_to_table_order(self, org_id, table_id, order_id, items):
        """Добавить блюда в открытый заказ стола (его открыл официант на кассе или в iikoWaiter, заказ за ним).
        items — как у create_table_order. Возвращает {"order_id", "correlation_id", "hall", "table", "number"}.
        Зал, стол и статус заказа проверяются по iiko перед отправкой."""
        target = self.order_table(org_id, table_id)
        lines = order_lines(items)
        order = next((o for o in self.table_orders(org_id, [table_id]) if o["id"] == order_id), None)
        if not order or order["table_id"] != table_id:
            raise IikoError("Этого заказа на столе уже нет (закрыт или перенесён). Обновите заказы.")
        if order["status"] != "New":
            raise WriteRefused("По заказу напечатан пречек: блюда добавляют на кассе.")
        res = self._send(ORDER_ADD, {"organizationId": org_id, "orderId": order_id, "items": lines})
        return {"order_id": order_id, "correlation_id": res.get("correlationId") or "", "hall": target["hall"],
                "table": target["table"]["number"], "number": order["number"]}

    def table_orders(self, org_id, table_ids):
        """Открытые заказы столов: [{"id", "table_id", "status", "sum", "guests", "created", "waiter", "waiter_id",
        "number", "items": [{"name", "amount", "status", "comment", "product_id", "printed"}]}]. Только чтение.
        printed — когда блюдо ушло на кухню (время кассы, «yyyy-MM-dd HH:mm:ss.fff»)."""
        if not table_ids:
            return []
        res = self.post("/api/1/order/by_table", {"organizationIds": [org_id], "tableIds": list(table_ids)[:200],
                                                  "statuses": ["New", "Bill"]})
        out = []
        for o in res.get("orders") or []:
            od = o.get("order") or {}
            if not od or od.get("status") not in ("New", "Bill"):
                continue
            items = []
            for it in od.get("items") or []:
                if it.get("deleted") or it.get("status") == "Deleted":
                    continue
                prod = it.get("product") or {}
                items.append({"name": (prod.get("name") or it.get("name") or "").strip(), "amount": it.get("amount") or 0,
                              "status": it.get("status") or "", "comment": (it.get("comment") or "").strip(),
                              "product_id": prod.get("id") or "", "printed": it.get("whenPrinted") or ""})
            out.append({"id": o.get("id") or "", "table_id": (od.get("tableIds") or [""])[0], "status": od.get("status"),
                        "sum": od.get("sum") or 0, "guests": (od.get("guestsInfo") or {}).get("count") or 0,
                        "created": od.get("whenCreated") or "", "number": od.get("number"),
                        "waiter": ((od.get("waiter") or {}).get("name") or "").strip(),
                        "waiter_id": (od.get("waiter") or {}).get("id") or "", "items": items})
        return out

    def command_status(self, org_id, correlation_id):
        """Что с отправленным заказом: ("InProgress" | "Success" | "Error", текст ошибки)."""
        res = self.post("/api/1/commands/status", {"organizationId": org_id, "correlationId": correlation_id})
        exc = res.get("exception") or {}
        return res.get("state") or "", (exc.get("message") or exc.get("description") or "") if isinstance(exc, dict) else str(exc)


def image_url(*objs):
    """Ссылка на фото блюда из ответа iiko, "" — фото нет. Во внешнем меню (QR-меню) фото лежит
    в buttonImageUrl размера или самого блюда, в номенклатуре — в imageLinks."""
    for o in objs:
        if not isinstance(o, dict):
            continue
        for k in ("buttonImageUrl", "buttonImageCroppedUrl", "imageUrl", "imageLinks", "imageUrls", "images"):
            v = o.get(k)
            for u in (v if isinstance(v, list) else [v]):
                if isinstance(u, dict):
                    u = u.get("url") or u.get("src") or next((x for x in u.values() if isinstance(x, str)), "")
                if isinstance(u, str) and u.strip().lower().startswith(("https://", "http://")) and len(u) < 2000:
                    return u.strip()
    return ""


def order_lines(items):
    """Позиции [{"product_id", "amount", "size_id", "comment"}] -> позиции заказа iiko (без цен)."""
    lines = []
    for it in items:
        amount = round(float(it.get("amount") or 0), 3)        # дробное — весовые блюда, 0.3 кг
        amount = int(amount) if amount == int(amount) else amount
        if not it.get("product_id") or not 0 < amount <= 50:
            raise IikoError("Неверная позиция заказа.")
        line = {"type": "Product", "productId": it["product_id"], "amount": amount}
        if it.get("size_id"):
            line["productSizeId"] = it["size_id"]
        if it.get("comment"):
            line["comment"] = str(it["comment"])[:255]
        lines.append(line)
    if not lines:
        raise IikoError("В заказе нет блюд.")
    return lines


def match_items(items, dishes):
    """Позиции заказа Кати ([{"name", "qty", "notes"}]) -> позиции iiko по названию блюда.
    Возвращает (позиции для create_table_order, [названия, которых нет в меню iiko])."""
    by_name = {}
    for d in dishes:
        by_name.setdefault(norm(d["name"]), d)
    out, missing = [], []
    for it in items:
        d = by_name.get(norm(it.get("name")))
        if not d or not d.get("id"):
            missing.append(it.get("name") or "?")
            continue
        out.append({"product_id": d["id"], "size_id": d.get("size_id"), "amount": it.get("qty") or 1,
                    "menu_id": d.get("menu_id"), "price_category_id": d.get("price_category_id"),
                    "comment": "; ".join(it.get("notes") or [])})
    return out, missing

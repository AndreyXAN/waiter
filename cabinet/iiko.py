"""
Связь с iiko (касса ресторана) через iikoCloud API — ТОЛЬКО ЧТЕНИЕ.

Рестораны работают по-настоящему, поэтому в iiko мы ничего не пишем и ничего не меняем: ни заказов, ни броней,
ни стоп-листа, ни настроек вебхуков. Все запросы iikoCloud API — POST, поэтому по методу запроса чтение от записи
не отличить; вместо этого здесь жёсткий список адресов, которые только читают (READ_ONLY_PATHS).
Любой другой адрес post() отказывается вызывать ещё до отправки. check_cabinet.py проверяет, что в списке
нет ничего похожего на запись. Добавлять в список адрес, который что-то меняет в iiko, нельзя
без отдельного решения Андрея.

Ключи (секреты) — только на сервере, в репозиторий не попадают. Кабинет читает их из /etc/waiter/iiko.env
(root, 600; служба подключает его строкой EnvironmentFile, остальные секреты Кати кабинету не нужны):
    IIKO_API_LOGIN       API-логин ресторана (iikoWeb → «Настройки Cloud API»)
    IIKO_APP_ID          ID нашего приложения на портале разработчика iiko (api.iiko.help/portal)
    IIKO_CLIENT_SECRET   секрет приложения оттуда же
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
})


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
    return Client(login, (env.get("IIKO_APP_ID") or "").strip(), (env.get("IIKO_CLIENT_SECRET") or "").strip())


def _jwt_exp(token):
    """Срок действия токена (поле exp внутри JWT) или None."""
    try:
        part = token.split(".")[1]
        part += "=" * (-len(part) % 4)
        return int(json.loads(base64.urlsafe_b64decode(part))["exp"])
    except Exception:
        return None


class Client:
    def __init__(self, api_login, app_id="", client_secret="", base=BASE, opener=None):
        self.api_login = api_login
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
            out.append({"id": s["id"], "name": (s.get("name") or "").strip(), "tables": tables})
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
                            "group": (cat.get("name") or "").strip(), "price": price,
                            "weight": size.get("portionWeightGrams"), "description": (it.get("description") or "").strip()})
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
                        "group": groups.get(p.get("parentGroup"), ""), "price": price})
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

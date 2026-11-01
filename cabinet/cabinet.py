"""
Кабинет ресторанов для ИИ-официанта: сайт, где у каждого ресторана свой личный кабинет.

В кабинете: настройки ресторана, столы (и ключи плат на столах), официанты (и их личные коды входа),
загрузка меню с проверкой, приглашения администраторов. Рестораны создаёт суперадминистратор (Андрей),
владелец приходит по ссылке-приглашению. Открытой регистрации нет.

Это отдельная служба (waiter-cabinet) рядом с сервером Кати: правки кабинета не перезапускают Катю.
Работает за тем же Caddy по адресу https://сервер/cabinet/ .

Запуск:
    python3 cabinet.py                         сервер кабинета (по умолчанию 127.0.0.1:8770)
    python3 cabinet.py invite-super ПОЧТА      ссылка-приглашение суперадминистратора (печатается в окне)

Настройки через переменные окружения:
    CABINET_HOST, CABINET_PORT  адрес и порт, по умолчанию 127.0.0.1 и 8770
    CABINET_DATA                папка базы и меню, по умолчанию ./cabinet_data
    PUBLIC_URL                  внешний адрес (https://...), для ссылок-приглашений
    WAITER_SERVER_DIR           папка сервера Кати (menu_logic.py), по умолчанию ../server
"""
import json
import os
import re
import secrets
import sys
import threading
import time
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import menu_check
from store import Store, check_password, norm_email

try:
    import iiko
except ImportError:     # старый скрипт автообновления ставит только прежний список файлов кабинета, без iiko.py
    iiko = None

HERE = os.path.dirname(os.path.abspath(__file__))
HOST = os.environ.get("CABINET_HOST", "127.0.0.1")
PORT = int(os.environ.get("CABINET_PORT", "8770"))
DATA = os.environ.get("CABINET_DATA", os.path.join(HERE, "cabinet_data"))
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")
PREFIX = "/cabinet"
COOKIE = "cab_session"
MAX_JSON = 64 * 1024
MAX_MENU = 10 * 1024 * 1024
TABLE_NAME_MAX = 40          # «номер» стола: «12» или, для столов из iiko, «Винный зал 15»
VOICES = ["alena", "marina", "dasha", "lera", "julia", "jane", "omazh", "filipp", "ermil", "zahar"]
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
LOGIN_FAILS = {}            # ip или почта -> [время неудачных попыток]
LOGIN_LIMIT = (10, 900)     # не больше 10 неудачных попыток за 15 минут

store = None
IIKO = None             # клиент iiko (только чтение); создаётся по ключам из окружения, проверка подставляет свой


def log(*args):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *args, flush=True)


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def need(cond, message, status=HTTPStatus.BAD_REQUEST):
    if not cond:
        raise ApiError(status, message)


def text_field(body, name, maxlen=200, required=False):
    v = body.get(name, "")
    v = "" if v is None else str(v).strip()
    need(len(v) <= maxlen, "Поле «%s» слишком длинное." % name)
    if required:
        need(v, "Заполните поле «%s»." % name)
    return v


def int_field(body, name, lo=0, hi=10000):
    try:
        v = int(body.get(name) or 0)
    except (TypeError, ValueError):
        raise ApiError(HTTPStatus.BAD_REQUEST, "Поле «%s» должно быть числом." % name)
    need(lo <= v <= hi, "Поле «%s»: число от %d до %d." % (name, lo, hi))
    return v


def rate_limited(keys):
    t = time.time()
    for k in keys:
        LOGIN_FAILS[k] = [x for x in LOGIN_FAILS.get(k, []) if t - x < LOGIN_LIMIT[1]]
        if len(LOGIN_FAILS[k]) >= LOGIN_LIMIT[0]:
            return True
    return False


def note_fail(keys):
    for k in keys:
        LOGIN_FAILS.setdefault(k, []).append(time.time())


def restaurant_dir(rid):
    d = os.path.join(DATA, "restaurants", str(int(rid)))
    os.makedirs(d, exist_ok=True)
    return d


def iiko_client():
    global IIKO
    if IIKO is None:
        IIKO = (iiko and iiko.from_env()) or False
    return IIKO or None


def iiko_hall(name):
    """Название зала из iiko без кавычек: «"Италия"» → «Италия»."""
    return " ".join((name or "").replace('"', " ").replace("«", " ").replace("»", " ").split())


def iiko_table_label(hall, number):
    """Стол в кабинете называется так же, как в iiko: зал и номер в зале («Италия 5»). Номера в iiko свои
    в каждом зале, поэтому без зала стол не однозначен."""
    hall = iiko_hall(hall)
    return ("%s %s" % (hall, number)).strip()[:TABLE_NAME_MAX]


def norm_name(name):
    """Название блюда для сравнения меню iiko и Кати: без регистра, «ё», кавычек и лишних пробелов."""
    s = (name or "").lower().replace("ё", "е")
    s = "".join(ch if ch.isalnum() else " " for ch in s)
    return " ".join(s.split())


def public_restaurant(r, role):
    # пароль Wi-Fi наружу не отдаём: только есть он или нет (сам пароль уходит светильнику при привязке)
    return {k: r[k] for k in ("id", "name", "address", "hours", "assistant", "greeting", "voice")} | \
        {"role": role, "wifi_ssid": r.get("wifi_ssid") or "", "wifi_pass_set": bool(r.get("wifi_pass"))}


# Кабинет как приложение на телефоне (PWA): значок на экране, без рамки браузера. Значки — те же, что
# у приложения официанта (их раздаёт сервер Кати по адресу /icon-192.png). Всё здесь: автообновление
# ставит только известные ему файлы кабинета.
MANIFEST = json.dumps({
    "name": "Кабинет ресторана", "short_name": "Кабинет", "id": PREFIX + "/", "start_url": PREFIX + "/",
    "scope": PREFIX + "/", "display": "standalone", "background_color": "#f6f5f1", "theme_color": "#f6f5f1",
    "icons": [{"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
              {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"}],
}, ensure_ascii=False)
SERVICE_WORKER = """"use strict";
// Служба кабинета: без неё телефон не предлагает «Установить приложение». Ничего не кэширует:
// кабинет всегда показывает свежие данные с сервера.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));
self.addEventListener("fetch", () => {});
"""

# ---------------------------------------------------------------- фото и видео блюд (страница стола по QR)
# Файлы лежат в папке ресторана media/ под случайными именами и отдаются всем по /cabinet/media/РЕСТОРАН/ФАЙЛ:
# их показывает страница стола, которую гость открывает по QR-коду на светильнике (её отдаёт сервер Кати).
# Фото из меню iiko (у «Династии» — «QR МЕНЮ») кабинет скачивает сам: раз в IIKO_PHOTOS_S и сразу после
# включения меню или связи с iiko. Загруженное вручную главнее: его iiko не заменяет.
MEDIA_MAX = 25 * 1024 * 1024         # видео 5–10 секунд
PHOTO_MAX = 8 * 1024 * 1024
MEDIA_FILE_RE = re.compile(r"^[A-Za-z0-9_-]{8,40}\.(jpg|png|webp|mp4|webm|mov)$")
MEDIA_TYPES = {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp", "mp4": "video/mp4",
               "webm": "video/webm", "mov": "video/quicktime"}
IIKO_PHOTOS_S = int(os.environ.get("IIKO_PHOTOS_S", str(6 * 3600)))
PHOTO_SYNC = {}                       # ресторан -> итог последней загрузки фото из iiko
_photo_wake = threading.Event()
_dish_cache = {}                      # файл меню -> (время изменения, блюда)


def media_key(name):
    """Ключ блюда для фото: то же, что norm_name (так же считает server.py, media_key)."""
    return norm_name(name)


def media_kind(data):
    """(вид, расширение) по первым байтам файла; None — не фото и не видео."""
    if data[:3] == b"\xff\xd8\xff":
        return "photo", "jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "photo", "png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "photo", "webp"
    if data[4:8] == b"ftyp":
        return "video", "mov" if data[8:12] == b"qt  " else "mp4"
    if data[:4] == b"\x1a\x45\xdf\xa3":
        return "video", "webm"
    return None


def media_dir(rid):
    d = os.path.join(restaurant_dir(rid), "media")
    os.makedirs(d, exist_ok=True)
    return d


def save_media_file(rid, data, ext):
    name = "%s.%s" % (secrets.token_urlsafe(12), ext)
    tmp = os.path.join(media_dir(rid), name + ".tmp")
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, os.path.join(media_dir(rid), name))
    return name


def drop_media_file(rid, name):
    if name and MEDIA_FILE_RE.match(name):
        try:
            os.remove(os.path.join(media_dir(rid), name))
        except OSError:
            pass


def active_dishes(rid):
    """Блюда включённого меню ресторана (список Dish), [] — меню не включено."""
    active = [m for m in store.menus(rid) if m["active"]]
    if not active:
        return []
    path = os.path.join(restaurant_dir(rid), store.menu(rid, active[0]["id"])["file"])
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return []
    c = _dish_cache.get(path)
    if not c or c[0] != mtime:
        c = _dish_cache[path] = (mtime, menu_check.load_menu(path))
    return c[1]


def fetch_url(url, limit=PHOTO_MAX):
    """Скачать картинку по ссылке из iiko (проверка подменяет эту функцию)."""
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "waiter-cabinet"})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise ValueError("файл больше %d МБ" % (limit // 1024 // 1024))
    return data


def sync_iiko_photos(rid):
    """Фото блюд из меню iiko → к блюдам Кати с тем же названием. Ничего в iiko не меняет (только чтение)."""
    client = iiko_client()
    r = store.restaurant(rid)
    if not client or not r or not r["iiko_org_id"]:
        return None
    dishes = active_dishes(rid)
    res = {"at": int(time.time()), "iiko_items": 0, "iiko_photos": 0, "matched": 0, "new": 0, "failed": 0,
           "katya": len(dishes), "error": ""}
    try:
        _src, items = client.menu(r["iiko_org_id"])
    except Exception as e:      # iiko недоступна: попробуем в следующий раз
        res["error"] = str(e)[:300]
        PHOTO_SYNC[rid] = res
        return res
    res["iiko_items"] = len(items)
    photos = {}
    for it in items:
        if it.get("image"):
            photos.setdefault(media_key(it["name"]), it["image"])
    res["iiko_photos"] = len(photos)
    have = {(m["dish_key"], m["kind"]): m for m in store.media(rid)}
    todo = []
    for d in dishes:
        key = media_key(d.name)
        url = photos.get(key)
        if not url:
            continue
        res["matched"] += 1
        old = have.get((key, "photo"))
        if old and (old["source"] != "iiko" or old["source_url"] == url):
            continue            # своё фото, убранное вручную или уже скачанное
        todo.append((key, d.name, url))
    from concurrent.futures import ThreadPoolExecutor

    def one(job):
        key, name, url = job
        try:
            data = fetch_url(url)
            kind = media_kind(data)
            if not kind or kind[0] != "photo":
                raise ValueError("это не картинка")
            file = save_media_file(rid, data, kind[1])
            drop_media_file(rid, store.set_media(rid, key, name, "photo", file, "iiko", url))
            return True
        except Exception as e:
            log("Фото из iiko не скачалось:", name, url[:120], e)
            return False

    with ThreadPoolExecutor(6) as pool:
        for ok in pool.map(one, todo):
            res["new" if ok else "failed"] += 1
    PHOTO_SYNC[rid] = res
    if todo or not PHOTO_SYNC.get(("logged", rid)):
        PHOTO_SYNC[("logged", rid)] = True
        log("Фото из iiko: ресторан", rid, "в iiko с фото", res["iiko_photos"], "совпало с меню Кати", res["matched"],
            "из", res["katya"], "скачано новых", res["new"], "ошибок", res["failed"])
    return res


def photo_sync_loop():
    time.sleep(20)
    while True:
        try:
            for r in store.q("SELECT id FROM restaurants WHERE iiko_org_id != ''"):
                try:
                    sync_iiko_photos(r["id"])
                except Exception as e:      # одна ошибка не должна останавливать загрузку навсегда
                    log("Фото из iiko: ошибка, ресторан", r["id"], repr(e))
        except Exception as e:
            log("Фото из iiko: ошибка", repr(e))
        _photo_wake.wait(IIKO_PHOTOS_S)
        _photo_wake.clear()


# ---------------------------------------------------------------- QR-код (без внешних библиотек)
# Байтовый режим, коррекция ошибок M (код читается, даже если часть наклейки затёрта), версии 1–10.
QR_M = {1: (10, [(1, 16)]), 2: (16, [(1, 28)]), 3: (26, [(1, 44)]), 4: (18, [(2, 32)]), 5: (24, [(2, 43)]),
        6: (16, [(4, 27)]), 7: (18, [(4, 31)]), 8: (22, [(2, 38), (2, 39)]), 9: (22, [(3, 36), (2, 37)]),
        10: (26, [(4, 43), (1, 44)])}
QR_ALIGN = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34], 7: [6, 22, 38], 8: [6, 24, 42],
            9: [6, 26, 46], 10: [6, 28, 50]}


def _gf_tables():
    exp, log_ = [0] * 512, [0] * 256
    x = 1
    for i in range(255):
        exp[i] = x
        log_[x] = i
        x <<= 1
        if x & 0x100:
            x ^= 0x11D
    for i in range(255, 512):
        exp[i] = exp[i - 255]
    return exp, log_


_QEXP, _QLOG = _gf_tables()


def _rs_ec(data, n):
    gen = [1]
    for i in range(n):
        nxt = [0] * (len(gen) + 1)
        for j, g in enumerate(gen):
            nxt[j] ^= g
            if g:
                nxt[j + 1] ^= _QEXP[_QLOG[g] + i]
        gen = nxt
    rem = list(data) + [0] * n
    for i in range(len(data)):
        c = rem[i]
        if c:
            for j in range(1, len(gen)):
                if gen[j]:
                    rem[i + j] ^= _QEXP[_QLOG[gen[j]] + _QLOG[c]]
    return rem[len(data):]


def _bch(value, poly, bits):
    v = value << bits
    top = poly.bit_length() - 1
    while v.bit_length() > top:
        v ^= poly << (v.bit_length() - poly.bit_length())
    return (value << bits) | v


def qr_matrix(text):
    """Матрица QR-кода (список строк из True/False) для текста (адреса)."""
    data = text.encode("utf-8")
    for ver in range(1, 11):
        ec_n, groups = QR_M[ver]
        cap = sum(c * k for c, k in groups)
        if 4 + (8 if ver < 10 else 16) + 8 * len(data) <= cap * 8:
            break
    else:
        raise ValueError("слишком длинный текст для QR-кода")
    bits = [0, 1, 0, 0]
    nb = 8 if ver < 10 else 16
    bits += [(len(data) >> i) & 1 for i in range(nb - 1, -1, -1)]
    for b in data:
        bits += [(b >> i) & 1 for i in range(7, -1, -1)]
    bits += [0] * min(4, cap * 8 - len(bits))
    bits += [0] * (-len(bits) % 8)
    cw = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    pad = [0xEC, 0x11]
    while len(cw) < cap:
        cw.append(pad[(len(cw) - len(bits) // 8) % 2])
    blocks, pos = [], 0
    for count, k in groups:
        for _ in range(count):
            blocks.append(cw[pos:pos + k])
            pos += k
    ecs = [_rs_ec(b, ec_n) for b in blocks]
    final = []
    for i in range(max(len(b) for b in blocks)):
        final += [b[i] for b in blocks if i < len(b)]
    for i in range(ec_n):
        final += [e[i] for e in ecs]
    size = 17 + 4 * ver
    m = [[None] * size for _ in range(size)]

    def put(r, c, v):
        if 0 <= r < size and 0 <= c < size:
            m[r][c] = v

    for r0, c0 in ((0, 0), (0, size - 7), (size - 7, 0)):
        for r in range(-1, 8):
            for c in range(-1, 8):
                inside = 0 <= r <= 6 and 0 <= c <= 6
                put(r0 + r, c0 + c, inside and (r in (0, 6) or c in (0, 6) or (2 <= r <= 4 and 2 <= c <= 4)))
    for i in range(8, size - 8):
        m[6][i] = m[i][6] = i % 2 == 0
    al = QR_ALIGN[ver]
    for r in al:
        for c in al:
            if (r, c) in ((al[0], al[0]), (al[0], al[-1]), (al[-1], al[0])):
                continue                            # там угловые квадраты
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    m[r + dr][c + dc] = max(abs(dr), abs(dc)) != 1
    m[size - 8][8] = True                           # тёмный модуль
    for i in range(9):                              # место под формат
        if m[8][i] is None:
            m[8][i] = False
        if m[i][8] is None:
            m[i][8] = False
    for i in range(8):
        m[8][size - 1 - i] = False
        m[size - 1 - i][8] = False
    if ver >= 7:
        vb = _bch(ver, 0x1F25, 12)
        for i in range(18):
            b = bool((vb >> i) & 1)
            m[size - 11 + i % 3][i // 3] = b
            m[i // 3][size - 11 + i % 3] = b
    fixed = [[v is not None for v in row] for row in m]
    allbits = []
    for b in final:
        allbits += [(b >> i) & 1 for i in range(7, -1, -1)]
    idx, up, c = 0, True, size - 1
    while c > 0:
        if c == 6:
            c -= 1
        rows = range(size - 1, -1, -1) if up else range(size)
        for r in rows:
            for cc in (c, c - 1):
                if not fixed[r][cc]:
                    m[r][cc] = bool(allbits[idx]) if idx < len(allbits) else False
                    idx += 1
        up = not up
        c -= 2
    masks = [lambda r, c: (r + c) % 2 == 0, lambda r, c: r % 2 == 0, lambda r, c: c % 3 == 0,
             lambda r, c: (r + c) % 3 == 0, lambda r, c: (r // 2 + c // 3) % 2 == 0,
             lambda r, c: (r * c) % 2 + (r * c) % 3 == 0, lambda r, c: ((r * c) % 2 + (r * c) % 3) % 2 == 0,
             lambda r, c: ((r + c) % 2 + (r * c) % 3) % 2 == 0]
    best = None
    for k, fn in enumerate(masks):
        t = [[(not fixed[r][c] and fn(r, c)) != m[r][c] for c in range(size)] for r in range(size)]
        fb = _bch((0 << 3) | k, 0x537, 10) ^ 0x5412     # уровень M = 00
        for i in range(15):
            b = bool((fb >> i) & 1)
            if i < 6:
                t[i][8] = b
            elif i < 8:
                t[i + 1][8] = b
            else:
                t[size - 15 + i][8] = b
            if i < 8:
                t[8][size - 1 - i] = b
            elif i < 9:
                t[8][7] = b
            else:
                t[8][14 - i] = b
        t[size - 8][8] = True
        score = _qr_penalty(t)
        if best is None or score < best[0]:
            best = (score, t)
    return best[1]


def _qr_penalty(t):
    n = len(t)
    s = 0
    for lines in (t, [list(col) for col in zip(*t)]):
        for row in lines:
            run, prev = 0, None
            for v in row:
                if v == prev:
                    run += 1
                else:
                    if run >= 5:
                        s += run - 2
                    run, prev = 1, v
            if run >= 5:
                s += run - 2
            for i in range(n - 6):
                if row[i:i + 7] == [True, False, True, True, True, False, True]:
                    if row[max(0, i - 4):i] == [False] * len(row[max(0, i - 4):i]) and i >= 4 or \
                            row[i + 7:i + 11] == [False] * 4:
                        s += 40
    for r in range(n - 1):
        for c in range(n - 1):
            if t[r][c] == t[r][c + 1] == t[r + 1][c] == t[r + 1][c + 1]:
                s += 3
    dark = sum(v for row in t for v in row)
    s += abs(dark * 20 // (n * n) - 10) * 10
    return s


def qr_svg(text, px=4, border=4):
    """QR-код картинкой SVG (чёрное на белом, с полем вокруг)."""
    m = qr_matrix(text)
    n = len(m) + 2 * border
    path = "".join("M%d %dh1v1h-1z" % (c + border, r + border) for r, row in enumerate(m) for c, v in enumerate(row) if v)
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" width="%d" height="%d" shape-rendering="crispEdges">'
            '<rect width="100%%" height="100%%" fill="#fff"/><path d="%s" fill="#000"/></svg>' % (n, n, n * px, n * px, path))


LAMP_SETUP_URL = "http://192.168.4.1/pair"     # страница светильника в его собственной сети Katya-XXXX
LAMP_RE = re.compile(r"^\d{4}$")


class Handler(BaseHTTPRequestHandler):
    server_version = "cabinet"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):     # обычный журнал http.server слишком подробный
        pass

    # ---------------------------------------------------------------- ответы

    def send(self, status, body, ctype="application/json; charset=utf-8", headers=()):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")     # в адресе бывает приглашение
        for h, v in headers:
            self.send_header(h, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def client_ip(self):
        fwd = self.headers.get("X-Forwarded-For", "")
        return fwd.split(",")[-1].strip() if fwd else self.client_address[0]

    def https(self):
        return self.headers.get("X-Forwarded-Proto", "") == "https"

    def base_url(self):
        if PUBLIC_URL:
            return PUBLIC_URL
        return ("https://" if self.https() else "http://") + self.headers.get("Host", "%s:%d" % (HOST, PORT))

    def session_cookie(self, token, max_age):
        c = "%s=%s; Path=%s; HttpOnly; SameSite=Strict; Max-Age=%d" % (COOKIE, token, PREFIX, max_age)
        return c + "; Secure" if self.https() else c

    def session_token(self):
        c = SimpleCookie()
        try:
            c.load(self.headers.get("Cookie", ""))
        except Exception:
            return ""
        return c[COOKIE].value if COOKIE in c else ""

    # ---------------------------------------------------------------- приём запросов

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    def do_PUT(self):
        self.dispatch("PUT")

    def do_DELETE(self):
        self.dispatch("DELETE")

    def read_body(self, limit):
        need(len(self.raw) <= limit, "Файл слишком большой (больше %d МБ)." % (limit // 1024 // 1024 or 1),
             HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        return self.raw

    def json_body(self):
        raw = self.read_body(MAX_JSON)
        if not raw:
            return {}
        try:
            body = json.loads(raw)
        except ValueError:
            raise ApiError(HTTPStatus.BAD_REQUEST, "Неверный запрос.")
        need(isinstance(body, dict), "Неверный запрос.")
        return body

    def dispatch(self, method):
        url = urlparse(self.path)
        path = url.path
        self.raw = b""
        try:
            # тело читаем сразу целиком: иначе при ответе с ошибкой его остаток примется за следующий запрос
            n = int(self.headers.get("Content-Length") or 0)
            big = MEDIA_MAX if method == "POST" and path.endswith("/photos") else MAX_MENU   # видео блюда
            if n > big:
                self.close_connection = True
                raise ApiError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                               "Файл слишком большой (больше %d МБ)." % (big // 1024 // 1024))
            self.raw = self.rfile.read(n) if n > 0 else b""
            if method == "GET" and path in (PREFIX, PREFIX + "/", PREFIX + "/index.html"):
                if path == PREFIX:
                    return self.send(HTTPStatus.MOVED_PERMANENTLY, "", "text/plain", [("Location", PREFIX + "/")])
                with open(os.path.join(HERE, "cabinet.html"), "rb") as f:
                    return self.send(HTTPStatus.OK, f.read(), "text/html; charset=utf-8")
            if method == "GET" and path == PREFIX + "/health":
                return self.send(HTTPStatus.OK, {"ok": True})
            if method == "GET" and path == PREFIX + "/manifest.webmanifest":
                return self.send(HTTPStatus.OK, MANIFEST, "application/manifest+json")
            if method == "GET" and path == PREFIX + "/sw.js":
                return self.send(HTTPStatus.OK, SERVICE_WORKER, "application/javascript; charset=utf-8")
            if method == "GET" and path.startswith(PREFIX + "/media/"):
                return self.serve_media(path[len(PREFIX + "/media/"):])
            if not path.startswith(PREFIX + "/api/"):
                return self.send(HTTPStatus.NOT_FOUND, {"error": "Нет такой страницы."})
            if method != "GET":
                # защита от подделки запросов с чужих сайтов: такой заголовок чужая страница без нашего
                # разрешения (CORS) поставить не может, а мы его никому не разрешаем
                need(self.headers.get("X-Cabinet") == "1", "Запрос отклонён.", HTTPStatus.FORBIDDEN)
            parts = [p for p in path[len(PREFIX + "/api/"):].split("/") if p]
            self.query = parse_qs(url.query)
            return self.api(method, parts)
        except ApiError as e:
            return self.send(e.status, {"error": e.message})
        except Exception as e:     # ошибка в программе: в журнал подробно, пользователю коротко
            log("ОШИБКА", method, path, repr(e))
            import traceback
            traceback.print_exc()
            return self.send(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Ошибка на сервере. Попробуйте ещё раз."})

    def serve_media(self, rest):
        """Фото и видео блюд для страницы стола: открыты всем (имена файлов случайные), видео — кусками (Range),
        иначе iPhone его не показывает."""
        parts = rest.split("/")
        if len(parts) != 2 or not parts[0].isdigit() or not MEDIA_FILE_RE.match(parts[1]):
            return self.send(HTTPStatus.NOT_FOUND, {"error": "Нет такого файла."})
        path = os.path.join(DATA, "restaurants", str(int(parts[0])), "media", parts[1])
        try:
            f = open(path, "rb")
        except OSError:
            return self.send(HTTPStatus.NOT_FOUND, {"error": "Нет такого файла."})
        with f:
            size = os.fstat(f.fileno()).st_size
            start, end, status = 0, size - 1, HTTPStatus.OK
            m = re.match(r"^bytes=(\d*)-(\d*)$", self.headers.get("Range", "").strip())
            if m and (m.group(1) or m.group(2)):
                if m.group(1):
                    start = int(m.group(1))
                    end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
                else:
                    start = max(0, size - int(m.group(2)))
                if start > end:
                    return self.send(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE, b"", "text/plain",
                                     [("Content-Range", "bytes */%d" % size)])
                status = HTTPStatus.PARTIAL_CONTENT
            self.send_response(status)
            self.send_header("Content-Type", MEDIA_TYPES[parts[1].rsplit(".", 1)[1]])
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "public, max-age=31536000, immutable")
            self.send_header("X-Content-Type-Options", "nosniff")
            if status == HTTPStatus.PARTIAL_CONTENT:
                self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
            self.end_headers()
            if self.command == "HEAD":
                return
            f.seek(start)
            left = end - start + 1
            try:
                while left > 0:
                    chunk = f.read(min(65536, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass

    # ---------------------------------------------------------------- API

    def current_user(self):
        u = store.session_user(self.session_token())
        need(u, "Войдите в кабинет.", HTTPStatus.UNAUTHORIZED)
        return u

    def api(self, method, parts):
        head = parts[0] if parts else ""
        if head == "login" and method == "POST":
            return self.api_login()
        if head == "logout" and method == "POST":
            store.end_session(self.session_token())
            return self.send(HTTPStatus.OK, {"ok": True}, headers=[("Set-Cookie", self.session_cookie("", 0))])
        if head == "invite" and len(parts) == 1 and method == "GET":
            return self.api_invite_info()
        if head == "invite" and parts[1:] == ["accept"] and method == "POST":
            return self.api_invite_accept()
        if head == "lamp" and parts[1:] == ["claim"] and method == "POST":
            return self.api_lamp_claim()
        if head == "menu-template" and method == "GET":
            return self.send(HTTPStatus.OK, menu_check.template_bytes(),
                             "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             [("Content-Disposition", "attachment; filename=\"menu_template.xlsx\"")])

        user = self.current_user()
        if head == "me" and method == "GET":
            return self.send(HTTPStatus.OK, {
                "user": {"id": user["id"], "email": user["email"], "name": user["name"], "is_super": bool(user["is_super"])},
                "restaurants": [public_restaurant(r, r["role"] or "super") for r in store.restaurants_for(user)],
                "voices": VOICES})
        if head == "restaurants" and len(parts) == 1:
            if method == "GET":
                return self.send(HTTPStatus.OK, [public_restaurant(r, r["role"] or "super")
                                                 for r in store.restaurants_for(user)])
            if method == "POST":
                return self.api_create_restaurant(user)
        if head == "r" and len(parts) >= 2 and parts[1].isdigit():
            rid = int(parts[1])
            role = store.role_in(user, rid)
            need(role and store.restaurant(rid), "Нет доступа к этому ресторану.", HTTPStatus.FORBIDDEN)
            return self.api_restaurant(method, user, rid, role, parts[2:])
        raise ApiError(HTTPStatus.NOT_FOUND, "Нет такого действия.")

    def api_login(self):
        body = self.json_body()
        email = norm_email(text_field(body, "email", 200))
        password = str(body.get("password") or "")
        keys = ["ip:" + self.client_ip(), "email:" + email]
        need(not rate_limited(keys), "Слишком много попыток. Подождите 15 минут.", HTTPStatus.TOO_MANY_REQUESTS)
        u = store.login(email, password)
        if not u:
            note_fail(keys)
            log("Вход: неверная почта или пароль", email, self.client_ip())
            raise ApiError(HTTPStatus.UNAUTHORIZED, "Неверная почта или пароль.")
        token = store.new_session(u["id"])
        log("Вход:", email)
        return self.send(HTTPStatus.OK, {"ok": True},
                         headers=[("Set-Cookie", self.session_cookie(token, 30 * 86400))])

    def api_invite_info(self):
        inv = store.invite((self.query.get("token") or [""])[0])
        need(inv, "Приглашение не найдено или уже использовано. Попросите прислать новое.", HTTPStatus.NOT_FOUND)
        return self.send(HTTPStatus.OK, {"email": inv["email"], "role": inv["role"],
                                         "restaurant": inv["restaurant_name"] or "",
                                         "user_exists": bool(store.user_by_email(inv["email"]))})

    def api_invite_accept(self):
        body = self.json_body()
        token = str(body.get("token") or "")
        inv = store.invite(token)
        need(inv, "Приглашение не найдено или уже использовано. Попросите прислать новое.", HTTPStatus.NOT_FOUND)
        password = str(body.get("password") or "")
        existing = store.user_by_email(inv["email"])
        keys = ["ip:" + self.client_ip(), "email:" + inv["email"]]
        need(not rate_limited(keys), "Слишком много попыток. Подождите 15 минут.", HTTPStatus.TOO_MANY_REQUESTS)
        if existing:
            if not check_password(password, existing["pw_hash"]):
                note_fail(keys)
                raise ApiError(HTTPStatus.UNAUTHORIZED, "Неверный пароль. Это почта уже зарегистрирована: "
                                                        "введите пароль от кабинета.")
            name = existing["name"]
        else:
            name = text_field(body, "name", 100, required=True)
            need(len(password) >= 8, "Пароль: не меньше 8 символов.")
        u = store.accept_invite(token, name, password)
        need(u, "Приглашение не найдено или уже использовано.", HTTPStatus.NOT_FOUND)
        log("Приглашение принято:", inv["email"], inv["role"], inv["restaurant_name"] or "")
        session = store.new_session(u["id"])
        return self.send(HTTPStatus.OK, {"ok": True, "restaurant_id": inv["restaurant_id"]},
                         headers=[("Set-Cookie", self.session_cookie(session, 30 * 86400))])

    def api_lamp_claim(self):
        """Светильник после привязки с телефона: {"ticket", "lamp"} → ключ стола. Без входа в кабинет:
        билет одноразовый и короткоживущий, его выдал кабинет тому, кто вошёл."""
        body = self.json_body()
        ticket = "".join(ch for ch in str(body.get("ticket") or "").upper() if ch.isalnum())[:20]
        lamp = str(body.get("lamp") or "")
        need(LAMP_RE.match(lamp), "Неверный номер светильника.")
        keys = ["ip:" + self.client_ip()]
        need(not rate_limited(keys), "Слишком много попыток. Подождите 15 минут.", HTTPStatus.TOO_MANY_REQUESTS)
        res = store.claim_lamp(ticket, lamp)
        if not res:
            note_fail(keys)
            log("Светильник %s: билет привязки не подошёл" % lamp, self.client_ip())
            raise ApiError(HTTPStatus.NOT_FOUND, "Билет привязки не найден или устарел. Начните привязку заново.")
        log("Светильник %s привязан: ресторан %s, стол %s" % (lamp, res["restaurant_id"], res["number"]))
        return self.send(HTTPStatus.OK, {"key": res["key"], "table": res["number"], "restaurant": res["restaurant"]})

    def invite_link(self, token):
        return "%s%s/#invite=%s" % (self.base_url(), PREFIX, token)

    def api_create_restaurant(self, user):
        need(user["is_super"], "Создавать рестораны может только администратор сервиса.", HTTPStatus.FORBIDDEN)
        body = self.json_body()
        name = text_field(body, "name", 100, required=True)
        email = norm_email(text_field(body, "owner_email", 200, required=True))
        need(EMAIL_RE.match(email), "Проверьте почту владельца.")
        rid = store.create_restaurant(name)
        restaurant_dir(rid)
        token = store.create_invite(email, "owner", rid, user["id"])
        log("Создан ресторан", rid, name, "владелец", email)
        return self.send(HTTPStatus.OK, {"id": rid, "invite_link": self.invite_link(token)})

    def api_restaurant(self, method, user, rid, role, parts):
        head = parts[0] if parts else ""
        manage_people = role in ("owner", "super")
        if not parts:
            if method == "GET":
                r = store.restaurant(rid)
                active = [m for m in store.menus(rid) if m["active"]]
                return self.send(HTTPStatus.OK, {
                    "restaurant": public_restaurant(r, role),
                    "members": store.members(rid),
                    "invites": store.pending_invites(rid) if manage_people else [],
                    "counts": {"tables": len(store.tables(rid)), "waiters": len(store.waiters(rid)),
                               "lamps": sum(1 for t in store.tables(rid) if t["has_key"]),
                               "dishes": active[0]["dishes"] if active else 0}})
            if method == "PUT":
                body = self.json_body()
                fields = {}
                for k, n in (("name", 100), ("address", 200), ("hours", 200), ("assistant", 40), ("greeting", 300)):
                    if k in body:
                        fields[k] = text_field(body, k, n, required=(k == "name"))
                if "voice" in body:
                    need(body["voice"] in VOICES, "Нет такого голоса.")
                    fields["voice"] = body["voice"]
                if "wifi_ssid" in body:
                    fields["wifi_ssid"] = text_field(body, "wifi_ssid", 32)
                if body.get("wifi_pass"):     # пустое поле = пароль не менять
                    pw = str(body["wifi_pass"])
                    need(8 <= len(pw) <= 63, "Пароль Wi-Fi: от 8 до 63 символов.")
                    fields["wifi_pass"] = pw
                if body.get("wifi_open"):     # сеть без пароля
                    fields["wifi_pass"] = ""
                store.update_restaurant(rid, fields)
                return self.send(HTTPStatus.OK, {"ok": True})

        # ---------- люди: приглашения и администраторы
        if head == "invites":
            need(manage_people, "Приглашать может только владелец.", HTTPStatus.FORBIDDEN)
            if method == "POST" and len(parts) == 1:
                body = self.json_body()
                email = norm_email(text_field(body, "email", 200, required=True))
                need(EMAIL_RE.match(email), "Проверьте почту.")
                inv_role = body.get("role") or "admin"
                need(inv_role in ("admin", "owner"), "Неверная роль.")
                token = store.create_invite(email, inv_role, rid, user["id"])
                return self.send(HTTPStatus.OK, {"invite_link": self.invite_link(token)})
            if method == "DELETE" and len(parts) == 2 and parts[1].isdigit():
                store.run("DELETE FROM invites WHERE id = ? AND restaurant_id = ? AND used IS NULL", int(parts[1]), rid)
                return self.send(HTTPStatus.OK, {"ok": True})
        if head == "members" and method == "DELETE" and len(parts) == 2 and parts[1].isdigit():
            uid = int(parts[1])
            need(manage_people or uid == user["id"], "Удалять людей может только владелец.", HTTPStatus.FORBIDDEN)
            res = store.remove_member(rid, uid)
            need(res != "last_owner", "Это единственный владелец. Сначала пригласите другого владельца.")
            return self.send(HTTPStatus.OK, {"ok": res == "ok"})

        # ---------- столы
        if head == "tables":
            return self.api_tables(method, rid, parts[1:])
        # ---------- официанты
        if head == "waiters":
            return self.api_waiters(method, rid, parts[1:])
        # ---------- меню
        if head == "menu":
            return self.api_menu(method, user, rid, parts[1:])
        # ---------- iiko (только чтение из iiko)
        if head == "iiko":
            return self.api_iiko(method, user, rid, parts[1:])
        # ---------- фото и видео блюд, QR-коды столов для гостей
        if head == "photos":
            return self.api_photos(method, rid, parts[1:])
        if head == "qr" and method == "GET" and len(parts) == 1:
            return self.qr_sheet(rid)
        raise ApiError(HTTPStatus.NOT_FOUND, "Нет такого действия.")

    def api_tables(self, method, rid, parts):
        if not parts:
            if method == "GET":
                return self.send(HTTPStatus.OK, store.tables(rid))
            if method == "POST":
                body = self.json_body()
                number = text_field(body, "number", TABLE_NAME_MAX, required=True)
                need(not store.one("SELECT 1 FROM tables WHERE restaurant_id = ? AND number = ?", rid, number),
                     "Стол %s уже есть." % number)
                need(len(store.tables(rid)) < 500, "Слишком много столов.")
                tid = store.add_table(rid, number, text_field(body, "zone", 50), int_field(body, "seats", 0, 100))
                return self.send(HTTPStatus.OK, {"id": tid})
        if parts == ["count"] and method == "POST":
            count = int_field(self.json_body(), "count", 1, 500)
            return self.send(HTTPStatus.OK, {"added": store.set_table_count(rid, count)})
        if parts and parts[0].isdigit():
            tid = int(parts[0])
            need(store.table(rid, tid), "Нет такого стола.", HTTPStatus.NOT_FOUND)
            if len(parts) == 1 and method == "PUT":
                body = self.json_body()
                number = text_field(body, "number", TABLE_NAME_MAX, required=True)
                other = store.one("SELECT id FROM tables WHERE restaurant_id = ? AND number = ?", rid, number)
                need(not other or other["id"] == tid, "Стол %s уже есть." % number)
                store.update_table(rid, tid, number, text_field(body, "zone", 50), int_field(body, "seats", 0, 100))
                return self.send(HTTPStatus.OK, {"ok": True})
            if len(parts) == 1 and method == "DELETE":
                store.delete_table(rid, tid)
                return self.send(HTTPStatus.OK, {"ok": True})
            if parts[1:] == ["key"] and method == "POST":
                return self.send(HTTPStatus.OK, {"device_key": store.new_table_key(rid, tid)})
            if parts[1:] == ["lamp"] and method == "POST":
                # начало привязки светильника: билет + Wi-Fi ресторана, приложение передаст их светильнику
                r = store.restaurant(rid)
                need(r["wifi_ssid"], "Сначала укажите Wi-Fi ресторана в настройках.")
                return self.send(HTTPStatus.OK, {"ticket": store.new_lamp_ticket(rid, tid), "ssid": r["wifi_ssid"],
                                                 "pass": r["wifi_pass"], "url": LAMP_SETUP_URL})
            if parts[1:] == ["lamp"] and method == "DELETE":
                store.unpair_lamp(rid, tid)
                return self.send(HTTPStatus.OK, {"ok": True})
        raise ApiError(HTTPStatus.NOT_FOUND, "Нет такого действия.")

    def waiter_fields(self, body):
        ids = body.get("table_ids") or []
        need(isinstance(ids, list) and all(isinstance(x, int) for x in ids), "Неверный список столов.")
        return text_field(body, "name", 60, required=True), text_field(body, "phone", 30), ids

    def api_waiters(self, method, rid, parts):
        if not parts:
            if method == "GET":
                return self.send(HTTPStatus.OK, store.waiters(rid))
            if method == "POST":
                name, phone, ids = self.waiter_fields(self.json_body())
                need(len(store.waiters(rid)) < 300, "Слишком много официантов.")
                wid, code = store.add_waiter(rid, name, phone, ids)
                return self.send(HTTPStatus.OK, {"id": wid, "code": code, "pin": store.new_waiter_pin(rid, wid)})
        if parts and parts[0].isdigit():
            wid = int(parts[0])
            need(store.waiter(rid, wid), "Нет такого официанта.", HTTPStatus.NOT_FOUND)
            if len(parts) == 1 and method == "PUT":
                body = self.json_body()
                name, phone, ids = self.waiter_fields(body)
                store.update_waiter(rid, wid, name, phone, body.get("active", True), ids)
                return self.send(HTTPStatus.OK, {"ok": True})
            if len(parts) == 1 and method == "DELETE":
                store.delete_waiter(rid, wid)
                return self.send(HTTPStatus.OK, {"ok": True})
            if parts[1:] == ["code"] and method == "POST":
                return self.send(HTTPStatus.OK, {"code": store.new_waiter_code(rid, wid)})
            if parts[1:] == ["pin"] and method == "POST":
                return self.send(HTTPStatus.OK, {"pin": store.new_waiter_pin(rid, wid)})
        raise ApiError(HTTPStatus.NOT_FOUND, "Нет такого действия.")

    def api_menu(self, method, user, rid, parts):
        if not parts:
            if method == "GET":
                return self.send(HTTPStatus.OK, store.menus(rid))
            if method == "POST":
                # файл приходит телом запроса как есть (без multipart), имя — в заголовке
                data = self.read_body(MAX_MENU)
                need(data, "Файл пустой.")
                original = text_field({"n": self.headers.get("X-File-Name", "")}, "n", 300)
                try:
                    original = bytes(original, "latin-1").decode("utf-8")   # заголовки приходят в latin-1
                except (UnicodeEncodeError, UnicodeDecodeError):
                    pass
                fname = "menu-%s-%d.xlsx" % (time.strftime("%Y%m%d-%H%M%S"), int(time.time() * 1000) % 1000)
                path = os.path.join(restaurant_dir(rid), fname)
                with open(path, "wb") as f:
                    f.write(data)
                rep = menu_check.check_menu(path)
                mid = store.add_menu(rid, fname, original, rep["dishes"], rep["ok"], rep, user["id"])
                log("Меню загружено: ресторан", rid, original, "блюд", rep["dishes"], "ok" if rep["ok"] else "ОШИБКИ")
                return self.send(HTTPStatus.OK, {"id": mid, "report": rep})
        if parts and parts[0].isdigit():
            m = store.menu(rid, int(parts[0]))
            need(m, "Нет такого меню.", HTTPStatus.NOT_FOUND)
            path = os.path.join(restaurant_dir(rid), m["file"])
            if parts[1:] == ["activate"] and method == "POST":
                need(m["ok"], "В меню есть ошибки: такое меню включить нельзя.")
                store.activate_menu(rid, m["id"])
                _photo_wake.set()        # новое меню: сразу подобрать к нему фото из iiko
                log("Меню включено: ресторан", rid, m["original_name"])
                return self.send(HTTPStatus.OK, {"ok": True})
            if parts[1:] == ["ask"] and method == "POST":
                need(m["ok"], "В меню есть ошибки.")
                question = text_field(self.json_body(), "question", 300, required=True)
                return self.send(HTTPStatus.OK, menu_check.ask_file(path, question))
            if parts[1:] == ["file"] and method == "GET":
                with open(path, "rb") as f:
                    data = f.read()
                return self.send(HTTPStatus.OK, data,
                                 "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                 [("Content-Disposition", "attachment; filename=\"menu-%d.xlsx\"" % m["id"])])
        raise ApiError(HTTPStatus.NOT_FOUND, "Нет такого действия.")


    def api_photos(self, method, rid, parts):
        if not parts and method == "GET":
            media = {(m["dish_key"], m["kind"]): m for m in store.media(rid)}
            base = "%s/media/%d/" % (PREFIX, rid)

            def one(key, kind):
                m = media.get((key, kind))
                if not m:
                    return None
                return {"id": m["id"], "url": base + m["file"] if m["file"] else "", "source": m["source"]}
            out = []
            for d in active_dishes(rid):
                k = media_key(d.name)
                out.append({"name": d.name, "category": d.category, "photo": one(k, "photo"), "video": one(k, "video")})
            r = store.restaurant(rid)
            return self.send(HTTPStatus.OK, {"dishes": out, "iiko_linked": bool(r["iiko_org_id"]),
                                             "iiko": PHOTO_SYNC.get(rid), "every_h": round(IIKO_PHOTOS_S / 3600, 1)})
        if not parts and method == "POST":
            name = text_field({"n": (self.query.get("dish") or [""])[0]}, "n", 300, required=True)
            dish = next((d for d in active_dishes(rid) if media_key(d.name) == media_key(name)), None)
            need(dish, "Такого блюда нет во включённом меню.")
            data = self.read_body(MEDIA_MAX)
            kind = media_kind(data)
            need(kind, "Это не фото (JPG, PNG, WebP) и не видео (MP4, WebM, MOV).")
            need(kind[0] == "video" or len(data) <= PHOTO_MAX, "Фото больше 8 МБ.")
            file = save_media_file(rid, data, kind[1])
            drop_media_file(rid, store.set_media(rid, media_key(dish.name), dish.name, kind[0], file))
            log("Медиа блюда: ресторан", rid, dish.name, kind[0], len(data), "байт")
            return self.send(HTTPStatus.OK, {"ok": True, "kind": kind[0]})
        if len(parts) == 1 and parts[0].isdigit() and method == "DELETE":
            m = store.delete_media(rid, int(parts[0]))
            need(m, "Нет такого файла.", HTTPStatus.NOT_FOUND)
            drop_media_file(rid, m["file"])
            return self.send(HTTPStatus.OK, {"ok": True})
        raise ApiError(HTTPStatus.NOT_FOUND, "Нет такого действия.")

    def qr_sheet(self, rid):
        """Лист QR-кодов столов для печати: гость наводит камеру и видит фото блюд, о которых рассказывает Катя."""
        r = store.restaurant(rid)
        only = (self.query.get("table") or [""])[0]
        ts = [t for t in store.tables(rid) if not only or str(t["id"]) == only]
        need(ts, "Нет столов.", HTTPStatus.NOT_FOUND)
        cards = []
        for t in ts:
            url = "%s/m/%s" % (self.base_url(), store.guest_code(rid, t["id"]))
            cards.append('<div class="card"><div class="name">%s</div>%s<div class="tbl">Стол %s</div>'
                         '<div class="hint">Наведите камеру телефона:<br>фото блюд, о которых рассказывает %s</div></div>'
                         % (html_esc(r["name"]), qr_svg(url), html_esc(t["number"]), html_esc(r["assistant"] or "Катя")))
        page = QR_PAGE.replace("{title}", "QR-коды столов · " + html_esc(r["name"])).replace("{cards}", "".join(cards))
        return self.send(HTTPStatus.OK, page, "text/html; charset=utf-8")

    def api_iiko(self, method, user, rid, parts):
        """Связь с кассой iiko. Из iiko только читаем; меняется лишь база кабинета (связь, столы, официанты)."""
        client = iiko_client()
        r = store.restaurant(rid)
        if not parts and method == "GET":
            out = {"configured": bool(client), "org_id": r["iiko_org_id"], "org_name": r["iiko_org_name"],
                   "can_link": bool(user["is_super"]), "orgs": []}
            if client and user["is_super"]:
                try:
                    out["orgs"] = client.organizations()
                except iiko.IikoError as e:
                    out["error"] = str(e)
            return self.send(HTTPStatus.OK, out)
        need(client, "Ключи iiko на сервере не настроены.")
        if parts == ["link"] and method == "POST":
            # ключ iiko на сервере один на всех, поэтому связывать рестораны может только администратор сервиса
            need(user["is_super"], "Связать ресторан с iiko может только администратор сервиса.", HTTPStatus.FORBIDDEN)
            org_id = text_field(self.json_body(), "org_id", 100)
            name = ""
            if org_id:
                org = next((o for o in self.iiko_call(client.organizations) if o["id"] == org_id), None)
                need(org, "Ключ iiko не видит такого ресторана.")
                name = org["name"]
            store.set_iiko_org(rid, org_id, name)
            _photo_wake.set()
            log("iiko: ресторан", rid, "связан с", name or "(никем)")
            return self.send(HTTPStatus.OK, {"ok": True})
        need(r["iiko_org_id"], "Ресторан ещё не связан с iiko.")
        org_id = r["iiko_org_id"]
        if parts == ["tables"] and method == "GET":
            cab = store.tables(rid)
            have = {t["number"] for t in cab}
            sections = self.iiko_call(client.sections, org_id)
            labels = set()
            for s in sections:
                for t in s["tables"]:
                    t["label"] = iiko_table_label(s["name"], t["number"])
                    t["in_cabinet"] = t["label"] in have
                    labels.add(t["label"])
            extra = [t["number"] for t in cab if t["number"] not in labels]
            return self.send(HTTPStatus.OK, {"sections": sections, "only_cabinet": extra})
        if parts == ["tables", "import"] and method == "POST":
            rows, skipped = [], []
            for s in self.iiko_call(client.sections, org_id):
                for t in s["tables"]:
                    if not t["number"]:
                        skipped.append("%s: стол без номера" % s["name"])
                        continue
                    rows.append({"id": t["id"], "number": iiko_table_label(s["name"], t["number"]),
                                 "zone": iiko_hall(s["name"])[:50], "seats": min(t["seats"], 100)})
            need(len(store.tables(rid)) + len(rows) <= 500, "Слишком много столов.")
            added, linked = store.import_iiko_tables(rid, rows)
            log("iiko: столы ресторана", rid, "добавлено", added, "связано", linked)
            return self.send(HTTPStatus.OK, {"added": added, "linked": linked, "skipped": skipped})
        if parts == ["menu"] and method == "GET":
            return self.send(HTTPStatus.OK, self.iiko_menu_compare(client, rid, org_id))
        if parts == ["waiters"] and method == "GET":
            people = self.iiko_call(client.employees, org_id)
            cab = store.waiters(rid)
            linked = {w["iiko_id"] for w in cab if w["iiko_id"]}
            names = {w["name"].strip().lower() for w in cab}
            for p in people:
                p["in_cabinet"] = p["id"] in linked or p["name"].strip().lower() in names
                p["waiter"] = "официант" in p["role"].lower()     # отметить по умолчанию
            ids = {p["id"] for p in people}
            gone = [w["name"] for w in cab if w["iiko_id"] and w["iiko_id"] not in ids and w["active"]]
            return self.send(HTTPStatus.OK, {"people": people, "gone": gone})
        if parts == ["waiters", "import"] and method == "POST":
            body = self.json_body()
            want = body.get("ids")
            need(isinstance(want, list) and all(isinstance(x, str) for x in want), "Не выбраны сотрудники.")
            people = self.iiko_call(client.employees, org_id)
            ids = {p["id"] for p in people}
            pick = [{"id": p["id"], "name": p["name"][:60]} for p in people if p["id"] in set(want)]
            have = {w["iiko_id"] for w in store.waiters(rid)}
            need(len(store.waiters(rid)) + sum(p["id"] not in have for p in pick) <= 300, "Слишком много официантов.")
            # пустой ответ iiko — скорее сбой, чем все уволены: тогда никого не выключаем
            gone = [w["iiko_id"] for w in store.waiters(rid) if w["iiko_id"] and w["iiko_id"] not in ids] if ids else []
            added, linked, off = store.import_iiko_waiters(rid, pick, gone)
            log("iiko: официанты ресторана", rid, "добавлено", len(added), "связано", linked, "выключено", off)
            return self.send(HTTPStatus.OK, {"added": added, "linked": linked, "off": off})
        raise ApiError(HTTPStatus.NOT_FOUND, "Нет такого действия.")

    def iiko_call(self, fn, *args):
        try:
            return fn(*args)
        except iiko.IikoError as e:
            raise ApiError(HTTPStatus.BAD_GATEWAY, str(e))

    def iiko_menu_compare(self, client, rid, org_id):
        """Сравнение меню iiko с включённым меню Кати и стоп-лист iiko. Ничего не меняет."""
        source, dishes = self.iiko_call(client.menu, org_id)
        stop = self.iiko_call(client.stop_list, org_id)
        by_id = {d["id"]: d for d in dishes}
        katya = []
        active = [m for m in store.menus(rid) if m["active"]]
        if active:
            m = store.menu(rid, active[0]["id"])
            katya = [{"name": d.name, "price": d.price}
                     for d in menu_check.load_menu(os.path.join(restaurant_dir(rid), m["file"]))]
        ik = {norm_name(d["name"]): d for d in dishes}
        kt = {norm_name(d["name"]): d for d in katya}
        price_diff = []
        for k in sorted(set(ik) & set(kt)):
            pi, pk = ik[k]["price"], kt[k]["price"]
            if pi is not None and pk and abs(float(pi) - float(pk)) >= 1:
                price_diff.append({"name": kt[k]["name"], "iiko": pi, "katya": pk})
        limit = 300
        return {
            "source": source, "iiko_count": len(dishes), "katya_count": len(katya), "has_katya_menu": bool(active),
            "matched": len(set(ik) & set(kt)),
            "only_iiko": [ik[k] for k in sorted(set(ik) - set(kt))][:limit],
            "only_katya": [kt[k] for k in sorted(set(kt) - set(ik))][:limit],
            "price_diff": price_diff[:limit],
            # позиции стоп-листа, которых нет в меню (ингредиенты, напитки), только считаем
            "stop": sorted(({"name": by_id[p]["name"], "balance": b} for p, b in stop.items() if p in by_id),
                           key=lambda x: x["name"])[:limit],
            "stop_other": sum(1 for p in stop if p not in by_id),
        }


def html_esc(s):
    import html
    return html.escape(str(s or ""))


QR_PAGE = """<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{title}</title>
<style>
  body { margin: 0; font: 14px/1.3 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; background: #fff; color: #111; }
  .bar { padding: 12px 16px; display: flex; gap: 12px; align-items: center; flex-wrap: wrap; border-bottom: 1px solid #ddd; }
  .bar button { font: inherit; padding: 8px 14px; border-radius: 8px; border: 0; background: #1f6f5c; color: #fff; cursor: pointer; }
  .sheet { display: grid; grid-template-columns: repeat(auto-fill, 60mm); gap: 6mm; padding: 8mm; justify-content: center; }
  .card { width: 60mm; border: 1px dashed #999; border-radius: 4mm; padding: 4mm; text-align: center; break-inside: avoid; }
  .card svg { width: 46mm; height: 46mm; display: block; margin: 2mm auto; }
  .name { font-weight: 600; }
  .tbl { font-size: 18px; font-weight: 700; }
  .hint { color: #444; font-size: 11px; margin-top: 1mm; }
  @media print { .bar { display: none; } .sheet { padding: 0; } }
</style></head><body>
<div class="bar"><button onclick="print()">Печать</button>
<span>Вырежьте по пунктиру и наклейте на светильник. Код у каждого стола свой и не меняется.</span></div>
<div class="sheet">{cards}</div></body></html>"""


def make_server(host=HOST, port=PORT, data=None):
    global store, DATA
    if data:
        DATA = data
    store = Store(os.path.join(DATA, "cabinet.db"))
    return ThreadingHTTPServer((host, port), Handler)


def main(argv):
    global store
    if len(argv) >= 2 and argv[0] == "invite-super":
        email = norm_email(argv[1])
        if not EMAIL_RE.match(email):
            sys.exit("Укажите почту:  python3 cabinet.py invite-super почта@пример.ру")
        store = Store(os.path.join(DATA, "cabinet.db"))
        token = store.create_invite(email, "super")
        base = PUBLIC_URL or "http://%s:%d" % (HOST, PORT)
        print("Ссылка-приглашение администратора сервиса (действует 7 дней, одна на почту):")
        print("%s%s/#invite=%s" % (base, PREFIX, token))
        return
    if argv:
        sys.exit(__doc__)
    srv = make_server()
    threading.Thread(target=photo_sync_loop, daemon=True).start()    # фото блюд из меню iiko, само
    log("Кабинет ресторанов: http://%s:%d%s/  база %s" % (HOST, PORT, PREFIX, store.path))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main(sys.argv[1:])

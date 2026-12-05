#!/usr/bin/env python3
"""
Сервер Пина: разбирает текст, распознанный на телефоне, и раскладывает сказанное по папкам
(напоминания, покупки, задачи, заметки, договорённости, люди). Модель — Alice AI LLM в Yandex AI Studio.

Звук сюда не приходит — только текст. Содержимое разговоров в журнал НЕ пишется (только счётчики и время).

Настройки (переменные окружения; служба читает /etc/waiter/env Кати и свой /etc/pin/env):
    YC_API_KEY     ключ Yandex Cloud (тот же, что у Кати; нужна роль ai.languageModels.user)
    YC_FOLDER_ID   каталог Yandex Cloud
    PIN_TOKEN      пароль, с которым приходит телефон (Authorization: Bearer ...)
    PIN_MODEL      модель, по умолчанию aliceai-llm
    PIN_PORT       порт, по умолчанию 8810 (наружу — через Caddy, https)

Запросы:
    GET  /health                    -> {"ok": true, "model": ...}
    POST /analyze  (Bearer PIN_TOKEN)
         {"now": мс, "tz_offset_min": 180,
          "phrases":  [{"t": мс, "text": "..."}],      новые фразы — их разбираем
          "context":  [{"t": мс, "text": "..."}],      несколько минут до них — только для понимания
          "gestures": [{"t": мс, "type": "important"|"question"}],
          "existing": [{"folder": "...", "text": "..."}]}   уже найденное сегодня — не повторять
      -> {"items": [{"folder", "text", "due" (ISO или null), "t" (мс фразы), "star" (bool)}], "ms": ...}
"""

import datetime
import hmac
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

API_KEY = os.environ.get("YC_API_KEY", "")
FOLDER = os.environ.get("YC_FOLDER_ID", "")
TOKEN = os.environ.get("PIN_TOKEN", "")
MODEL = os.environ.get("PIN_MODEL", "aliceai-llm")
PORT = int(os.environ.get("PIN_PORT", "8810"))
ENDPOINT = "https://ai.api.cloud.yandex.net/v1/chat/completions"
FOLDERS = ["reminders", "shopping", "tasks", "notes", "agreements", "people"]

SYSTEM = """Ты — личный секретарь. Тебе дают расшифровку того, что слышали часы владельца за последние минуты.
Расшифровка автоматическая: в ней бывают ошибки, обрывки, чужие разговоры, телевизор, радио.
Найди в НОВЫХ фразах то, что владельцу важно не забыть, и разложи по папкам:
- reminders — напоминание с конкретным временем или днём («завтра в девять позвонить в банк», «в пятницу забрать посылку»). Поле due обязательно.
- shopping — что купить. Каждый товар — отдельным пунктом, коротко: «маргарин», «хлеб», «батарейки AA».
- tasks — дело без конкретного времени («починить кран», «отправить договор»).
- notes — мысль, идея, факт, который стоит запомнить («идея: сделать скидку постоянным гостям», «код от домофона 4512»).
- agreements — договорённость: кто, что, кому обещал («Сергей пришлёт счёт до пятницы», «я обещал перезвонить Ане»). Пиши, кто обещал.
- people — новый человек: имя, кто он, телефон («Олег — поставщик рыбы, 8-916-123-45-67»).
Правила:
- Бери только то, что действительно сказано. Ничего не придумывай. Пустые разговоры, шутки, телевизор — пропускай.
- Просьбы к владельцу от других людей («Андрей, пришли договор») — тоже его дела (tasks или agreements).
- Метка «★ ЖЕСТ важное» значит: владелец специально отметил этот момент. Найди, что было важным рядом с ней
  (сначала ±1 минута, затем до 3 минут до и 2 минут после) и обязательно оформи это пунктом со star=true.
- Пиши коротко, по-русски, в повелительной или назывной форме, как в списке дел.
- Не повторяй то, что уже есть в списке УЖЕ НАЙДЕНО.
- due — дата и время в формате ГГГГ-ММ-ДДTЧЧ:ММ по местному времени владельца; «завтра», «в пятницу», «через час»
  считай от ТЕКУЩЕГО ВРЕМЕНИ. Если время не названо, а день назван — 09:00 этого дня.
- t — время фразы, из которой взят пункт (число из квадратных скобок).
Ответ — ТОЛЬКО JSON без пояснений: {"items":[{"folder":"...","text":"...","due":null,"t":0,"star":false}]}
Если ничего нет: {"items":[]}"""


def log(msg):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


def hhmmss(ms, off):
    return (datetime.datetime.utcfromtimestamp(ms / 1000) + datetime.timedelta(minutes=off)).strftime("%H:%M:%S")


def build_prompt(req):
    off = int(req.get("tz_offset_min", 180))
    now = datetime.datetime.utcfromtimestamp(req.get("now", time.time() * 1000) / 1000) + datetime.timedelta(minutes=off)
    days = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]
    lines = [f"ТЕКУЩЕЕ ВРЕМЯ: {now.strftime('%Y-%m-%d %H:%M')} ({days[now.weekday()]})", ""]
    ctx = req.get("context") or []
    if ctx:
        lines.append("РАНЕЕ (только для понимания, отсюда пункты не брать):")
        lines += [f"[{p['t']}] {hhmmss(p['t'], off)} {p['text']}" for p in ctx]
        lines.append("")
    marks = sorted([(g["t"], "★ ЖЕСТ важное" if g.get("type") != "question" else "❓ ЖЕСТ вопрос")
                    for g in (req.get("gestures") or [])])
    events = sorted([(p["t"], p["text"]) for p in (req.get("phrases") or [])] + marks)
    lines.append("НОВЫЕ ФРАЗЫ:")
    lines += [f"[{t}] {hhmmss(t, off)} {txt}" for t, txt in events]
    ex = req.get("existing") or []
    if ex:
        lines += ["", "УЖЕ НАЙДЕНО (не повторять):"] + [f"- {e.get('folder')}: {e.get('text')}" for e in ex[-80:]]
    return "\n".join(lines)


def call_model(user):
    body = json.dumps({
        "model": f"gpt://{FOLDER}/{MODEL}",
        "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}],
        "max_tokens": 2000,
        "temperature": 0.1,
    }).encode("utf-8")
    req = urllib.request.Request(ENDPOINT, data=body, method="POST", headers={
        "Content-Type": "application/json",
        "Authorization": f"Api-Key {API_KEY}",
        "OpenAI-Project": FOLDER,
        "x-data-logging-enabled": "false",      # Яндекс не сохраняет запросы для обучения
    })
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return (data["choices"][0]["message"].get("content") or "").strip(), data.get("usage") or {}


def parse_items(text, phrases):
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return []
    try:
        items = json.loads(m.group(0)).get("items") or []
    except Exception:
        return []
    known_t = [p["t"] for p in phrases]
    out = []
    for it in items:
        folder = str(it.get("folder", "")).strip()
        txt = str(it.get("text", "")).strip()
        if folder not in FOLDERS or not txt:
            continue
        due = it.get("due")
        if due and not re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", str(due)):
            due = None
        try:
            t = int(it.get("t") or 0)
        except Exception:
            t = 0
        if known_t and t not in known_t:                      # модель ошиблась со временем — берём ближайшую фразу
            t = min(known_t, key=lambda k: abs(k - t)) if t else known_t[0]
        out.append({"folder": folder, "text": txt[:300], "due": due, "t": t, "star": bool(it.get("star"))})
    return out


class Handler(BaseHTTPRequestHandler):
    server_version = "pin/0.1"

    def log_message(self, fmt, *args):         # стандартный журнал запросов не нужен
        pass

    def reply(self, code, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.rstrip("/").endswith("/health"):
            return self.reply(200, {"ok": True, "model": MODEL, "llm": bool(API_KEY and FOLDER)})
        self.reply(404, {"error": "not found"})

    def do_POST(self):
        if not self.path.rstrip("/").endswith("/analyze"):
            return self.reply(404, {"error": "not found"})
        auth = self.headers.get("Authorization", "")
        if not TOKEN or not hmac.compare_digest(auth, f"Bearer {TOKEN}"):
            return self.reply(401, {"error": "bad token"})
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > 2_000_000:
            return self.reply(413, {"error": "too large"})
        try:
            req = json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            return self.reply(400, {"error": "bad json"})
        phrases = req.get("phrases") or []
        if not phrases and not req.get("gestures"):
            return self.reply(200, {"items": [], "ms": 0})
        t0 = time.time()
        try:
            text, usage = call_model(build_prompt(req))
        except urllib.error.HTTPError as e:
            log(f"analyze: модель ответила HTTP {e.code}")
            return self.reply(502, {"error": f"model HTTP {e.code}"})
        except Exception as e:
            log(f"analyze: ошибка модели {type(e).__name__}")
            return self.reply(502, {"error": "model unavailable"})
        items = parse_items(text, phrases)
        ms = int((time.time() - t0) * 1000)
        log(f"analyze: фраз {len(phrases)}, жестов {len(req.get('gestures') or [])}, пунктов {len(items)}, "
            f"{ms} мс, токены {usage.get('total_tokens', '?')}")
        self.reply(200, {"items": items, "ms": ms, "model": MODEL})


def main():
    if not TOKEN:
        log("Нет PIN_TOKEN — сервер не примет ни одного запроса. Задайте его в /etc/pin/env.")
    if not (API_KEY and FOLDER):
        log("Нет YC_API_KEY / YC_FOLDER_ID — разбор работать не будет.")
    log(f"Пин-сервер: порт {PORT}, модель {MODEL}")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()


if __name__ == "__main__":
    sys.exit(main())

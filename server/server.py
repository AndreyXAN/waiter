"""
Тестовый сервер-посредник «помощник для официантов».

Принимает по WebSocket звук (или готовый текст), распознаёт речь через Yandex SpeechKit,
отвечает по меню (menu_logic.py), озвучивает ответ через Yandex SpeechKit и отправляет звук обратно.
Заявки для официанта (вызов, счёт, заказ, просьбы) пока выводятся в окне сервера.

Запуск (PowerShell):
    $env:YC_API_KEY="ваш_ключ"
    python server.py

Настройки через переменные окружения (всё необязательное, кроме YC_API_KEY):
    YC_API_KEY    секрет API-ключа сервисного аккаунта (роли ai.speechkit-stt.user и ai.speechkit-tts.user)
    MENU_FILE     файл меню, по умолчанию menu.xlsx (меню ресторана; учебное меню для проверок — tests/menu_test.xlsx)
    HOST, PORT    адрес и порт, по умолчанию 0.0.0.0 и 8765
    VOICE         голос озвучки, по умолчанию alena (выбор Андрея 2026-10-24; ещё: marina, dasha, lera, julia ...)
    VOICE_ROLE    амплуа голоса, по умолчанию neutral (у alena ещё good)
    TTS_SPEED     скорость речи, 1.0 по умолчанию
    USE_TTS       0 = не озвучивать (только текст), по умолчанию 1
    TTS_RATE      частота озвучки, по умолчанию 16000 (как у микрофона и динамика на ESP32)
    SPEECH_GATE_DBFS  порог громкости речи для клиентов без своего детектора голоса, по умолчанию -42
    TTS_CACHE_DIR, USAGE_FILE  папка озвученных ответов и файл учёта расходов (по умолчанию рядом с памятью столов)
    DEVICE_TOKEN  пароль устройств на столах (и тестовой страницы стола)
    WAITER_TOKEN  пароль приложения официанта (даёт и права устройства)
                  Если пароли заданы, клиент подключается по адресу  ws(s)://сервер/?token=ПАРОЛЬ.
                  Без паролей сервер открыт всем: так можно только дома, в своей сети.
    SERVER_TOKEN  старая настройка: один пароль сразу для всех
    PUBLIC_URL    внешний адрес (https://...), только чтобы напечатать ссылки при запуске
    HISTORY_FOR_LLM  сколько последних реплик стола передавать языковой модели, по умолчанию 15
    SESSIONS_FILE    файл памяти столов, по умолчанию table_sessions.json
    LLM=1         включить языковую модель (нужны YC_FOLDER_ID и роль ai.languageModels.user), подробности в llm.py
    LLM_REPHRASE=1  дополнительно оформлять ответы естественнее (медленнее на секунду)
    LLM_WAITER=1    рассказывать о блюдах живо, как официант (по умолчанию включено; 0 = шаблоны)
    WAITER_VARIANTS сколько вариантов одного ответа запоминать, по умолчанию 3 (дальше без модели, мгновенно)
    DIALOG_DAYS     сколько дней хранить журнал разговоров (только текст, без звука), по умолчанию 14; 0 = не вести
    ADMIN_TOKEN     пароль страницы «Платы» https://сервер/devices: состояние и журнал плат, тесты, настройки,
                    перезагрузка. Не задан = страница только для чтения по LOGS_TOKEN (без команд)
    LOGS_TOKEN      ключ к журналу: https://сервер/logs?key=КЛЮЧ (только чтение). Не задан = журнал никому не отдаётся
    LLM_CHAT        разговорная Катя для всех столов: free51 (по умолчанию: Pro 5.1 ведёт разговор, правила оформляют заказ
                    и отвечают про аллергию), eco51 (Pro 5.1, только если правила не уверены), pro51, giga-ultra... (см. CHAT_MODELS);
                    off = старая схема. Нужен GIGACHAT_AUTH_KEY для giga-*. Ошибка или занятость модели = старая схема.
                    Токены: https://сервер/logs?key=КЛЮЧ&usage=1
    REPORT_TOKEN, REPORT_EMAIL, SMTP_USER, SMTP_PASSWORD, REPORT_HOUR  отзывы гостей и утренний отчёт собственнику,
                    подробности в feedback.py
    CABINET_DB      база кабинета ресторанов (cabinet/), по умолчанию cabinet/cabinet.db рядом с памятью столов.
                    Из неё: включённое меню и настройки каждого ресторана, ключи плат (?token=tbl_...), коды официантов.
                    Нет базы — один ресторан, как раньше. Меню в кабинете не включено — меню из MENU_FILE.
    CABINET_LEGACY_ID  ресторан, к которому относятся общие пароли DEVICE_TOKEN/WAITER_TOKEN и старые платы;
                    по умолчанию первый созданный в кабинете
    FIRMWARE_FILE   файл прошивки для плат на столах, по умолчанию firmware/firmware.bin рядом с server.py.
                    Платы со старой версией сами скачают его, когда не идёт разговор (см. firmware_info)
    IIKO_API_LOGIN, IIKO_APP_ID, IIKO_CLIENT_SECRET  ключи iiko (касса): меню iiko в приложении официанта
    IIKO_ORDER_HALLS  залы iiko через запятую, куда официант может отправить заказ из приложения (например «Тест»).
                    Пусто — заказы в iiko не отправляются. Подробности в cabinet/iiko.py.
"""

import array
import asyncio
import base64
import collections
import contextvars
import copy
import datetime
import hashlib
import hmac
import json
import math
import os
import random
import re
import socket
import sqlite3
import sys
import time
import wave
from http import HTTPStatus
from urllib.parse import parse_qs, urlparse

import grpc
import websockets

try:
    import feedback                  # отзывы гостей: хранение и ежедневный отчёт собственнику
    from feedback import save_feedback
except ImportError:
    # старое автообновление ставит только известные ему файлы: пока feedback.py не доехал, отзывы просто пишутся
    feedback = None

    def save_feedback(table, text, source):
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "table": str(table), "text": text, "source": source}
        try:
            folder = os.path.join(os.path.dirname(os.path.abspath(SESSIONS_FILE)), "feedback")
            os.makedirs(folder, exist_ok=True)
            with open(os.path.join(folder, time.strftime("%Y-%m-%d") + ".jsonl"), "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except OSError as err:
            log("Не удалось сохранить отзыв:", err)
from llm import YandexLLM, GigaChatLLM, spoken_limit, check_chat, trim_spoken
from menu_logic import Assistant, load_menu, load_venue, welcome_text, tokens, has_word, REQUEST_VERBS, tts_markup, \
    TTS_PAUSE, APPROVE_WORDS, WINE_CATEGORY, action, portions
try:
    import staff_voice           # рация официантов
except ImportError:              # автообновление копирует новый файл только со следующей версии своего списка
    staff_voice = None

STT_ENDPOINT = "stt.api.cloud.yandex.net:443"
TTS_ENDPOINT = "tts.api.cloud.yandex.net:443"

HOST = os.environ.get("HOST", "0.0.0.0")
PORT = int(os.environ.get("PORT", "8765"))
MENU_FILE = os.environ.get("MENU_FILE", "menu.xlsx")
if os.path.basename(MENU_FILE) == "menu_test.xlsx" and \
        os.path.exists(os.path.join(os.path.dirname(MENU_FILE), "menu.xlsx")):
    # в старых настройках сервера указано учебное меню; рядом уже лежит настоящее — работаем по нему
    MENU_FILE = os.path.join(os.path.dirname(MENU_FILE), "menu.xlsx")
VOICE = os.environ.get("VOICE", "alena")
VOICE_ROLE = os.environ.get("VOICE_ROLE", "neutral")
TTS_SPEED = os.environ.get("TTS_SPEED", "")
USE_TTS = os.environ.get("USE_TTS", "1") != "0"
TTS_RATE = int(os.environ.get("TTS_RATE", "16000"))
SERVER_TOKEN = os.environ.get("SERVER_TOKEN", "")
DEVICE_TOKEN = os.environ.get("DEVICE_TOKEN", "") or SERVER_TOKEN
WAITER_TOKEN = os.environ.get("WAITER_TOKEN", "") or SERVER_TOKEN
ADMIN_TOKEN = os.environ.get("ADMIN_TOKEN", "")      # панель «Платы»: команды платам
AUTH_ON = bool(DEVICE_TOKEN or WAITER_TOKEN)
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")
# что разрешено только официанту
WAITER_ONLY = {"seat", "new_guests", "request_done", "request_take", "history", "push_subscribe", "push_unsubscribe",
               "watch_login", "watch_logout", "iiko_menu", "iiko_order", "iiko_orders", "app_login", "app_set_pin",
               "voice_start", "voice_end", "staff_text", "staff_route", "staff_audio", "staff_recall", "staff_history"}


def connection_path(ws, path=None):
    """Адрес, по которому подключился клиент (с ?token=...), для старой и новой версии websockets."""
    if path:
        return path
    req = getattr(ws, "request", None)
    if req is not None and getattr(req, "path", None):
        return req.path
    return getattr(ws, "path", "") or ""


def token_rights(path):
    """Возвращает 'admin', 'waiter', 'device', 'tester' или None (пароль не подошёл)."""
    if not AUTH_ON:
        return "waiter"
    q = parse_qs(urlparse(path).query)
    tok = (q.get("token") or [""])[0]
    if ADMIN_TOKEN and hmac.compare_digest(tok.encode(), ADMIN_TOKEN.encode()):
        return "admin"      # панель «Платы»
    if WAITER_TOKEN and hmac.compare_digest(tok.encode(), WAITER_TOKEN.encode()):
        return "waiter"
    if DEVICE_TOKEN and hmac.compare_digest(tok.encode(), DEVICE_TOKEN.encode()):
        return "device"
    if LOGS_TOKEN and hmac.compare_digest(tok.encode(), LOGS_TOKEN.encode()):
        return "tester"     # проверка ответов текстом: заявки официанту не уходят, голоса нет
    return None
API_KEY = os.environ.get("YC_API_KEY", "")
USE_LLM = os.environ.get("LLM", "0") == "1"
FOLDER_ID = os.environ.get("YC_FOLDER_ID", "")
LLM_MODEL = os.environ.get("LLM_MODEL", "yandexgpt-lite/latest")
LLM_UNDERSTAND = os.environ.get("LLM_UNDERSTAND", "1") != "0"
LLM_REPHRASE = os.environ.get("LLM_REPHRASE", "0") == "1"
LLM_WAITER = os.environ.get("LLM_WAITER", "1") != "0"           # отвечать о блюдах живо, как официант
WAITER_VARIANTS = int(os.environ.get("WAITER_VARIANTS", "3"))   # сколько вариантов одного ответа сохранять
HISTORY_FOR_LLM = int(os.environ.get("HISTORY_FOR_LLM", "15"))   # сколько последних реплик стола видит модель
SESSIONS_FILE = os.environ.get("SESSIONS_FILE", "table_sessions.json")
DATA_DIR = os.path.dirname(os.path.abspath(SESSIONS_FILE))
TTS_MARKUP_MAX = 220      # длина одного запроса озвучки с паузами sil<[...]> (у Яндекса предел ~230)
TTS_CACHE_DIR = os.environ.get("TTS_CACHE_DIR", os.path.join(DATA_DIR, "tts_cache"))
USAGE_FILE = os.environ.get("USAGE_FILE", os.path.join(DATA_DIR, "usage.json"))
# Платное распознавание включается только когда в звуке появилась речь.
# Для устройств со своим детектором голоса (ESP-SR, "vad": true) звук и так приходит только во время речи.
SPEECH_GATE_DBFS = float(os.environ.get("SPEECH_GATE_DBFS", "-42"))   # громкость, с которой считаем «говорят»
PREROLL_S = 0.4          # столько звука до начала речи сохраняем, чтобы не обрезать первое слово
MAX_WAIT_S = 20          # дольше речь не ждём
REPHRASE_INTENTS = {"price", "weight", "recommend", "availability", "dish_info"}
# ответы, которые официант-модель пересказывает живым языком (про аллергены и заказы: только шаблон, без фантазий)
WAITER_INTENTS = {"story", "composition", "cooking", "recommend", "dish_info", "price", "weight", "availability"}
WAITER_FILE = os.path.join(DATA_DIR, "waiter_phrases.json")
# «разговорная» Катя: модели по ключу (LLM_CHAT для гостей, поле "chat" на тестовых столах)
CHAT_MODELS = {"lite": "yandexgpt-lite/latest", "pro": "yandexgpt-5-pro", "pro-rc": "yandexgpt-5.1", "pro51": "yandexgpt-5.1",
               "alice": "aliceai-llm", "flash": "aliceai-llm-flash", "qwen": "qwen3.6-35b-a3b", "eco51": "yandexgpt-5.1", "free51": "yandexgpt-5.1", "deepseek": "deepseek-v4.1-flash",
               "giga-lite": "GigaChat-2", "giga-pro": "GigaChat-2-Pro", "giga-max": "GigaChat-2-Max",
               "giga-ultra": "GigaChat-3-Ultra"}
giga = None   # GigaChat: только если в /etc/waiter/env есть GIGACHAT_AUTH_KEY
# разговорная Катя для всех столов: ключ из CHAT_MODELS; off = старая схема (правила + пересказ моделью)
CHAT_LIVE = os.environ.get("LLM_CHAT", "free51").strip().lower()
CHAT_USAGE_FILE = os.path.join(DATA_DIR, "chat_usage.json")   # сколько токенов потрачено (бесплатный запас GigaChat)
CHAT_PAUSE_S = 3600      # модель сказала «кончились токены / нет доступа»: час работаем по старой схеме
# экономный режим (ключи eco*): модель не зовём, если правила ответили уверенно
CHAT_ECO_ALWAYS = {"cart_order", "order", "order_cancel", "order_dup", "order_clarify", "orders", "call_waiter", "bill", "bill_offer",
                   "pay_help", "bye", "goodbye", "thanks", "decline", "review", "review_wait", "allergy",
                   "about", "sound_check", "tech", "venue", "no_drinks", "service",
                   "complaint", "relay_ask", "tips", "modify"}
# про конкретное блюдо: уверенно, только если ответ про то блюдо, которое гость назвал в этой фразе
CHAT_ECO_DISH = {"price", "weight", "story", "dish_info", "composition", "cooking", "cook_time", "availability",
                 "wine_pairing", "compare", "contains"}
# свободный разговор (ключи free*): модель ведёт разговор сама, правила оформляют заказ и проверяют аллергены;
# эти ответы правил остаются как есть, модель не зовём
FREE_KEEP = {"orders", "call_waiter", "bill", "bill_offer", "pay_help", "bye", "goodbye", "thanks", "decline", "review",
             "review_wait", "sound_check", "tech", "tips", "complaint", "relay_ask", "service", "repeat"}
FREE_ORDERISH = {"order", "order_clarify", "cart_order", "order_dup", "order_cancel", "modify"}
# Катя ничего не делает сама и не знает того, чего нет в меню
FREE_BANNED = ("уточню", "сообщу", "добавим", "добавлю", "сделаем", "передам", "скажу официант", "предупрежу", "организуем", "будут готов", "будет готов",
               "в ближайшее время", "обсудить с повар")
_chat_busy = {}          # модель -> идёт запрос (у бесплатного GigaChat один запрос за раз)
_chat_off_until = [0.0]
UNHEARD_DIR = os.path.join(DATA_DIR, "unheard")      # звук фраз, в которых Яндекс не нашёл слов (для разбора)
SAVE_UNHEARD = int(os.environ.get("SAVE_UNHEARD", "20"))   # сколько последних таких фраз хранить; 0 = не хранить
DIALOG_DIR = os.path.join(DATA_DIR, "dialogs")        # журнал разговоров: один файл .jsonl на день, только текст
DIALOG_DAYS = int(os.environ.get("DIALOG_DAYS", "14"))   # сколько дней хранить; 0 = не вести журнал
LOGS_TOKEN = os.environ.get("LOGS_TOKEN", "")           # ключ, по которому журнал можно прочитать через /logs
LOGS_MAX_LINES = 3000                                   # больше строк за один запрос не отдаём
_dialog_day = [""]


def dialog_log(table, kind, **fields):
    """Одна строка журнала: что сказал гость, что ответил помощник. Звук не пишется.
    Файлы старше DIALOG_DAYS дней удаляются сами."""
    if DIALOG_DAYS <= 0:
        return
    day = time.strftime("%Y-%m-%d")
    rec = {"time": time.strftime("%H:%M:%S"), "table": str(table), "kind": kind}
    rec.update({k: v for k, v in fields.items() if v not in (None, "")})
    try:
        os.makedirs(DIALOG_DIR, exist_ok=True)
        with open(os.path.join(DIALOG_DIR, day + ".jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        if _dialog_day[0] != day:
            _dialog_day[0] = day
            old = time.strftime("%Y-%m-%d", time.localtime(time.time() - DIALOG_DAYS * 86400))
            for name in os.listdir(DIALOG_DIR):
                if name.endswith(".jsonl") and name[:10] <= old:
                    os.remove(os.path.join(DIALOG_DIR, name))
    except OSError as err:
        log("Не удалось записать журнал разговоров:", err)


def chat_usage_load():
    try:
        with open(CHAT_USAGE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def chat_usage_add(model_key, usage, error=""):
    """Счётчик для разговорной схемы: всего и по дням. Читается через /logs?usage=1."""
    u = chat_usage_load()
    m = u.setdefault(model_key, {"since": time.strftime("%Y-%m-%d"), "tokens": 0, "calls": 0, "errors": 0, "days": {}})
    day = m["days"].setdefault(time.strftime("%Y-%m-%d"), {"tokens": 0, "calls": 0, "errors": 0})
    tok = int((usage or {}).get("total_tokens") or 0)
    for x in (m, day):
        x["tokens"] += tok
        x["calls"] += 1
        x["errors"] += 1 if error else 0
    if error:
        m["last_error"] = f"{time.strftime('%Y-%m-%d %H:%M')} {error[:200]}"
    else:
        m["last_ok"] = time.strftime("%Y-%m-%d %H:%M")
    for d in sorted(m["days"])[:-60]:
        del m["days"][d]
    try:
        with open(CHAT_USAGE_FILE + ".tmp", "w", encoding="utf-8") as f:
            json.dump(u, f, ensure_ascii=False, indent=1)
        os.replace(CHAT_USAGE_FILE + ".tmp", CHAT_USAGE_FILE)
    except OSError as err:
        log("Не удалось записать счётчик токенов:", err)


def logs_response(path, headers):
    """GET /logs?key=КЛЮЧ[&days=N][&table=5][&format=json]: журнал разговоров, только чтение.
    Ключ можно передать и заголовком X-Logs-Key или Authorization: Bearer КЛЮЧ."""
    q = parse_qs(urlparse(path).query)
    key = (q.get("key") or [""])[0] or headers.get("X-Logs-Key", "") or \
        headers.get("Authorization", "").removeprefix("Bearer ").strip()
    if not LOGS_TOKEN or not hmac.compare_digest(key.encode(), LOGS_TOKEN.encode()):
        return HTTPStatus.FORBIDDEN, "text/plain; charset=utf-8", "forbidden".encode()
    try:
        days = max(1, min(int((q.get("days") or ["1"])[0]), max(DIALOG_DAYS, 1)))
    except ValueError:
        days = 1
    if (q.get("usage") or [""])[0]:
        u = dict(chat_usage_load(), live=CHAT_LIVE, paused_until=time.strftime("%Y-%m-%d %H:%M",
                 time.localtime(_chat_off_until[0])) if _chat_off_until[0] > time.time() else "")
        return HTTPStatus.OK, "application/json; charset=utf-8", json.dumps(u, ensure_ascii=False, indent=1).encode()
    table = (q.get("table") or [""])[0]
    want = [time.strftime("%Y-%m-%d", time.localtime(time.time() - i * 86400)) for i in range(days - 1, -1, -1)]
    rows = []
    for day in want:
        try:
            with open(os.path.join(DIALOG_DIR, day + ".jsonl"), encoding="utf-8") as f:
                for line in f:
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    if not table or rec.get("table") == table:
                        rows.append(dict(rec, day=day))
        except OSError:
            pass
    rows = rows[-LOGS_MAX_LINES:]
    if (q.get("format") or [""])[0] == "json":
        return HTTPStatus.OK, "application/json; charset=utf-8", json.dumps(rows, ensure_ascii=False).encode()
    out = [f"Журнал разговоров за {days} дн. (время сервера), строк: {len(rows)}"]
    day = ""
    for r in rows:
        if r["day"] != day:
            day = r["day"]
            out.append(f"\n=== {day}")
        head = f"{r['time']} стол {r.get('table')}"
        if r["kind"] == "reply":
            how = "+".join(x for x in (r.get("intent"), r.get("via")) if x)
            src = " (текстом)" if r.get("src") == "text" else ""
            out.append(f"{head}  гость{src}: {r.get('guest', '')}")
            out.append(f"{' ' * len(head)}  помощник [{how}]: {r.get('reply', '')}")
        else:
            out.append(f"{head}  [{r['kind']}] {r.get('note', '')} {r.get('reply', '')}".rstrip())
    return HTTPStatus.OK, "text/plain; charset=utf-8", "\n".join(out).encode()


def save_unheard(table, pcm, rate):
    """Сохраняет нераспознанную фразу в WAV, чтобы её можно было послушать. Хранит SAVE_UNHEARD последних."""
    if SAVE_UNHEARD <= 0 or not pcm:
        return ""
    try:
        os.makedirs(UNHEARD_DIR, exist_ok=True)
        name = os.path.join(UNHEARD_DIR, time.strftime("%Y%m%d-%H%M%S") + f"-stol{table}.wav")
        with wave.open(name, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(bytes(pcm))
        files = sorted(f for f in os.listdir(UNHEARD_DIR) if f.endswith(".wav"))
        for f in files[:-SAVE_UNHEARD]:
            os.remove(os.path.join(UNHEARD_DIR, f))
        return name
    except OSError as err:
        log("Не удалось сохранить нераспознанный звук:", err)
        return ""

GREETING = "Чем вам помочь?"
FOLLOWUP_PROMPT = os.environ.get("FOLLOWUP_PROMPT", "Я ещё могу вам чем-то помочь?")
FAREWELL = os.environ.get("FAREWELL", "Хорошо. Если понадоблюсь, просто коснитесь светильника.")
LISTEN_AGAIN = "Слушаю вас."
SILENCE_S = float(os.environ.get("SILENCE_S", "6"))          # сколько ждать, пока гость заговорит
# плата с ESP-SR сама решает, что гость молчит, и присылает «end» без звука. Её часы идут позже наших:
# сначала до неё доходит и проигрывается «Чем вам помочь?», а при слабом Wi-Fi звук ещё и опаздывает.
# Поэтому для неё сервер ждёт дольше и не обрывает ход прощанием, пока плата ещё слушает гостя.
VAD_EXTRA_S = float(os.environ.get("VAD_EXTRA_S", "10"))
MAX_TURNS = int(os.environ.get("MAX_TURNS", "10"))           # максимум вопросов за одно нажатие
GOODBYE_WORDS = {"нет", "неа", "спасибо", "ничего", "все", "всё", "хватит", "достаточно", "пока", "благодарю",
                 "стоп", "отбой", "свидания"}
GOODBYE_FILLER = {"не", "надо", "нужно", "больше", "пожалуйста", "а", "ну", "вот", "уже", "так", "большое", "вам", "нам",
                  "хорошо", "ладно", "отлично", "понятно", "ясно", "окей", "ок", "супер", "все", "понял", "поняла",
                  "да", "вроде", "наверное", "пожалуй", "думаю", "пока", "что", "сейчас", "ничего", "до"}
YES_ONLY = {"да", "ага", "угу", "можете", "можешь", "можно", "давайте", "давай", "конечно", "есть", "хочу", "хотим"}
NOT_HEARD = "Простите, не расслышала. Повторите, пожалуйста."
NOT_HEARD_MIN_BYTES = 16000   # 0,5 с речи (16 кГц, 16 бит): гость точно что-то сказал
SHORT_NOISE_BYTES = int(float(os.environ.get("SHORT_NOISE_S", "2")) * 32000)   # короче и без слов: скорее шум,
                                                                             # молча слушаем дальше
WAITER_HINTS = ("официант", "позов", "позв", "зови", "вызов", "вызва", "подойд", "подойт", "человек", "администратор",
                "менеджер", "счет", "счёт")


def words(text):
    return [w for w in text.lower().replace("ё", "е").replace(",", " ").replace(".", " ").replace("!", " ")
            .replace("?", " ").split() if w]


def is_goodbye(text):
    w = words(text)
    return bool(w) and any(x in GOODBYE_WORDS for x in w) and all(x in GOODBYE_WORDS | GOODBYE_FILLER for x in w)


def is_repeat(text):
    """«Повтори», «что ты сказала?», «не расслышал» — просьба повторить прошлый ответ."""
    t = " ".join(words(text))
    w = t.split()
    return any(x.startswith("повтор") for x in w) or "что ты сказал" in t or "что вы сказал" in t or \
        ("расслыш" in t and len(w) <= 5) or (t in ("что", "а что", "чего", "не понял", "не поняла", "еще раз"))


def is_yes_only(text):
    w = words(text)
    return bool(w) and all(x in YES_ONLY | GOODBYE_FILLER for x in w) and any(x in YES_ONLY for x in w)


# Планшет с Катей (katya-app): гость отмечает блюда «Нравится», они копятся в корзине стола (сообщение "cart"),
# а фраза «всё, я сделал весь заказ» отправляет корзину официанту одной заявкой.
CART_DONE = ("весь заказ", "все заказал", "все заказали", "заказ сделал", "сделал заказ", "сделали заказ",
             "заказ готов", "это все", "больше ничего", "оформляй", "оформите", "оформи заказ")


def is_cart_done(text):
    t = " ".join(words(text))
    if t in ("все", "все спасибо", "на этом все", "пока все", "вот и все"):
        return True
    if any(p in t for p in CART_DONE):
        return True
    return "заказ" in t and any(x.startswith("отправ") or x.startswith("передай") or x.startswith("передав")
                                  for x in t.split())


def cart_line(cart):
    return ", ".join(f"{c['name']} × {c['qty']}" if c.get("qty", 1) > 1 else c["name"] for c in cart)


def cart_reply(state):
    """Корзина с планшета уходит официанту одной заявкой."""
    cart = state.pop("cart", [])
    line = cart_line(cart)
    r = type("R", (), {})()
    r.intent = "cart_order"
    r.text = f"Отправила официанту ваш заказ: {line}. Он подойдёт, всё уточнит, и заказ уйдёт на кухню."
    r.actions = [{"type": "order", "text": line,
                  "items": [{"name": c["name"], "qty": c.get("qty", 1), "notes": []} for c in cart]}]
    r.ask_review = False
    r.dish_ids = [c["id"] for c in cart]
    return r


def reply_dishes(reply, limit=3):
    """Блюда, о которых ответ (для фото на планшете): названные в тексте ответа, иначе — из правил."""
    text = (getattr(reply, "text", "") or "").lower().replace("ё", "е")
    found = []
    for d in bot.dishes:
        i = text.find(d.name.lower().replace("ё", "е"))
        if i >= 0:
            found.append((i, d.id))
    ids = [i for _, i in sorted(found)]
    if not ids and getattr(reply, "intent", "") not in ("chat", "cart_order"):
        ids = list(getattr(reply, "dish_ids", None) or [])
    out = []
    for i in ids:
        d = bot.by_id.get(i)
        if d and all(o["id"] != i for o in out):
            out.append({"id": i, "name": d.name, "price": d.price, "category": d.category})
    return out[:limit]
AUDIO_FRAME = 4096  # байт в одном сообщении со звуком


def log(*args):
    print(time.strftime("%H:%M:%S"), *args, flush=True)


# --------------------------------------------------------------------------
# Яндекс: распознавание и озвучка
# --------------------------------------------------------------------------

class Yandex:
    def __init__(self):
        self.enabled = bool(API_KEY)
        self.tts_cache = {}
        if not self.enabled:
            return
        from yandex.cloud.ai.stt.v3 import stt_pb2, stt_service_pb2_grpc
        from yandex.cloud.ai.tts.v3 import tts_pb2, tts_service_pb2_grpc
        self.stt_pb2, self.tts_pb2 = stt_pb2, tts_pb2
        creds = grpc.ssl_channel_credentials()
        self.stt_stub = stt_service_pb2_grpc.RecognizerStub(grpc.aio.secure_channel(STT_ENDPOINT, creds))
        self.tts_stub = tts_service_pb2_grpc.SynthesizerStub(grpc.aio.secure_channel(TTS_ENDPOINT, creds))
        self.md = (("authorization", f"Api-Key {API_KEY}"),)

    # ---- STT ----
    def stt_options(self, rate_hz):
        p = self.stt_pb2
        return p.StreamingOptions(
            recognition_model=p.RecognitionModelOptions(
                audio_format=p.AudioFormatOptions(
                    raw_audio=p.RawAudio(
                        audio_encoding=p.RawAudio.LINEAR16_PCM,
                        sample_rate_hertz=rate_hz,
                        audio_channel_count=1,
                    )
                ),
                text_normalization=p.TextNormalizationOptions(
                    text_normalization=p.TextNormalizationOptions.TEXT_NORMALIZATION_ENABLED,
                    profanity_filter=False,
                    literature_text=False,
                ),
                language_restriction=p.LanguageRestrictionOptions(
                    restriction_type=p.LanguageRestrictionOptions.WHITELIST,
                    language_code=["ru-RU"],
                ),
                audio_processing_type=p.RecognitionModelOptions.REAL_TIME,
            )
        )

    async def recognize(self, queue, rate_hz, on_partial, on_final, silence_s=None, gate=True):
        """Читает звук из queue (None = конец), возвращает итоговый текст.
        Распознавание Яндекса (платное) включается только когда пришла речь:
          gate=True  — сервер сам ищет речь по громкости (телефон, старая прошивка ESP32);
          gate=False — устройство уже отправляет только речь (ESP-SR), первый же кусок звука и есть речь.
        silence_s: если за это время гость не начал говорить, возвращается пустая строка, ничего не оплачено."""
        p = self.stt_pb2
        loop = asyncio.get_running_loop()
        deadline = loop.time() + (silence_s or MAX_WAIT_S) + (0 if gate else VAD_EXTRA_S)
        preroll_bytes = int(rate_hz * 2 * PREROLL_S)
        pre = collections.deque()
        pre_size = 0
        first = None
        while first is None:
            remaining = deadline - loop.time()
            if remaining <= 0:
                usage.stt_skipped()
                return ""
            try:
                chunk = await asyncio.wait_for(queue.get(), remaining)
            except asyncio.TimeoutError:
                usage.stt_skipped()
                return ""
            if chunk is None:
                usage.stt_skipped()
                return ""
            if not gate or chunk_dbfs(chunk) > SPEECH_GATE_DBFS:
                first = list(pre) + [chunk]
                break
            pre.append(chunk)
            pre_size += len(chunk)
            while pre and pre_size > preroll_bytes:
                pre_size -= len(pre.popleft())

        sent = {"bytes": 0}

        async def requests():
            yield p.StreamingRequest(session_options=self.stt_options(rate_hz))
            for c in first:
                sent["bytes"] += len(c)
                yield p.StreamingRequest(chunk=p.AudioChunk(data=c))
            while True:
                chunk = await queue.get()
                if chunk is None:
                    return
                sent["bytes"] += len(chunk)
                yield p.StreamingRequest(chunk=p.AudioChunk(data=chunk))

        finals = []
        normalized = []
        call = self.stt_stub.RecognizeStreaming(requests(), metadata=self.md)
        async for resp in call:
            ev = resp.WhichOneof("Event")
            if ev == "partial" and resp.partial.alternatives:
                await on_partial(resp.partial.alternatives[0].text)
            elif ev == "final" and resp.final.alternatives:
                text = resp.final.alternatives[0].text
                if not text.strip():
                    continue
                finals.append(text)
                await on_final(text)
                queue.put_nowait(None)  # фраза закончилась: закрываем отправку звука
            elif ev == "final_refinement":
                alts = resp.final_refinement.normalized_text.alternatives
                if alts:
                    normalized.append(alts[0].text)
        seconds = sent["bytes"] / (rate_hz * 2)
        usage.stt(seconds)
        log(f"   распознавание: {seconds:.1f} с звука; {usage.today_text()}")
        return " ".join(normalized or finals).strip()

    async def recognize_pcm(self, pcm, rate_hz):
        """Голосовое сообщение рации целиком (PCM 16 бит моно): весь текст, все фразы, а не только первая."""
        p = self.stt_pb2
        step = rate_hz * 2 // 5          # куски по 0,2 с

        async def requests():
            yield p.StreamingRequest(session_options=self.stt_options(rate_hz))
            for i in range(0, len(pcm), step):
                yield p.StreamingRequest(chunk=p.AudioChunk(data=pcm[i:i + step]))

        finals, normalized = [], []
        async for resp in self.stt_stub.RecognizeStreaming(requests(), metadata=self.md):
            ev = resp.WhichOneof("Event")
            if ev == "final" and resp.final.alternatives and resp.final.alternatives[0].text.strip():
                finals.append(resp.final.alternatives[0].text)
            elif ev == "final_refinement" and resp.final_refinement.normalized_text.alternatives:
                normalized.append(resp.final_refinement.normalized_text.alternatives[0].text)
        usage.stt(len(pcm) / (rate_hz * 2))
        return " ".join(normalized or finals).strip()

    # ---- TTS ----
    def _cache_path(self, text):
        key = hashlib.sha1(f"{VOICE}|{VOICE_ROLE}|{TTS_SPEED}|{TTS_RATE}|{text}".encode("utf-8")).hexdigest()
        return os.path.join(TTS_CACHE_DIR, key + ".pcm")

    async def synthesize(self, text):
        """Возвращает звук PCM 16 бит, моно, TTS_RATE Гц.
        Каждую фразу озвучиваем у Яндекса один раз и сохраняем на диск: повторные ответы бесплатны."""
        text = tts_markup(text)     # паузы между пунктами перечисления
        if text in self.tts_cache:
            usage.tts(len(text), cached=True)
            return self.tts_cache[text]
        path = self._cache_path(text)
        try:
            with open(path, "rb") as f:
                audio = f.read()
            if len(self.tts_cache) < 200:
                self.tts_cache[text] = audio
            usage.tts(len(text), cached=True)
            return audio
        except OSError:
            pass
        audio = await self._synth_parts(text)
        if len(self.tts_cache) < 200:
            self.tts_cache[text] = audio
        usage.tts(len(text), cached=False)
        try:
            os.makedirs(TTS_CACHE_DIR, exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "wb") as f:
                f.write(audio)
            os.replace(tmp, path)
        except OSError as err:
            log("Не удалось сохранить озвучку на диск:", err)
        return audio

    async def _synth_parts(self, text):
        """С разметкой пауз Яндекс берёт не больше ~230 символов (unsafe_mode тогда не помогает, «Too long text»):
        длинное перечисление озвучиваем кусками по паузам и склеиваем, между кусками своя тишина."""
        if len(text) <= TTS_MARKUP_MAX or TTS_PAUSE not in text:
            return await self._synth(text, VOICE, VOICE_ROLE, TTS_SPEED)
        chunks = []
        for piece in text.split(TTS_PAUSE):
            if chunks and len(chunks[-1]) + len(TTS_PAUSE) + len(piece) <= TTS_MARKUP_MAX:
                chunks[-1] += TTS_PAUSE + piece
            else:
                chunks.append(piece)
        gap = bytes(2 * int(TTS_RATE * 0.35))
        out = []
        for c in chunks:
            out.append(await self._synth(c, VOICE, VOICE_ROLE, TTS_SPEED))
        return gap.join(out)

    async def sample(self, text, voice, role="", speed=""):
        """Образец другого голоса для выбора (по ключу журнала): без сохранения на диск."""
        audio = await self._synth(text, voice, role, speed)
        usage.tts(len(text), cached=False)
        return audio

    async def _synth(self, text, voice, role, speed):
        p = self.tts_pb2
        hints = [p.Hints(voice=voice)]
        if role:
            hints.append(p.Hints(role=role))
        if speed:
            hints.append(p.Hints(speed=float(speed)))
        request = p.UtteranceSynthesisRequest(
            text=text,
            output_audio_spec=p.AudioFormatOptions(
                raw_audio=p.RawAudio(audio_encoding=p.RawAudio.LINEAR16_PCM, sample_rate_hertz=TTS_RATE)
            ),
            hints=hints,
            loudness_normalization_type=p.UtteranceSynthesisRequest.LUFS,
            unsafe_mode=len(text) > 250,
        )
        out = bytearray()
        async for resp in self.tts_stub.UtteranceSynthesis(request, metadata=self.md):
            out += resp.audio_chunk.data
        return bytes(out)


def chunk_dbfs(chunk):
    """Средняя громкость куска PCM16 в дБ относительно максимума."""
    a = array.array("h")
    a.frombytes(chunk[: len(chunk) // 2 * 2])
    if not a:
        return -120.0
    acc = 0
    for v in a:
        acc += v * v
    rms = math.sqrt(acc / len(a))
    return 20 * math.log10(rms / 32768) if rms > 0 else -120.0


class Usage:
    """Сколько потрачено на Яндекс за день: секунды и единицы распознавания (по 15 с), знаки озвучки."""

    def __init__(self, path):
        self.path = path
        try:
            with open(path, encoding="utf-8") as f:
                self.data = json.load(f)
        except (OSError, ValueError):
            self.data = {}

    def _day(self):
        d = time.strftime("%Y-%m-%d")
        return self.data.setdefault(d, {"stt_sessions": 0, "stt_seconds": 0.0, "stt_units": 0,
                                        "stt_skipped_silence": 0, "tts_requests": 0, "tts_chars": 0,
                                        "tts_from_cache": 0})

    def stt(self, seconds):
        d = self._day()
        d["stt_sessions"] += 1
        d["stt_seconds"] = round(d["stt_seconds"] + seconds, 1)
        d["stt_units"] += max(1, math.ceil(seconds / 15))
        self.save()

    def stt_skipped(self):
        self._day()["stt_skipped_silence"] += 1
        self.save()

    def tts(self, chars, cached):
        d = self._day()
        if cached:
            d["tts_from_cache"] += 1
        else:
            d["tts_requests"] += 1
            d["tts_chars"] += chars
        self.save()

    def today_text(self):
        d = self._day()
        rub = (d["stt_units"] + d["tts_requests"]) * 0.1626
        return (f"сегодня: распознавание {d['stt_units']} ед. ({d['stt_seconds']} с), тишина без оплаты "
                f"{d['stt_skipped_silence']} раз, озвучка {d['tts_requests']} запр. (из сохранённых {d['tts_from_cache']}), "
                f"примерно {rub:.2f} ₽")

    def save(self):
        tmp = self.path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)
        except OSError:
            pass


usage = Usage(USAGE_FILE)


def explain_grpc_error(err):
    code = err.code()
    if code == grpc.StatusCode.UNAUTHENTICATED:
        return "ключ не принят: проверьте YC_API_KEY (целиком ли скопирован секрет, не удалён ли ключ)"
    if code == grpc.StatusCode.PERMISSION_DENIED:
        return ("нет прав: сервисному аккаунту нужны роли ai.speechkit-stt.user (распознавание) "
                "и ai.speechkit-tts.user (озвучка) на каталог")
    return f"{code.name}: {err.details()}"


# --------------------------------------------------------------------------
# Сервер
# --------------------------------------------------------------------------

yandex = None
llm = None


# --------------------------------------------------------------------------
# Память столов: живёт, пока официант не отметит новых гостей
# --------------------------------------------------------------------------

SEAT_IDLE = 3 * 3600   # столько секунд тишины за столом = новые гости


class TableSessions:
    """Для каждого стола: состояние диалога (последнее блюдо, аллергии, заказы) и история реплик.
    Сохраняется в файл, поэтому переживает перезапуск сервера. Голос не хранится, только текст."""

    def __init__(self, path):
        self.path = path
        self.data = {}
        try:
            with open(path, encoding="utf-8") as f:
                self.data = json.load(f)
        except (OSError, ValueError):
            self.data = {}

    def get(self, table):
        key = str(table)
        old = self.data.get(key)
        if old and time.time() - old.get("last_ts", time.time()) > SEAT_IDLE:
            # стол молчал несколько часов: это уже другие гости, даже если официант не отметил посадку
            # (иначе «отзыв уже спрашивали» и заказы остаются от вчерашних гостей)
            self.data.pop(key, None)
            guest_table_reset(key)
        if key not in self.data:
            self.data[key] = {"started": time.strftime("%Y-%m-%d %H:%M:%S"), "state": {}, "history": []}
        return self.data[key]

    def add(self, table, heard, reply):
        sess = self.get(table)
        sess["history"].append({"time": time.strftime("%H:%M:%S"), "guest": heard,
                                "intent": reply.intent, "reply": reply.text})
        sess["last_ts"] = time.time()
        self.save()

    def reset(self, table):
        self.data.pop(str(table), None)
        self.save()
        guest_table_reset(str(table))

    def save(self):
        tmp = self.path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)
        except OSError as err:
            log("Не удалось сохранить память столов:", err)


# --------------------------------------------------------------------------
# Рестораны из кабинета (cabinet/): меню, ключи плат, коды официантов
# --------------------------------------------------------------------------
# Кабинет хранит всё в своей базе SQLite; сервер только читает её. Если кабинета нет, всё работает по-старому.
# Стол внутри сервера называется ключом: у «старого» ресторана (тот, к которому относятся общие пароли
# DEVICE_TOKEN и WAITER_TOKEN, — первый созданный в кабинете или CABINET_LEGACY_ID) это просто номер, «5»,
# как раньше (память столов, журналы, панель «Платы» не меняются); у остальных ресторанов — «r2-5».
# Официанту ключ не показывается: он видит и присылает номер стола своего ресторана.
CABINET_DB = os.environ.get("CABINET_DB", os.path.join(DATA_DIR, "cabinet", "cabinet.db"))
CABINET_LEGACY_ID = os.environ.get("CABINET_LEGACY_ID", "")
CABINET_CACHE_S = 5          # так часто перечитываем, какое меню включено в кабинете
TABLE_KEY_RE = re.compile(r"^r(\d+)-(.+)$")


class Cabinet:
    def __init__(self, path):
        self.path = path
        self._legacy = (0, None)

    def q(self, sql, *args):
        """Строки из базы кабинета; нет базы или ошибка — пустой список (сервер работает по-старому)."""
        if not os.path.exists(self.path):
            return []
        try:
            con = sqlite3.connect("file:%s?mode=ro" % self.path, uri=True, timeout=2)
            try:
                con.row_factory = sqlite3.Row
                return [dict(r) for r in con.execute(sql, args).fetchall()]
            finally:
                con.close()
        except sqlite3.Error as err:
            log("Кабинет: не читается база", self.path, err)
            return []

    def legacy_rid(self):
        """Ресторан, к которому относятся общие пароли и старые платы."""
        if CABINET_LEGACY_ID.isdigit():
            return int(CABINET_LEGACY_ID)
        at, rid = self._legacy
        if time.time() - at > CABINET_CACHE_S:
            rows = self.q("SELECT MIN(id) AS id FROM restaurants")
            rid = rows[0]["id"] if rows else None
            self._legacy = (time.time(), rid)
        return rid

    def device(self, token):
        rows = self.q("SELECT restaurant_id, number FROM tables WHERE device_key_hash = ?",
                      hashlib.sha256(token.encode()).hexdigest())
        return rows[0] if rows else None

    def waiter(self, token):
        code = "".join(ch for ch in token.upper() if ch.isalnum())
        code = code[:4] + "-" + code[4:] if len(code) == 8 else code
        rows = self.q("SELECT id, restaurant_id, name FROM waiters WHERE code_hash = ? AND active = 1",
                      hashlib.sha256(code.encode()).hexdigest())
        return rows[0] if rows else None

    def table_numbers(self, rid):
        """Все столы ресторана из кабинета (номера), для страницы официанта."""
        nums = [r["number"] for r in self.q("SELECT number FROM tables WHERE restaurant_id = ?", rid)]
        return sorted(nums, key=lambda x: (len(x), x))

    def waiter_by_pin(self, rid, pin):
        """PIN, который официант вводит на общих часах ресторана (выдаётся в кабинете)."""
        rows = self.q("SELECT id, restaurant_id, name FROM waiters WHERE restaurant_id = ? AND pin_hash = ? AND active = 1",
                      rid, hashlib.sha256(("pin:%s:%s" % (rid, pin)).encode()).hexdigest())
        return rows[0] if rows else None

    def has_pin(self, wid):
        rows = self.q("SELECT pin_hash IS NOT NULL AS p FROM waiters WHERE id = ?", wid)
        return bool(rows and rows[0]["p"])

    def set_waiter_pin(self, rid, wid, pin):
        """ПИН для входа в приложение (и на часах): официант задаёт его сам после входа по личному коду.
        Единственная запись сервера в базу кабинета, только поле pin_hash. Возвращает False, если ПИН занят."""
        h = hashlib.sha256(("pin:%s:%s" % (rid, pin)).encode()).hexdigest()
        con = sqlite3.connect(self.path, timeout=5)
        try:
            with con:
                if con.execute("SELECT 1 FROM waiters WHERE restaurant_id = ? AND pin_hash = ? AND id != ?",
                               (rid, h, wid)).fetchone():
                    return False
                con.execute("UPDATE waiters SET pin_hash = ? WHERE id = ? AND restaurant_id = ?", (h, wid, rid))
            return True
        finally:
            con.close()

    def waiter_tables(self, wid):
        """Номера столов, закреплённых за официантом; пусто — все столы."""
        return {r["number"] for r in self.q("SELECT t.number FROM waiter_tables wt JOIN tables t ON t.id = wt.table_id "
                                            "WHERE wt.waiter_id = ?", wid)}

    def iiko_org(self, rid):
        """Ресторан iiko, с которым связан ресторан кабинета ("" — не связан)."""
        rows = self.q("SELECT iiko_org_id FROM restaurants WHERE id = ?", rid)
        return (rows[0]["iiko_org_id"] or "") if rows else ""

    def waiter_iiko_id(self, wid):
        """id сотрудника iiko, с которым связан работающий официант ("" — не из iiko или выключен)."""
        rows = self.q("SELECT iiko_id FROM waiters WHERE id = ? AND active = 1", wid)
        return (rows[0]["iiko_id"] or "") if rows else ""

    def waiter_by_iiko(self, rid, iiko_id):
        """Работающий официант ресторана, связанный с сотрудником iiko: {"id", "name"} или None."""
        rows = self.q("SELECT id, name FROM waiters WHERE restaurant_id = ? AND iiko_id = ? AND active = 1",
                      rid, iiko_id) if iiko_id else []
        return rows[0] if rows else None

    def iiko_tables(self, rid):
        """{номер стола в кабинете: id стола в iiko} — столы, перенесённые из iiko."""
        return {r["number"]: r["iiko_id"] for r in self.q("SELECT number, iiko_id FROM tables WHERE restaurant_id = ? "
                                                          "AND iiko_id IS NOT NULL AND iiko_id != ''", rid)}

    def restaurant(self, rid):
        rows = self.q("SELECT r.*, m.file AS menu_file FROM restaurants r "
                      "LEFT JOIN menus m ON m.restaurant_id = r.id AND m.active = 1 AND m.ok = 1 WHERE r.id = ?", rid)
        return rows[0] if rows else None


cabinet = Cabinet(CABINET_DB)
current_rid = contextvars.ContextVar("current_rid", default=None)   # ресторан текущего подключения
default_brain = None      # меню из MENU_FILE: если в кабинете меню не включено (или кабинета нет)
_brains = {}              # ресторан -> {"at", "file", "mtime", "brain"}


class Brain:
    def __init__(self, bot_, venue_):
        self.bot, self.venue = bot_, venue_


def load_brain(path):
    dishes = load_menu(path)
    b = Assistant(dishes)
    v = load_venue(path)
    v["menu_name"] = v.get("name", "")     # название из листа «Заведение» главнее названия в кабинете
    b.assistant_name = v.get("assistant") or "помощник"
    return Brain(b, v)


def brain_for(rid):
    """Меню и заведение ресторана: включённое в кабинете меню, иначе прежнее (MENU_FILE)."""
    if rid is None:
        return default_brain
    c = _brains.get(rid)
    if c and time.time() - c["at"] < CABINET_CACHE_S:
        return c["brain"]
    r = cabinet.restaurant(rid)
    path = os.path.join(os.path.dirname(CABINET_DB), "restaurants", str(int(rid)), r["menu_file"]) \
        if r and r.get("menu_file") else ""
    try:
        mtime = os.path.getmtime(path) if path else 0
    except OSError:
        mtime, path = 0, ""
    brain = c["brain"] if c and c["file"] == path and c["mtime"] == mtime else None
    if brain is None and path:
        try:
            brain = load_brain(path)
            log(f"Ресторан {rid}: меню из кабинета, {len(brain.bot.dishes)} блюд")
        except Exception as err:      # проверенное кабинетом меню не должно падать, но Катя важнее
            log(f"Ресторан {rid}: меню из кабинета не читается ({err}), работаю по прежнему меню")
            path, brain = "", None
    if brain is None:
        brain = default_brain if rid == cabinet.legacy_rid() else Brain(Assistant([]), {})
    elif r:
        # настройки из кабинета (перечитываются вместе с меню): имя помощника, название, приветствие
        if r.get("assistant"):
            brain.bot.assistant_name = r["assistant"]
            brain.venue["assistant"] = r["assistant"]
        brain.venue["name"] = brain.venue.get("menu_name") or r.get("name") or ""
        brain.venue["greeting"] = r.get("greeting") or ""
    _brains[rid] = {"at": time.time(), "file": path, "mtime": mtime, "brain": brain}
    return brain


def current_brain():
    rid = current_rid.get()
    return brain_for(rid if rid is not None else cabinet.legacy_rid())


class _CurrentBot:
    """bot.xxx — помощник того ресторана, с которым идёт разговор (по подключению)."""
    def __getattr__(self, name):
        return getattr(current_brain().bot, name)


bot = _CurrentBot()


class _CurrentVenue:
    def get(self, key, default=None):
        return current_brain().venue.get(key, default)

    def __getitem__(self, key):
        return current_brain().venue[key]


def seat_welcome():
    v = current_brain().venue
    return v.get("greeting") or welcome_text(v)


def identify(path):
    """Кто подключился: (права, ресторан, стол платы или None, имя официанта, id официанта в кабинете).
    Ключ платы из кабинета — плата конкретного стола; код официанта — официант своего ресторана;
    общие пароли (DEVICE_TOKEN, WAITER_TOKEN ...) — как раньше, «старый» ресторан."""
    tok = (parse_qs(urlparse(path).query).get("token") or [""])[0].strip()
    if tok and len(tok) <= 100:
        d = cabinet.device(tok)
        if d:
            return "device", d["restaurant_id"], d["number"], "", None
        w = cabinet.waiter(tok)
        if w:
            return "waiter", w["restaurant_id"], None, w["name"], w["id"]
    rights = token_rights(path)
    return rights, (cabinet.legacy_rid() if rights else None), None, "", None


def table_key(rid, number):
    number = str(number)
    if rid is None or rid == cabinet.legacy_rid():
        return number
    return f"r{rid}-{number}"


def key_rid(key):
    m = TABLE_KEY_RE.match(str(key))
    return int(m.group(1)) if m else cabinet.legacy_rid()


def key_number(key):
    m = TABLE_KEY_RE.match(str(key))
    return m.group(2) if m else str(key)


sessions = None
venue = _CurrentVenue()
devices = {}         # ключ стола -> {"ws": соединение устройства, "convo": состояние разговора}
fw_by_ws = {}        # соединение устройства -> версия его прошивки
waiters = set()      # соединения приложений официанта
waiter_rid = {}      # соединение официанта -> ресторан
open_requests = []   # заявки, которые официант ещё не отметил выполненными (table — ключ стола)
_req_counter = [0]
done_requests = []   # закрытые заявки смены для вкладки «История» (только в памяти: после перезапуска пусто)
HISTORY_MAX = 500          # закрытых заявок храним не больше
HISTORY_S = 16 * 3600      # и не старше смены
# Заявку никто не принял: через REMIND_S повторный push тем же официантам, через ESCALATE_S — всем официантам
# ресторана («никто не подошёл»). 0 — выключено. Отзывы гостей не напоминаем: ответа на них не ждут.
REQUEST_REMIND_S = int(os.environ.get("REQUEST_REMIND_S", "180"))
REQUEST_ESCALATE_S = int(os.environ.get("REQUEST_ESCALATE_S", "360"))
REMIND_CHECK_S = float(os.environ.get("REMIND_CHECK_S", "15"))
REMIND_KINDS = {"guests", "call_waiter", "bill", "order", "service", "cancel"}
watch_wearer = {}    # соединение общих часов -> {"watch": номер часов, "name": кто вошёл по PIN ("" — никто)}
_pin_fails = {}      # (ресторан, часы или "*") -> [неверных PIN, время последней ошибки]
PIN_MAX_FAILS = 5    # столько ошибок подряд на одних часах, и они ждут PIN_LOCK_S
PIN_MAX_FAILS_ALL = 20   # столько ошибок на всех часах ресторана (кто-то перебирает, меняя номер часов)
PIN_LOCK_S = 300


def pin_lock_left(key, limit):
    """Сколько секунд ещё ждать после подбора PIN (0 — можно вводить)."""
    rec = _pin_fails.get(key)
    if not rec:
        return 0
    since = time.time() - rec[1]
    if since > PIN_LOCK_S:
        _pin_fails.pop(key, None)
        return 0
    return int(PIN_LOCK_S - since) + 1 if rec[0] >= limit else 0


def pin_failed(key):
    rec = _pin_fails.get(key)
    if not rec or time.time() - rec[1] > PIN_LOCK_S:
        rec = _pin_fails[key] = [0, 0]
    rec[0] += 1
    rec[1] = time.time()
    return rec[0]


def watches_of(rid):
    """Общие часы ресторана на связи и кто их сейчас носит (для страницы официанта)."""
    return sorted(({"watch": v["watch"], "name": v["name"]} for w, v in watch_wearer.items()
                   if waiter_rid.get(w) == rid), key=lambda x: x["watch"])


def for_waiter(obj):
    """То, что видит официант: номера столов своего ресторана вместо ключей."""
    out = dict(obj)
    if "table" in out:
        out["table"] = key_number(out["table"])
    if "tables" in out:
        out["tables"] = [key_number(t) for t in out["tables"]]
    return out


async def broadcast_waiters(obj, rid):
    """Сообщение официантам одного ресторана."""
    data = json.dumps(for_waiter(obj), ensure_ascii=False)
    for w in list(waiters):
        if waiter_rid.get(w) != rid:
            continue
        try:
            await w.send(data)
        except Exception:
            waiters.discard(w)


def tables_of(rid):
    return sorted((k for k in devices if key_rid(k) == rid), key=lambda x: (len(x), x))


def requests_of(rid):
    return [for_waiter(r) for r in open_requests if key_rid(r["table"]) == rid]


def history_of(rid):
    """Закрытые заявки смены ресторана (старые сначала) для вкладки «История»."""
    return [for_waiter(h) for h in done_requests if key_rid(h["table"]) == rid]


async def close_request(r, how, by=""):
    """Заявка закрыта (официант выполнил, отправил в iiko, стол открыли или закрыли в iiko …): убрать из открытых,
    записать в историю смены и сообщить всем официантам ресторана."""
    if r in open_requests:
        open_requests.remove(r)
    now = time.time()
    h = {"id": r["id"], "table": r["table"], "kind": r["kind"], "text": r.get("text") or "", "time": r.get("time", ""),
         "ts": r.get("ts", now), "done_ts": now, "how": how, "by": by or r.get("taken_by") or ""}
    done_requests.append(h)
    while done_requests and (len(done_requests) > HISTORY_MAX or now - done_requests[0]["done_ts"] > HISTORY_S):
        done_requests.pop(0)
    await broadcast_waiters({"type": "request_done", "id": r["id"], "by": h["by"], "how": how, "done": for_waiter(h)},
                            key_rid(r["table"]))


async def requests_remind():
    """Раз в REMIND_CHECK_S: заявки, которые никто не принял, напоминаем (push ещё раз), а долгие — всем официантам."""
    while True:
        await asyncio.sleep(REMIND_CHECK_S)
        now = time.time()
        for r in list(open_requests):
            if r["kind"] not in REMIND_KINDS or r.get("taken_by"):
                continue
            age, level = now - r.get("ts", now), r.get("reminded", 0)
            if REQUEST_ESCALATE_S and age >= REQUEST_ESCALATE_S and level < 2:
                level = 2
            elif REQUEST_REMIND_S and age >= REQUEST_REMIND_S and level < 1:
                level = 1
            else:
                continue
            r["reminded"] = level
            log(f"Заявка {r['id']} (стол {r['table']}) ждёт {int(age // 60)} мин: "
                + ("напоминание всем официантам" if level == 2 else "напоминание"))
            await broadcast_waiters({"type": "request_remind", "id": r["id"], "level": level}, key_rid(r["table"]))
            if webpush:
                asyncio.create_task(webpush.notify_request(r, level))


async def watches_changed(rid):
    await broadcast_waiters({"type": "watches", "list": watches_of(rid)}, rid)


# --------------------------------------------------------------------------
# Рация официантов: голосовое (или текст) -> распознавание -> кому (staff_voice.py) -> доставка
# --------------------------------------------------------------------------
# Официант жмёт кнопку на наушнике или в приложении, говорит, жмёт ещё раз: «voice_start», звук (PCM 16 бит моно),
# «voice_end». Сервер распознаёт речь, по имени в начале фразы находит адресата среди тех, кто сейчас в смене
# (вошёл по ПИН на часах или в приложении), и отправляет ему текст и звук. Имени нет — всем в смене;
# два человека с одним именем и уточнить нечем — отправитель выбирает сам (staff_choose -> staff_route).
# Сообщения и звук живут в памяти сервера до конца смены (после перезапуска пусто).
staff_on = {}              # соединение -> {"id": официант кабинета, "name", "rid"}: кто в смене и где его часы/телефон
staff_msgs = []            # сообщения смены (без звука)
staff_audio = {}           # id сообщения -> (частота, PCM)
staff_pending = {}         # id -> сообщение, ждёт, кому из тёзок его отправить
_staff_counter = [0]
STAFF_MAX_S = 60           # самое длинное голосовое
STAFF_KEEP_S = 16 * 3600
STAFF_RECALL_S = 120       # «Отменить» отправленное — в течение 2 минут


def staff_set(ws, wid, name, rid):
    if wid:
        staff_on[ws] = {"id": wid, "name": name or "", "rid": rid}


def staff_roster(rid):
    """Кто сейчас в смене ресторана: [{"id", "name", "first"}] без повторов (часы и телефон одного человека)."""
    seen = {}
    for v in staff_on.values():
        if v["rid"] == rid and v["id"] not in seen:
            seen[v["id"]] = {"id": v["id"], "name": v["name"]}
    return list(seen.values())


def staff_public(m):
    return {k: m[k] for k in ("id", "from", "from_id", "to", "to_names", "text", "table", "ts", "time", "audio")}


def staff_visible(m, wid):
    return m["from_id"] == wid or not m["to"] or wid in m["to"]


async def staff_new(ws, rid, wid, who, text, pcm=None, rate=16000):
    """Новое сообщение рации от официанта wid: кому, и либо доставить, либо спросить, кому из тёзок."""
    route = staff_voice.resolve(text, staff_roster(rid), wid)
    _staff_counter[0] += 1
    m = {"id": _staff_counter[0], "rid": rid, "from": who, "from_id": wid, "to": [], "to_names": [],
         "text": text, "table": route["table"], "ts": time.time(), "time": time.strftime("%H:%M"), "audio": bool(pcm)}
    if pcm:
        staff_audio[m["id"]] = (rate, bytes(pcm))
    if route["choose"]:
        staff_pending[m["id"]] = m
        names = {p["id"]: p["name"] for p in staff_roster(rid)}
        log(f"Рация: {who} — «{text}»: тёзки {[names.get(i) for i in route['choose']]}, спрашиваем, кому")
        await send_json(ws, {"type": "staff_choose", "id": m["id"], "text": text,
                             "candidates": [{"id": i, "name": names.get(i, "?")} for i in route["choose"]]})
        return
    await staff_deliver(ws, m, route["to"])


async def staff_deliver(ws, m, to_ids):
    names = {p["id"]: p["name"] for p in staff_roster(m["rid"])}
    m["to"], m["to_names"] = list(to_ids), [names.get(i, "?") for i in to_ids]
    staff_msgs.append(m)
    now = time.time()
    while staff_msgs and (len(staff_msgs) > 500 or now - staff_msgs[0]["ts"] > STAFF_KEEP_S):
        staff_audio.pop(staff_msgs.pop(0)["id"], None)
    data = json.dumps(dict(staff_public(m), type="staff_msg"), ensure_ascii=False)
    reached = set()
    for w, v in list(staff_on.items()):
        if v["rid"] == m["rid"] and staff_visible(m, v["id"]):
            try:
                await w.send(data)
                if v["id"] != m["from_id"]:
                    reached.add(v["id"])
            except Exception:
                pass
    whom = ", ".join(m["to_names"]) or "всем в смене"
    log(f"Рация: {m['from']} -> {whom}" + (f" (стол {m['table']})" if m["table"] else "")
        + f": «{m['text'] or 'голосовое'}»; на связи получили: {len(reached)}")
    await send_json(ws, {"type": "staff_sent", "id": m["id"], "to_names": m["to_names"], "text": m["text"],
                         "table": m["table"], "reached": len(reached)})
    if webpush:
        asyncio.create_task(webpush.notify_staff(m))


def staff_get_audio(m_id, wid, rid):
    """Звук сообщения — только тем, кому оно видно."""
    m = next((x for x in staff_msgs if x["id"] == m_id and x["rid"] == rid), None)
    if not m or not staff_visible(m, wid) or m_id not in staff_audio:
        return None
    rate, pcm = staff_audio[m_id]
    return {"type": "staff_audio", "id": m_id, "rate": rate, "pcm_b64": base64.b64encode(pcm).decode("ascii")}


async def staff_recall(m_id, wid, rid):
    m = next((x for x in staff_msgs if x["id"] == m_id and x["rid"] == rid and x["from_id"] == wid), None)
    if not m or time.time() - m["ts"] > STAFF_RECALL_S:
        return False
    staff_msgs.remove(m)
    staff_audio.pop(m_id, None)
    for w, v in list(staff_on.items()):
        if v["rid"] == rid:
            try:
                await send_json(w, {"type": "staff_recalled", "id": m_id})
            except Exception:
                pass
    log(f"Рация: {m['from']} отменил(а) сообщение {m_id}")
    return True


async def devices_changed():
    for rid in set(waiter_rid.values()):
        await broadcast_waiters({"type": "devices", "tables": tables_of(rid)}, rid)


async def new_request(table, kind, text, guest="", items=None):
    _req_counter[0] += 1
    req = {"id": _req_counter[0], "table": table, "kind": kind, "text": text, "guest": guest,
           "time": time.strftime("%H:%M:%S"), "ts": time.time()}
    if items:
        # блюда заказа: приложение официанта откроет по ним заказ для iiko
        req["items"] = [{"name": str(it.get("name") or ""), "qty": int(it.get("qty") or 1),
                         "notes": [str(n) for n in it.get("notes") or []]} for it in items]
    who = await asyncio.to_thread(iiko_table_waiter, key_rid(table), key_number(table)) if IIKO else None
    if who:
        # стол открыт в iiko: заявка — официанту этого заказа (его телефону и часам в первую очередь)
        req["waiter"], req["waiter_id"] = who["name"], who["waiter_id"]
    open_requests.append(req)
    await broadcast_waiters(dict(req, type="request"), key_rid(table))
    if webpush:
        asyncio.create_task(webpush.notify_request(req))


# --------------------------------------------------------------------------
# iiko (касса): меню iiko и заказ из приложения официанта
# --------------------------------------------------------------------------
# Официант собирает заказ стола в приложении по меню iiko (или открывает заказ, который записала Катя) и
# отправляет его в iiko. Клиент iiko — cabinet/iiko.py (тот же, что у кабинета): он только читает, кроме создания
# заказа, и создаёт заказ только на столах залов из IIKO_ORDER_HALLS. Связь ресторана и столов с iiko — в кабинете.
def _load_iiko():
    import importlib.util
    here = os.path.dirname(os.path.abspath(__file__))
    for path in (os.path.join(here, "cabinet", "iiko.py"), os.path.join(here, "..", "cabinet", "iiko.py")):
        if os.path.exists(path):
            spec = importlib.util.spec_from_file_location("iiko", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod if hasattr(mod, "match_items") else None     # старый iiko.py (только чтение) — без заказов
    return None


try:
    iiko = _load_iiko()
except Exception as _err:      # без iiko Катя работает как раньше
    print("iiko: модуль не загрузился:", _err)
    iiko = None
IIKO = iiko.from_env() if iiko else None
IIKO_MENU_S = 600          # меню iiko перечитываем раз в 10 минут
IIKO_STOP_S = 60           # стоп-лист — раз в минуту
IIKO_TABLES_S = 300        # залы и столы — раз в 5 минут
IIKO_ORDER_WAIT_S = 15     # сколько ждать ответа кассы о созданном заказе
IIKO_ORDERS_S = 10         # открытые заказы столов — не чаще раза в 10 секунд
IIKO_WATCH_S = int(os.environ.get("IIKO_WATCH_S", "15"))         # «гости сели»: как часто смотреть, открыл ли официант стол в iiko
IIKO_STAFF_S = 600         # сотрудники iiko (кто может отправлять заказы) — раз в 10 минут
_iiko_cache = {}           # (что, организация) -> (время, данные)
_iiko_busy = set()         # (ресторан, стол): заказ уже отправляется


def iiko_cached(what, org, ttl, fn):
    hit = _iiko_cache.get((what, org))
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    data = fn(org)
    _iiko_cache[(what, org)] = (time.time(), data)
    return data


def iiko_order_tables(rid, org):
    """Столы ресторана (номера в кабинете), куда можно отправить заказ: перенесены из iiko и их зал разрешён."""
    if not IIKO.order_halls:
        return []
    allowed = {t["id"] for s in iiko_cached("sections", org, IIKO_TABLES_S, IIKO.sections)
               if iiko.norm(s["name"]) in IIKO.order_halls for t in s["tables"]}
    return sorted((n for n, tid in cabinet.iiko_tables(rid).items() if tid in allowed), key=lambda x: (len(x), x))


def iiko_halls(rid, org):
    """Залы iiko со столами, перенесёнными в кабинет: [{"name", "tables": [{"label", "number", "order"}]}]."""
    labels = {tid: n for n, tid in cabinet.iiko_tables(rid).items()}
    out = []
    for s in iiko_cached("sections", org, IIKO_TABLES_S, IIKO.sections):
        can = iiko.norm(s["name"]) in IIKO.order_halls
        tables = [{"label": labels[t["id"]], "number": t["number"], "order": can} for t in s["tables"] if t["id"] in labels]
        if tables:
            out.append({"name": s["name"].strip('"«» '), "tables": tables})
    return out


def iiko_orders_for(rid, waiter_id=None):
    """Открытые заказы столов ресторана из iiko (только чтение) для экрана «Заказы»."""
    if not IIKO:
        return {"on": False, "message": "iiko не подключена."}
    org = cabinet.iiko_org(rid)
    if not org:
        return {"on": False, "message": "Ресторан не связан с iiko."}
    tables = cabinet.iiko_tables(rid)
    labels = {tid: n for n, tid in tables.items()}
    try:
        halls = iiko_halls(rid, org)
        orders = iiko_cached("orders", org, IIKO_ORDERS_S, lambda o: IIKO.table_orders(o, sorted(labels)))
    except iiko.IikoError as err:
        return {"on": False, "message": str(err)}
    hall_of = {t["label"]: h["name"] for h in halls for t in h["tables"]}
    my_staff = cabinet.waiter_iiko_id(waiter_id) if waiter_id else ""
    # me — заказ открыл в iiko этот официант (его сотрудник iiko, связь — в кабинете)
    out = [dict(o, table=labels[o["table_id"]], hall=hall_of.get(labels[o["table_id"]], ""),
                me=bool(my_staff) and o["waiter_id"] == my_staff)
           for o in orders if o["table_id"] in labels]
    mine = sorted(cabinet.waiter_tables(waiter_id)) if waiter_id else []
    return {"on": True, "orders": out, "mine": mine,
            "halls": [{"name": h["name"], "tables": [t["label"] for t in h["tables"]]} for h in halls]}


def iiko_table_waiter(rid, number):
    """Кто ведёт стол сейчас: официант открытого заказа стола в iiko (только чтение).
    {"name", "waiter_id"} (waiter_id — официант кабинета, None, если он не перенесён из iiko) или None."""
    org = cabinet.iiko_org(rid)
    table_id = cabinet.iiko_tables(rid).get(number)
    if not org or not table_id or not hasattr(IIKO, "add_to_table_order"):
        return None
    try:
        orders = [o for o in IIKO.table_orders(org, [table_id]) if o["waiter_id"]]
    except iiko.IikoError as err:
        log(f"iiko: не прочитан заказ стола {number}: {err}")
        return None
    if not orders:
        return None
    last = max(orders, key=lambda o: o["created"])
    w = cabinet.waiter_by_iiko(rid, last["waiter_id"])
    return {"name": (w and w["name"]) or last["waiter"] or "?", "waiter_id": w["id"] if w else None}


def iiko_table_sum(rid, number):
    """Сумма открытого заказа стола в iiko (только чтение) или None (стол не открыт / не связан / iiko молчит)."""
    org = cabinet.iiko_org(rid) if IIKO else ""
    table_id = cabinet.iiko_tables(rid).get(number) if org else None
    if not table_id:
        return None
    try:
        orders = IIKO.table_orders(org, [table_id])
    except iiko.IikoError as err:
        log(f"iiko: не прочитана сумма стола {number}: {err}")
        return None
    return sum(float(o["sum"] or 0) for o in orders) if orders else None


def rubles(x):
    n = int(round(x))
    w = "рублей" if 11 <= n % 100 <= 14 else {1: "рубль", 2: "рубля", 3: "рубля", 4: "рубля"}.get(n % 10, "рублей")
    return f"{n:,}".replace(",", " ") + " " + w


SUM_RE = re.compile(r"(сколько|какая|какую).{0,25}(счет|сумм|набрал|наел|должн)|сколько (у нас|мы|с нас) \w*"
                    r"(вышло|выходит|наели|набрали)|сумм\w* (счет|заказ)")


def iiko_table_items(rid, number):
    """Открытые заказы стола в iiko (только чтение): (блюда [(название, количество)], сумма) или None."""
    org = cabinet.iiko_org(rid) if IIKO else ""
    table_id = cabinet.iiko_tables(rid).get(number) if org else None
    if not table_id:
        return None
    try:
        orders = IIKO.table_orders(org, [table_id])
    except iiko.IikoError as err:
        log(f"iiko: не прочитан заказ стола {number}: {err}")
        return None
    if not orders:
        return None
    items = {}
    for o in orders:
        for it in o["items"]:
            items[it["name"]] = items.get(it["name"], 0) + (it["amount"] or 0)
    return list(items.items()), sum(float(o["sum"] or 0) for o in orders)


async def table_items_text(table):
    """«В вашем заказе: …. По заказу сейчас … рублей» — по заказу стола в iiko; None, если узнать нельзя."""
    try:
        got = await asyncio.wait_for(asyncio.to_thread(iiko_table_items, key_rid(table), key_number(table)), 4)
    except asyncio.TimeoutError:
        return None
    if not got or not got[0]:
        return None
    items, total = got

    def one(name, n):
        n = round(n, 3)
        return name if n == 1 else f"{name}, {int(n) if n == int(n) else str(n).replace('.', ',')}"
    t = "В вашем заказе: " + "; ".join(one(nm, n) for nm, n in items) + "."
    return t + (f" По заказу сейчас {rubles(total)}." if total else "")


FEMALE_A_EXCEPT = {"никита", "илья", "кузьма", "савва", "лука", "фома", "данила", "гаврила", "миша", "саша", "женя",
                   "паша", "дима", "вова", "коля", "петя", "ваня", "леша", "алеша", "сережа", "слава", "валера"}


def first_name_of(full, first=""):
    """Имя официанта без фамилии: поле «имя» из iiko, иначе из «Фамилия Имя» (хвосты вида «_10000408» убираем)."""
    name = re.sub(r"[_\d].*$", "", (first or "").strip()) or ""
    if not name:
        parts = re.sub(r"_.*$", "", full or "").split()
        parts = [p for p in parts if re.fullmatch(r"[А-ЯЁа-яё-]+", p)]
        name = parts[1] if len(parts) >= 2 else (parts[0] if parts else "")
    return name[:1].upper() + name[1:].lower() if re.fullmatch(r"[А-ЯЁа-яё-]{2,}", name) else ""


def name_forms(name):
    """Имя в винительном и дательном падеже и пол: «Аня» -> ("Аню", "Ане", True). None — склонять не берёмся."""
    low = name.lower()
    if low in ("пользователь", "администратор", "админ", "кассир", "менеджер", "официант", "тест", "user", "admin"):
        return None     # в тестовой iiko официант записан «Пользователь»: «позову вашего официанта Пользователя»
    if low.endswith("ия"):
        return name[:-1] + "ю", name[:-1] + "и", low not in FEMALE_A_EXCEPT
    if low.endswith(("а", "я")):
        acc = name[:-1] + ("у" if low.endswith("а") else "ю")
        dat = name[:-1] + "е"
        return acc, dat, low not in FEMALE_A_EXCEPT
    if low in ("любовь", "нинель", "адель", "юдифь", "эсфирь", "руфь"):
        return None
    if low.endswith(("й", "ь")):
        return name[:-1] + "я", name[:-1] + "ю", False
    if low[-1] in "бвгджзклмнпрстфхцчшщ":
        return name + "а", name + "у", False
    return None


def iiko_table_waiter_name(rid, number):
    """Имя официанта, который ведёт стол в iiko (без фамилии), или ""."""
    org = cabinet.iiko_org(rid) if IIKO else ""
    table_id = cabinet.iiko_tables(rid).get(number) if org else None
    if not table_id:
        return ""
    try:
        orders = [o for o in IIKO.table_orders(org, [table_id]) if o["waiter_id"]]
        if not orders:
            return ""
        last = max(orders, key=lambda o: o["created"])
        staff = {e["id"]: e for e in iiko_cached("staff", org, IIKO_STAFF_S, IIKO.employees)} \
            if hasattr(IIKO, "employees") else {}
    except iiko.IikoError as err:
        log(f"iiko: не прочитан официант стола {number}: {err}")
        return ""
    e = staff.get(last["waiter_id"]) or {}
    return first_name_of(e.get("name") or last["waiter"], e.get("first_name", ""))


async def name_the_waiter(table, text):
    """«Позову официанта» -> «Позову вашего официанта Аню», если стол открыт в iiko и имя склоняется."""
    if "официант" not in text:
        return text
    try:
        name = await asyncio.wait_for(asyncio.to_thread(iiko_table_waiter_name, key_rid(table), key_number(table)), 4)
    except asyncio.TimeoutError:
        return text
    forms = name_forms(name) if name else None
    if not forms:
        return text
    acc, dat, female = forms
    new = re.sub(r"\bофицианта\b", f"вашего официанта {acc}", text, count=1)
    if new == text:
        new = re.sub(r"\bофицианту\b", f"вашему официанту {dat}", text, count=1)
    if female and new != text:
        new = re.sub(r"\bОн (скоро|сейчас|подойд)", lambda m: "Она " + m.group(1), new)
        new = new.replace(" он скоро", " она скоро").replace(" он подойд", " она подойд")
    return new


# «Сколько ещё ждать?»: время с отправки блюда на кухню (из iiko) + норма по виду блюда + время, чтобы вынести.
# Кухни работают по бумажным чекам, статуса «готово» обычно нет — поэтому только примерная прикидка.
COOK_MIN = (("салат", 12), ("закуск", 12), ("холодн", 12), ("суп", 15), ("перв", 15), ("бульон", 15),
            ("десерт", 10), ("морожен", 10), ("напит", 5), ("чай", 5), ("кофе", 5), ("коктейл", 5), ("бар", 5),
            ("лимонад", 5), ("сок", 5), ("вино", 5), ("пиво", 5))
COOK_DEFAULT_MIN = 20      # горячее, паста, гриль и всё остальное
SERVE_MIN = 5              # официанту вынести блюдо
WAIT_RE = re.compile(r"сколько (еще |нам |мне )*(ждать|ожидать|готов)|когда (же )?(принесут|будет готов|подадут|"
                     r"будет наш|будут)|долго (еще|ждать|готов)|скоро (ли |уже )?(принесут|будет)|где (наш|мой) (заказ|салат|суп)")


def cook_minutes(group, name):
    t = f"{group} {name}".lower().replace("ё", "е")
    return next((m for w, m in COOK_MIN if w in t), COOK_DEFAULT_MIN)


def minutes_word(n):
    return "минут" if 11 <= n % 100 <= 14 else {1: "минуту", 2: "минуты", 3: "минуты", 4: "минуты"}.get(n % 10, "минут")


def iiko_wait_text(rid, number, now=None):
    """Сколько примерно ждать блюда стола (по заказу в iiko, только чтение); None — стол не открыт / не связан."""
    org = cabinet.iiko_org(rid) if IIKO else ""
    table_id = cabinet.iiko_tables(rid).get(number) if org else None
    if not table_id:
        return None
    try:
        orders = IIKO.table_orders(org, [table_id])
        _src, dishes = iiko_cached("menu", org, IIKO_MENU_S, IIKO.menu)
    except iiko.IikoError as err:
        log(f"iiko: не прочитан заказ стола {number}: {err}")
        return None
    if not orders:
        return None
    group = {d["id"]: d.get("group") or "" for d in dishes}
    now = now or datetime.datetime.now()
    parts, served = [], 0
    for it in [it for o in orders for it in o["items"]]:
        name = f"«{it['name']}»"
        if it["status"] == "Served":
            served += 1
            continue
        if it["status"] == "CookingCompleted":
            parts.append(f"{name} уже приготовили, сейчас принесут")
            continue
        try:
            sent = datetime.datetime.strptime(it["printed"][:19], "%Y-%m-%d %H:%M:%S") if it["printed"] else None
        except ValueError:
            sent = None
        if not sent:
            parts.append(f"{name} официант ещё не отправил на кухню")
            continue
        norm = cook_minutes(group.get(it["product_id"], ""), it["name"]) + SERVE_MIN
        passed = (now - sent).total_seconds() / 60
        if passed < -5 or passed > 600:       # часы кассы и сервера разошлись: говорим только норму
            parts.append(f"{name} обычно готовят около {norm} {minutes_word(norm)}")
            continue
        left = int(round(norm - max(passed, 0)))
        parts.append(f"{name} примерно через {left} {minutes_word(left)}" if left >= 2 else f"{name} должны принести вот-вот")
    if not parts:
        return "Всё, что вы заказали, уже подано. Если чего-то не хватает, скажите, я позову официанта." if served else None
    more = f" И ещё {len(parts) - 4} блюд в работе." if len(parts) > 4 else ""
    return "Примерно так: " + "; ".join(parts[:4]) + "." + more + " Это прикидка по обычному времени кухни."


async def table_wait_text(table):
    try:
        return await asyncio.wait_for(asyncio.to_thread(iiko_wait_text, key_rid(table), key_number(table)), 4)
    except asyncio.TimeoutError:
        return None


async def table_sum_text(table):
    """«По заказу сейчас 2 350 рублей» — сумма открытого заказа стола в iiko; None, если узнать нельзя."""
    try:
        total = await asyncio.wait_for(asyncio.to_thread(iiko_table_sum, key_rid(table), key_number(table)), 4)
    except asyncio.TimeoutError:
        return None
    if not total:
        return None
    return (f"По вашему заказу сейчас {rubles(total)}. Итог в счёте может немного отличаться, "
            "если на кассе добавят скидку или обслуживание.")


def iiko_table_state(rid, number):
    """Стол в iiko сейчас: "open" (есть открытый заказ), "free" или None (стол не связан с iiko / iiko не ответила)."""
    org = cabinet.iiko_org(rid) if IIKO else ""
    table_id = cabinet.iiko_tables(rid).get(number) if org else None
    if not table_id:
        return None
    try:
        return "open" if IIKO.table_orders(org, [table_id]) else "free"
    except iiko.IikoError as err:
        log(f"iiko: не прочитан стол {number}: {err}")
        return None


def guest_welcome():
    """Приветствие новых гостей, когда официанта ещё нет: Катя уже позвала его и предлагает рассказать о блюдах."""
    v = current_brain().venue
    place = f" в {v['name']}" if v.get("name") else ""
    t = (f"Здравствуйте! Добро пожаловать{place}. Меня зовут {v.get('assistant') or 'Катя'}. "
         "Я уже позвала официанта, он скоро подойдёт.")
    sp = v.get("specials") or []
    if sp:
        t += " А пока расскажу: сегодня у нас " + ("спецпредложение: " if len(sp) == 1 else "спецпредложения: ") + \
            "; ".join(sp) + "."
    return t + " Могу рассказать о любом блюде из меню. Что вам подсказать?"


async def guests_arrived(table):
    """Нажали светильник. Стол свободен в iiko и официанта ещё не звали — это новые гости: память стола
    с чистого листа, всем официантам в смене уходит «гости сели» (снимется, когда официант откроет стол в iiko)."""
    if any(r["kind"] == "guests" and str(r["table"]) == str(table) for r in open_requests):
        return False
    try:
        state = await asyncio.wait_for(asyncio.to_thread(iiko_table_state, key_rid(table), key_number(table)), 4)
    except asyncio.TimeoutError:
        state = None            # iiko думает долго — гостей не задерживаем, всё как раньше
    if state != "free":
        return False
    sessions.reset(table)
    _iiko_was_open.discard(str(table))
    for r in [r for r in open_requests if str(r["table"]) == str(table)]:
        await close_request(r, "новые гости за столом")
    await new_request(table, "guests", "Гости сели за стол и ждут официанта")
    log(f"Стол {key_number(table)}: новые гости, всем официантам ушло «гости сели»")
    return True


_iiko_was_open = set()     # столы (ключи), которые сервер видел открытыми в iiko


async def guests_watch():
    """Раз в IIKO_WATCH_S смотрит в iiko (только чтение) столы ресторанов, где есть платы или «гости сели»:
    официант открыл стол — «гости сели» снимается у всех; заказ стола закрыт — стол ждёт новых гостей:
    память Кати о прошлых гостях и их заявки стираются."""
    while True:
        await asyncio.sleep(IIKO_WATCH_S)
        if not IIKO:
            continue
        rids = {key_rid(k) for k in devices} | {key_rid(r["table"]) for r in open_requests if r["kind"] == "guests"}
        for rid in rids:
            try:
                await iiko_watch_restaurant(rid)
            except Exception as err:      # наблюдение не должно падать из-за одного ресторана
                log(f"iiko: наблюдение за столами ресторана {rid}: {err}")


def iiko_open_tables(rid):
    """{номер стола в кабинете: официант} — столы ресторана, открытые сейчас в iiko; None — узнать нельзя."""
    org = cabinet.iiko_org(rid)
    tables = cabinet.iiko_tables(rid) if org else {}
    if not tables:
        return None
    labels = {tid: n for n, tid in tables.items()}
    try:
        orders = IIKO.table_orders(org, sorted(labels))
    except iiko.IikoError as err:
        log(f"iiko: не прочитаны столы ресторана {rid}: {err}")
        return None
    return {labels[o["table_id"]]: o["waiter"] for o in orders if o["table_id"] in labels}


async def iiko_watch_restaurant(rid):
    opened = await asyncio.to_thread(iiko_open_tables, rid)
    if opened is None:
        return
    for number, waiter in opened.items():
        key = table_key(rid, number)
        _iiko_was_open.add(key)
        for r in [r for r in open_requests if r["kind"] == "guests" and str(r["table"]) == key]:
            log(f"Стол {number}: официант {waiter or '?'} открыл заказ в iiko, вызов «гости сели» снят")
            await close_request(r, "стол открыт в iiko", waiter or "")
    for key in [k for k in _iiko_was_open if key_rid(k) == rid and key_number(k) not in opened]:
        _iiko_was_open.discard(key)
        sessions.reset(key)
        for r in [r for r in open_requests if str(r["table"]) == key and r["kind"] != "guests"]:
            await close_request(r, "заказ стола закрыт в iiko")
        log(f"Стол {key_number(key)}: заказ в iiko закрыт, стол ждёт новых гостей (память стола очищена)")


def iiko_menu_for(rid):
    """Меню iiko для приложения официанта: блюда со стоп-листом и столы, куда можно отправить заказ."""
    if not IIKO:
        return {"on": False, "message": "iiko не подключена: на сервере нет ключей iiko."}
    org = cabinet.iiko_org(rid)
    if not org:
        return {"on": False, "message": "Ресторан не связан с iiko (кабинет, вкладка «iiko»)."}
    try:
        _source, dishes = iiko_cached("menu", org, IIKO_MENU_S, IIKO.menu)
        stop = iiko_cached("stop", org, IIKO_STOP_S, IIKO.stop_list)
        tables = iiko_order_tables(rid, org)
        halls = iiko_halls(rid, org)
    except iiko.IikoError as err:
        return {"on": False, "message": str(err)}
    return {"on": True, "tables": tables, "order_halls": sorted(IIKO.order_halls), "halls": halls,
            "dishes": [{"id": d["id"], "name": d["name"], "group": d.get("group") or "", "price": d.get("price"),
                        "weight": d.get("weight"), "stop": d["id"] in stop, "left": stop.get(d["id"])}
                       for d in dishes]}


def iiko_send_order(rid, number, items, comment, waiter="", waiter_id=None):
    """Добавить блюда в открытый заказ стола в iiko. items: [{"id", "qty", "comment"}] из меню iiko.
    Возвращает (удалось, текст). Стол открывает сам официант (на кассе или в iikoWaiter), поэтому на кассе
    заказ числится за ним; отправляет только официант, связанный с работающим сотрудником iiko, и только
    в свой заказ. Новый заказ не создаём: его касса записала бы на «Пользователя iikoTransport»."""
    if not IIKO:
        return False, "iiko не подключена."
    org = cabinet.iiko_org(rid)
    table_id = cabinet.iiko_tables(rid).get(number)
    if not org or not table_id:
        return False, f"Стол {number} не связан со столом iiko (перенесите столы из iiko в кабинете)."
    staff_id = cabinet.waiter_iiko_id(waiter_id) if waiter_id else ""
    if not staff_id or not hasattr(IIKO, "add_to_table_order"):
        return False, ("Заказ в iiko отправляет только официант из iiko: войдите под своим ПИН. "
                       "Официантов переносят из iiko в кабинете.")
    try:
        staff = iiko_cached("staff", org, IIKO_STAFF_S, IIKO.employees)
        if staff_id not in {e["id"] for e in staff}:
            return False, "В iiko вы не числитесь среди работающих сотрудников этого ресторана."
        _source, dishes = iiko_cached("menu", org, IIKO_MENU_S, IIKO.menu)
        by_id = {d["id"]: d for d in dishes}
        lines = []
        for it in items[:50]:
            d = by_id.get(str(it.get("id") or ""))
            if not d:
                return False, "В заказе блюдо, которого нет в меню iiko. Обновите меню и соберите заказ заново."
            lines.append({"product_id": d["id"], "size_id": d.get("size_id"), "amount": float(it.get("qty") or 0),
                          "comment": str(it.get("comment") or "")[:255], "menu_id": d.get("menu_id"),
                          "price_category_id": d.get("price_category_id")})
        if comment and lines:       # у добавления блюд нет комментария к заказу: пишем его к первому блюду
            lines[0]["comment"] = "; ".join(x for x in (lines[0]["comment"], comment) if x)[:255]
        opened = IIKO.table_orders(org, [table_id])
        mine = sorted((o for o in opened if o["waiter_id"] == staff_id), key=lambda o: o["created"])
        if not opened:
            return False, (f"Стол {number} ещё не открыт. Откройте его на кассе или в iikoWaiter, "
                           "потом отправьте блюда отсюда: заказ будет записан на вас.")
        if not mine:
            who = ", ".join(sorted({o["waiter"] or "?" for o in opened}))
            return False, f"Стол {number} открыт другим официантом ({who}). Добавить блюда может только он."
        res = IIKO.add_to_table_order(org, table_id, mine[-1]["id"], lines)
        log(f"iiko: {waiter or 'официант'} добавил {len(lines)} поз. в заказ №{res['number']} "
            f"стола {number} ({res['hall']} {res['table']})")
        state, err = "InProgress", ""
        deadline = time.time() + IIKO_ORDER_WAIT_S
        while res["correlation_id"] and state == "InProgress" and time.time() < deadline:
            time.sleep(1.5)
            state, err = IIKO.command_status(org, res["correlation_id"])
    except iiko.WriteRefused as err:
        return False, str(err)
    except (iiko.IikoError, ValueError, TypeError) as err:
        return False, str(err) or "Не удалось отправить заказ в iiko."
    if state == "Success":
        return True, f"Блюда добавлены в заказ стола {number}, касса iiko приняла."
    if state == "Error":
        log(f"iiko: касса не приняла блюда для стола {number}: {err}")
        return False, "Касса iiko не приняла блюда" + (f": {err}" if err else ".")
    return True, f"Блюда для стола {number} отправлены в iiko; касса ещё не ответила, проверьте на кассе."


# --------------------------------------------------------------------------
# Push-уведомления официантам (приложение официанта на телефоне, Web Push)
# --------------------------------------------------------------------------
# Телефон официанта подписывается на странице /waiter (кнопка «Включить уведомления»); заявка приходит
# уведомлением, даже когда приложение закрыто и телефон заблокирован, а с телефона — на связанные часы.
# Шифрование (RFC 8291, aes128gcm) и подпись VAPID (RFC 8292) — библиотекой cryptography, она уже стоит
# (её ставит yandexcloud). Ключ VAPID создаётся на сервере сам (vapid.json рядом с памятью столов) и наружу не уходит.
PUSH_FILE = os.path.join(DATA_DIR, "push_subs.json")
VAPID_FILE = os.path.join(DATA_DIR, "vapid.json")
PUSH_MAX = 1000
PUSH_KIND = {"guests": "Гости сели, ждут официанта", "call_waiter": "Вызов официанта", "bill": "Счёт", "order": "Заказ", "cancel": "Отмена заказа",
             "service": "Просьба", "review": "Отзыв гостя"}


def b64u(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64u_dec(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class WebPush:
    def __init__(self, keyfile, subsfile):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        self.ec, self.ser = ec, serialization
        self.subsfile = subsfile
        try:
            with open(keyfile, encoding="utf-8") as f:
                self.key = serialization.load_pem_private_key(json.load(f)["private_pem"].encode(), None)
        except (OSError, ValueError, KeyError):
            self.key = ec.generate_private_key(ec.SECP256R1())
            pem = self.key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                         serialization.NoEncryption()).decode()
            fd = os.open(keyfile, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"private_pem": pem}, f)
            log("Push: создан ключ VAPID", keyfile)
        self.public = b64u(self.key.public_key().public_bytes(serialization.Encoding.X962,
                                                              serialization.PublicFormat.UncompressedPoint))
        try:
            with open(subsfile, encoding="utf-8") as f:
                self.subs = json.load(f)
        except (OSError, ValueError):
            self.subs = {}
        self.subject = os.environ.get("PUSH_SUBJECT") or PUBLIC_URL or "mailto:waiter@example.com"

    def save(self):
        try:
            with open(self.subsfile + ".tmp", "w", encoding="utf-8") as f:
                json.dump(self.subs, f, ensure_ascii=False, indent=1)
            os.replace(self.subsfile + ".tmp", self.subsfile)
        except OSError as err:
            log("Push: не удалось сохранить подписки:", err)

    def subscribe(self, sub, rid, waiter_id, name):
        if not isinstance(sub, dict):
            return False
        ep, keys = str(sub.get("endpoint") or ""), sub.get("keys") or {}
        if not (ep.startswith("https://") and len(ep) < 1000 and isinstance(keys, dict)):
            return False
        p256dh, auth = str(keys.get("p256dh") or ""), str(keys.get("auth") or "")
        try:
            if len(b64u_dec(auth)) != 16:
                return False
            self.ec.EllipticCurvePublicKey.from_encoded_point(self.ec.SECP256R1(), b64u_dec(p256dh))
        except ValueError:
            return False
        if ep not in self.subs and len(self.subs) >= PUSH_MAX:
            return False
        new = {"p256dh": p256dh, "auth": auth, "rid": rid, "waiter_id": waiter_id, "name": name,
               "added": self.subs.get(ep, {}).get("added") or time.strftime("%Y-%m-%d %H:%M:%S")}
        if self.subs.get(ep) != new:
            self.subs[ep] = new
            self.save()
            log(f"Push: подписка официанта {name or '(общий пароль)'}, ресторан {rid}")
        return True

    def unsubscribe(self, endpoint):
        if self.subs.pop(str(endpoint), None) is not None:
            self.save()

    def encrypt(self, sub, payload):
        """RFC 8291: тело запроса aes128gcm для подписки браузера."""
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF
        ec, ser = self.ec, self.ser
        ua_public = b64u_dec(sub["p256dh"])
        auth = b64u_dec(sub["auth"])
        local = ec.generate_private_key(ec.SECP256R1())
        as_public = local.public_key().public_bytes(ser.Encoding.X962, ser.PublicFormat.UncompressedPoint)
        shared = local.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public))

        def hkdf(salt, ikm, info, n):
            return HKDF(algorithm=hashes.SHA256(), length=n, salt=salt, info=info).derive(ikm)
        ikm = hkdf(auth, shared, b"WebPush: info\x00" + ua_public + as_public, 32)
        salt = os.urandom(16)
        cek = hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
        nonce = hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
        body = AESGCM(cek).encrypt(nonce, payload + b"\x02", None)
        return salt + (4096).to_bytes(4, "big") + bytes([len(as_public)]) + as_public + body

    def vapid(self, endpoint):
        """RFC 8292: заголовок Authorization (подпись сервера) для службы push."""
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
        u = urlparse(endpoint)
        head = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
        claims = b64u(json.dumps({"aud": f"{u.scheme}://{u.netloc}", "exp": int(time.time()) + 12 * 3600,
                                  "sub": self.subject}, separators=(",", ":")).encode())
        r, s_ = decode_dss_signature(self.key.sign(f"{head}.{claims}".encode(), self.ec.ECDSA(hashes.SHA256())))
        jwt = f"{head}.{claims}.{b64u(r.to_bytes(32, 'big') + s_.to_bytes(32, 'big'))}"
        return f"vapid t={jwt}, k={self.public}"

    def send_one(self, endpoint, sub, payload):
        """Возвращает код ответа службы push (201 — принято), 0 — нет связи."""
        import urllib.error
        import urllib.request
        req = urllib.request.Request(endpoint, data=self.encrypt(sub, payload), method="POST", headers={
            "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream",
            "TTL": "600", "Urgency": "high", "Authorization": self.vapid(endpoint)})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status
        except urllib.error.HTTPError as err:
            return err.code
        except (OSError, ValueError):
            return 0

    def targets(self, rid, number, waiter_id=None):
        """Подписки ресторана. Стол открыт в iiko — официанту этого заказа; иначе (или он не подписан) — официантам,
        закреплённым за столом в кабинете; никто из них не подписан — всем."""
        mine = {ep: s for ep, s in self.subs.items() if s.get("rid") == rid}
        own = {ep: s for ep, s in mine.items() if waiter_id and s.get("waiter_id") == waiter_id}
        if own:
            return own
        chosen = {}
        for ep, s in mine.items():
            tables = cabinet.waiter_tables(s["waiter_id"]) if s.get("waiter_id") else set()
            if not tables or number in tables:
                chosen[ep] = s
        return chosen or mine

    async def notify_request(self, req, reminder=0):
        """Push о заявке. reminder: 0 — новая, 1 — напоминание тем же официантам, 2 — никто не подошёл: всем."""
        number = key_number(req["table"])
        if req["kind"] == "guests" or reminder >= 2:     # стол ничей или ждут долго: всем официантам ресторана
            subs = {ep: s for ep, s in self.subs.items() if s.get("rid") == key_rid(req["table"])}
        else:
            subs = self.targets(key_rid(req["table"]), number, req.get("waiter_id"))
        if not subs:
            return
        mins = int((time.time() - req.get("ts", time.time())) // 60)
        prefix = {1: f"Ждут {mins} мин · ", 2: f"Никто не подошёл {mins} мин · "}.get(reminder, "")
        payload = json.dumps({"title": f"{prefix}Стол {number} · {PUSH_KIND.get(req['kind'], req['kind'])}",
                              "body": re.sub(r"^заказ:\s*", "", req.get("text") or ""),
                              "tag": f"req-{req['id']}", "id": req["id"], "url": "/waiter"},
                             ensure_ascii=False).encode()
        results = await asyncio.gather(*[asyncio.to_thread(self.send_one, ep, s, payload) for ep, s in subs.items()],
                                       return_exceptions=True)
        gone = [ep for ep, code in zip(subs, results) if code in (404, 410)]
        bad = [str(code) for code in results if not (isinstance(code, int) and 200 <= code < 300)]
        for ep in gone:
            self.subs.pop(ep, None)
        if gone:
            self.save()
        log(f"Push: заявка {req['id']} (стол {req['table']})" + (f", напоминание {reminder}" if reminder else "")
            + f" — {len(subs) - len(bad)} из {len(subs)} телефонов"
            + (f"; ошибки: {', '.join(bad)}" if bad else "") + (f"; удалено устаревших подписок: {len(gone)}" if gone else ""))

    async def notify_staff(self, m):
        """Push о сообщении рации: адресатам (или всем в смене, кроме отправителя) на телефоны."""
        subs = {ep: s for ep, s in self.subs.items() if s.get("rid") == m["rid"] and s.get("waiter_id")
                and s["waiter_id"] != m["from_id"] and (not m["to"] or s["waiter_id"] in m["to"])}
        if not subs:
            return
        body = (m["text"] or "Голосовое сообщение") + (f" · стол {m['table']}" if m["table"] else "")
        payload = json.dumps({"title": f"Рация · {m['from']}" + ("" if m["to"] else " (всем)"), "body": body,
                              "tag": f"staff-{m['id']}", "url": "/waiter"}, ensure_ascii=False).encode()
        results = await asyncio.gather(*[asyncio.to_thread(self.send_one, ep, s, payload) for ep, s in subs.items()],
                                       return_exceptions=True)
        gone = [ep for ep, code in zip(subs, results) if code in (404, 410)]
        for ep in gone:
            self.subs.pop(ep, None)
        if gone:
            self.save()


webpush = None


async def send_json(ws, obj):
    await ws.send(json.dumps(obj, ensure_ascii=False))


async def send_audio(ws, audio):
    await send_json(ws, {"type": "audio_start", "rate": TTS_RATE, "bits": 16, "channels": 1, "bytes": len(audio)})
    for i in range(0, len(audio), AUDIO_FRAME):
        await ws.send(audio[i:i + AUDIO_FRAME])
    await send_json(ws, {"type": "audio_end"})


async def speak(ws, text):
    """Озвучивает text и отправляет клиенту. Возвращает (отправлено?, мс на озвучку)."""
    if not (USE_TTS and yandex.enabled):
        return False, 0
    t = time.time()
    try:
        audio = await yandex.synthesize(text)
    except grpc.aio.AioRpcError as err:
        msg = explain_grpc_error(err)
        log("ОШИБКА озвучки:", msg)
        await send_json(ws, {"type": "error", "where": "tts", "message": msg})
        return False, 0
    ms = int((time.time() - t) * 1000)
    await send_audio(ws, audio)
    return True, ms


VOICE_ARG_RE = re.compile(r"^[a-z_]{0,20}$")


async def voice_sample(ws, msg):
    """Озвучивает фразу заданным голосом и отдаёт PCM (16 бит, моно, TTS_RATE Гц) в base64. Гостям не идёт."""
    voice, role = str(msg.get("voice", "")), str(msg.get("role") or "")
    text = str(msg.get("text", "")).strip()[:300]
    try:
        speed = "" if msg.get("speed") in (None, "") else str(min(max(float(msg["speed"]), 0.5), 2.0))
    except (TypeError, ValueError):
        speed = ""
    if not (yandex.enabled and voice and text and VOICE_ARG_RE.match(voice) and VOICE_ARG_RE.match(role)):
        await send_json(ws, {"type": "voice_sample", "error": "нужны voice и text"})
        return
    try:
        audio = await yandex.sample(text, voice, role, speed)
    except grpc.aio.AioRpcError as err:
        await send_json(ws, {"type": "voice_sample", "voice": voice, "role": role, "error": explain_grpc_error(err)})
        return
    log(f"Образец голоса {voice} {role} {speed}: {len(text)} симв.")
    await send_json(ws, {"type": "voice_sample", "voice": voice, "role": role, "speed": speed, "rate": TTS_RATE,
                         "server_voice": VOICE, "server_role": VOICE_ROLE,
                         "pcm_b64": base64.b64encode(audio).decode("ascii")})


def dish_card(d):
    parts = [f"{d.name} (раздел {d.category}, цена {d.price} рублей"]
    if d.price_per:
        parts[0] += f" за {d.price_per}"
    if d.volume:
        parts[0] += f", {d.volume}"
    parts[0] += ")"
    wine = f"{d.wine}: {d.wine_why}" if d.wine else ""
    for label, val in (("Состав", d.composition), ("Как готовим", d.cooking), ("История", d.story),
                       ("Особенности", d.features), ("Хит", "да" if d.hit else ""), ("Цена, пояснение", d.price_note),
                       ("Вино к блюду", wine)):
        if val:
            parts.append(f"{label}: {str(val).rstrip('. ')}")
    return ". ".join(parts)


class WaiterPhrases:
    """Готовые «официантские» варианты ответов: модель зовём, пока вариантов меньше WAITER_VARIANTS,
    дальше выбираем из сохранённых. Это быстрее, бесплатно и попадает в кэш озвучки."""

    def __init__(self, path):
        self.path = path
        try:
            with open(path, encoding="utf-8") as f:
                self.data = json.load(f)
        except (OSError, ValueError):
            self.data = {}

    def key(self, reply):
        return hashlib.sha1(f"{reply.intent}|{reply.text}".encode("utf-8")).hexdigest()[:16]

    def pick(self, reply):
        v = [t for t in self.data.get(self.key(reply), []) if len(t) <= spoken_limit(reply.text)]
        return random.choice(v) if len(v) >= WAITER_VARIANTS else None

    def add(self, reply, text):
        v = self.data.setdefault(self.key(reply), [])
        v.append(text)   # повтор тоже считаем, чтобы не звать модель бесконечно
        try:
            with open(self.path + ".tmp", "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=1)
            os.replace(self.path + ".tmp", self.path)
        except OSError as err:
            log("Не удалось сохранить варианты ответов:", err)


waiter_phrases = None


async def waiter_text(heard, reply):
    global waiter_phrases
    if waiter_phrases is None:
        waiter_phrases = WaiterPhrases(WAITER_FILE)
    ready = waiter_phrases.pick(reply)
    if ready:
        return ready
    cards = "\n".join(dish_card(bot.by_id[i]) for i in reply.dish_ids[:3] if i in bot.by_id)
    must = []
    if reply.intent == "composition" and reply.dish_ids and reply.dish_ids[0] in bot.by_id:
        must = [x.strip() for x in bot.by_id[reply.dish_ids[0]].composition.split(",") if x.strip()]
    text = await llm.waiter(heard, reply.text, cards, [d.name for d in bot.dishes], log, must=must)
    if text:
        waiter_phrases.add(reply, text)
    return text


def menu_list_text():
    groups = {}
    for d in bot.dishes:
        groups.setdefault(d.category, []).append(d.name)
    return "\n".join(f"{c}: " + "; ".join(n) for c, n in groups.items())


def chat_cards(heard, reply, state, history):
    """Карточки блюд для разговора: из черновика, последнее блюдо, названные гостем и в последних ответах."""
    ids = list(getattr(reply, "dish_ids", None) or [])[:4]
    if state.get("last_dish"):
        ids.append(state["last_dish"])
    ids += [d.id for d, _ in bot.match_dishes(tokens(heard))[:3]]
    recent = " ".join(h.get("reply", "") for h in history[-2:]).lower()
    ids += [d.id for d in bot.dishes if d.name.lower() in recent]
    if len(set(ids)) < 3:   # гость спрашивает «вообще» (свидание, необычное): даём модели фирменные блюда
        ids += [d.id for d in bot.dishes if d.hit][:6]
    out = []
    for i in ids:
        if i in bot.by_id and i not in out:
            out.append(i)
    return out[:8]


def same_word(q, nt):
    """«рибаем» = «рибай», «карбонары» = «карбонара», но «молодец» != «молом»: отличается только окончание."""
    if q == nt:
        return len(q) >= 3
    k = len(os.path.commonprefix([q, nt]))
    return k >= 4 and k >= len(nt) - 1 and len(q) - k <= 2


def named_dishes(heard):
    toks = tokens(heard)
    named = set()    # блюда, названные редким словом из названия («рамен», «мачете», «рибай»)
    for d in bot.dishes:
        for nt in bot.name_tokens.get(d.id, []):
            if bot.df.get(nt[:6], 9) <= 2 and any(same_word(q, nt) for q in toks):
                named.add(d.id)
    return named


def invented_items(heard, r2, before, sess):
    """Блюда из заказа модели, которых гость не называл и Катя не предлагала в последних ответах."""
    known = named_dishes(heard) | set(before.get("suggested") or []) | {before.get("last_dish")}
    said = " ".join(h.get("reply", "") + " " + h.get("guest", "") for h in sess["history"][-6:]).lower()
    out = []
    for a in r2.actions or []:
        for it in a.get("items") or []:
            d = bot.by_id.get(it.get("dish_id"))
            if d and d.id not in known and d.name.lower() not in said:
                out.append(d.name)
    return out


def named_dish(heard, reply):
    """Гость явно назвал блюдо, о котором ответили правила («сколько стоит рамен»), и не спрашивает «почему»."""
    if has_word(tokens(heard), "почему", "зачем", "откуда"):
        return False
    named = named_dishes(heard)
    # «между рибаем и мачете»: названо блюдо, о котором правила не ответили — пусть решает модель
    return bool(named) and named <= set(getattr(reply, "dish_ids", None) or [])


async def chat_step(heard, reply, state, before, sess, model_key):
    """Модель ведёт разговор. Возвращает (новый Reply, via, usage) или None: тогда работает обычная схема."""
    model = CHAT_MODELS.get(model_key)
    if not model:
        return None
    eco = model_key.startswith("eco")
    # заказ, счёт, аллергия, отзыв: только правила (модель может потерять отзыв или список аллергенов)
    if reply.intent in CHAT_ECO_ALWAYS or (eco and reply.intent in CHAT_ECO_DISH and named_dish(heard, reply)):
        return reply, f"chat_{model_key}_skip", {"total_tokens": 0}
    history = sess["history"][-(6 if eco else 8):]
    ids = chat_cards(heard, reply, state, history)[:5 if eco else 8]
    cards = "\n".join(dish_card(bot.by_id[i]) for i in ids)
    draft = reply.text if reply.intent not in ("out_of_scope", "unclear") else f"{reply.text} (программа не поняла фразу)"
    persona = {"name": bot.assistant_name.split(",")[0].strip() or "Катя", "venue": venue.get("name", ""),
               "bar": bool(getattr(bot, "drink_cats", None))}
    brain = llm
    if model_key.startswith("giga"):
        brain = giga
    if not brain:
        return None, f"chat_{model_key}_error", {"error": "модель не подключена (ключ в /etc/waiter/env)"}
    one_at_a_time = model_key.startswith("giga")
    if one_at_a_time and _chat_busy.get(model):
        return None, f"chat_{model_key}_busy", {"error": "модель занята другим столом"}
    _chat_busy[model] = one_at_a_time
    brain.last_error = ""
    try:
        res = await brain.chat(heard, draft, reply.intent, cards, menu_list_text(), history, persona, model, log)
    finally:
        _chat_busy[model] = False
    if not res:
        err = brain.last_error or "нет ответа"
        chat_usage_add(model_key, {}, err)
        if re.match(r"HTTP (401|402|403)", err):   # закончились токены или ключ не годен: не дёргаем модель час
            _chat_off_until[0] = time.time() + CHAT_PAUSE_S
            log(f"ВНИМАНИЕ: разговорная модель {model_key} недоступна ({err[:80]}): час работаем по старой схеме")
        return None, f"chat_{model_key}_error", {"error": err}
    usage, do = res.get("usage", {}), res["do"]
    chat_usage_add(model_key, usage)
    via = f"chat_{model_key}_{do}"
    if do == "draft":
        return reply, via, usage
    if do == "say" and getattr(reply, "numbered", False):
        return reply, via + "_kept", usage   # «Первое — … Второе — …»: модель сливает список в одну строку
    if do == "say" and getattr(reply, "verbatim", False) and \
            not named_dishes(heard) - set(getattr(reply, "dish_ids", None) or []):
        return reply, via + "_kept", usage   # фраза из «Подачи» дословно (кроме «между рибаем и мачете»)
    if do == "say":
        text = trim_spoken(" ".join(str(res.get("text", "")).replace("«", "").replace("»", "").split()))
        why = check_chat(heard, reply.text, cards, text, [d.name for d in bot.dishes] + bot.categories,
                         [bot.by_id[i].name for i in ids])
        if why:
            log(f"   разговор: ответ отклонён ({why}): {text!r}")
            usage = dict(usage, rejected=f"{why}: {text}")   # для проверки на тестовых столах
            # модель сочла черновик невпопад, а свой ответ не прошёл проверку: честно говорим, что не подскажем
            return (bot.out_of_scope(state) if reply.intent not in WAITER_INTENTS else reply), via + "_rejected", usage
        listed = bot.number_spoken(text, state)   # перечисление модели — по номерам и с паузами
        r = type("R", (), {})()
        r.intent, r.text, r.actions, r.ask_review, r.dish_ids = "chat", listed or text, [], False, ids
        if state.get("pending") == "suggest_waiter" and "официант" not in text.lower():
            # черновик спрашивал «Позвать официанта?», а модель ответила по-своему: «да» дальше — не вызов
            state.pop("pending", None)
        return r, via, usage
    if do == "cancel":
        if reply.intent == "order_cancel":
            return reply, via, usage
        dish = bot.by_name.get(str(res.get("dish", "")).strip().lower())
        q = f"Не хочу {dish.name}" if dish else ""   # отмену делают правила: они знают, что заказано
    else:
        q = str(res.get("q", "")).strip()[:140]
    if not q:
        return reply, via + "_rejected", usage
    state2 = copy.deepcopy(before)   # состояние до черновика: черновик мог уже записать заказ
    r2 = bot.answer(q, state2)
    log(f"   разговор: модель поняла так: {q!r} -> [{r2.intent}]")
    if r2.intent == "call_waiter" and not any(h in heard.lower() for h in WAITER_HINTS):
        return reply, via + "_rejected", usage
    if r2.intent in ("order", "order_clarify") and not has_word(tokens(heard), *REQUEST_VERBS):
        return reply, via + "_rejected", usage
    if r2.intent in ("order", "order_clarify") and invented_items(heard, r2, before, sess):
        # «хочу пиццу и вино» → модель сама выбрала «Сторкс белое»: заказывать за гостя нельзя
        log(f"   разговор: модель добавила в заказ то, чего гость не называл: {invented_items(heard, r2, before, sess)}")
        return reply, via + "_rejected", usage
    if r2.intent in ("out_of_scope", "unclear", "not_in_menu", "clarify"):
        return reply, via + "_rejected", usage
    state.clear()
    state.update(state2)
    return r2, via, usage


# гость выбирает или спрашивает «что у вас есть»: модели нужно всё меню, иначе хватит карточек
FREE_BROWSE = ("посовет", "совет", "рекоменд", "что у вас", "что есть", "есть ли", "есть у вас", "у вас есть", "како",
               "какие", "какая", "что-нибудь", "что нибудь", "что-то", "что то", "нибудь", "популяр", "сытн", "остр",
               "легк", "лёгк", "необычн", "вегет", "постн", "подешев", "дешев", "подобр", "к нему", "к ней", "вместо",
               "разниц", "отлича", "похож", "друго", "ещё", "еще", "выбрать", "вин", "игрист", "десерт", "закуск",
               "салат", "суп", "паст", "пицц", "ролл", "суши", "сет", "гарнир", "соус", "горяч", "рыб", "мяс")
WINE_WORDS = ("вин", "игрист", "бокал", "бутыл", "красн", "бел", "розов", "сух", "сладк", "брют", "шампан", "просекко")


def free_menu_text(heard):
    """Меню для свободного разговора. Полный список дорого (треть запроса), шлём его, только когда гость выбирает;
    сорт и цвет вина — только когда речь о вине."""
    low = heard.lower()
    full = any(w in low for w in FREE_BROWSE)
    wine = any(w in low for w in WINE_WORDS)
    groups = {}
    for d in bot.dishes:
        groups.setdefault(d.category, []).append(f"{d.name} ({d.composition})" if wine and d.category == WINE_CATEGORY
                                                 else d.name)
    if not full:
        return "Разделы: " + "; ".join(groups) + ". Нужные блюда — в карточках."
    # барная карта большая: полностью шлём либо бар (гость про напитки), либо кухню, другое — только разделами
    bar = set(getattr(bot, "drink_cats", None) or [])
    if bar:
        toks = tokens(heard)
        about_bar = bool(bot.drink_word(toks)) or any(c in bar for c in bot.match_categories(toks)) or \
            any(w in low for w in ("выпит", "попит", "бар", "крепк", "покрепч", "безалког"))
        lines = [f"{c}: " + "; ".join(n) for c, n in groups.items() if (c in bar) == about_bar]
        rest = [c for c in groups if (c in bar) != about_bar]
        return "\n".join(lines) + ("\nЕщё разделы (блюда в карточках): " + "; ".join(rest) if rest else "")
    return "\n".join(f"{c}: " + "; ".join(n) for c, n in groups.items())


def free_card(d):
    """Карточка блюда покороче: длинные «История» и «Как готовим» обрезаем, иначе каждый ответ дорожает."""
    parts = [f"{d.name} (раздел {d.category}, цена {d.price} рублей" + (f" за {d.price_per}" if d.price_per else "") +
             (f", {d.volume}" if d.volume else "") + ")"]
    for label, val, n in (("Состав", d.composition, 160), ("Как готовим", d.cooking, 90), ("История", d.story, 160),
                          ("Особенности", d.features, 80), ("Хит", "да" if d.hit else "", 5),
                          ("Вино к блюду", d.wine, 40)):
        if val:
            v = str(val).rstrip(". ")
            parts.append(f"{label}: {v if len(v) <= n else v[:n].rsplit(' ', 1)[0] + '…'}")
    return ". ".join(parts)


def free_dish(name):
    """Блюдо по названию от модели: точное или единственное подходящее («Филадельфия сет» без «40 штук»)."""
    name = str(name or "").strip()
    d = bot.by_name.get(name.lower()) or bot.by_name.get(name.replace("«", "").replace("»", "").lower())
    if d:
        return d
    found = named_dishes(name)
    if len(found) == 1:
        return bot.by_id.get(next(iter(found)))
    m = bot.match_dishes(tokens(name))[:2]
    return m[0][0] if m and (len(m) == 1 or m[0][1] >= 1.5 * m[1][1]) else None


def free_known(heard, before, sess):
    """Блюда, которые гость может заказать словами «давай его»: названные сейчас, предложенные и из последних реплик."""
    def said(text):
        return set(named_dishes(text)) | {d.id for d in bot.dishes if d.name.lower() in text.lower()} | \
            {d.id for d, _ in bot.match_dishes(tokens(text))[:3]}
    known = said(heard) | set(before.get("suggested") or []) | {before.get("last_dish")}
    for h in sess["history"][-4:]:
        known |= said(h.get("reply", "")) | said(h.get("guest", ""))
    return known


async def free_step(heard, reply, state, before, sess, model_key):
    """Свободный разговор: модель отвечает сама и говорит, что заказать; заказ и аллергены делают правила.
    Возвращает (Reply, via, usage) или (None, via, info): тогда работает обычная схема."""
    model = CHAT_MODELS.get(model_key)
    toks = tokens(heard)
    if reply.intent in FREE_KEEP:
        return reply, f"chat_{model_key}_skip", {"total_tokens": 0}
    if getattr(reply, "numbered", False) and not has_word(toks, *REQUEST_VERBS, "аллерг", "посовет", "совет"):
        # «какие пасты есть?»: правила перечисляют весь раздел по номерам, с паузами и по 4 (модель сливает в строку)
        return reply, f"chat_{model_key}_skip", {"total_tokens": 0}
    # простая фраза об одном названном блюде («сколько стоит рибай», «давайте карбонару»): правила точны, модель не нужна
    low = heard.lower()
    simple = len(toks) <= 7 and "," not in heard and not any(w in low for w in FREE_BROWSE) and \
        not has_word(toks, "кстати", "также", "тоже", "потом", "но") and not (set(toks) & {"и", "а", "или"})
    said = named_dishes(heard)
    if simple and said and not before.get("pending_order") and (
            (reply.intent in CHAT_ECO_DISH and named_dish(heard, reply)) or
            (reply.intent in ("order", "order_clarify") and said <= {it.get("dish_id") for a in reply.actions
                                                                    for it in a.get("items") or []} |
             {it["dish_id"] for it in (state.get("pending_order") or {}).get("items", [])})):
        return reply, f"chat_{model_key}_skip", {"total_tokens": 0}
    po = before.get("pending_order")
    po_ids = {it["dish_id"] for it in po["items"]} if po else set()
    other_dish = any(d.id not in po_ids for d, _ in bot.match_dishes(toks)[:1])
    # короткий ответ на вопрос правил («средняя», «да», «нет») — правила знают, что спрашивали
    if (po or before.get("pending")) and len(toks) <= 4 and not (po and other_dish) and \
            reply.intent not in ("out_of_scope", "unclear", "clarify", "not_in_menu"):
        return reply, f"chat_{model_key}_skip", {"total_tokens": 0}
    history = sess["history"][-4:]
    ids = chat_cards(heard, reply, state, history)
    ids += [i for i in getattr(reply, "dish_ids", None) or [] if i not in ids][:3]
    cards = "\n".join(free_card(bot.by_id[i]) for i in ids[:7])
    ordered = ", ".join(f"{o['name']} × {o.get('qty', 1)}" for o in before.get("orders") or [])
    persona = {"name": bot.assistant_name.split(",")[0].strip() or "Катя", "venue": venue.get("name", ""),
               "bar": bool(getattr(bot, "drink_cats", None))}
    brain = giga if model_key.startswith("giga") else llm
    if not brain:
        return None, f"chat_{model_key}_error", {"error": "модель не подключена"}
    brain.last_error = ""
    res = await brain.free_chat(heard, reply.text, cards, free_menu_text(heard), ordered, history, persona, model, log)
    if not res:
        err = brain.last_error or "нет ответа"
        chat_usage_add(model_key, {}, err)
        if re.match(r"HTTP (401|402|403)", err):   # закончились деньги или ключ не годен: час по старой схеме
            _chat_off_until[0] = time.time() + CHAT_PAUSE_S
            log(f"ВНИМАНИЕ: разговорная модель {model_key} недоступна ({err[:80]}): час работаем по старой схеме")
        return None, f"chat_{model_key}_error", {"error": err}
    usage = res["usage"]
    chat_usage_add(model_key, usage)
    via = f"chat_{model_key}"
    notes = []
    state2 = copy.deepcopy(before)
    for k in ("sections", "want_pick"):
        if k in state:      # «Коктейли у нас авторские, …» — «авторские»; «хочу кофе» — «капучино»
            state2[k] = copy.deepcopy(state[k])
    if state.get("allergens"):
        state2["allergens"] = list(state["allergens"])   # «у меня аллергия на орехи» правила уже запомнили
    head, tail, actions, order_items = [], [], [], []
    if po and other_dish:
        # гость не ответил на «Прожарка?», а заговорил о другом: заказ уходит, детали уточнит официант
        act, phrase = bot.finish_order(state2, "уточнить у гостя")
        if act:
            actions.append(act)
            head.append(phrase + " Детали уточнит официант.")
    elif po:
        i, k = po["queue"][0]
        if bot.match_choice(toks, bot.by_id[po["items"][i]["dish_id"]].options[k][1]) is not None:
            # «средняя, и вина к нему посоветуйте»: ответ на уточнение уже разобрали правила
            state2 = copy.deepcopy(state)
            head.append(reply.text)
            actions += reply.actions
        else:
            act, phrase = bot.finish_order(state2, "уточнить у гостя")
            if act:
                actions.append(act)
                head.append(phrase + " Детали уточнит официант.")
    allergy, a_state = reply, state
    if reply.intent != "allergy" and has_word(toks, "аллерг", "непереносим"):
        # «аллергия на орехи, и закажи филадельфию»: правила могли ответить про заказ, аллергию разбираем отдельно
        a_state = copy.deepcopy(before)
        a_state.pop("pending_order", None)
        allergy = bot.answer(heard, a_state)
    if allergy.intent == "allergy":
        head.append(allergy.text)   # про аллергены говорят только правила
        actions += [a for a in allergy.actions if a["type"] == "suggest_waiter"]
        state2["allergens"] = list(a_state.get("allergens") or [])
        state2["pending"] = a_state.get("pending")
    for c in res["cancel"]:
        d = free_dish(c.get("dish"))
        mine = [o for o in state2.get("orders") or [] if d and o["dish_id"] == d.id]
        try:
            part = int(c.get("qty") or 0)
        except (TypeError, ValueError):
            part = 0
        if mine and 0 < part < sum(o["qty"] for o in mine):
            # «рамен один убери» из двух: убираем порцию, а не всё блюдо
            left = part
            for o in reversed(mine):
                take = min(left, o["qty"] - (1 if o is mine[0] else 0))
                o["qty"] -= take
                left -= take
            state2["orders"] = [o for o in state2["orders"] if o["qty"] > 0]
            head.append(f"Хорошо, убрала {portions(part) if part > 1 else 'одну порцию'}: {d.name}. Официант получит отмену.")
            actions.append(action("cancel", f"ОТМЕНА: {d.name} × {part}", [{"dish_id": d.id, "name": d.name, "qty": part}]))
        elif mine:
            r = bot.answer(f"Не хочу {d.name}", state2)
            if r.intent == "order_cancel":
                head.append(r.text)
                actions += r.actions
    asked = has_word(toks, *REQUEST_VERBS) or bool(set(toks) & APPROVE_WORDS) or \
        has_word(toks, "бер", "возьм", "оставь", "закажи", "бокал", "бутыл", "хорошо", "ладно", "окей") or \
        bool(set(toks) & {"мне", "нам", "ему", "ей"}) or \
        (bool(toks) and toks[0] in ("и", "еще", "плюс") and bool(before.get("orders")))   # «И карбонару» после заказа
    known = free_known(heard, before, sess)
    suggest = None
    for o in res["order"]:
        d = free_dish(o.get("dish"))
        if not d:
            notes.append(f"нет в меню: {o.get('dish')}")
            continue
        if not asked or d.id not in known:
            notes.append(f"не просил: {d.name}")   # заказывать за гостя нельзя
            if d.id not in known and not suggest:
                suggest = d   # «и вина посоветуйте»: модель сама выбрала вино — предлагаем, а не заказываем
            continue
        note = " ".join(str(o.get("note") or "").split())[:80]
        if note and not set(tokens(note)) & set(toks):
            notes.append(f"пожелание не из слов гостя: {note}")
            note = ""
        try:
            qty = max(1, min(20, int(o.get("qty") or 1)))
        except (TypeError, ValueError):
            qty = 1
        r = bot.answer(f"Принесите {qty} {d.name}" if qty > 1 else f"Принесите {d.name}", state2)
        if note:
            # пожелание гостя («один без яйца») — в заявку официанту; правилам не даём: «без яйца» они примут за аллергию
            for a in r.actions:
                if a["type"] == "order":
                    a["text"] += f" | {note}"
            for it in (state2.get("pending_order") or {}).get("items", [])[-1:]:
                it["notes"].append(note)
        if r.intent == "order":
            order_items.append(d.name + (f", {portions(qty)}" if qty > 1 else "") + (f", {note}" if note else ""))
            warn = [x for x in re.split(r"(?<=[.!?])\s+", r.text) if x.startswith(("Обратите", "Я предупредила"))]
            tail += warn
            actions += r.actions
        elif r.intent == "order_clarify":
            tail.append(r.text)   # «Прожарка: ...?» — вопрос в конце
            actions += r.actions
        else:
            notes.append(f"правила не заказали {d.name}: {r.intent}")
    say = trim_spoken(" ".join(res["say"].replace("«", "").replace("»", "").split()))
    if say:
        # «а дорадо большая?» — гость спрашивает про размер: вес назвать можно
        q_size = heard + (" вес" if has_word(toks, "больш", "маленьк", "размер", "наем", "наед", "хватит") else "")
        why = check_chat(q_size, reply.text, cards, say, [d.name for d in bot.dishes] + bot.categories,
                         [bot.by_id[i].name for i in ids])
        low = say.lower().replace("ё", "е")
        if not why and any(w in low for w in FREE_BANNED):
            why = "обещание, которого Катя не выполнит"
        # «в Калифорнии нет орехов» — про аллергены говорят только правила
        if not why and any(a.lower()[:4] in low for a in (state2.get("allergens") or []) + (state.get("allergens") or [])):
            why = "про аллерген гостя"
        if why == "про аллерген гостя" and allergy.intent != "allergy":
            notes.append(f"отклонено ({why}): {say}")
            say, why = "Про аллергены точно подскажет официант, на слово программы тут лучше не полагаться. Позвать его?", ""
            state2["pending"] = "suggest_waiter"
        if why:
            notes.append(f"отклонено ({why}): {say}")
            say = ""
    if say and any(a["type"] == "cancel" for a in actions):
        # «Хорошо, отменила: салат» уже сказали правила — повтор модели «ваш салат отменён» убираем
        parts = [p for p in re.split(r"(?<=[.!?])\s+", say) if "отмен" not in p.lower()]
        say = " ".join(parts)
    numbered_ids = None
    if say:
        listed = bot.number_spoken(say, state2)   # перечисление модели — по номерам и с паузами
        if listed:
            say, numbered_ids = listed, list(state2["suggested"])
    if suggest and not say:
        say = f"К нему советую {suggest.name}." if tail else f"Советую {suggest.name}. Принести?"
        state2["suggested"] = [suggest.id]
    if not (head or order_items or tail or say):
        usage = dict(usage, rejected="; ".join(notes) or "пусто")
        if reply.intent in FREE_ORDERISH:
            # «А дорадо большая?»: правила сочли это заказом, модель — нет; заказ за гостя не делаем
            state.clear()
            state.update(copy.deepcopy(before))
            return bot.out_of_scope(state), via + "_rejected", usage
        return None, via + "_rejected", usage   # модель ничего годного не сказала: обычная схема
    confirm = ("Записала и передала официанту: " + ", ".join(order_items) + ".") if order_items else ""
    text = " ".join(x for x in head + [confirm, say] + tail if x)
    r = type("R", (), {})()
    r.intent = "free_order" if order_items or any(a["type"] in ("order", "cancel") for a in actions) else "chat"
    r.text, r.ask_review = text, False
    # одна заявка на заказ вместо нескольких
    orders = [a for a in actions if a["type"] == "order"]
    if len(orders) > 1:
        merged = dict(orders[0], text="заказ: " + ", ".join(a["text"].split(": ", 1)[-1] for a in orders),
                      items=[it for a in orders for it in a.get("items") or []])
        actions = [a for a in actions if a["type"] != "order"] + [merged]
    r.actions = actions
    named = list(named_dishes(say)) if say else []
    r.dish_ids = named or ids[:3]
    if numbered_ids:
        r.dish_ids = numbered_ids
    elif named:
        state2["suggested"] = named
        state2["last_dish"] = named[0]
    state.clear()
    state.update(state2)
    if notes:
        usage = dict(usage, rejected="; ".join(notes))
    log(f"   свободный разговор: заказ {order_items}, отмена {res['cancel']}, заметки {notes}")
    return r, via, usage


async def flush_order(table, why):
    """Гость не ответил на уточнение (прожарка, молоко...): заказ всё равно уходит официанту.
    Возвращает фразу для гостя или пустую строку."""
    state = sessions.get(table)["state"]
    if not state.get("pending_order"):
        return ""
    act, phrase = bot.finish_order(state, "уточнить у гостя")
    sessions.save()
    if not act:
        return ""
    log(f"*** ЗАЯВКА официанту: стол {table}: order {act['text']} ({why})")
    await new_request(table, "order", act["text"], "", act.get("items"))
    return phrase + " Детали уточнит официант."


async def reply_to(ws, table, heard, stt_ms, src="voice", dry=False, tts=False, chat=""):
    """dry: проверка (ключ журнала) — заявки официанту не создаются, вместо озвучки только замер её времени."""
    t = time.time()
    sess = sessions.get(table)
    state = sess["state"]
    via = ""
    last_said = next((h["reply"] for h in reversed(sess["history"])
                      if h.get("intent") not in ("goodbye", "repeat", "decline", "thanks") and h.get("reply")), "")
    if is_repeat(heard) and last_said:
        reply = type("R", (), {})()
        reply.intent, reply.text, reply.actions, reply.ask_review = "repeat", last_said, [], False
    else:
        reply = None
    # проверка может выбрать модель полем chat ("off" = старая схема), гости получают CHAT_LIVE
    chat_key = (chat if dry and chat else CHAT_LIVE)
    if chat_key not in CHAT_MODELS or (not dry and _chat_off_until[0] > time.time()):
        chat_key = ""
    before = None
    if reply is None and not dry and IIKO:
        # счёт по заказу стола в iiko (только чтение): «сколько у нас выходит?» или «да» на предложение назвать сумму
        offered = state.pop("bill_sum_offer", None)
        said = " ".join(words(heard))
        text, intent = None, ""
        if (offered and is_yes_only(heard)) or SUM_RE.search(said):
            text, intent = await table_sum_text(table), "bill_sum"
        elif WAIT_RE.search(said):
            text, intent = await table_wait_text(table), "wait_time"
        if text:
            reply = type("R", (), {})()
            reply.intent, reply.text, reply.actions, reply.ask_review = intent, text, [], False
    if reply is None and state.get("cart") and is_cart_done(heard):
        reply = cart_reply(state)
    if reply is None:
        before = copy.deepcopy(state) if chat_key else None
        reply = bot.answer(heard, state)

    usage = None
    chat_info = None
    if chat_key and reply.intent not in ("repeat", "bill_sum", "wait_time"):
        step = free_step if chat_key.startswith("free") else chat_step
        done = await step(heard, reply, state, before, sess, chat_key)
        if done and done[0] is None:
            via, chat_info = done[1], done[2]   # модель не ответила: дальше обычная схема
        elif done:
            reply, via, usage = done
            chat_info = usage
    if usage is not None:
        pass    # разговорная схема уже ответила: старые шаги с моделью не нужны
    # языковая модель 1: непонятную фразу переписываем в простой вопрос, дальше отвечают обычные правила
    elif llm and LLM_UNDERSTAND and reply.intent != "repeat" and (reply.intent in ("out_of_scope", "not_in_menu", "clarify") or
                                   (reply.intent == "unclear" and len(heard.split()) >= 2)):
        last = bot.by_id.get(state.get("last_dish"))
        history = sess["history"][-HISTORY_FOR_LLM:] if HISTORY_FOR_LLM > 0 else []
        rewritten = await llm.rewrite(heard, bot.dishes, bot.categories, last.name if last else "", log,
                                      history=history)
        if rewritten:
            state2 = copy.deepcopy(state)
            r2 = bot.answer(rewritten, state2)
            log(f"   языковая модель поняла так: {rewritten!r} -> [{r2.intent}]")
            asked_waiter = any(h in heard.lower() for h in WAITER_HINTS)
            if r2.intent == "call_waiter" and not asked_waiter:
                log("   языковая модель хотела позвать официанта, но гость об этом не просил: не зову")
            elif r2.intent in ("order", "order_clarify") and not has_word(tokens(heard), *REQUEST_VERBS):
                log("   языковая модель сделала из вопроса заказ, но гость не заказывал: не передаю")
            elif r2.intent not in ("out_of_scope", "unclear", "not_in_menu", "clarify"):
                reply, via = r2, "llm_rewrite"
                state.clear()
                state.update(state2)
        else:
            log("   языковая модель: к меню и обслуживанию фраза не относится")

    # языковая модель 2: ответ о блюде рассказываем, как живой официант
    if usage is not None:
        pass    # разговорная схема: один вызов модели на фразу
    elif getattr(reply, "verbatim", False):
        pass    # готовая фраза ресторана из меню («Подача»): говорим как написано, без пересказа моделью
    elif llm and LLM_WAITER and reply.intent in WAITER_INTENTS and getattr(reply, "dish_ids", None) and \
            "нет в наличии" not in reply.text and "аллерг" not in reply.text:   # важное говорим дословно
        nice = await waiter_text(heard, reply)
        if nice:
            reply.text = nice
            via = (via + "+" if via else "") + "llm_waiter"
    elif llm and LLM_REPHRASE and reply.intent in REPHRASE_INTENTS:
        nice = await llm.rephrase(heard, reply.text, [d.name for d in bot.dishes], log)
        if nice:
            reply.text = nice
            via = (via + "+" if via else "") + "llm_rephrase"

    if not dry and IIKO and reply.intent == "orders":
        # «что мы уже заказали?» — всё, что в заказе стола в iiko (и от официанта, и от Кати)
        text = await table_items_text(table)
        if text:
            reply.text = text
    elif not dry and IIKO and reply.intent == "bill" and await table_sum_text(table):
        reply.text += " Хотите, скажу сумму вашего заказа?"
        state["bill_sum_offer"] = 1
    if not dry and IIKO and any(a["type"] in ("call_waiter", "bill", "order", "service") for a in reply.actions):
        reply.text = await name_the_waiter(table, reply.text)     # «позову вашего официанта Аню»

    shown = []
    if not dry:
        shown = note_shown(table, reply, state)
        offer = qr_offer(table, reply, shown, state)
        if offer:
            reply.text = (reply.text or "").rstrip() + offer
            log(f"Стол {table}: Катя предложила QR-код (фото блюда на телефоне)")

    logic_ms = int((time.time() - t) * 1000)
    sessions.add(table, heard, reply)

    for a in reply.actions:
        if a["type"] == "suggest_waiter":
            continue
        if a["type"] == "review" and a.get("feedback"):
            save_feedback(table, a["feedback"], a.get("source", "spontaneous"))
            if a.get("private"):
                log(f"Отзыв о персонале (стол {table}) — только в отчёт собственнику")
                continue
        if dry:
            continue
        log(f"*** ЗАЯВКА официанту: стол {table}: {a['type']} {a['text']}")
        await new_request(table, a["type"], a["text"], heard, a.get("items") if a["type"] == "order" else None)
    log(f"Гость (стол {table}): {heard!r}")
    log(f"Помощник [{reply.intent}]: {reply.text}")
    dialog_log(table, "reply", guest=heard, intent=reply.intent, via=via, reply=reply.text, src=src,
               orders=[a["text"] for a in reply.actions if a["type"] != "suggest_waiter"] or None,
               stt_ms=stt_ms or None, logic_ms=logic_ms,
               chat_tokens=(chat_info or {}).get("total_tokens"), chat_error=(chat_info or {}).get("error"))

    if not dry:
        await guest_push(table, shown)
    will_speak = USE_TTS and yandex.enabled
    await send_json(ws, {
        "type": "reply", "heard": heard, "intent": reply.intent, "text": reply.text,
        "actions": [dict(a, table=table) for a in reply.actions],
        "ask_review": reply.ask_review, "audio": will_speak, "via": via, "dishes": reply_dishes(reply),
        "memory": {"turns": len(sess["history"]), "allergens": state.get("allergens", []),
                   "orders": len(state.get("orders", []))},
        "timing_ms": {"stt": stt_ms, "logic": logic_ms},
    })
    if dry:
        tts_ms = 0
        if tts and USE_TTS and yandex.enabled:
            t2 = time.time()
            try:
                await yandex.synthesize(reply.text)
                tts_ms = int((time.time() - t2) * 1000)
            except grpc.aio.AioRpcError as err:
                log("ОШИБКА озвучки (проверка):", explain_grpc_error(err))
        await send_json(ws, {"type": "test_done", "logic_ms": logic_ms, "tts_ms": tts_ms, "via": via, "usage": chat_info})
        return
    spoken, tts_ms = await speak(ws, reply.text)
    if will_speak and not spoken:
        await send_json(ws, {"type": "audio_end"})  # чтобы клиент не ждал звук
    if spoken:
        log(f"   озвучка: {tts_ms} мс")


# ---------------------------------------------------------------- страница стола для гостя (QR на светильнике)
# Гость наводит камеру на QR-код светильника (лист для печати — в кабинете, Столы → «QR-коды»), открывается
# https://сервер/m/КОД. Страница держит WebSocket ?guest=КОД и только смотрит: когда Катя рассказывает о блюде,
# сервер шлёт его сюда (фото или видео из кабинета, описание, цена), и видно, как Катя поняла заказ.
# Заказать с неё нельзя: если QR сфотографировали и открыли дома, заказ всё равно идёт только голосом за столом.
# Новые гости за столом (посадка, заказ в iiko закрыт, стол долго молчал) — страница прежних гостей закрывается.
GUEST_MAX_PER_TABLE = 8
GUEST_MAX = 400
GUEST_CODE_RE = re.compile(r"^[A-Za-z0-9_-]{6,40}$")
GUEST_SHOWN = 12          # столько последних блюд разговора видно на странице
guest_pages = {}          # ключ стола -> {соединение страницы гостя: когда начался визит}
_media_cache = {}         # ресторан -> (время, {ключ блюда: {"photo": адрес, "video": адрес}})
_qr_cache = {}            # ключ стола -> (время, есть ли у стола QR-код)
# ответы, после которых Катя не предлагает QR (заказ, счёт, официант, аллергия ...): только рассказ о блюде
QR_OFFER_SKIP = FREE_KEEP | FREE_ORDERISH | {"free_order", "allergy", "repeat", "bill_sum", "wait_time", "cart_order", "orders",
                                             "goodbye", "unclear", "out_of_scope", "not_in_menu", "clarify"}


def media_key(name):
    """Ключ блюда для фото: как norm_name в кабинете (без регистра, «ё», кавычек и лишних пробелов)."""
    s = (name or "").lower().replace("ё", "е")
    s = "".join(ch if ch.isalnum() else " " for ch in s)
    return " ".join(s.split())


def media_of(rid):
    """Фото и видео блюд ресторана из кабинета (только чтение)."""
    if rid is None:
        return {}
    c = _media_cache.get(rid)
    if c and time.time() - c[0] < CABINET_CACHE_S:
        return c[1]
    out = {}
    for r in cabinet.q("SELECT dish_key, kind, file FROM dish_media WHERE restaurant_id = ? AND file != ''", rid):
        out.setdefault(r["dish_key"], {})[r["kind"]] = "/cabinet/media/%d/%s" % (int(rid), r["file"])
    _media_cache[rid] = (time.time(), out)
    return out


def table_has_qr(table):
    """У стола есть QR-код для гостей (его хоть раз печатали в кабинете)."""
    key = str(table)
    c = _qr_cache.get(key)
    if c and time.time() - c[0] < 60:
        return c[1]
    rid = key_rid(key)
    rows = cabinet.q("SELECT guest_code FROM tables WHERE restaurant_id = ? AND number = ?", rid, key_number(key)) \
        if rid is not None else []
    has = bool(rows and rows[0].get("guest_code"))
    _qr_cache[key] = (time.time(), has)
    return has


def guest_card(d, media):
    m = media.get(media_key(d.name), {})
    return {"id": d.id, "name": d.name, "cat": d.category, "price": d.price, "per": d.price_per, "vol": d.volume,
            "text": d.story or "", "comp": d.composition or "", "hit": bool(d.hit), "off": not d.available,
            "photo": m.get("photo", ""), "video": m.get("video", "")}


def guest_order(state):
    """Заказ стола, как его поняла Катя (официант его ещё проверит)."""
    lines = {}
    for o in state.get("orders", []):
        k = o.get("name", "")
        lines[k] = lines.get(k, 0) + int(o.get("qty", 1) or 1)
    out = [{"name": k, "qty": q, "state": "sent"} for k, q in lines.items()]
    po = state.get("pending_order") or {}
    out += [{"name": it.get("name", ""), "qty": it.get("qty", 1), "state": "asking"} for it in po.get("items", [])]
    out += [{"name": c.get("name", ""), "qty": c.get("qty", 1), "state": "cart"} for c in state.get("cart", [])]
    return out


def guest_update(table, focus=()):
    sess = sessions.get(table)
    st = sess["state"]
    media = media_of(key_rid(table))
    cards = [guest_card(bot.by_id[i], media) for i in st.get("shown", []) if i in bot.by_id]
    return {"type": "guest_update", "focus": list(focus), "shown": cards, "order": guest_order(st)}


async def guest_push(table, focus=()):
    pages = guest_pages.get(str(table))
    if not pages:
        return
    msg = guest_update(table, focus)
    for ws in list(pages):
        try:
            await send_json(ws, msg)
        except Exception:
            pages.pop(ws, None)


def note_shown(table, reply, state):
    """Блюда ответа — в «показанные» стола. Возвращает их id."""
    # сначала блюда, о которых ответ по правилам (в тексте «Цезарь» может стоять рядом с «пармезаном» из состава),
    # иначе — названные в тексте ответа (так говорит нейросеть)
    ids = [i for i in (getattr(reply, "dish_ids", None) or []) if i in bot.by_id][:3] or \
        [d["id"] for d in reply_dishes(reply)]
    if ids:
        old = state.get("shown", [])
        state["shown"] = (ids + [i for i in old if i not in ids])[:GUEST_SHOWN]
    return ids


def qr_offer(table, reply, ids, state):
    """Один раз за визит, когда Катя впервые рассказывает о блюде с фото: «наведите камеру на QR-код».
    Не предлагаем, если страница стола уже открыта (или открывалась у этих гостей)."""
    if not ids or reply.intent in QR_OFFER_SKIP or state.get("qr_offered") or state.get("qr_seen"):
        return ""
    if guest_pages.get(str(table)) or key_rid(table) is None:
        return ""
    media = media_of(key_rid(table))
    m = next((media[k] for k in (media_key(bot.by_id[i].name) for i in ids if i in bot.by_id) if k in media), None)
    if not m or not table_has_qr(table):
        return ""
    state["qr_offered"] = 1
    if m.get("video"):
        return " Если хотите увидеть, как это выглядит, наведите камеру телефона на QR-код на светильнике: там короткое видео."
    return " Если хотите посмотреть фото, наведите камеру телефона на QR-код на светильнике."


def guest_table_reset(table):
    """За столом новые гости: страницы прежних гостей закрываются (им больше не видно, что заказывают другие)."""
    pages = guest_pages.pop(str(table), None)
    if not pages:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    async def bye():
        for ws in list(pages):
            try:
                await send_json(ws, {"type": "guest_bye"})
                await ws.close(1000, "new guests")
            except Exception:
                pass
    loop.create_task(bye())


async def guest_conn(ws, code):
    code = (code or "").strip()
    rows = cabinet.q("SELECT restaurant_id, number FROM tables WHERE guest_code = ?", code) \
        if GUEST_CODE_RE.match(code) else []
    if not rows:
        await send_json(ws, {"type": "guest_error", "message": "QR-код не найден. Спросите официанта."})
        await ws.close(4004, "code")
        return
    rid, number = rows[0]["restaurant_id"], rows[0]["number"]
    current_rid.set(rid)
    table = table_key(rid, number)
    sess = sessions.get(table)      # до учёта страницы: стол мог долго молчать, тогда это уже новые гости
    pages = guest_pages.setdefault(table, {})
    if len(pages) >= GUEST_MAX_PER_TABLE or sum(len(p) for p in guest_pages.values()) >= GUEST_MAX:
        await send_json(ws, {"type": "guest_error", "message": "Слишком много открытых страниц у этого стола."})
        await ws.close(4008, "busy")
        return
    pages[ws] = sess.get("started")
    if not sess["state"].get("qr_seen"):
        sess["state"]["qr_seen"] = 1
        sessions.save()
        log(f"Стол {table}: гость открыл страницу стола по QR")
        dialog_log(table, "guest_page", note="гость открыл страницу стола по QR")
    brain = brain_for(rid)
    media = media_of(rid)
    try:
        await send_json(ws, {"type": "guest_hello", "table": number, "restaurant": brain.venue.get("name") or "",
                             "assistant": brain.bot.assistant_name or "Катя",
                             "menu": [guest_card(d, media) for d in brain.bot.dishes]})
        await send_json(ws, guest_update(table))
        async for _ in ws:      # страница только смотрит: всё, что она присылает, не читаем
            pass
    except websockets.ConnectionClosed:
        pass
    finally:
        p = guest_pages.get(table)
        if p is not None:
            p.pop(ws, None)
            if not p:
                guest_pages.pop(table, None)


# ---------------------------------------------------------------- панель «Платы»
# Платы на столах шлют сюда своё состояние (раз в 5 с) и копию всего, что пишут в Serial.
# Страница https://сервер/devices (пароль ADMIN_TOKEN) показывает это вживую и передаёт платам команды.
# Ключ LOGS_TOKEN открывает то же только для чтения: /devices/api?key=КЛЮЧ (так журнал плат читает Claude).
DEVLOG_DIR = os.path.join(DATA_DIR, "device_logs")     # журнал плат: один файл на день
DEV_LOG_KEEP = 500                                     # столько последних строк каждой платы держим в памяти
DEV_CMD_RE = re.compile(r"^/(status|tone|touch|say|fw|ota|stop|reboot|mic( \d{1,3})?|vol \d{1,3}"
                        r"|sens \d(\.\d{1,3})?|micshift \d{1,2}|selftest|noise|autovol (on|off)|volmin \d{1,3}"
                        r"|noiseq -?\d{1,3}(\.\d)? -?\d{1,3}(\.\d)?)$")
dev_info = {}        # номер стола -> {"online", "seen", "status", "status_at", "log": deque[(n, время, строка)], "n"}
admins = set()       # открытые страницы «Платы»


def dev_entry(table):
    key = str(table)
    d = dev_info.get(key)
    if d is None:
        d = dev_info[key] = {"online": False, "seen": 0, "status": {}, "status_at": 0,
                             "log": collections.deque(maxlen=DEV_LOG_KEEP), "n": 0}
    return d


def dev_snapshot(d, lines=300):
    return {"online": d["online"], "seen": d["seen"], "status": d["status"], "status_at": d["status_at"],
            "log": list(d["log"])[-lines:]}


async def broadcast_admins(obj):
    if not admins:
        return
    data = json.dumps(obj, ensure_ascii=False)
    for a in list(admins):
        try:
            await a.send(data)
        except Exception:
            admins.discard(a)


async def dev_log_add(table, lines):
    """Строки журнала платы: в память, в файл и на открытые страницы «Платы»."""
    key = str(table)
    if key in ("?", "", "0", "None") or not lines:
        return
    d = dev_entry(key)
    now = time.strftime("%H:%M:%S")
    new = []
    for line in lines:
        d["n"] += 1
        rec = (d["n"], now, str(line)[:300])
        d["log"].append(rec)
        new.append(rec)
    if DIALOG_DAYS > 0:
        try:
            os.makedirs(DEVLOG_DIR, exist_ok=True)
            day = time.strftime("%Y-%m-%d")
            with open(os.path.join(DEVLOG_DIR, day + ".log"), "a", encoding="utf-8") as f:
                for _, t, line in new:
                    f.write(f"{t} стол {key} | {line}\n")
            old = time.strftime("%Y-%m-%d", time.localtime(time.time() - DIALOG_DAYS * 86400))
            for name in os.listdir(DEVLOG_DIR):
                if name.endswith(".log") and name[:10] <= old:
                    os.remove(os.path.join(DEVLOG_DIR, name))
        except OSError as err:
            log("Не удалось записать журнал платы:", err)
    await broadcast_admins({"type": "dev_log", "table": key, "lines": new})


async def dev_set_online(table, on):
    key = str(table)
    if key in ("?", "", "0", "None"):
        return
    d = dev_entry(key)
    if d["online"] == on:
        return
    d["online"] = on
    d["seen"] = time.time()
    await dev_log_add(key, ["— сервер: плата на связи" if on else "— сервер: связь с платой пропала"])
    await broadcast_admins({"type": "dev_online", "table": key, "online": on, "seen": d["seen"]})


async def dev_set_status(table, st):
    key = str(table)
    if key in ("?", "", "0", "None"):
        return
    d = dev_entry(key)
    st.pop("type", None)
    d["status"] = st
    d["status_at"] = d["seen"] = time.time()
    await broadcast_admins({"type": "dev_status", "table": key, "status": st, "at": d["status_at"]})


def devices_api_response(path, headers):
    """GET /devices/api?key=КЛЮЧ[&table=5][&lines=200][&format=text]: состояние и журнал плат, только чтение.
    Подходит ключ ADMIN_TOKEN или LOGS_TOKEN."""
    q = parse_qs(urlparse(path).query)
    key = (q.get("key") or [""])[0] or headers.get("X-Logs-Key", "")
    ok = any(t and hmac.compare_digest(key.encode(), t.encode()) for t in (ADMIN_TOKEN, LOGS_TOKEN))
    if not ok:
        return HTTPStatus.FORBIDDEN, "text/plain; charset=utf-8", b"forbidden"
    want = (q.get("table") or [""])[0]
    try:
        lines = max(1, min(DEV_LOG_KEEP, int((q.get("lines") or ["200"])[0])))
    except ValueError:
        lines = 200
    tables = {k: dev_snapshot(v, lines) for k, v in sorted(dev_info.items()) if not want or k == want}
    if (q.get("format") or [""])[0] == "text":
        out = []
        for k, v in tables.items():
            out.append(f"===== стол {k}: {'на связи' if v['online'] else 'НЕТ СВЯЗИ'}, "
                       f"последний раз {time.strftime('%H:%M:%S', time.localtime(v['seen'])) if v['seen'] else '—'}")
            out.append("состояние: " + json.dumps(v["status"], ensure_ascii=False))
            out += [f"{t} | {line}" for _, t, line in v["log"]]
        return HTTPStatus.OK, "text/plain; charset=utf-8", ("\n".join(out) + "\n").encode()
    body = json.dumps({"now": time.time(), "tables": tables}, ensure_ascii=False).encode()
    return HTTPStatus.OK, "application/json; charset=utf-8", body



async def handle(ws, path=None):
    peer = getattr(ws, "remote_address", None)
    guest = (parse_qs(urlparse(connection_path(ws, path)).query).get("guest") or [""])[0]
    if guest:                    # страница стола гостя (QR на светильнике): только смотрит
        try:
            await guest_conn(ws, guest)
        except websockets.ConnectionClosed:
            pass
        return
    rights, rest, fixed_table, who, waiter_id = identify(connection_path(ws, path))
    current_rid.set(rest)        # ресторан этого подключения: его меню, его столы, его официанты
    if rights is None:
        log("Отклонено подключение с неверным паролем", peer)
        try:
            await send_json(ws, {"type": "error", "where": "auth", "message": "неверный пароль"})
            await ws.close(4001, "auth")
        except Exception:
            pass
        return
    log("Подключился клиент", peer, f"(ресторан {rest}, стол {fixed_table})" if fixed_table else
        (f"(ресторан {rest}, официант {who})" if who else ""))
    if rights == "device" and fixed_table is not None:
        keyed_devices[ws] = (parse_qs(urlparse(connection_path(ws, path)).query).get("token") or [""])[0].strip()
    table = "?"
    queue = None
    stt_task = None
    convo = {"on": False, "turns": 0, "silences": 0, "prompted": False, "active": False, "unheard": 0}
    rx = {"bytes": 0, "pcm": bytearray()}   # звук текущего хода (копия до 20 с, для разбора нераспознанного)
    role = {"v": ""}
    test_tables = set()                     # столы «тест-…» этой проверки (ключ журнала)
    voice = {"buf": None, "rate": 16000}    # рация: идёт запись голосового официанта

    def my_table(v):
        """Ключ стола по номеру из сообщения; плата с ключом из кабинета всегда за своим столом."""
        if fixed_table is not None:
            return table_key(rest, fixed_table)
        if v is None or str(v) in ("?", "", "0", "None"):
            return v
        return table_key(rest, str(v)[:20])

    async def register_device(t):
        key = str(t)
        if key in ("?", "", "0", "None"):
            return
        old = devices.get(key)
        if not old or old["ws"] is not ws:
            # то же соединение могло раньше числиться за другим столом
            for k in [k for k, v in devices.items() if v["ws"] is ws and k != key]:
                devices.pop(k, None)
            devices[key] = {"ws": ws, "convo": convo}
            await devices_changed()

    async def end_turn(next_step):
        if next_step == "sleep":
            convo["active"] = False
        await send_json(ws, {"type": "turn_end", "next": next_step})

    async def say_and_end(text, next_step):
        convo["last_say"] = text
        await send_json(ws, {"type": "say", "text": text})
        if not (await speak(ws, text))[0] and USE_TTS and yandex.enabled:
            await send_json(ws, {"type": "audio_end"})
        await end_turn(next_step)

    async def run_utterance(q, rate, gate=True):
        t_end = {"v": None}
        prev_say = convo.pop("last_say", "")     # что устройство сказало перед этим ходом

        async def on_partial(text):
            await send_json(ws, {"type": "partial", "text": text})

        async def on_final(text):
            t_end["v"] = t_end["v"] or time.time()
            await send_json(ws, {"type": "final", "text": text})

        try:
            heard = await yandex.recognize(q, rate, on_partial, on_final,
                                           silence_s=SILENCE_S if convo["on"] else None, gate=gate)
        except grpc.aio.AioRpcError as err:
            msg = explain_grpc_error(err)
            log("ОШИБКА распознавания:", msg)
            await send_json(ws, {"type": "error", "where": "stt", "message": msg})
            await end_turn("sleep")
            return
        stt_ms = int((time.time() - (t_end["v"] or time.time())) * 1000)

        if not convo["on"]:                       # старый режим: один вопрос, один ответ
            await reply_to(ws, table, heard, stt_ms)
            await end_turn("sleep")
            return

        # ---- режим разговора ----
        if not heard and rx["bytes"] >= NOT_HEARD_MIN_BYTES and convo["unheard"] < 2:
            # устройство прислало речь, но слов не разобрали: переспрашиваем, а не «Я ещё могу помочь?»
            convo["unheard"] += 1
            saved = save_unheard(table, rx["pcm"], rate)
            short = rx["bytes"] < SHORT_NOISE_BYTES
            log(f"Стол {table}: речь была ({rx['bytes'] / 32000:.1f} с), но слов не распознано, "
                + ("скорее шум: молча слушаю дальше" if short else "переспрашиваю")
                + (f"; звук: {saved}" if saved else ""))
            dialog_log(table, "unheard", note=f"речь {rx['bytes'] / 32000:.1f} с, слов не распознано"
                       + (", похоже на шум" if short else ", переспросил"))
            await send_json(ws, {"type": "silence"})
            if short:
                # короткий звук без слов (стук, эхо, шум зала): не перебиваем гостя «не расслышал»
                await end_turn("listen")
            else:
                await say_and_end(NOT_HEARD, "listen")
            return
        if not heard:
            convo["silences"] += 1
            await send_json(ws, {"type": "silence"})
            sent = await flush_order(table, "гость промолчал")
            if sent:
                await say_and_end(sent + " " + FAREWELL, "sleep")
                return
            if convo["turns"] > 0 and convo["silences"] == 1:
                log(f"Стол {table}: тишина, переспрашиваю")
                convo["prompted"] = True
                await say_and_end(FOLLOWUP_PROMPT, "listen")
            else:
                log(f"Стол {table}: тишина, засыпаю")
                await say_and_end(FAREWELL, "sleep")
            return

        st_now = sessions.get(table)["state"]
        # «нет» на «подсказать, как оплатить?» и «всё отлично, спасибо» на вопрос об отзыве — не прощание
        has_pending_order = bool(st_now.get("pending_order")) or st_now.get("pending") in ("review", "pay_help") or \
            bool(st_now.get("cart"))
        if convo["turns"] > 0 and is_goodbye(heard) and not has_pending_order:
            log(f"Гость (стол {table}): {heard!r} -> прощание, засыпаю")
            sessions.add(table, heard, type("R", (), {"intent": "goodbye", "text": FAREWELL})())
            dialog_log(table, "reply", guest=heard, intent="goodbye", reply=FAREWELL)
            await say_and_end(FAREWELL, "sleep")
            return

        if prev_say == NOT_HEARD and is_repeat(heard):
            # «что ты не расслышал?» сразу после «Простите, не расслышал»: просим повторить, а не повторяем старый ответ
            await say_and_end("Я не разобрал вашу прошлую фразу. Скажите её ещё раз, пожалуйста.", "listen")
            return
        if convo["prompted"]:
            # последним прозвучал вопрос «Я ещё могу помочь?»: прежнее «Позвать официанта?» уже не в силе
            sessions.get(table)["state"].pop("pending", None)
        if (convo["prompted"] and is_yes_only(heard)) or \
                ("понадоб" in heard.lower() and len(words(heard)) <= 4):   # «ты понадобилась»
            convo["prompted"] = False
            convo["silences"] = 0
            await say_and_end(LISTEN_AGAIN, "listen")
            return

        convo["prompted"] = False
        convo["silences"] = 0
        convo["unheard"] = 0
        convo["turns"] += 1
        await reply_to(ws, table, heard, stt_ms)
        await end_turn("listen" if convo["turns"] < MAX_TURNS else "sleep")

    try:
        async for message in ws:
            if isinstance(message, (bytes, bytearray)):
                if voice["buf"] is not None:          # голосовое рации, а не разговор с Катей
                    if len(voice["buf"]) < STAFF_MAX_S * voice["rate"] * 2:
                        voice["buf"] += message
                    continue
                if queue is not None:
                    queue.put_nowait(bytes(message))
                    rx["bytes"] += len(message)
                    if len(rx["pcm"]) < 20 * 32000:
                        rx["pcm"] += message
                continue

            try:
                msg = json.loads(message)
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue
            kind = msg.get("type")
            if rights == "admin":
                # панель «Платы»: смотрит состояние и журнал плат, передаёт им команды
                if kind == "hello":
                    admins.add(ws)
                    await send_json(ws, {"type": "dev_init", "can_cmd": True,
                                         "devices": {k: dev_snapshot(v) for k, v in dev_info.items()}})
                    log("Открыта панель «Платы»")
                elif kind == "dev_cmd":
                    key, cmd = str(msg.get("table", "")), str(msg.get("cmd", "")).strip()[:78]
                    dev = devices.get(key)
                    if not dev or dev["ws"] not in fw_by_ws:
                        await send_json(ws, {"type": "dev_cmd_error", "message": f"Плата стола {key} не на связи"})
                    elif not (DEV_CMD_RE.match(cmd) or (cmd and not cmd.startswith("/"))):
                        await send_json(ws, {"type": "dev_cmd_error", "message": f"Неизвестная команда: {cmd}"})
                    else:
                        await dev_log_add(key, [f"— панель: {cmd}"])
                        log(f"Стол {key}: команда с панели {cmd}")
                        await send_json(dev["ws"], {"type": "cmd", "cmd": cmd.replace('"', "'").replace("\\", " ")})
                elif kind == "ping":
                    await send_json(ws, {"type": "pong"})
                continue
            if rights == "tester":
                # ключ журнала: только текстовые вопросы на отдельных столах «тест-…»
                if kind == "text":
                    t_test = "тест-" + str(msg.get("table", "1"))[:20]
                    test_tables.add(t_test)
                    if msg.get("new"):
                        sessions.reset(t_test)
                    await reply_to(ws, t_test, str(msg.get("text", ""))[:300], 0, src="test",
                                   dry=True, tts=bool(msg.get("tts")), chat=str(msg.get("chat") or "")[:10])
                elif kind == "voice_sample":
                    # образцы голосов для выбора: {"voice": "alena", "role": "good", "speed": 1.0, "text": "..."}
                    await voice_sample(ws, msg)
                elif kind == "ping":
                    await send_json(ws, {"type": "pong"})
                continue
            if rights != "waiter" and (kind in WAITER_ONLY or (kind == "hello" and msg.get("role") == "waiter")):
                await send_json(ws, {"type": "error", "where": "auth",
                                     "message": "это может только официант: нужен пароль официанта"})
                continue

            if kind == "start":
                table = my_table(msg.get("table")) if "table" in msg or fixed_table is not None else \
                    (table if msg.get("followup") else "?")
                rate = int(msg.get("rate", 16000))
                await register_device(table)
                if not msg.get("followup"):
                    # новое нажатие кнопки
                    convo.update(on=bool(msg.get("conversation")), turns=0, silences=0, prompted=False, unheard=0)
                convo["active"] = True
                new_guests = False
                if msg.get("greet") and not msg.get("followup"):
                    new_guests = await guests_arrived(table)
                if not yandex.enabled:
                    await send_json(ws, {"type": "error", "where": "stt",
                                         "message": "на сервере не задан YC_API_KEY: распознавание речи недоступно"})
                    continue
                if msg.get("greet") and not msg.get("followup"):
                    await speak(ws, guest_welcome() if new_guests else GREETING)
                    await send_json(ws, {"type": "greeting_done"})
                queue = asyncio.Queue()
                rx["bytes"] = 0
                rx["pcm"] = bytearray()
                stt_task = asyncio.create_task(run_utterance(queue, rate, gate=not msg.get("vad")))
                await send_json(ws, {"type": "ready"})

            elif kind == "end":
                if queue is not None:
                    queue.put_nowait(None)

            elif kind == "text":
                # проверка без микрофона: готовый текст вместо звука
                table = my_table(msg.get("table")) if "table" in msg or fixed_table is not None else table
                await register_device(table)
                await reply_to(ws, table, str(msg.get("text", "")), 0, src="text")

            elif kind == "hello":
                # устройство на столе или приложение официанта представилось
                role["v"] = msg.get("role", "")
                if role["v"] == "waiter":
                    waiters.add(ws)
                    waiter_rid[ws] = rest
                    staff_set(ws, waiter_id, who, rest)       # вошёл по личному коду: сразу в смене для рации
                    if msg.get("watch"):
                        # общие часы ресторана: кто их носит, скажет PIN (watch_login)
                        watch_wearer[ws] = {"watch": str(msg["watch"])[:12], "name": ""}
                    await send_json(ws, {"type": "waiter_init", "requests": requests_of(rest),
                                         "history": history_of(rest), "now": time.time(),
                                         "tables": [key_number(k) for k in tables_of(rest)], "name": who,
                                         "all_tables": cabinet.table_numbers(rest) if rest is not None else [],
                                         "watches": watches_of(rest),
                                         "has_pin": cabinet.has_pin(waiter_id) if waiter_id else None,
                                         "restaurant": (cabinet.restaurant(rest) or {}).get("name", "") if rest is not None else "",
                                         "vapid": webpush.public if webpush else ""})
                    log("Подключилось приложение официанта" + (f": {who}" if who else "")
                        + (f" (часы {watch_wearer[ws]['watch']})" if ws in watch_wearer else ""))
                    if ws in watch_wearer:
                        await watches_changed(rest)
                else:
                    table = my_table(msg.get("table")) if "table" in msg or fixed_table is not None else table
                    await register_device(table)
                    if "fw" in msg:
                        fw_by_ws[ws] = int(msg.get("fw") or 0)
                        note = " (на проверке)" if msg.get("fw_trial") else ""
                        if msg.get("fw_failed"):
                            note += f"; ВНИМАНИЕ: прошивка версии {msg.get('fw_failed')} не прижилась, плата вернулась к прежней"
                        log(f"Стол {table}: прошивка версии {fw_by_ws[ws]}{note}")
                        await dev_set_online(table, True)
                        await offer_firmware(ws, table)
                    if msg.get("lamp"):
                        log(f"Стол {table}: светильник {str(msg['lamp'])[:8]}")
                    if msg.get("paired") and fixed_table is not None:
                        # светильник только что привязали к столу с телефона: подтверждает голосом
                        await speak(ws, f"Готово! Я светильник стола {fixed_table}. Коснитесь меня, и я помогу гостям.")

            elif kind == "status":
                # плата: состояние раз в 5 секунд (для панели «Платы»)
                if ws in fw_by_ws:
                    await dev_set_status(table, msg)

            elif kind == "log":
                # плата: новые строки своего журнала (то, что она пишет в Serial)
                if ws in fw_by_ws and isinstance(msg.get("lines"), list):
                    await dev_log_add(table, [str(x) for x in msg["lines"][:50]])

            elif kind == "ota_check":
                # плата спрашивает о новой прошивке (команда /ota)
                if "fw" in msg:
                    fw_by_ws[ws] = int(msg.get("fw") or 0)
                if not await offer_firmware(ws, table):
                    await send_json(ws, {"type": "ota_none"})

            elif kind == "fw_ok":
                fw_by_ws[ws] = int(msg.get("fw") or 0)
                log(f"Стол {table}: новая прошивка версии {fw_by_ws[ws]} проверена и оставлена")

            elif kind == "cancel":
                # гость нажал кнопку во время разговора
                if stt_task and not stt_task.done():
                    stt_task.cancel()
                if queue is not None:
                    queue.put_nowait(None)
                if msg.get("end"):
                    convo["on"] = False
                    convo["active"] = False
                    log(f"Стол {table}: гость завершил разговор кнопкой")
                    await flush_order(table, "разговор завершён кнопкой")
                else:
                    log(f"Стол {table}: гость прервал ответ кнопкой")

            elif kind in ("seat", "new_guests"):
                # официант посадил новых гостей: память стола очищается, устройство здоровается
                t_new = str(my_table(msg["table"]) if "table" in msg else table)
                sessions.reset(t_new)
                gone = [r for r in open_requests if str(r["table"]) == t_new]
                for r in gone:
                    await close_request(r, "посадили новых гостей", who)
                text = seat_welcome()
                dev = devices.get(t_new)
                announced, reason = False, ""
                if not dev:
                    reason = "устройство стола не подключено"
                elif dev["convo"].get("active"):
                    reason = "устройство сейчас разговаривает с гостем"
                else:
                    await send_json(dev["ws"], {"type": "announce", "text": text})
                    ok, _ = await speak(dev["ws"], text)
                    if not ok and USE_TTS and yandex.enabled:
                        await send_json(dev["ws"], {"type": "audio_end"})
                    await send_json(dev["ws"], {"type": "announce_end"})
                    announced = True
                log(f"Стол {t_new}: посадили новых гостей, память очищена, приветствие: "
                    f"{'сказано' if announced else 'нет (' + reason + ')'}")
                result = {"type": "seat_done", "table": t_new, "announced": announced, "reason": reason, "text": text}
                await send_json(ws, for_waiter(result))
                if dev and dev["ws"] is not ws:
                    await send_json(dev["ws"], {"type": "new_guests_done", "table": key_number(t_new)})
                if ws not in waiters:
                    await broadcast_waiters(result, rest)

            elif kind == "request_done":
                rid = msg.get("id")
                found = [r for r in open_requests if r["id"] == rid and key_rid(r["table"]) == rest]
                for r in found:
                    log(f"Заявка {rid} (стол {r['table']}) выполнена")
                    await close_request(r, "выполнено", who)
                if not found:           # уже закрыта (другим официантом): пусть исчезнет и здесь
                    await broadcast_waiters({"type": "request_done", "id": rid}, rest)

            elif kind == "iiko_menu":
                # приложение официанта: меню iiko для заказа
                menu = await asyncio.to_thread(iiko_menu_for, rest) if rest is not None else {"on": False}
                await send_json(ws, dict(menu, type="iiko_menu"))

            elif kind == "iiko_orders":
                # экран «Заказы»: открытые заказы столов из iiko (только чтение)
                res = await asyncio.to_thread(iiko_orders_for, rest, waiter_id) if rest is not None else {"on": False}
                await send_json(ws, dict(res, type="iiko_orders"))

            elif kind == "iiko_order":
                # официант отправляет заказ стола в iiko (свой или записанный Катей, тогда request_id)
                number = str(msg.get("table") or "")[:40]
                items = msg.get("items") if isinstance(msg.get("items"), list) else []
                busy_key = (rest, number)
                if rest is None or not number or not items:
                    ok, text = False, "Выберите стол и блюда."
                elif busy_key in _iiko_busy:
                    ok, text = False, "Заказ на этот стол уже отправляется, подождите."
                else:
                    _iiko_busy.add(busy_key)
                    try:
                        ok, text = await asyncio.to_thread(iiko_send_order, rest, number,
                                                           [i for i in items if isinstance(i, dict)],
                                                           str(msg.get("comment") or "")[:500], who, waiter_id)
                    finally:
                        _iiko_busy.discard(busy_key)
                log(f"iiko: {who or 'официант'}, стол {number}: {text}")
                rid_req = msg.get("request_id")
                await send_json(ws, {"type": "iiko_order_result", "ok": ok, "message": text, "table": number,
                                     "request_id": rid_req})
                if ok:
                    _iiko_cache.pop(("orders", cabinet.iiko_org(rest)), None)     # новый заказ сразу виден
                if ok and rid_req is not None:
                    found = [r for r in open_requests if r["id"] == rid_req and key_rid(r["table"]) == rest]
                    for r in found:
                        log(f"Заявка {rid_req} (стол {r['table']}) отправлена в iiko")
                        await close_request(r, "отправлено в iiko", who)
                    if not found:
                        await broadcast_waiters({"type": "request_done", "id": rid_req}, rest)

            elif kind == "request_take":
                # официант нажал «Принял» (на часах): остальные видят, что заявка уже не их
                rid = msg.get("id")
                by = who or str(msg.get("name") or "официант").strip()[:40] or "официант"
                for r in [r for r in open_requests if r["id"] == rid and key_rid(r["table"]) == rest]:
                    r["taken_by"] = by
                    log(f"Заявку {rid} (стол {r['table']}) принял: {by}")
                await broadcast_waiters({"type": "request_taken", "id": rid, "by": by}, rest)

            elif kind == "watch_login":
                # общие часы: официант вводит свой PIN из кабинета, и сервер знает, кто их сейчас носит
                pin = "".join(ch for ch in str(msg.get("pin", "")) if ch.isdigit())[:8]
                watch = watch_wearer.get(ws, {}).get("watch") or str(msg.get("watch") or "?")[:12]
                wait = max(pin_lock_left((rest, watch), PIN_MAX_FAILS), pin_lock_left((rest, "*"), PIN_MAX_FAILS_ALL))
                if wait:
                    await send_json(ws, {"type": "login_fail", "left": 0, "wait": wait})
                    continue
                w = cabinet.waiter_by_pin(rest, pin) if 4 <= len(pin) <= 6 and rest is not None else None
                if not w:
                    n = pin_failed((rest, watch))
                    pin_failed((rest, "*"))
                    log(f"Часы {watch}: неверный PIN ({n} подряд)")
                    await send_json(ws, {"type": "login_fail", "left": max(0, PIN_MAX_FAILS - n),
                                         "wait": pin_lock_left((rest, watch), PIN_MAX_FAILS)})
                    continue
                _pin_fails.pop((rest, watch), None)
                who, waiter_id = w["name"], w["id"]
                watch_wearer[ws] = {"watch": watch, "name": who}
                log(f"Часы {watch}: вошёл официант {who}")
                staff_set(ws, waiter_id, who, rest)
                await send_json(ws, {"type": "login_ok", "name": who})
                await watches_changed(rest)

            elif kind == "app_login":
                # приложение официанта: вход по ПИН (как в приложении кассы); на этом телефоне может работать любой
                # официант ресторана — дальше заявки, заказы и «Мои столы» идут от его имени
                pin = "".join(ch for ch in str(msg.get("pin", "")) if ch.isdigit())[:8]
                lock = (rest, "app-%x" % id(ws))
                wait = max(pin_lock_left(lock, PIN_MAX_FAILS), pin_lock_left((rest, "*"), PIN_MAX_FAILS_ALL))
                w = None if wait else (cabinet.waiter_by_pin(rest, pin) if 4 <= len(pin) <= 6 and rest is not None else None)
                if not w:
                    if not wait:
                        n = pin_failed(lock)
                        pin_failed((rest, "*"))
                        log(f"Приложение официанта: неверный ПИН ({n} подряд)")
                    await send_json(ws, {"type": "app_login", "ok": False, "wait": max(wait, pin_lock_left(lock, PIN_MAX_FAILS))})
                    continue
                _pin_fails.pop(lock, None)
                who, waiter_id = w["name"], w["id"]
                log(f"Приложение официанта: вошёл {who} по ПИН")
                staff_set(ws, waiter_id, who, rest)
                await send_json(ws, {"type": "app_login", "ok": True, "name": who})

            elif kind == "app_set_pin":
                # первый вход по личному коду: официант задаёт себе ПИН (можно тот же, что в iikoWaiter)
                pin = "".join(ch for ch in str(msg.get("pin", "")) if ch.isdigit())
                if not waiter_id or rest is None:
                    ok, text = False, "ПИН задаётся после входа по личному коду из кабинета."
                elif not 4 <= len(pin) <= 6 or len(set(pin)) == 1:
                    ok, text = False, "ПИН — от 4 до 6 цифр, не одна и та же цифра."
                elif pin_lock_left((rest, "set-%s" % waiter_id), PIN_MAX_FAILS):
                    ok, text = False, "Слишком много попыток, подождите несколько минут."
                else:
                    try:
                        ok = await asyncio.to_thread(cabinet.set_waiter_pin, rest, waiter_id, pin)
                    except sqlite3.Error as err:
                        log("Кабинет: не удалось сохранить ПИН:", err)
                        ok = None
                    if ok is False:
                        pin_failed((rest, "set-%s" % waiter_id))
                    text = "ПИН сохранён." if ok else ("Этот ПИН не подходит, выберите другой." if ok is False
                                                       else "Не удалось сохранить ПИН, попробуйте позже.")
                    ok = bool(ok)
                if ok:
                    log(f"Официант {who} задал себе ПИН")
                await send_json(ws, {"type": "app_set_pin", "ok": ok, "message": text})

            elif kind == "watch_logout":
                if watch_wearer.get(ws, {}).get("name"):
                    log(f"Часы {watch_wearer[ws]['watch']}: {watch_wearer[ws]['name']} сдал(а) часы")
                    watch_wearer[ws]["name"] = ""
                staff_on.pop(ws, None)
                who, waiter_id = "", None
                await send_json(ws, {"type": "logout_ok"})
                await watches_changed(rest)

            elif kind == "push_subscribe":
                # телефон официанта включил уведомления (страница /waiter)
                ok = bool(webpush) and webpush.subscribe(msg.get("sub"), rest, waiter_id, who)
                await send_json(ws, {"type": "push_subscribed", "ok": ok})

            elif kind == "push_unsubscribe":
                if webpush:
                    webpush.unsubscribe(msg.get("endpoint", ""))

            elif kind == "cart":
                # планшет с Катей: блюда, которые гость отметил «Нравится» (ещё не заказ)
                t_c = my_table(msg.get("table")) if "table" in msg or fixed_table is not None else table
                if t_c not in ("?", "", "0", "None", None):
                    items = []
                    for it in (msg.get("items") or [])[:30]:
                        if not isinstance(it, dict):
                            continue
                        try:
                            d = bot.by_id.get(int(it.get("id")))
                        except (TypeError, ValueError):
                            d = None
                        try:
                            qty = min(max(int(it.get("qty", 1)), 1), 20)
                        except (TypeError, ValueError):
                            qty = 1
                        if d:
                            items.append({"id": d.id, "name": d.name, "qty": qty})
                    st_c = sessions.get(t_c)["state"]
                    if items:
                        st_c["cart"] = items
                    else:
                        st_c.pop("cart", None)
                    sessions.save()
                    log(f"Стол {t_c}: корзина на планшете: {cart_line(items) or 'пусто'}")

            elif kind in ("voice_start", "voice_end", "staff_text", "staff_route", "staff_audio", "staff_recall",
                          "staff_history"):
                # рация официантов: только тот, кто вошёл по ПИН или личному коду (сервер знает, кто говорит)
                if staff_voice is None:
                    await send_json(ws, {"type": "staff_error", "message": "Рация включится после следующего обновления сервера."})
                    voice["buf"] = None
                elif not waiter_id or rest is None:
                    await send_json(ws, {"type": "staff_error", "message": "Войдите по ПИН, чтобы пользоваться рацией."})
                    voice["buf"] = None
                elif kind == "voice_start":
                    try:
                        voice["rate"] = min(max(int(msg.get("rate") or 16000), 8000), 48000)
                    except (TypeError, ValueError):
                        voice["rate"] = 16000
                    voice["buf"] = bytearray()
                elif kind == "voice_end":
                    pcm, voice["buf"] = voice["buf"], None
                    if not pcm or len(pcm) < voice["rate"] * 2 * 0.3:      # меньше 0,3 с — случайное нажатие
                        await send_json(ws, {"type": "staff_error", "message": "Слишком коротко, ничего не отправлено."})
                        continue
                    text = ""
                    if yandex.enabled:
                        try:
                            text = await yandex.recognize_pcm(bytes(pcm), voice["rate"])
                        except grpc.aio.AioRpcError as err:
                            log("Рация: ошибка распознавания:", explain_grpc_error(err))
                    await staff_new(ws, rest, waiter_id, who, text, pcm, voice["rate"])
                elif kind == "staff_text":
                    text = str(msg.get("text") or "").strip()[:500]
                    if text:
                        await staff_new(ws, rest, waiter_id, who, text)
                elif kind == "staff_route":
                    # отправитель выбрал, кому из тёзок (или "all" — всем)
                    m = staff_pending.pop(msg.get("id"), None)
                    if m and m["from_id"] == waiter_id:
                        to = msg.get("to")
                        await staff_deliver(ws, m, [] if to == "all" else [to])
                elif kind == "staff_audio":
                    got = staff_get_audio(msg.get("id"), waiter_id, rest)
                    await send_json(ws, got or {"type": "staff_error", "message": "Голосового уже нет."})
                elif kind == "staff_recall":
                    ok = await staff_recall(msg.get("id"), waiter_id, rest)
                    if not ok:
                        await send_json(ws, {"type": "staff_error", "message": "Отменить уже нельзя."})
                elif kind == "staff_history":
                    await send_json(ws, {"type": "staff_history", "items": [
                        staff_public(m) for m in staff_msgs if m["rid"] == rest and staff_visible(m, waiter_id)]})

            elif kind == "history":
                t_h = my_table(msg["table"]) if "table" in msg else table
                await send_json(ws, for_waiter({"type": "history", "table": t_h, "items": sessions.get(t_h)["history"]}))

            elif kind == "ping":
                await send_json(ws, {"type": "pong"})
    except websockets.ConnectionClosed:
        pass
    finally:
        for t_test in test_tables:
            sessions.reset(t_test)      # память проверочных столов не храним
        if stt_task and not stt_task.done():
            stt_task.cancel()
        waiters.discard(ws)
        waiter_rid.pop(ws, None)
        staff_on.pop(ws, None)
        if watch_wearer.pop(ws, None) is not None:
            await watches_changed(rest)
        admins.discard(ws)
        keyed_devices.pop(ws, None)
        lamp_key_misses.pop(ws, None)
        board = fw_by_ws.pop(ws, None) is not None
        gone = [k for k, v in devices.items() if v["ws"] is ws]
        for k in gone:
            devices.pop(k, None)
            if board:
                await dev_set_online(k, False)
        if gone:
            await devices_changed()
        log("Клиент отключился", peer)


HERE = os.path.dirname(os.path.abspath(__file__))

# приложение официанта как PWA: значок на экране, работа без браузерной рамки, push-уведомления
# (всё здесь же, в server.py: автообновление ставит только известные ему файлы)
WAITER_MANIFEST = json.dumps({
    "name": "Официант: заявки гостей", "short_name": "Официант", "id": "/waiter", "start_url": "/waiter",
    "scope": "/waiter", "display": "standalone", "background_color": "#000000", "theme_color": "#000000",
    "icons": [{"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
              {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"}],
}, ensure_ascii=False).encode()
WAITER_SW = r'''"use strict";
// Служба приложения официанта: показывает заявки уведомлениями, когда страница закрыта.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));
self.addEventListener("push", (e) => {
  let d = {};
  try { d = e.data.json(); } catch (err) { d = { title: "Новая заявка", body: e.data ? e.data.text() : "" }; }
  e.waitUntil(self.registration.showNotification(d.title || "Новая заявка", {
    body: d.body || "", tag: d.tag || undefined, renotify: true, requireInteraction: true,
    vibrate: [300, 100, 300, 100, 300], icon: "/icon-192.png", badge: "/icon-192.png",
    data: { url: d.url || "/waiter", id: d.id }
  }));
});
self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  const url = (e.notification.data && e.notification.data.url) || "/waiter";
  e.waitUntil(self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((list) => {
    for (const c of list) { if (c.url.indexOf("/waiter") >= 0 && "focus" in c) return c.focus(); }
    return self.clients.openWindow(url);
  }));
});
'''.encode()
ICON_192 = base64.b64decode(
    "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")
ICON_512 = base64.b64decode(
    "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")
STATIC = {"/waiter.webmanifest": ("application/manifest+json", WAITER_MANIFEST),
          "/waiter-sw.js": ("application/javascript; charset=utf-8", WAITER_SW),
          "/icon-192.png": ("image/png", ICON_192), "/icon-512.png": ("image/png", ICON_512),
          "/apple-touch-icon.png": ("image/png", ICON_192)}

PAGES = {"/": "phone_test.html", "/index.html": "phone_test.html", "/phone_test.html": "phone_test.html",
         "/waiter": "waiter.html", "/waiter.html": "waiter.html"}


# страница стола для гостя по QR-коду светильника (здесь же, в server.py: автообновление ставит только известные файлы)
GUEST_PAGE = r'''<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="referrer" content="no-referrer">
<meta name="theme-color" content="#f7f4ee" media="(prefers-color-scheme: light)">
<meta name="theme-color" content="#161513" media="(prefers-color-scheme: dark)">
<title>Меню стола</title>
<style>
  :root { --bg: #f7f4ee; --card: #ffffff; --text: #1d1b18; --muted: #6d675e; --line: #e5dfd4; --accent: #9a4a1c;
          --accent-text: #ffffff; --soft: #f1e7dc; }
  @media (prefers-color-scheme: dark) {
    :root { --bg: #161513; --card: #211f1c; --text: #f1ece4; --muted: #a59d91; --line: #35312b; --accent: #e08a52;
            --accent-text: #1a1107; --soft: #2d2620; }
  }
  * { box-sizing: border-box; }
  body { margin: 0; background: var(--bg); color: var(--text); font: 16px/1.45 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; }
  header { position: sticky; top: 0; z-index: 3; background: var(--bg); border-bottom: 1px solid var(--line);
           padding: max(10px, env(safe-area-inset-top)) 16px 0; }
  .top { display: flex; justify-content: space-between; align-items: baseline; gap: 10px; }
  .top b { font-size: 17px; }
  .top span { color: var(--muted); font-size: 14px; white-space: nowrap; }
  nav { display: flex; gap: 4px; margin-top: 8px; }
  nav button { flex: 1; font: inherit; font-size: 15px; background: none; border: 0; border-bottom: 2px solid transparent;
               color: var(--muted); padding: 8px 4px; cursor: pointer; }
  nav button.on { color: var(--text); border-color: var(--accent); font-weight: 600; }
  main { max-width: 640px; margin: 0 auto; padding: 16px 16px max(24px, env(safe-area-inset-bottom)); display: grid; gap: 16px; }
  .dish { background: var(--card); border: 1px solid var(--line); border-radius: 16px; overflow: hidden; }
  .dish .media { width: 100%; aspect-ratio: 4 / 3; object-fit: cover; display: block; background: var(--soft); }
  .dish .body { padding: 14px 16px 16px; display: grid; gap: 6px; }
  .dish h2 { margin: 0; font-size: 21px; line-height: 1.25; }
  .meta { color: var(--muted); font-size: 15px; }
  .price { font-weight: 700; color: var(--text); }
  .tag { display: inline-block; font-size: 12px; padding: 2px 8px; border-radius: 999px; background: var(--soft); color: var(--accent); margin-right: 4px; }
  .off { color: var(--muted); font-style: italic; }
  .empty { text-align: center; color: var(--muted); padding: 36px 12px; border: 1px dashed var(--line); border-radius: 16px; }
  .empty b { display: block; color: var(--text); font-size: 18px; margin-bottom: 6px; }
  h3 { font-size: 13px; text-transform: uppercase; letter-spacing: .04em; color: var(--muted); margin: 4px 0 -6px; }
  .strip { display: flex; gap: 10px; overflow-x: auto; padding-bottom: 4px; scroll-snap-type: x mandatory; }
  .mini { flex: 0 0 132px; background: var(--card); border: 1px solid var(--line); border-radius: 12px; overflow: hidden;
          cursor: pointer; scroll-snap-align: start; text-align: left; padding: 0; font: inherit; color: inherit; }
  .mini .ph { width: 100%; height: 88px; object-fit: cover; display: block; background: var(--soft); }
  .mini div { padding: 6px 8px 8px; font-size: 13px; line-height: 1.3; }
  .mini.on { border-color: var(--accent); }
  .order { background: var(--card); border: 1px solid var(--line); border-radius: 16px; padding: 12px 16px; display: grid; gap: 6px; }
  .order .ln { display: flex; justify-content: space-between; gap: 10px; }
  .order .st { color: var(--muted); font-size: 13px; white-space: nowrap; }
  .note { color: var(--muted); font-size: 14px; }
  .chips { display: flex; gap: 6px; overflow-x: auto; padding-bottom: 2px; }
  .chip { flex: 0 0 auto; font: inherit; font-size: 14px; border: 1px solid var(--line); border-radius: 999px; padding: 6px 12px;
          background: var(--card); color: var(--text); cursor: pointer; }
  .chip.on { background: var(--accent); border-color: var(--accent); color: var(--accent-text); }
  .row { display: flex; gap: 12px; align-items: center; background: var(--card); border: 1px solid var(--line);
         border-radius: 12px; padding: 8px; cursor: pointer; text-align: left; font: inherit; color: inherit; width: 100%; }
  .row .ph { width: 64px; height: 64px; border-radius: 8px; object-fit: cover; background: var(--soft); flex: 0 0 64px; }
  .row .t { min-width: 0; }
  .row .t b { display: block; font-weight: 600; }
  .list { display: grid; gap: 8px; }
  .status { position: fixed; left: 16px; right: 16px; bottom: max(16px, env(safe-area-inset-bottom)); max-width: 608px; margin: 0 auto;
            background: var(--text); color: var(--bg); border-radius: 12px; padding: 10px 14px; font-size: 14px; display: none; z-index: 5; }
  .flash { animation: flash 1.2s ease-out; }
  @keyframes flash { from { box-shadow: 0 0 0 4px var(--accent); } to { box-shadow: 0 0 0 0 transparent; } }
  @media (prefers-reduced-motion: reduce) { .flash { animation: none; } }
</style>
</head>
<body>
<header>
  <div class="top"><b id="rest">Меню</b><span id="tbl"></span></div>
  <nav><button data-tab="now" class="on">Сейчас</button><button data-tab="menu">Меню</button><button data-tab="order">Заказ</button></nav>
</header>
<main id="main"></main>
<div class="status" id="status"></div>
<script>
"use strict";
const code = (location.pathname.split("/")[2] || "").replace(/[^A-Za-z0-9_-]/g, "");
let menu = [], shown = [], order = [], cur = null, tab = "now", cat = "", katya = "Катя", closed = false, tries = 0;
const main = document.getElementById("main");
function esc(s) { return String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])); }
function status(t) { const s = document.getElementById("status"); s.textContent = t || ""; s.style.display = t ? "block" : "none"; }
function rub(n) { return n ? Number(n).toLocaleString("ru-RU") + " ₽" : ""; }
function priceLine(d) {
  const p = [d.price ? `<span class="price">${rub(d.price)}${d.per ? " за " + esc(d.per) : ""}</span>` : "", esc(d.vol || "")].filter(Boolean);
  return p.join(" · ");
}
function mediaHtml(d, cls) {
  if (d.video) return `<video class="${cls}" src="${esc(d.video)}" ${d.photo ? `poster="${esc(d.photo)}"` : ""} autoplay muted loop playsinline preload="auto"></video>`;
  if (d.photo) return `<img class="${cls}" src="${esc(d.photo)}" alt="${esc(d.name)}" loading="lazy">`;
  return "";
}
function dishCard(d) {
  return `<article class="dish" id="cur">${mediaHtml(d, "media")}<div class="body">
    <div>${d.hit ? `<span class="tag">хит</span>` : ""}<span class="meta">${esc(d.cat)}</span></div>
    <h2>${esc(d.name)}</h2>
    ${priceLine(d) ? `<div class="meta">${priceLine(d)}</div>` : ""}
    ${d.off ? `<div class="off">Сейчас нет в наличии</div>` : ""}
    ${d.text ? `<div>${esc(d.text)}</div>` : ""}
    ${d.comp ? `<div class="meta">Состав: ${esc(d.comp)}</div>` : ""}</div></article>`;
}
function thumb(d, cls) {
  return d.photo ? `<img class="${cls}" src="${esc(d.photo)}" alt="" loading="lazy">`
    : d.video ? `<video class="${cls}" src="${esc(d.video)}#t=0.5" muted playsinline preload="metadata"></video>` : `<div class="${cls}"></div>`;
}
function orderHtml() {
  if (!order.length) return `<div class="empty"><b>Заказа пока нет</b>Скажите вслух, что хотите заказать, и заказ появится здесь.</div>`;
  const st = { sent: "передано официанту", asking: `${esc(katya)} уточняет`, cart: "в корзине" };
  return `<div class="order">${order.map(o => `<div class="ln"><span>${esc(o.name)}${o.qty > 1 ? " × " + o.qty : ""}</span><span class="st">${st[o.state] || ""}</span></div>`).join("")}</div>
    <p class="note">Так ${esc(katya)} поняла ваш заказ. Официант его проверит. Если что-то не так, скажите об этом вслух или официанту: заказать или изменить заказ с этой страницы нельзя.</p>`;
}
function render(flash) {
  document.querySelectorAll("nav button").forEach(b => b.classList.toggle("on", b.dataset.tab === tab));
  if (tab === "now") {
    const c = cur || shown[0];
    main.innerHTML = (c ? dishCard(c) : `<div class="empty"><b>Спросите вслух о любом блюде</b>${esc(katya)} расскажет о нём, а здесь появятся фото, описание и цена.</div>`)
      + (shown.length > 1 ? `<h3>Вы спрашивали</h3><div class="strip">${shown.map(d => `<button class="mini ${c && d.id === c.id ? "on" : ""}" data-id="${d.id}">${thumb(d, "ph")}<div>${esc(d.name)}</div></button>`).join("")}</div>` : "")
      + (order.length ? `<h3>Ваш заказ</h3>` + orderHtml() : "");
    if (flash && c) { const el = document.getElementById("cur"); if (el) { el.classList.add("flash"); window.scrollTo({ top: 0, behavior: "smooth" }); } }
  } else if (tab === "menu") {
    const cats = [...new Set(menu.map(d => d.cat))];
    if (!cat || !cats.includes(cat)) cat = cats[0] || "";
    const list = menu.filter(d => d.cat === cat);
    main.innerHTML = menu.length ? `<div class="chips">${cats.map(c => `<button class="chip ${c === cat ? "on" : ""}" data-cat="${esc(c)}">${esc(c)}</button>`).join("")}</div>
      <div class="list">${list.map(d => `<button class="row" data-id="${d.id}">${thumb(d, "ph")}<span class="t"><b>${esc(d.name)}</b><span class="meta">${priceLine(d)}${d.off ? " · сейчас нет" : ""}</span></span></button>`).join("")}</div>`
      : `<div class="empty">Меню загружается…</div>`;
  } else {
    main.innerHTML = orderHtml();
  }
  main.querySelectorAll("[data-id]").forEach(b => b.onclick = () => {
    const id = Number(b.dataset.id);
    cur = shown.find(d => d.id === id) || menu.find(d => d.id === id) || cur;
    tab = "now"; render(true);
  });
  main.querySelectorAll("[data-cat]").forEach(b => b.onclick = () => { cat = b.dataset.cat; render(); });
}
document.querySelectorAll("nav button").forEach(b => b.onclick = () => { tab = b.dataset.tab; render(); });
function connect() {
  if (!code) { status("Неверная ссылка. Отсканируйте QR-код на светильнике ещё раз."); return; }
  const ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/?guest=" + encodeURIComponent(code));
  ws.onopen = () => { tries = 0; status(""); };
  ws.onmessage = ev => {
    let m; try { m = JSON.parse(ev.data); } catch (e) { return; }
    if (m.type === "guest_hello") {
      menu = m.menu || []; katya = m.assistant || katya;
      document.getElementById("rest").textContent = m.restaurant || "Меню";
      document.getElementById("tbl").textContent = "стол " + m.table;
      document.title = (m.restaurant || "Меню") + " · стол " + m.table;
      render();
    } else if (m.type === "guest_update") {
      shown = m.shown || []; order = m.order || [];
      const f = (m.focus || [])[0];
      if (f !== undefined) { cur = shown.find(d => d.id === f) || cur; tab = "now"; }
      render(f !== undefined);
    } else if (m.type === "guest_bye") {
      closed = true; menu = []; shown = []; order = []; cur = null;
      main.innerHTML = `<div class="empty"><b>Спасибо, что были у нас!</b>За столом новые гости. Чтобы снова открыть меню, отсканируйте QR-код на светильнике.</div>`;
    } else if (m.type === "guest_error") {
      closed = true; status(m.message || "Ошибка");
    }
  };
  ws.onclose = () => {
    if (closed) return;
    status("Нет связи, подключаюсь…");
    setTimeout(connect, Math.min(15000, 1000 * Math.pow(2, tries++)));
  };
}
render();
connect();
</script>
</body>
</html>
'''


# страница «Платы» (лежит прямо здесь, чтобы автообновление не требовало нового файла в списке)
DEVICES_PAGE = r'''<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>Платы на столах</title>
<style>
  :root {
    --bg: #f6f5f1; --card: #ffffff; --text: #1d1d1b; --muted: #6b6a66; --line: #e2e0d9;
    --accent: #1f6f5c; --accent-text: #ffffff; --warn: #a15c00; --bad: #b3261e; --sel: #e6f2ee; --log: #fbfaf7;
  }
  @media (prefers-color-scheme: dark) {
    :root {
      --bg: #151514; --card: #1f1f1d; --text: #efeee9; --muted: #a09f99; --line: #33322f;
      --accent: #3fae94; --accent-text: #0b1512; --warn: #e0a24a; --bad: #f2867d; --sel: #1b2b26; --log: #181817;
    }
  }
  * { box-sizing: border-box; }
  body { margin: 0; background: var(--bg); color: var(--text);
         font: 15px/1.4 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; }
  header { padding: 12px 16px; display: flex; align-items: center; justify-content: space-between;
           border-bottom: 1px solid var(--line); font-weight: 600; position: sticky; top: 0; background: var(--bg); z-index: 2; }
  main { padding: 16px; max-width: 980px; margin: 0 auto; display: grid; gap: 14px; }
  h2 { font-size: 13px; margin: 0 0 8px; color: var(--muted); font-weight: 600; text-transform: uppercase; letter-spacing: .03em; }
  .card { background: var(--card); border: 1px solid var(--line); border-radius: 12px; padding: 12px 14px; }
  .dot { width: 10px; height: 10px; border-radius: 50%; background: var(--bad); display: inline-block; flex: none; }
  .dot.on { background: var(--accent); }
  .dot.warn { background: var(--warn); }
  #tables { display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: 10px; }
  .tbl { cursor: pointer; display: grid; gap: 4px; text-align: left; font: inherit; color: inherit; }
  .tbl.sel { background: var(--sel); border-color: var(--accent); }
  .tbl .top { display: flex; align-items: center; gap: 8px; font-size: 18px; font-weight: 700; }
  .muted { color: var(--muted); font-size: 13px; }
  .bad { color: var(--bad); font-weight: 600; }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(170px, 1fr)); gap: 6px 14px; font-size: 14px; }
  .grid b { font-weight: 600; }
  .row { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
  button { font: inherit; border-radius: 10px; border: 1px solid var(--line); background: var(--card);
           color: var(--text); padding: 8px 12px; cursor: pointer; }
  button.primary { background: var(--accent); color: var(--accent-text); border: 0; font-weight: 600; }
  button.danger { color: var(--bad); }
  button:disabled { opacity: .5; cursor: default; }
  input { font: inherit; padding: 8px; border-radius: 8px; border: 1px solid var(--line); background: var(--bg); color: var(--text); }
  input.num { width: 5.5em; }
  #log { background: var(--log); border: 1px solid var(--line); border-radius: 10px; padding: 10px; margin: 0;
         height: 50vh; overflow: auto; white-space: pre-wrap; word-break: break-word;
         font: 12px/1.45 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
  #log .t { color: var(--muted); }
  #log .srv { color: var(--muted); font-style: italic; }
  #log .alarm { color: var(--bad); font-weight: 600; }
  .empty { color: var(--muted); text-align: center; padding: 18px; }
  a { color: var(--accent); }
  #toast { position: fixed; left: 16px; right: 16px; bottom: 16px; max-width: 600px; margin: 0 auto; padding: 12px 14px;
           border-radius: 12px; background: var(--text); color: var(--bg); display: none; z-index: 3; }
</style>
</head>
<body>
<header>Платы на столах <span id="conn" class="dot" title="связь с сервером"></span></header>
<main>
  <div id="keybox" class="card row" style="display:none">
    <span id="keymsg" style="flex-basis:100%" class="bad">Нужен пароль панели</span>
    <input id="keyinput" type="password" placeholder="ADMIN_TOKEN" style="flex:1;min-width:200px">
    <button id="keysave" class="primary">Войти</button>
    <label style="flex-basis:100%;display:flex;align-items:center;gap:8px" class="muted"><input id="keyshow" type="checkbox" style="width:auto"> Показать пароль</label>
  </div>
  <section>
    <h2>Столы</h2>
    <div id="tables"><div class="empty">Пока ни одна плата не выходила на связь</div></div>
  </section>
  <section id="detail" style="display:none">
    <h2 id="dtitle">Стол</h2>
    <div class="card grid" id="dstatus"></div>
    <div class="card" style="margin-top:10px;display:grid;gap:10px">
      <div class="row">
        <button data-cmd="/status">Состояние</button>
        <button data-cmd="/tone">Тест динамика</button>
        <button data-cmd="/selftest">Самопроверка</button>
        <button data-cmd="/noise">Шум зала</button>
        <button data-cmd="/mic 20">Тест микрофонов 20 с</button>
        <button data-cmd="/touch">Тест сенсора</button>
        <button data-cmd="/say">Сказать фразу</button>
        <button data-cmd="/stop">Стоп</button>
        <button data-cmd="/ota">Проверить обновление</button>
        <button data-cmd="/reboot" class="danger">Перезагрузить</button>
      </div>
      <div class="row">
        <label>Громкость в шумном зале, % <input id="s_vol" class="num" type="number" min="5" max="100"></label>
        <button data-set="vol">Сохранить</button>
        <label>в тихом, % <input id="s_volmin" class="num" type="number" min="5" max="100"></label>
        <button data-set="volmin">Сохранить</button>
        <label>Сенсор, порог × <input id="s_sens" class="num" type="number" min="1.02" max="2" step="0.01"></label>
        <button data-set="sens">Сохранить</button>
        <label>MIC_SHIFT <input id="s_mic" class="num" type="number" min="10" max="20"></label>
        <button data-set="micshift">Сохранить</button>
      </div>
      <div class="row">
        <input id="cmd" placeholder="Команда (/vol 70) или вопрос помощнику" style="flex:1;min-width:200px">
        <button id="cmdsend" class="primary">Отправить</button>
      </div>
      <div id="ro" class="muted" style="display:none">Только просмотр: команды доступны с паролем ADMIN_TOKEN.</div>
    </div>
    <div class="row" style="justify-content:space-between;margin:12px 0 6px">
      <h2 style="margin:0">Журнал платы</h2>
      <label class="muted"><input id="follow" type="checkbox" checked> листать за новыми строками</label>
    </div>
    <pre id="log"></pre>
  </section>
</main>
<div id="toast"></div>
<script>
const $ = (id) => document.getElementById(id);
function store(k, v) { try { localStorage.setItem(k, v); } catch (e) {} }
function load(k, d) { try { return localStorage.getItem(k) || d; } catch (e) { return d; } }
function toast(t) { const el = $("toast"); el.textContent = t; el.style.display = "block"; clearTimeout(toast.h); toast.h = setTimeout(() => el.style.display = "none", 4000); }
function esc(s) { return String(s).replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c])); }

// Ссылку вида https://сервер/devices?key=ПАРОЛЬ достаточно открыть один раз: пароль запомнится.
function initKey(name) {
  try {
    const u = new URL(location.href);
    const k = u.searchParams.get("key");
    if (k) { store(name, k); u.searchParams.delete("key"); history.replaceState(null, "", u.pathname + u.search + u.hash); }
  } catch (e) {}
  return load(name, "");
}
let KEY = initKey("akey");
let ws = null, devs = {}, sel = load("asel", ""), canCmd = false;

const NAMES = [
  ["fw", "Прошивка", (v, s) => v + (s.trial ? " (на проверке)" : "") + (s.ota_offer ? ", ждёт " + s.ota_offer : "")],
  ["up", "Работает", (v) => dur(v)],
  ["reset", "Причина запуска", (v) => /СБОЙ|ЗАВИСАНИЕ|ПРОСАДКА/.test(v) ? '<span class="bad">' + esc(v) + "</span>" : esc(v)],
  ["state", "Сейчас", esc],
  ["rssi", "Wi-Fi", (v) => v + " дБм " + (v > -60 ? "(отлично)" : v > -70 ? "(хорошо)" : v > -80 ? '<span class="bad">(слабо)</span>' : '<span class="bad">(очень слабо)</span>')],
  ["ip", "Адрес в сети", (v, s) => s.web ? '<a href="http://' + esc(v) + '/" target="_blank">' + esc(v) + "</a>" : esc(v)],
  ["heap", "Свободная память", (v, s) => kb(v) + " (мин. " + kb(s.heap_min) + ")"],
  ["psram", "PSRAM свободно", kb],
  ["temp", "Температура чипа", (v) => v + " °C"],
  ["vol_now", "Громкость сейчас", (v, s) => v + "%" + (s.autovol ? " (по шуму зала: " + s.vol_min + "–" + s.vol + "%)" : " (по шуму выключено)")],
  ["noise", "Шум зала", (v, s) => v + " дБ (тихо " + s.noise_q + ", шумно " + s.noise_l + ")"],
  ["selftest", "Самопроверка", (v) => /НЕТ|не дали/.test(v) ? '<span class="bad">' + esc(v) + "</span>" : esc(v)],
  ["vol", "Громкость", (v, s) => v + "%" + (s.vol_now !== undefined ? " в шумном зале" : "")],
  ["mic_shift", "MIC_SHIFT", (v, s) => v + ", микрофонов " + s.mics],
  ["sens", "Сенсор", (v, s) => "×" + v + (s.touch_base !== undefined ? ", ноль " + s.touch_base + ", сейчас " + s.touch_now : "")],
];
function dur(s) { s = +s; const d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60); return (d ? d + " д " : "") + (d || h ? h + " ч " : "") + m + " мин"; }
function kb(v) { return Math.round(v / 1024) + " КБ"; }
function ago(t) { if (!t) return "никогда"; const s = Math.round(Date.now() / 1000 - t); return s < 60 ? s + " с назад" : s < 3600 ? Math.round(s / 60) + " мин назад" : new Date(t * 1000).toLocaleString(); }

function renderTables() {
  const keys = Object.keys(devs).sort((a, b) => a.length - b.length || a.localeCompare(b));
  if (!keys.length) { $("tables").innerHTML = '<div class="empty">Пока ни одна плата не выходила на связь</div>'; return; }
  if (!sel || !devs[sel]) sel = keys[0];
  $("tables").innerHTML = keys.map((k) => {
    const d = devs[k], s = d.status || {};
    const stale = d.online && Date.now() / 1000 - (d.status_at || 0) > 20;
    const bad = /СБОЙ|ЗАВИСАНИЕ|ПРОСАДКА/.test(s.reset || "");
    return '<button class="card tbl' + (k === sel ? " sel" : "") + '" data-t="' + esc(k) + '">' +
      '<span class="top"><span class="dot ' + (d.online ? (stale ? "warn" : "on") : "") + '"></span>Стол ' + esc(k) + "</span>" +
      '<span class="muted">' + (d.online ? (s.state || "на связи") : "нет связи, " + ago(d.seen)) + "</span>" +
      '<span class="muted">' + (s.fw ? "прошивка " + s.fw + (s.trial ? " (проверка)" : "") : "") + (s.rssi ? ", Wi-Fi " + s.rssi : "") + "</span>" +
      (bad ? '<span class="bad">' + esc(s.reset) + "</span>" : "") + "</button>";
  }).join("");
  for (const b of $("tables").querySelectorAll(".tbl")) b.onclick = () => { sel = b.dataset.t; store("asel", sel); renderAll(); };
}
function renderStatus() {
  const d = devs[sel];
  if (!d) { $("detail").style.display = "none"; return; }
  $("detail").style.display = "block";
  const s = d.status || {};
  $("dtitle").textContent = "Стол " + sel + (d.online ? "" : " — нет связи с " + ago(d.seen));
  $("dstatus").innerHTML = NAMES.filter(([k]) => k in s).map(([k, n, f]) => "<div><b>" + n + ":</b> " + f(s[k], s) + "</div>").join("") +
    '<div class="muted">обновлено ' + ago(d.status_at) + "</div>";
  for (const [id, k] of [["s_vol", "vol"], ["s_volmin", "vol_min"], ["s_sens", "sens"], ["s_mic", "mic_shift"]])
    if (document.activeElement !== $(id) && s[k] !== undefined) $(id).value = s[k];
  for (const b of document.querySelectorAll("#detail button")) b.disabled = !canCmd || !d.online;
  $("ro").style.display = canCmd ? "none" : "block";
}
function lineHtml(r) {
  const [, t, line] = r;
  const cls = line.startsWith("— ") ? "srv" : /СБОЙ|ЗАВИСАНИЕ|ПРОСАДКА|ВНИМАНИЕ|Ошибка|НЕТ СИГНАЛА|не прижилась/.test(line) ? "alarm" : "";
  return '<span class="t">' + t + "</span> " + (cls ? '<span class="' + cls + '">' + esc(line) + "</span>" : esc(line));
}
function renderLog() {
  const d = devs[sel];
  $("log").innerHTML = d ? d.log.map(lineHtml).join("\n") : "";
  if ($("follow").checked) $("log").scrollTop = $("log").scrollHeight;
}
function renderAll() { renderTables(); renderStatus(); renderLog(); }

function entry(k) { return devs[k] || (devs[k] = { online: false, seen: 0, status: {}, status_at: 0, log: [] }); }
function sendCmd(c) {
  c = c.trim(); if (!c || !ws || ws.readyState !== 1) return;
  if (c === "/reboot" && !confirm("Перезагрузить плату стола " + sel + "?")) return;
  ws.send(JSON.stringify({ type: "dev_cmd", table: sel, cmd: c }));
}
for (const b of document.querySelectorAll("[data-cmd]")) b.onclick = () => sendCmd(b.dataset.cmd);
for (const b of document.querySelectorAll("[data-set]")) b.onclick = () => {
  const id = { vol: "s_vol", volmin: "s_volmin", sens: "s_sens", micshift: "s_mic" }[b.dataset.set];
  sendCmd("/" + b.dataset.set + " " + $(id).value);
};
$("cmdsend").onclick = () => { sendCmd($("cmd").value); $("cmd").value = ""; };
$("cmd").addEventListener("keydown", (e) => { if (e.key === "Enter") $("cmdsend").onclick(); });
$("keyshow").onchange = () => { $("keyinput").type = $("keyshow").checked ? "text" : "password"; };
$("keysave").onclick = () => { KEY = $("keyinput").value.trim(); store("akey", KEY); $("keybox").style.display = "none"; if (ws) ws.close(); else connect(); };
function askKey(msg) { $("keybox").style.display = "flex"; $("keymsg").textContent = msg; }

function connect() {
  const proto = location.protocol === "https:" ? "wss://" : "ws://";
  ws = new WebSocket(proto + location.host + "/" + (KEY ? "?token=" + encodeURIComponent(KEY) : ""));
  ws.onopen = () => { $("conn").classList.add("on"); ws.send(JSON.stringify({ type: "hello", role: "admin" })); };
  ws.onclose = (e) => {
    $("conn").classList.remove("on");
    if (e.code === 4001) { askKey(KEY ? "Пароль не подошёл" : "Нужен пароль панели (ADMIN_TOKEN)"); ws = null; return; }
    setTimeout(connect, 2000);
  };
  ws.onmessage = (e) => {
    if (typeof e.data !== "string") return;
    let m; try { m = JSON.parse(e.data); } catch (err) { return; }
    if (m.type === "dev_init") {
      devs = m.devices || {}; canCmd = !!m.can_cmd; renderAll();
    } else if (m.type === "dev_log") {
      const d = entry(m.table); d.log.push(...m.lines); if (d.log.length > 1000) d.log.splice(0, d.log.length - 1000);
      if (m.table === sel) {
        const end = $("follow").checked;
        $("log").insertAdjacentHTML("beforeend", (d.log.length > m.lines.length ? "\n" : "") + m.lines.map(lineHtml).join("\n"));
        if (end) $("log").scrollTop = $("log").scrollHeight;
      }
    } else if (m.type === "dev_status") {
      const d = entry(m.table); d.status = m.status; d.status_at = m.at; d.seen = m.at; d.online = true;
      renderTables(); if (m.table === sel) renderStatus();
    } else if (m.type === "dev_online") {
      const d = entry(m.table); d.online = m.online; d.seen = m.seen; renderTables(); if (m.table === sel) renderStatus();
    } else if (m.type === "dev_cmd_error") {
      toast(m.message);
    } else if (m.type === "error" && m.where === "auth") {
      askKey(m.message);
    }
  };
}
setInterval(() => { renderTables(); renderStatus(); }, 10000);
connect();
</script>
</body>
</html>
'''


def read_page(path):
    name = PAGES.get(path)
    if not name:
        return None
    try:
        with open(os.path.join(HERE, name), "rb") as f:
            return f.read()
    except OSError:
        return None


# ---------------------------------------------------------------- прошивка для плат на столах
FIRMWARE_FILE = os.environ.get("FIRMWARE_FILE", os.path.join(HERE, "firmware", "firmware.bin"))
FW_MAX_SIZE = 0x300000           # место под прошивку в плате (разметка ESP SR 16M): 3 МБ
_fw_cache = {"key": None, "info": None}


def firmware_info():
    """Прошивка, которую раздаём платам: {"version", "size", "md5", "data"} или None.
    Версию берём из самого файла (метка WAITER_FW_VERSION=N; в скетче), поэтому достаточно положить файл.
    Файл проверяется: это прошивка приложения для ESP32-S3, а не merged.bin и не файл другой платы."""
    try:
        st = os.stat(FIRMWARE_FILE)
    except OSError:
        return None
    key = (st.st_mtime, st.st_size)
    if _fw_cache["key"] == key:
        return _fw_cache["info"]
    _fw_cache["key"] = key
    _fw_cache["info"] = None
    try:
        with open(FIRMWARE_FILE, "rb") as f:
            data = f.read()
    except OSError as err:
        log("Прошивка: не удалось прочитать", FIRMWARE_FILE, err)
        return None
    problem = ""
    if len(data) < 0x100 or data[0] != 0xE9:
        problem = "это не файл прошивки ESP32"
    elif int.from_bytes(data[12:14], "little") != 9:
        problem = "прошивка не для ESP32-S3"
    elif data[0x20:0x24] != bytes.fromhex("3254cdab"):
        problem = "это не прошивка приложения (возможно, взят .merged.bin или .bootloader.bin вместо .ino.bin)"
    elif len(data) > FW_MAX_SIZE:
        problem = f"файл {len(data)} байт больше места в плате ({FW_MAX_SIZE})"
    m = re.search(rb"WAITER_FW_VERSION=(\d+);", data)
    if not problem and not m:
        problem = "в файле нет метки версии WAITER_FW_VERSION (скетч старше обновления по Wi-Fi?)"
    if problem:
        log(f"Прошивка {FIRMWARE_FILE} НЕ раздаётся: {problem}")
        return None
    info = {"version": int(m.group(1)), "size": len(data), "md5": hashlib.md5(data).hexdigest(), "data": data}
    _fw_cache["info"] = info
    log(f"Прошивка для плат: версия {info['version']}, {len(data)} байт")
    return info


async def offer_firmware(ws, table):
    """Если у платы прошивка старее файла на сервере, предлагаем ей обновиться. True, если предложили."""
    info = firmware_info()
    have = fw_by_ws.get(ws)
    if not info or have is None or info["version"] <= have:
        return False
    try:
        await send_json(ws, {"type": "ota", "version": info["version"], "size": info["size"], "md5": info["md5"]})
    except Exception:
        return False
    log(f"Стол {table}: предложил прошивку версии {info['version']} (у платы {have})")
    return True


keyed_devices = {}   # соединение платы с ключом стола из кабинета -> ключ
LAMP_KEYS_WATCH_S = float(os.environ.get("LAMP_KEYS_WATCH_S", "10"))
lamp_key_misses = {}


async def lamp_keys_watch():
    """Раз в 10 с (LAMP_KEYS_WATCH_S): светильник отвязали или привязали к столу другой — его ключ больше не действует.
    Отключаем его: светильник включит свою сеть и будет ждать новой привязки с телефона."""
    while True:
        await asyncio.sleep(LAMP_KEYS_WATCH_S)
        for ws, tok in list(keyed_devices.items()):
            # база кабинета при ошибке чтения отвечает «пусто»: отключаем, только если ключа нет дважды подряд
            gone = cabinet.device(tok) is None and os.path.exists(cabinet.path)
            lamp_key_misses[ws] = lamp_key_misses.get(ws, 0) + 1 if gone else 0
            if lamp_key_misses[ws] >= 2:
                keyed_devices.pop(ws, None)
                lamp_key_misses.pop(ws, None)
                log("Ключ стола отозван в кабинете: отключаю плату", getattr(ws, "remote_address", None))
                try:
                    await send_json(ws, {"type": "error", "where": "auth", "message": "светильник отвязан от стола"})
                    await ws.close(4001, "auth")
                except Exception:
                    pass


async def firmware_watch():
    """Раз в минуту: появилась новая прошивка, предлагаем её всем подключённым платам."""
    last = None
    while True:
        await asyncio.sleep(60)
        info = firmware_info()
        ver = info["version"] if info else None
        if ver is not None and ver != last:
            for key, dev in list(devices.items()):
                await offer_firmware(dev["ws"], key)
        last = ver


def firmware_response(path):
    """Ответ на GET /firmware/firmware.bin?token=ПАРОЛЬ_УСТРОЙСТВА: (статус, тип, тело, доп. заголовки)."""
    if identify(path)[0] is None:
        return HTTPStatus.FORBIDDEN, "text/plain; charset=utf-8", b"forbidden", {}
    info = firmware_info()
    if not info:
        return HTTPStatus.NOT_FOUND, "text/plain; charset=utf-8", b"no firmware", {}
    q = parse_qs(urlparse(path).query)
    log(f"Стол {(q.get('table') or ['?'])[0]}: скачивает прошивку версии {info['version']}")
    return HTTPStatus.OK, "application/octet-stream", info["data"], {"x-MD5": info["md5"]}


def process_request(*args):
    """Отдаёт тестовую страницу для телефона по обычному http-запросу; WebSocket пропускает дальше.
    Работает и с новой, и со старой версией библиотеки websockets."""
    a, b = args[0], args[1]
    if hasattr(b, "path"):              # новая версия: (connection, request)
        path, headers, new_api = b.path, b.headers, True
    else:                               # старая версия: (path, request_headers)
        path, headers, new_api = a, b, False
    if headers.get("Upgrade", "").lower() == "websocket":
        return None
    extra = {}
    if path.split("?")[0] in STATIC:
        ctype, body = STATIC[path.split("?")[0]]
        status = HTTPStatus.OK
        extra = {"Cache-Control": "no-cache"}
    elif path.split("?")[0] == "/firmware/firmware.bin":
        status, ctype, body, extra = firmware_response(path)
    elif path.split("?")[0] in ("/devices", "/devices/"):
        status, ctype, body = HTTPStatus.OK, "text/html; charset=utf-8", DEVICES_PAGE.encode()
        extra = {"Cache-Control": "no-store"}
    elif path.split("?")[0] == "/devices/api":
        status, ctype, body = devices_api_response(path, headers)
        extra = {"Cache-Control": "no-store"}
    elif path.split("?")[0].startswith("/m/"):
        status, ctype, body = HTTPStatus.OK, "text/html; charset=utf-8", GUEST_PAGE.encode()
        extra = {"Cache-Control": "no-cache", "Referrer-Policy": "no-referrer"}
    elif path.split("?")[0] == "/logs":
        status, ctype, body = logs_response(path, headers)
        extra = {"Cache-Control": "no-store"}
    elif path.split("?")[0] == "/report" and feedback:
        return report_request(a, path, headers, new_api)
    else:
        path = path.split("?")[0]
        page = read_page(path)
        if page is None:
            body, status = b"not found", HTTPStatus.NOT_FOUND
        else:
            body, status = page, HTTPStatus.OK
        ctype = "text/html; charset=utf-8" if page is not None else "text/plain; charset=utf-8"
    if new_api:
        resp = a.respond(status, "")
        resp.body = body
        for h in ("Content-Type", "Content-Length"):
            if h in resp.headers:
                del resp.headers[h]
        resp.headers["Content-Type"] = ctype
        resp.headers["Content-Length"] = str(len(body))
        for h, v in extra.items():
            resp.headers[h] = v
        return resp
    return status, [("Content-Type", ctype), ("Content-Length", str(len(body)))] + list(extra.items()), body


def report_request(conn, path, headers, new_api):
    """/report: отчёт по отзывам. Ответ собирается асинхронно (разбор может звать языковую модель)."""
    async def make():
        status, ctype, body = await feedback.report_response(
            path, headers, [d.name for d in bot.dishes] if bot else [], llm, LOGS_TOKEN, log=log)
        if new_api:
            resp = conn.respond(HTTPStatus(status), "")
            resp.body = body
            for h in ("Content-Type", "Content-Length"):
                if h in resp.headers:
                    del resp.headers[h]
            resp.headers["Content-Type"] = ctype
            resp.headers["Content-Length"] = str(len(body))
            resp.headers["Cache-Control"] = "no-store"
            return resp
        return HTTPStatus(status), [("Content-Type", ctype), ("Content-Length", str(len(body))),
                                    ("Cache-Control", "no-store")], body
    return make()


def local_ip():
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("10.255.255.255", 1))     # пакет не отправляется, нужен только выбор сетевой карты
        ip = sock.getsockname()[0]
        sock.close()
        return ip
    except OSError:
        return "адрес_компьютера"


async def main():
    global yandex, sessions, default_brain
    sessions = TableSessions(SESSIONS_FILE)
    if sessions.data:
        log(f"Память столов загружена: {', '.join(sorted(sessions.data))} (сброс: «Новые гости»)")
    default_brain = load_brain(MENU_FILE)
    v = default_brain.venue
    log(f"Меню загружено: {len(default_brain.bot.dishes)} блюд из {MENU_FILE}")
    log(f"Заведение: {v.get('name') or '(не указано)'}, помощник: {v.get('assistant')}, "
        f"спецпредложений: {len(v.get('specials', []))}")
    if os.path.exists(CABINET_DB):
        legacy = cabinet.legacy_rid()
        b = brain_for(legacy) if legacy is not None else None
        log(f"Кабинет ресторанов: {CABINET_DB}; общие пароли относятся к ресторану {legacy}"
            + (f", его меню из кабинета: {len(b.bot.dishes)} блюд" if b is not None and b is not default_brain else
               ", меню в кабинете не включено: работаю по прежнему меню"))
    else:
        log(f"Кабинета ресторанов нет ({CABINET_DB}): один ресторан, как раньше")

    global webpush
    try:
        webpush = WebPush(VAPID_FILE, PUSH_FILE)
        log(f"Push-уведомления официантам: вкл, подписок {len(webpush.subs)}")
    except Exception as err:      # нет библиотеки cryptography и т.п.: всё остальное работает
        log("Push-уведомления выключены:", err)
    try:
        yandex = Yandex()
    except ImportError as err:
        sys.exit(f"Не установлена библиотека: {err}\nВыполните: py -3.13 -m pip install yandexcloud websockets openpyxl")
    global llm, giga
    if USE_LLM:
        if not (API_KEY and FOLDER_ID):
            log("ВНИМАНИЕ: LLM=1, но не заданы YC_API_KEY и YC_FOLDER_ID: языковая модель выключена.")
        else:
            llm = YandexLLM(API_KEY, FOLDER_ID, LLM_MODEL)
            log(f"Языковая модель: {LLM_MODEL}; понимание фраз: {'вкл' if LLM_UNDERSTAND else 'выкл'}, "
                f"ответы как у официанта: {'вкл' if LLM_WAITER else 'выкл'}, "
                f"старое оформление ответов: {'вкл' if LLM_REPHRASE else 'выкл'}")
    if os.environ.get("GIGACHAT_AUTH_KEY"):
        try:
            giga = GigaChatLLM(os.environ["GIGACHAT_AUTH_KEY"], os.environ.get("GIGACHAT_SCOPE", "GIGACHAT_API_PERS"),
                               os.environ.get("GIGACHAT_BASE"))
            log(f"GigaChat подключён; разговорная схема для гостей: {CHAT_LIVE}")
        except Exception as err:
            log("ОШИБКА GigaChat:", err)
    if not yandex.enabled:
        log("ВНИМАНИЕ: YC_API_KEY не задан. Работает только режим текста (--text / --chat в test_client.py), "
            "без распознавания и озвучки.")
    else:
        log(f"Яндекс подключён. Голос: {VOICE}, озвучка: {'вкл' if USE_TTS else 'выкл'}")

    async with websockets.serve(handle, HOST, PORT, max_size=2 ** 22, ping_interval=20,
                                process_request=process_request):
        log(f"Сервер слушает ws://{HOST}:{PORT}  (остановить: Ctrl+C)")
        firmware_info()
        asyncio.create_task(firmware_watch())
        asyncio.create_task(guests_watch())
        asyncio.create_task(requests_remind())
        asyncio.create_task(lamp_keys_watch())
        log(f"Панель «Платы»: {PUBLIC_URL or ''}/devices " + ("(пароль ADMIN_TOKEN)" if ADMIN_TOKEN else
            "— НЕТ ADMIN_TOKEN: команды платам выключены, просмотр только через /devices/api по LOGS_TOKEN"))
        if feedback is None:
            log("ВНИМАНИЕ: нет feedback.py: отзывы пишутся, но отчёта и Telegram нет "
                "(переустановите автообновление, см. README «Отзывы гостей»)")
        else:
            dish_names = lambda: [d.name for d in bot.dishes]
            asyncio.create_task(feedback.daily_loop(dish_names, lambda: llm, log=log))
            asyncio.create_task(feedback.telegram_loop(dish_names, lambda: llm, log=log))
            log(f"Отзывы гостей: {feedback.FEEDBACK_DIR}; отчёт по /report "
                + ("открыт по ключу REPORT_TOKEN" if feedback.REPORT_TOKEN else "только по LOGS_TOKEN (нет REPORT_TOKEN)")
                + f"; утренняя отправка в {feedback.REPORT_HOUR}:00: "
                + (", ".join(x for x in (
                    "почта" if feedback.email_enabled() else "",
                    f"Telegram ({len(feedback.tg_chats())} получ.)" if feedback.tg_enabled() else "")
                    if x) or "выключена (нет REPORT_EMAIL / SMTP_USER / SMTP_PASSWORD)"))
        if DIALOG_DAYS <= 0:
            log("Журнал разговоров выключен (DIALOG_DAYS=0)")
        else:
            log(f"Журнал разговоров: {DIALOG_DIR}, хранится {DIALOG_DAYS} дн.; чтение по /logs "
                + ("открыто по ключу LOGS_TOKEN" if LOGS_TOKEN else "закрыто (нет LOGS_TOKEN)"))
        base = PUBLIC_URL or f"http://{local_ip()}:{PORT}"
        log(f"Страница стола (тест с телефона): {base}/")
        log(f"Приложение официанта:             {base}/waiter")
        if AUTH_ON:
            log("Пароли включены: страницы спросят пароль (или откройте ссылку с ?key=ПАРОЛЬ один раз).")
        else:
            log("ВНИМАНИЕ: пароли не заданы, сервер открыт всем. В интернете так нельзя (см. DEVICE_TOKEN/WAITER_TOKEN).")
        await asyncio.Future()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nСервер остановлен.")

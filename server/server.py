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
    TTS_SPEED     скорость речи, 1.15 по умолчанию (1.0 — обычная скорость Яндекса)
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
    QUIZ_GOLD       образцы лучших официантов из игры-тренажёра, по умолчанию /var/lib/waiter/quiz/gold.json
                    (их отбирает управляющий; Катя перенимает тон и подачу, факты по-прежнему из меню)
    DIALOG_DAYS     сколько дней хранить журнал разговоров (только текст, без звука), по умолчанию 14; 0 = не вести
    ADMIN_TOKEN     пароль страницы «Платы» https://сервер/devices: состояние и журнал плат, тесты, настройки,
                    перезагрузка. Не задан = страница только для чтения по LOGS_TOKEN (без команд)
    LOGS_TOKEN      ключ к журналу: https://сервер/logs?key=КЛЮЧ (только чтение). Не задан = журнал никому не отдаётся
    LLM_CHAT        разговорная Катя для всех столов: free3 (по умолчанию, три ступени: правила, где могут; лёгкая модель
                    LLM_LIGHT на простые вопросы; Pro 5.1 на сложные и если лёгкая не справилась), free51 (откат: всё,
                    что не правила, ведёт Pro 5.1, правила оформляют заказ и отвечают про аллергию), eco51 (Pro 5.1, только если правила не уверены), pro51, giga-ultra... (см. CHAT_MODELS);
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
import secrets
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
from llm import YandexLLM, GigaChatLLM, GoldExamples, spoken_limit, check_chat, trim_spoken
from menu_logic import wine_stories
try:
    import dialog                    # сценарий разговора (решение Андрея 25.11.2026): шаг разговора держит сервер
    SCEN = dialog.Scenario()
except Exception as _err:            # нет файла (первая выкладка) или ошибка в стандарте — работаем по-старому
    SCEN = None
    print("Сценарий разговора не подключён:", _err)
SCENARIO_ON = os.environ.get("SCENARIO", "on").lower() not in ("off", "0", "no")
try:
    import agent as agent_mod        # Катя на нейросети (решение Андрея 26.11.2026), пока только тест-столы / AGENT_TABLES
except Exception as _err:
    agent_mod = None
    print("Катя на нейросети не подключена:", _err)
AGENT = None


def agent_on(table):
    """За этим столом разговор ведёт нейросеть (есть файл, ключ Яндекса и стол в AGENT_TABLES / тест-стол «ии»)."""
    return bool(agent_mod and os.environ.get("YC_API_KEY") and os.environ.get("YC_FOLDER_ID") and agent_mod.model_for(table))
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
TTS_SPEED = os.environ.get("TTS_SPEED", "1.15")    # 1.0 звучало медленно (Андрей 23.11.2026)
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
               "watch_login", "watch_logout", "watch_qr", "watch_claim", "iiko_menu", "iiko_order", "iiko_orders", "app_login", "app_set_pin",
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
# образцы лучших официантов из игры-тренажёра (quiz/): только подтверждённые управляющим; нет файла — нет образцов
gold = GoldExamples(os.environ.get("QUIZ_GOLD", "/var/lib/waiter/quiz/gold.json"))
# «разговорная» Катя: модели по ключу (LLM_CHAT для гостей, поле "chat" на тестовых столах)
CHAT_MODELS = {"lite": "yandexgpt-lite/latest", "pro": "yandexgpt-5-pro", "pro-rc": "yandexgpt-5.1", "pro51": "yandexgpt-5.1",
               "alice": "aliceai-llm", "flash": "aliceai-llm-flash", "qwen": "qwen3.6-35b-a3b", "eco51": "yandexgpt-5.1", "free51": "yandexgpt-5.1", "deepseek": "deepseek-v4.1-flash",
               "giga-lite": "GigaChat-2", "giga-pro": "GigaChat-2-Pro", "giga-max": "GigaChat-2-Max",
               "giga-ultra": "GigaChat-3-Ultra", "free3": "yandexgpt-5.1"}
# три ступени (ключ free3): 1) правила отвечают сами; 2) фраза с небольшим рассуждением — лёгкая модель;
# 3) сложная фраза (сравнить, подобрать под условия, несколько вопросов сразу) — Pro 5.1.
# YandexGPT Lite 5 Яндекс отключает 15.11.2026, замены Lite 5.1 нет, поэтому лёгкая ступень — Alice AI Flash
# (дешевле Lite). Другую лёгкую модель можно задать строкой LLM_LIGHT=... в /etc/waiter/env (например qwen3.6-35b-a3b).
CHAT_LIGHT_MODEL = os.environ.get("LLM_LIGHT", "aliceai-llm-flash").strip()
# примерная цена 1000 токенов в рублях (для счётчика /logs?usage=1; точные цены — в счёте Яндекса)
RUB_PER_1K = {"yandexgpt-5.1": 0.8, "aliceai-llm-flash": 0.1, "qwen3.6-35b-a3b": 0.2, "deepseek-v4.1-flash": 0.3}
giga = None   # GigaChat: только если в /etc/waiter/env есть GIGACHAT_AUTH_KEY
# разговорная Катя для всех столов: ключ из CHAT_MODELS; off = старая схема (правила + пересказ моделью)
CHAT_LIVE = os.environ.get("LLM_CHAT", "free3").strip().lower()
CHAT_USAGE_FILE = os.path.join(DATA_DIR, "chat_usage.json")   # сколько токенов потрачено (бесплатный запас GigaChat)
CHAT_PAUSE_S = 3600      # модель сказала «кончились токены / нет доступа»: час работаем по старой схеме
# экономный режим (ключи eco*): модель не зовём, если правила ответили уверенно
CHAT_ECO_ALWAYS = {"cart_order", "order", "order_cancel", "order_dup", "order_clarify", "orders", "call_waiter", "bill", "bill_offer",
                   "pay_help", "bye", "goodbye", "thanks", "decline", "review", "review_wait", "allergy",
                   "about", "sound_check", "tech", "venue", "no_drinks", "service",
                   "complaint", "relay_ask", "tips", "modify", "menu_overview", "choose",
                   "welcome", "take_order", "bill_upsell", "bill_ask", "order_fix", "advise", "wait_ask",
                   "wine_story", "wine_story_no"}
# про конкретное блюдо: уверенно, только если ответ про то блюдо, которое гость назвал в этой фразе
CHAT_ECO_DISH = {"price", "weight", "story", "dish_info", "composition", "cooking", "cook_time", "availability",
                 "wine_pairing", "compare", "contains"}
# свободный разговор (ключи free*): модель ведёт разговор сама, правила оформляют заказ и проверяют аллергены;
# эти ответы правил остаются как есть, модель не зовём
FREE_KEEP = {"orders", "call_waiter", "bill", "bill_offer", "pay_help", "bye", "goodbye", "thanks", "decline", "review",
             "review_wait", "sound_check", "tech", "tips", "complaint", "relay_ask", "service", "repeat",
             "welcome", "take_order", "bill_upsell", "bill_ask", "order_fix", "advise", "call_extra", "wait_ask",
             "wine_story", "wine_story_no"}     # история о вине — готовый текст (wine_stories.json), модель не пересказывает
# шаги официанта, которые ведут правила (заходы Андрея 23.11.2026): «Всё верно?», «что подать первым?»,
# «к стейку бокал вина?», «десерт перед счётом?» — ответ гостя на них разбирают правила, а не модель
WAITER_STEPS = {"serve_first", "offer", "bill_upsell", "bill_pay", "welcome", "advise", "call_extra", "call_ask", "advise_drink", "call_help",
                "wine_story"}
# о блюде Катя рассказывает своими словами на основе «Подачи» и состава, а не дословно (просьба Андрея 23.11.2026)
FREE_OWN_WORDS = {"story", "dish_info"}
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


REMARKS_DIR = os.path.join(DATA_DIR, "remarks")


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


# ---- автооценка ответов Кати (просьба Андрея 24.11.2026, «на недельку»): после каждого ответа лёгкая модель
# сверяет его с правилами и пишет в журнал строку kind=grade (✅/❌ и причина). На гостя не влияет: оценка идёт
# после ответа, в фоне. До даты GRADE_UNTIL (не включая её); GRADE_UNTIL=off — выключить сразу.
GRADE_UNTIL = os.environ.get("GRADE_UNTIL", "2026-12-01").strip()
GRADE_MODEL = os.environ.get("GRADE_MODEL", "").strip() or CHAT_LIGHT_MODEL
GRADE_SYSTEM = """Ты проверяешь ответы Кати — голосового помощника официанта в ресторане. Катя стоит на столе в светильнике.
Главная задача Кати — быстро позвать официанта и принять дозаказ, а не читать меню.
Правила:
1. Касание светильника: Катя спрашивает «Позвать официанта?». Официанта зовёт только после явного «да» или просьбы (счёт, заказ). На «нет» не зовёт.
2. После вызова: «Официант идёт. Что ему передать?» — сама ничего не предлагает; конкретная просьба — повторить и «Всё верно?»; «ничего» — «Хорошо». Если официант уже вызван, говорит «Официант уже идёт», а не зовёт снова.
3. Советы — только когда гость просит совета. Советует как официант: сначала ОДИН наводящий вопрос (плотно или перекусить, блюдо или напиток, безалкогольное или покрепче), потом 1–2 блюда. Не называет блюда, если гость не сказал, чего хочет. Не повторяет уже советованное.
4. Не больше трёх вариантов в одной фразе, без нумерованных списков.
5. Заказ: повторяет и спрашивает «Всё верно?», только потом «Передала официанту». Не обещает «добавлено», если не оформила заказ.
6. Цену и вес называет только если гость спросил. Про аллергию сама не отвечает — зовёт официанта.
7. Тон вежливый, сдержанный, коротко; без панибратства, без слова «фирменный».
8. Отвечает на то, что гость сказал, помнит контекст; не теряет нить разговора.
9. Свет светильника (включи, выключи, ярче, тише) Катя меняет сама — это правильно, официанта звать не нужно.
Ответь ОДНОЙ строкой JSON: {"ok": true или false, "why": "до 15 слов: что не так и как надо; если хорошо — почему"}"""
_grader = [None]


def grade_on():
    return bool(GRADE_UNTIL) and GRADE_UNTIL.lower() not in ("off", "0", "нет") and time.strftime("%Y-%m-%d") < GRADE_UNTIL


async def grade_reply(table, guest, reply, prev, at):
    """Фоновая оценка одного ответа Кати лёгкой моделью; результат — строка журнала kind=grade."""
    if not (API_KEY and FOLDER_ID):
        return
    if _grader[0] is None:
        _grader[0] = YandexLLM(API_KEY, FOLDER_ID, GRADE_MODEL)      # свой объект: счётчик токенов не путается с Катей
    g = _grader[0]
    user = (f"Прошлая реплика Кати: {prev or '(начало разговора)'}\nГость сказал: {guest}\nКатя ответила: {reply}\n"
            "Оцени ответ Кати.")
    out = await g.complete(GRADE_SYSTEM, user, max_tokens=80, temperature=0.0, log=lambda *a: None, timeout=15)
    chat_usage_add("grade", g.last_usage if out else {}, "" if out else (g.last_error or "нет ответа"))
    if not out:
        return
    m = re.search(r"\{.*\}", out, re.S)
    try:
        res = json.loads(m.group(0)) if m else {}
    except ValueError:
        res = {}
    if "ok" not in res:
        return
    ok = res.get("ok") in (True, "true", "да", 1)
    dialog_log(table, "grade", ok=ok, mark="✅" if ok else "❌", note=str(res.get("why") or "")[:200],
               guest=guest, reply=reply, at=at)


def tier_summary(u, key="free3"):
    """Сводка трёх ступеней для /logs?usage=1: сколько ответов дала каждая ступень и примерно во сколько рублей."""
    price = {"lite": RUB_PER_1K.get(CHAT_LIGHT_MODEL, 0.2), "pro": RUB_PER_1K.get(CHAT_MODELS.get(key, ""), 0.8)}
    days = sorted(set().union(*[(u.get(f"{key}-{t}") or {}).get("days", {}) for t in ("rules", "lite", "pro", "up")]))
    out = {"note": "rules = ответили правила; lite = лёгкая модель; pro = Pro 5.1; up = лёгкая не справилась и "
                   "фразу переспросили у Pro (её токены и в lite, и в pro); rub — примерно", "days": {}}

    def one(get):
        row = {}
        for t in ("rules", "lite", "pro", "up"):
            m = get(u.get(f"{key}-{t}") or {})
            row[t] = int(m.get("calls") or 0) - (int(m.get("errors") or 0) if t in ("lite", "pro") else 0)
            if t in price:
                row[t + "_tokens"] = int(m.get("tokens") or 0)
                row[t + "_rub"] = round(row[t + "_tokens"] / 1000 * price[t], 1)
        row["rub"] = round(row["lite_rub"] + row["pro_rub"], 1)
        return row
    out["total"] = one(lambda m: m)
    for d in days[-14:]:
        out["days"][d] = one(lambda m, d=d: m.get("days", {}).get(d) or {})
    return out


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
        u = dict(chat_usage_load(), live=CHAT_LIVE, light_model=CHAT_LIGHT_MODEL, paused_until=time.strftime(
                 "%Y-%m-%d %H:%M", time.localtime(_chat_off_until[0])) if _chat_off_until[0] > time.time() else "")
        u["tiers"] = tier_summary(u)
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
    grades = [r for r in rows if r.get("kind") == "grade"]
    if grades:
        good = sum(1 for r in grades if r.get("ok"))
        out.append(f"Автооценка ответов: ✅ {good}, ❌ {len(grades) - good}"
                   + (f" (включена до {GRADE_UNTIL})" if grade_on() else " (сейчас выключена)"))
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
        elif r["kind"] == "grade":
            out.append(f"{' ' * len(head)}  оценка {r.get('mark', '')} (к ответу {r.get('at', '')}): {r.get('note', '')}")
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
# «Секунду, сейчас подскажу»: пока нейросеть думает, светильник говорит короткую фразу, гость не слышит паузы.
# Звучит, только если ответа нет дольше THINK_DELAY_S (правила отвечают за сотые доли секунды — им фраза не нужна).
# Фразы идут по очереди, у каждого стола своя очередь; озвучены один раз и лежат в кэше (бесплатно).
# THINK_DELAY_S=0 в /etc/waiter/env — выключить.
# короткие (~1 с) — когда ответит быстрая Pro 5.1; длинные (~2,5 с) — когда лёгкая модель (она думает дольше)
THINK_PHRASES = ("Одну секундочку, я поищу.", "Так, дайте подумать.", "Одну минутку, загляну в меню.",
                 "Секунду, сейчас подскажу.", "Хороший вопрос, секунду.", "Сейчас посмотрю.")
THINK_PHRASES_LONG = ("Одну секундочку, загляну в меню и всё вам расскажу.",
                      "Хороший вопрос. Дайте мне минутку, я посмотрю, что у нас есть.",
                      "Минутку, сверюсь с меню, чтобы ничего не напутать.",
                      "Так, сейчас подумаю. Одну секундочку, пожалуйста.",
                      "Сейчас всё посмотрю, буквально одну минутку.",
                      "Дайте подумать секундочку, сейчас подскажу.")
THINK_DELAY_S = float(os.environ.get("THINK_DELAY_S", "0.6"))
THINK_SKIP = {"hello", "thanks", "bye", "goodbye", "decline", "complaint", "review", "review_wait", "sound_check",
              "tech", "about"}
_think_next = {}
SILENCE_S = float(os.environ.get("SILENCE_S", "6"))          # сколько ждать, пока гость заговорит
# плата с ESP-SR сама решает, что гость молчит, и присылает «end» без звука. Её часы идут позже наших:
# сначала до неё доходит и проигрывается «Чем вам помочь?», а при слабом Wi-Fi звук ещё и опаздывает.
# Поэтому для неё сервер ждёт дольше и не обрывает ход прощанием, пока плата ещё слушает гостя.
VAD_EXTRA_S = float(os.environ.get("VAD_EXTRA_S", "10"))
MAX_TURNS = int(os.environ.get("MAX_TURNS", "30"))           # максимум вопросов за одно нажатие (просьба Андрея 24.11.2026: было 10)
TURNS_LEFT_SAY = "Если нужно что-то ещё, коснитесь светильника."  # лимит кончился: не обрываем на вопросе молча
GOODBYE_WORDS = {"нет", "неа", "спасибо", "ничего", "ничем", "все", "всё", "хватит", "достаточно", "пока", "благодарю",
                 "стоп", "отбой", "свидания"}
GOODBYE_FILLER = {"не", "надо", "нужно", "больше", "пожалуйста", "а", "ну", "вот", "уже", "так", "большое", "вам", "нам",
                  "хорошо", "ладно", "отлично", "понятно", "ясно", "окей", "ок", "супер", "все", "понял", "поняла",
                  "да", "вроде", "наверное", "пожалуй", "думаю", "пока", "что", "сейчас", "ничего", "до", "всем"}
YES_ONLY = {"да", "ага", "угу", "можете", "можешь", "можно", "давайте", "давай", "конечно", "есть", "хочу", "хотим"}
NOT_HEARD = "Простите, не расслышала. Повторите, пожалуйста."
STOP_REPLY = "Хорошо, замолкаю. Если понадоблюсь, коснитесь светильника."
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


STOP_STEMS = ("стоп", "хватит", "замолч", "помолч", "отстан", "задолбал", "надоел", "заткн", "уймись")


# «Катя, замечание: …» (просьба Андрея 24.11.2026): обучение на рабочем месте. Человек поправляет прошлый ответ Кати
# голосом, сервер записывает замечание (REMARKS_DIR) вместе с этим ответом; Катя не заказывает, не советует и реплику не тратит.
REMARK_RE = re.compile(r"^\W*(?:(?:ну|так|слушай|это|вот)\s+)?(?:кат[яеюиь]|катенька)?\W*(?:замечани[еяй]|заметк[аиуе]|поправка)"
                       r"(?:\s+(?:такое|такое\s+же|к\s+ответу|по\s+ответу))?(?=\W|$)\W*(.*)$", re.I | re.S)
REMARK_SAVED = "Записала замечание. Продолжаем."
REMARK_ASK = "Слушаю замечание."


def remark_of(heard, state):
    """Текст замечания или None. Пустая строка: сказали только «Катя, замечание» — само замечание будет следующей фразой."""
    text = (heard or "").strip()
    if state.get("remark_wait"):
        return text
    m = REMARK_RE.match(text)
    if not m:
        return None
    # «Заметка, Катя» — имя после слова не замечание (тест Андрея 24.11.2026: записалось замечание «катя»)
    return re.sub(r"(?i)^\W*(?:кат[яеюиь]|катенька)(?!\w)", "", m.group(1)).strip(" ,.:;—-")


def save_remark(table, remark, sess, src):
    """Замечание в REMARKS_DIR/ДАТА.jsonl: что сказал человек и к какому ответу Кати (последний в истории стола)."""
    last = sess["history"][-1] if sess.get("history") else {}
    rec = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "table": str(table), "remark": remark, "src": src,
           "about_guest": last.get("guest", ""), "about_reply": last.get("reply", ""), "about_intent": last.get("intent", "")}
    try:
        os.makedirs(REMARKS_DIR, exist_ok=True)
        with open(os.path.join(REMARKS_DIR, time.strftime("%Y-%m-%d") + ".jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError as err:
        log("Не удалось записать замечание:", err)
    return rec


def is_stop(text):
    """«Стоп», «хватит», «задолбала ты»: гость (или тот, кто настраивает светильник) просит замолчать."""
    w = words(text)
    return bool(w) and len(w) <= 6 and any(x == "стоп" or x.startswith(STOP_STEMS[1:]) for x in w) and \
        not any(x.startswith(WAITER_HINTS) for x in w) and "ли" not in w and "?" not in text


def is_repeat(text):
    """«Повтори», «что ты сказала?», «не расслышал» — просьба повторить прошлый ответ."""
    t = " ".join(words(text))
    w = t.split()
    # «с мясом, с каким ты сказала?», «какие ты назвала?» (журнал светильника 23.11)
    said = re.search(r"\b(как\w*|что|чего) (ты|вы) (сказал|назвал|говорил|предлагал|советовал)", t)
    return any(x.startswith("повтор") for x in w) or "что ты сказал" in t or "что вы сказал" in t or \
        (said and len(w) <= 8) or \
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

    def waiter_by_id(self, rid, wid):
        """Работающий официант ресторана по номеру (вход на часах по QR: билет хранит номер официанта)."""
        rows = self.q("SELECT id, restaurant_id, name FROM waiters WHERE restaurant_id = ? AND id = ? AND active = 1",
                      rid, wid)
        return rows[0] if rows else None

    def waiter_by_pin(self, rid, pin):
        """ПИН официанта из 4 цифр: на телефоне и на общих часах ресторана."""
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

    def waiters(self, rid):
        """Работающие официанты ресторана: [{"id", "name"}] (рация: адресат, который сейчас не на связи)."""
        return self.q("SELECT id, name FROM waiters WHERE restaurant_id = ? AND active = 1", rid)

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
        if wine_stories:
            # истории о винах: правки ресторана из кабинета (Меню → «Истории о винах») главнее исходных
            own = os.path.join(os.path.dirname(CABINET_DB), "restaurants", str(int(rid)), wine_stories.OWN_NAME)
            brain.bot.wine_stories = wine_stories.texts(brain.bot.dishes, own)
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
lamp_by_ws = {}      # соединение устройства -> номер светильника (4 цифры, из hello)

# Свет светильника голосом и автотест (22.11.2026). Команды плате: /light up|down|on|off|N (проценты),
# /autotest. «Выключи свет» = 0%, «включи» = 100% (решение Андрея 24.11.2026), остальное 10-100%.
LIGHT_NOUN_RE = re.compile(r"(?<![а-яё])(свет|света|свету|светом|подсветк\w*|освещени\w*|ламп\w*|светильник\w*)(?![а-яё])")
LIGHT_ALONE_RE = re.compile(r"(?<![а-яё])(ярче|поярче|темнее|потемнее|тусклее)(?![а-яё])")
LIGHT_OFF_RE = re.compile(r"(выключ|отключ|погас|потуш)\w*")
LIGHT_ON_RE = re.compile(r"(?<![а-яё])(включ|зажг|зажечь)\w*")
LIGHT_UP_RE = re.compile(r"(ярче|поярче|прибав\w*|посильнее|сильнее|побольше|больше|максимал\w*|на полную)")
LIGHT_DOWN_RE = re.compile(r"(тише|потише|темнее|потемнее|тусклее|приглуш\w*|убав\w*|поменьше|меньше|слабее|послабее|минимал\w*|притуш\w*)")
LIGHT_MAX_RE = re.compile(r"(максимум|максимал\w*|на полную|на всю|самый яркий|ярче некуда)")
LIGHT_MIN_RE = re.compile(r"(минимум|минимал\w*|самый тусклый|самый слабый)")
LIGHT_PCT_RE = re.compile(r"(\d{1,3})\s*(%|процент)")
AUTOTEST_RE = re.compile(r"авто\s*-?\s*тест")


def light_command(heard):
    """Фраза гостя про свет светильника -> (команда плате, ответ Кати) или None."""
    t = " ".join(words(heard)) if heard else ""
    t = t.replace("ё", "е")
    if not t or AUTOTEST_RE.search(t):
        return None
    if len(t.split()) <= 8 and "?" not in heard and (re.search(r"\bне (выключил|погасил)", t) or (
            re.search(r"\b(еще|все|осталось|остался|до сих пор) (горит|светит)\b", t) and re.search(r"\bсвет|\bламп", t))):
        # «нет, не выключила, ещё горит» (журнал 24.11): гость говорит про свет без слова «свет» — выключаем ещё раз
        return "/light off", "Выключаю ещё раз."
    if not (LIGHT_NOUN_RE.search(t) or LIGHT_ALONE_RE.search(t)):
        return None
    m = LIGHT_PCT_RE.search(heard.lower())
    if m:
        v = max(10, min(100, int(m.group(1))))
        return f"/light {v}", f"Хорошо, свет на {v} процентов."
    if "половин" in t:
        return "/light 50", "Хорошо, свет на половину."
    if LIGHT_MAX_RE.search(t):
        return "/light 100", "Хорошо, свет на полную."
    # решение Андрея 24.11.2026: «выключи свет» — совсем (0%), «включи свет» — на полную (100%)
    if LIGHT_OFF_RE.search(t):
        return "/light off", "Хорошо, выключила свет."
    if LIGHT_MIN_RE.search(t):
        return "/light 10", "Хорошо, сделала свет совсем мягким."
    if LIGHT_DOWN_RE.search(t):       # решение Андрея 24.11.2026: «свет тише / темнее» = 50%
        return "/light 50", "Хорошо, сделала свет потише."
    if LIGHT_UP_RE.search(t):
        return "/light up", "Хорошо, сделала свет ярче."
    if LIGHT_ON_RE.search(t):
        return "/light 100", "Хорошо, включила свет."
    return None


def autotest_command(heard, lamp):
    """«Автотест светильника 2145»: номер должен совпасть с номером этого светильника."""
    t = (heard or "").lower()
    if not AUTOTEST_RE.search(t.replace("ё", "е")):
        return None
    digits = "".join(ch for ch in t if ch.isdigit())
    if lamp and digits.endswith(str(lamp)):
        return "/autotest", "Запускаю автотест светильника. Слушайте подсказки."
    if lamp and digits:
        # журнал 08.12: «двадцать один пятнадцать» вместо 2145 — говорим, какой номер у этого светильника
        return "", f"Номер не совпал. Мой номер {' '.join(str(lamp))}."
    return "", "Скажите: автотест светильника и его номер из четырёх цифр."


LAMP_NO_RE = re.compile(r"(какой|скажи|назови)\w*\s.*\b(тво[йе]|у тебя|светильник\w*)\s.*номер|"
                        r"номер\s+(у\s+)?(тебя|светильник\w*)", re.I)


def lamp_number_reply(heard, lamp):
    """«А какой у тебя номер из 4 цифр?» (журнал 08.12: Катя молчала) — номер светильника без нейросети."""
    if lamp and LAMP_NO_RE.search(heard or ""):
        return "", f"Мой номер {' '.join(str(lamp))}."
    return None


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


# --------------------------------------------------------------------------
# ПИН ровно из 4 цифр (решение Андрея 23.11.2026) и вход на общих часах по QR.
# Часы без официанта показывают QR со ссылкой /waiter?watch=КОД (код живёт WATCH_QR_S и годится один раз).
# Официант наводит камеру своего телефона: приложение официанта (уже вошедшее по ПИН) шлёт watch_claim, сервер
# отдаёт часам билет (watch_ticket), часы входят им (watch_login с ticket) и помнят его, чтобы после обрыва связи
# и перезапуска сервера войти снова самим. Билет живёт смену (WATCH_TICKET_S), стирается при «Сдать часы»;
# на диске только его sha256.
# --------------------------------------------------------------------------
PIN_LEN = 4
WATCH_QR_S = 180
WATCH_TICKET_S = 18 * 3600
WATCH_TICKETS_FILE = os.environ.get("WATCH_TICKETS_FILE", os.path.join(DATA_DIR, "watch_tickets.json"))
watch_qr = {}        # код из QR на часах -> {"ws": соединение часов, "rid", "exp"}


def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _load_tickets():
    try:
        with open(WATCH_TICKETS_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return {k: v for k, v in data.items() if isinstance(v, dict) and v.get("exp", 0) > time.time()}
    except (OSError, ValueError):
        return {}


watch_tickets = _load_tickets()     # sha256(билет) -> {"rid", "wid", "exp"}


def _save_tickets():
    now = time.time()
    for k in [k for k, v in watch_tickets.items() if v["exp"] <= now]:
        watch_tickets.pop(k, None)
    try:
        tmp = WATCH_TICKETS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(watch_tickets, f)
        os.chmod(tmp, 0o600)
        os.replace(tmp, WATCH_TICKETS_FILE)
    except OSError as err:
        log("Часы: не сохранились билеты входа:", err)


def ticket_new(rid, wid):
    t = secrets.token_urlsafe(18)
    watch_tickets[_sha(t)] = {"rid": rid, "wid": wid, "exp": time.time() + WATCH_TICKET_S}
    _save_tickets()
    return t


def ticket_get(t):
    rec = watch_tickets.get(_sha(t)) if t else None
    return rec if rec and rec["exp"] > time.time() else None


def ticket_drop(t):
    if t and watch_tickets.pop(_sha(t), None) is not None:
        _save_tickets()


def watch_qr_new(ws, rid):
    now = time.time()
    for k in [k for k, v in watch_qr.items() if v["exp"] <= now or v["ws"] is ws]:
        watch_qr.pop(k, None)            # у часов один живой код: старый QR больше не годится
    code = secrets.token_urlsafe(9)
    watch_qr[code] = {"ws": ws, "rid": rid, "exp": now + WATCH_QR_S}
    return code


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
# Сообщения и их звук хранятся на диске ровно сутки (STAFF_KEEP_S), переживают перезапуск сервера, потом стираются:
# список — staff_radio/messages.json, звук каждого — staff_radio/<id>.pcm (PCM 16 бит моно).
staff_on = {}              # соединение -> {"id": официант кабинета, "name", "rid"}: кто в смене и где его часы/телефон
staff_msgs = []            # сообщения за сутки (звук — в файлах)
staff_pending = {}         # id -> сообщение, ждёт, кому из тёзок его отправить
_staff_counter = [0]
STAFF_MAX_S = 60           # самое длинное голосовое
STAFF_KEEP_S = int(os.environ.get("STAFF_KEEP_S", str(24 * 3600)))
STAFF_RECALL_S = 120       # «Отменить» отправленное — в течение 2 минут
STAFF_DIR = os.path.join(DATA_DIR, "staff_radio")
STAFF_INDEX = os.path.join(STAFF_DIR, "messages.json")


def staff_audio_path(m_id):
    return os.path.join(STAFF_DIR, "%d.pcm" % int(m_id))


def staff_save():
    try:
        os.makedirs(STAFF_DIR, exist_ok=True)
        with open(STAFF_INDEX + ".tmp", "w", encoding="utf-8") as f:
            json.dump(staff_msgs, f, ensure_ascii=False)
        os.replace(STAFF_INDEX + ".tmp", STAFF_INDEX)
    except OSError as err:
        log("Рация: не удалось сохранить сообщения:", err)


def staff_prune():
    """Стереть всё старше суток: сообщения и их звук (и звук неотправленных, кому из тёзок — так и не выбрали)."""
    now = time.time()
    old = [m for m in staff_msgs if now - m["ts"] > STAFF_KEEP_S]
    for m in old:
        staff_msgs.remove(m)
    keep = {m["id"] for m in staff_msgs} | set(staff_pending)
    try:
        names = os.listdir(STAFF_DIR)
    except OSError:
        names = []
    for name in names:
        path = os.path.join(STAFF_DIR, name)
        if name.endswith(".pcm") and name[:-4].isdigit() and int(name[:-4]) not in keep:
            try:
                if now - os.path.getmtime(path) > STAFF_KEEP_S or int(name[:-4]) in {m["id"] for m in old}:
                    os.remove(path)
            except OSError:
                pass
    for i in [i for i, m in staff_pending.items() if now - m["ts"] > STAFF_KEEP_S]:
        staff_pending.pop(i, None)
    return bool(old)


def staff_load():
    """При запуске: сообщения за последние сутки с диска; номера новых — дальше самого большого."""
    try:
        with open(STAFF_INDEX, encoding="utf-8") as f:
            staff_msgs[:] = [m for m in json.load(f) if isinstance(m, dict) and "id" in m and "ts" in m]
    except (OSError, ValueError):
        staff_msgs[:] = []
    try:
        files = [int(n[:-4]) for n in os.listdir(STAFF_DIR) if n.endswith(".pcm") and n[:-4].isdigit()]
    except OSError:
        files = []
    _staff_counter[0] = max([m["id"] for m in staff_msgs] + files + [0])
    if staff_prune():
        staff_save()
    if staff_msgs:
        log(f"Рация: с диска {len(staff_msgs)} сообщений за последние сутки")


async def staff_cleanup():
    """Раз в 10 минут стираем то, чему больше суток."""
    while True:
        await asyncio.sleep(600)
        if staff_prune():
            staff_save()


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
    if not route["to"] and not route["choose"] and not staff_voice.to_all(text):
        # среди тех, кто на связи, имени нет: может, это официант ресторана, который сейчас не в сети —
        # тогда сообщение ему (увидит при входе, на телефон придёт push), а не всем
        offline = staff_voice.resolve(text, cabinet.waiters(rid), wid)
        if offline["to"] or offline["choose"]:
            route = offline
    _staff_counter[0] += 1
    m = {"id": _staff_counter[0], "rid": rid, "from": who, "from_id": wid, "to": [], "to_names": [],
         "text": text, "table": route["table"], "ts": time.time(), "time": time.strftime("%H:%M"), "audio": bool(pcm),
         "rate": rate}
    if pcm:
        try:
            os.makedirs(STAFF_DIR, exist_ok=True)
            with open(staff_audio_path(m["id"]), "wb") as f:
                f.write(bytes(pcm))
        except OSError as err:
            log("Рация: не удалось сохранить звук:", err)
            m["audio"] = False
    if route["choose"]:
        staff_pending[m["id"]] = m
        names = staff_names(rid)
        log(f"Рация: {who} — «{staff_short(text)}»: тёзки {[names.get(i) for i in route['choose']]}, спрашиваем, кому")
        await send_json(ws, {"type": "staff_choose", "id": m["id"], "text": text,
                             "candidates": [{"id": i, "name": names.get(i, "?")} for i in route["choose"]]})
        return
    await staff_deliver(ws, m, route["to"])


def staff_names(rid):
    """{id: имя} — кто на связи и все работающие официанты ресторана."""
    names = {w["id"]: w["name"] for w in cabinet.waiters(rid)}
    names.update({p["id"]: p["name"] for p in staff_roster(rid)})
    return names


def staff_short(text, n=60):
    """Начало сообщения рации для журнала сервера: целиком текст в журнал не пишем (это переговоры людей)."""
    return text if len(text) <= n else text[:n].rstrip() + "…"


async def staff_deliver(ws, m, to_ids):
    names = staff_names(m["rid"])
    m["to"], m["to_names"] = list(to_ids), [names.get(i, "?") for i in to_ids]
    staff_msgs.append(m)
    staff_prune()
    staff_save()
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
        + f": «{staff_short(m['text']) or 'голосовое'}»; на связи получили: {len(reached)}")
    # адресаты не на связи: получат при входе (история смены) и push на телефон
    away = [names.get(i, "?") for i in to_ids if i not in reached]
    await send_json(ws, {"type": "staff_sent", "id": m["id"], "to_names": m["to_names"], "text": m["text"],
                         "table": m["table"], "reached": len(reached), "offline": away})
    if webpush:
        asyncio.create_task(webpush.notify_staff(m))


def staff_get_audio(m_id, wid, rid):
    """Звук сообщения — только тем, кому оно видно."""
    m = next((x for x in staff_msgs if x["id"] == m_id and x["rid"] == rid), None)
    if not m or not staff_visible(m, wid) or not m.get("audio"):
        return None
    try:
        with open(staff_audio_path(m_id), "rb") as f:
            pcm = f.read()
    except OSError:
        return None
    return {"type": "staff_audio", "id": m_id, "rate": m.get("rate", 16000),
            "pcm_b64": base64.b64encode(pcm).decode("ascii")}


async def staff_recall(m_id, wid, rid):
    m = next((x for x in staff_msgs if x["id"] == m_id and x["rid"] == rid and x["from_id"] == wid), None)
    if not m or time.time() - m["ts"] > STAFF_RECALL_S:
        return False
    staff_msgs.remove(m)
    try:
        os.remove(staff_audio_path(m_id))
    except OSError:
        pass
    staff_save()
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
    return req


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
    return {"on": True, "orders": out,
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


SUM_RE = re.compile(r"(сколько|какой|какая|какую|каков).{0,25}(счет|сумм|набрал|наел|должн)|сколько (у нас|мы|с нас) \w*"
                    r"(вышло|выходит|наели|набрали)|сумм\w* (счет|заказ)|сколько с (нас|меня)(?!\w)")
SUM_UNKNOWN = "Сумму заказа я сейчас не вижу. Точно её назовёт официант, когда принесёт счёт."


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


# цеха кухни (решение Андрея 23.11.2026): у цеха своя норма (стандартные средние, правятся в кабинете → Настройки),
# плюс поправка на загрузку цеха: позиции всех столов, ушедшие на кухню раньше и ещё не готовые. Гостю — только время.
# (ключ, слова в группе/названии блюда iiko, норма минут, сколько позиций цех ведёт параллельно)
KITCHEN_SHOPS = (("bar", ("напит", "чай", "кофе", "коктейл", "бар", "лимонад", "сок", "вино", "пиво", "фреш", "настойк",
                          "виски", "водк", "коньяк", "ром", "джин", "текил", "вермут", "ликер", "биттер", "газиров"), 5, 6),
                 ("pastry", ("десерт", "морожен", "джелато", "торт", "чизкейк", "тирамису"), 10, 4),
                 ("sushi", ("ролл", "суши", "сашими", "сет", "гункан"), 15, 3),
                 ("pizza", ("пицц", "кальцоне"), 15, 4),
                 ("cold", ("салат", "холодн", "антипаст", "тар-тар", "тартар", "карпаччо"), 12, 4),
                 ("hot", (), 20, 6))
KITCHEN_DEFAULT = {k: m for k, _, m, _ in KITCHEN_SHOPS}


def kitchen_shop(group, name):
    t = f"{group} {name}".lower().replace("ё", "е")
    return next((k for k, words, _, _ in KITCHEN_SHOPS if any(w in t for w in words)), "hot")


def kitchen_norms(rid):
    """Нормы цехов ресторана: из кабинета (Настройки → Время кухни), иначе стандартные."""
    norms = dict(KITCHEN_DEFAULT)
    try:
        saved = json.loads((cabinet.restaurant(rid) or {}).get("kitchen_norms") or "{}") if rid is not None else {}
    except (ValueError, TypeError, AttributeError):
        saved = {}
    for k, v in (saved or {}).items():
        if k in norms and isinstance(v, (int, float)) and 1 <= v <= 180:
            norms[k] = int(v)
    return norms


def kitchen_extra(shop, norm, ahead):
    """Сколько минут добавить, если в цехе до нас больше позиций, чем он готовит одновременно."""
    cap = next((c for k, _, _, c in KITCHEN_SHOPS if k == shop), 4)
    return min(2 * norm, int(round(max(0, ahead - cap) * norm / cap)))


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
    norms = kitchen_norms(rid)

    def sent_at(it):
        try:
            return datetime.datetime.strptime(it["printed"][:19], "%Y-%m-%d %H:%M:%S") if it["printed"] else None
        except ValueError:
            return None

    # загрузка цехов: позиции всех открытых столов ресторана, ушедшие на кухню и ещё не готовые
    try:
        everyone = IIKO.table_orders(org, list(cabinet.iiko_tables(rid).values())) or orders
    except iiko.IikoError:
        everyone = orders
    queue = []
    for it in [it for o in everyone for it in o["items"]]:
        at = sent_at(it)
        if at and it["status"] not in ("CookingCompleted", "Served") and 0 <= (now - at).total_seconds() < 3 * 3600:
            queue.append((kitchen_shop(group.get(it["product_id"], ""), it["name"]), at, it["amount"] or 1))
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
        shop = kitchen_shop(group.get(it["product_id"], ""), it["name"])
        ahead = sum(int(q) for sh, at, q in queue if sh == shop and at < sent)
        norm = norms[shop] + kitchen_extra(shop, norms[shop], ahead) + SERVE_MIN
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
    # просьба Андрея (замечание голосом 08.12): без оговорки про скидку и обслуживание — просто «примерный итог»
    return f"Примерный итог по вашему счёту — {rubles(total)}."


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
    t = (f"Здравствуйте! Добро пожаловать{place}. Меня зовут {v.get('assistant') or 'Катя'}, "
         "официант уже идёт к вам.")
    sp = v.get("specials") or []
    if sp:
        t += " Сегодня у нас " + ("спецпредложение: " if len(sp) == 1 else "спецпредложения: ") + \
            "; ".join(sp) + "."
    # как официант (заход 1): «бывали у нас?», дальше — напиток; ответ гостя разбирают правила (pending welcome)
    return t + " Вы у нас раньше бывали?"


def touch_open_call(table):
    """Открытый вызов официанта с этого стола по касанию светильника (к нему цепляется дозаказ)."""
    return next((r for r in open_requests if r.get("touch") and str(r["table"]) == str(table)), None)


def waiter_coming(table):
    """Вызов официанта к этому столу уже ушёл, а официант его ещё не выполнил (просьба Андрея 24.11.2026:
    тогда Катя говорит «официант уже идёт», а не зовёт снова)."""
    return next((r for r in open_requests if str(r["table"]) == str(table) and
                 (r.get("touch") or r["kind"] == "call_waiter")), None)


# Кнопки часов вместо «Принял» (просьба Андрея 24.11.2026): светильник стола сам, без касания, один раз говорит гостям,
# что официант идёт. «Через пару минут», а не «через 3 минуты»: точное обещание подводит, если официант задержится.
ETA_TEXT = {"now": "Официант уже идёт к вам.",
            "soon": "Официант принял {what} и подойдёт к вам через пару минут."}
ETA_WHAT = {"order": "ваш заказ", "bill": "вашу просьбу", "service": "вашу просьбу", "cancel": "вашу просьбу"}
ETA_SKIP = {"review"}          # отзыв гостя — официанту не к столу
ETA_WAIT_S = 120               # светильник занят разговором — ждём, пока договорит, не дольше
ETA_GAP_S = 60                 # несколько заявок стола взяли разом — гостям говорим один раз
_eta_said = {}                 # стол -> когда светильник последний раз сказал «официант идёт»


def eta_text(r, eta):
    if r["kind"] == "guests" and eta == "soon":      # «гости сели»: официанта не звали, «принял вызов» не к месту
        return "Официант подойдёт к вам через пару минут."
    return ETA_TEXT[eta].format(what=ETA_WHAT.get(r["kind"], "ваш вызов"))


async def eta_announce(r, eta):
    """Официант нажал «Иду» / «Через пару минут»: светильник стола говорит это гостям один раз. Идёт разговор
    с Катей — ждём его конца (до ETA_WAIT_S); не дождались, заявку выполнили или стол не на связи — молчим."""
    table = str(r["table"])
    if r["kind"] in ETA_SKIP or table.startswith("тест-"):
        return
    text = eta_text(r, eta)
    waited = 0
    while True:
        dev = devices.get(table)
        if not dev:
            log(f"Стол {table}: «{text}» не сказано — светильник не на связи")
            return
        if not dev["convo"].get("active"):
            break
        if waited >= ETA_WAIT_S:
            log(f"Стол {table}: «{text}» не сказано — светильник {ETA_WAIT_S} с занят разговором")
            return
        await asyncio.sleep(1)
        waited += 1
    if waited and r not in open_requests and eta == "soon":
        return                  # пока ждали, официант уже подошёл и закрыл заявку
    if time.time() - _eta_said.get(table, 0) < ETA_GAP_S:
        return
    _eta_said[table] = time.time()
    ws = dev["ws"]
    try:
        await send_json(ws, {"type": "announce", "text": text})
        ok, _ = await speak(ws, text)
        if not ok and USE_TTS and yandex.enabled:
            await send_json(ws, {"type": "audio_end"})
        await send_json(ws, {"type": "announce_end"})
    except Exception as err:
        log(f"Стол {table}: «{text}» не сказано — {err}")
        return
    log(f"Стол {table}: светильник сказал гостям «{text}»")
    dialog_log(table, "eta", reply=text, note=f"официант {r.get('taken_by') or ''}, заявка {r['id']}")


async def precheck_review(table):
    """Пречек напечатан: «Не хотите оставить отзыв?» и коротко слушать. Идёт разговор — ждём его конца (до ETA_WAIT_S)."""
    table = str(table)
    if not PRECHECK_REVIEW or table.startswith("тест-"):
        return
    st = sessions.get(table)["state"]
    if st.get("review_asked"):
        log(f"Стол {table}: пречек, отзыв уже спрашивали — не спрашиваю")
        return
    waited = 0
    while True:
        dev = devices.get(table)
        if not dev:
            log(f"Стол {table}: пречек, об отзыве не спросила — светильник не на связи")
            return
        if not dev["convo"].get("active"):
            break
        if waited >= ETA_WAIT_S:
            log(f"Стол {table}: пречек, об отзыве не спросила — светильник {ETA_WAIT_S} с занят разговором")
            return
        await asyncio.sleep(1)
        waited += 1
    ws = dev["ws"]
    if fw_by_ws.get(ws, 0) < PRECHECK_FW:
        log(f"Стол {table}: пречек, об отзыве не спросила — прошивка {fw_by_ws.get(ws, 0)} не умеет слушать "
            f"после вопроса (нужна {PRECHECK_FW})")
        return
    st = sessions.get(table)["state"]
    if st.get("review_asked"):
        return
    st["review_asked"] = True
    st["pending"] = "review"
    st["review_source"] = "precheck"
    sessions.save()
    try:
        await send_json(ws, {"type": "announce", "text": PRECHECK_ASK, "listen": True})
        ok, _ = await speak(ws, PRECHECK_ASK)
        if not ok and USE_TTS and yandex.enabled:
            await send_json(ws, {"type": "audio_end"})
        await send_json(ws, {"type": "announce_end"})
    except Exception as err:
        log(f"Стол {table}: пречек, вопрос об отзыве не сказан — {err}")
        return
    log(f"Стол {table}: пречек, светильник спросил об отзыве")
    sessions.add(table, "", type("R", (), {"intent": "review_ask", "text": PRECHECK_ASK})())
    dialog_log(table, "precheck", reply=PRECHECK_ASK, note="пречек в iiko: вопрос об отзыве, слушаю ответ")


def quiet_passed(acts):
    """Тихий вызов: «Передала: разливное пиво, счёт.» — гость слышит, что именно ушло (итог автооценки 01.12:
    одно «Передала.» на заказ — непонятно, что передано). Не вышло назвать — просто «Передала.»"""
    what = []
    for a in acts:
        if a["type"] == "order":
            what += [(it["name"] if it.get("qty", 1) == 1 else f"{it['name']} {it['qty']} шт.") for it in a.get("items") or []]
        elif a["type"] == "bill":
            what.append("счёт")
        elif "просьба гостя:" in (a.get("text") or ""):
            what.append(a["text"].split("просьба гостя:", 1)[1].strip())
    what = [w for w in dict.fromkeys(w.strip(" .") for w in what) if w]
    text = "Передала: " + (", ".join(what[:-1]) + " и " + what[-1] if len(what) > 1 else what[0]) + "." if what else "Передала."
    return text if len(text) <= 120 else "Передала."


COMING_TEXT = "Официант уже идёт к вам."
COMING_TOUCH = "Официант уже идёт к вам. Что ему передать?"


def coming_reply(table, reply):
    """Официант уже идёт: «Зову официанта…» → «Официант уже идёт…», второй вызов не создаём (заказ и счёт уходят)."""
    if not any(a["type"] == "call_waiter" for a in reply.actions) or not waiter_coming(table):
        return
    notes = [a for a in reply.actions if a["type"] == "call_waiter" and "просьба гостя:" in (a.get("text") or "")]
    # просьба гостя («пусть принесёт пиво») уходит официанту и тогда, когда он уже идёт (журнал 26.11: терялась)
    reply.actions = [a for a in reply.actions if a["type"] != "call_waiter"] + \
        [action("service", a["text"].split("просьба гостя:", 1)[1].strip()) for a in notes]
    if notes or str(getattr(reply, "via", "")).startswith("agent"):
        return
    text = reply.text
    if text.startswith("Зову официанта. Пока он идёт") or text == bot.CALL_EXTRA:
        reply.text = COMING_TOUCH
    elif text.startswith("Зову официанта. "):
        reply.text = "Официант уже идёт. " + text[len("Зову официанта. "):]
    elif reply.intent == "call_waiter":
        reply.text = COMING_TEXT


async def touch_call(table, dry=False):
    """Гость коснулся светильника (решение Андрея 23.11.2026): «Позвать официанта?». Ответ разбирают правила
    (pending call_ask): «да» — вызов сразу и «пока он идёт, могу помочь?»; «нет, подскажи» — наводящие вопросы."""
    sess = sessions.get(table)
    if agent_on(table):
        # тихий вызов (решение Андрея 30.11.2026): касание и есть вызов — заявка уходит сразу, Катя только
        # «Что передать официанту?»; молчание — вызов остаётся; официант ещё не выполнил прошлый — «уже идёт»
        sess["state"]["pending"] = "agent_call"
        sess["last_ts"] = time.time()
        sessions.save()
        if not dry and waiter_coming(table):
            return COMING_TOUCH     # замечание Андрея 08.12: «не официант идёт, а что передать — он уже идёт»
        if not dry:
            log(f"*** ЗАЯВКА официанту: стол {table}: call_waiter вызов официанта (касание светильника)")
            req = await new_request(table, "call_waiter", "вызов официанта", "касание светильника")
            req["touch"] = True
        return agent_mod.QUIET_OPEN
    if not dry and waiter_coming(table):
        # вызов уже ушёл, официант ещё не выполнил: не спрашиваем «Позвать?», а говорим, что он идёт
        sess["state"]["pending"] = "call_extra"
        sess["last_ts"] = time.time()
        sessions.save()
        return COMING_TOUCH
    sess["state"]["pending"] = "call_ask"
    sess["last_ts"] = time.time()
    sessions.save()
    text = bot.CALL_ASK
    if not dry and IIKO:
        text = await name_the_waiter(table, text)
    return text


async def touch_silence(table):
    """После «Позвать официанта?» гость промолчал: вызов НЕ уходит — касание могло быть случайным (решение Андрея
    23.11.2026: официанта зовём только по явному «да» или просьбе)."""
    st = sessions.get(table)["state"]
    if st.get("pending") in ("call_ask", "agent_open", "agent_call"):     # agent_call: вызов уже ушёл и остаётся
        st.pop("pending", None)
        sessions.save()
    return ""


def welcome_table(table):
    """Поздороваться с новыми гостями и ждать ответа на «Вы у нас раньше бывали?»."""
    sess = sessions.get(table)
    sess["state"]["pending"] = "welcome"
    sess["last_ts"] = time.time()
    sessions.save()
    return guest_welcome()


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
_iiko_status = {}          # стол -> статус его заказа в iiko при прошлой проверке («New», «Bill» — напечатан пречек)

# Отзыв после пречека (просьба Андрея 26.11.2026, фраза утверждена им): официант напечатал пречек в iiko — светильник сам,
# спрашивает гостей об отзыве и коротко слушает ответ. Молчат — ничего не делаем. Один раз за посадку и не после того,
# как об отзыве уже спрашивали (после просьбы о счёте). Нужна прошивка с PRECHECK_FW: она слушает после такой фразы.
PRECHECK_REVIEW = os.environ.get("PRECHECK_REVIEW", "on").lower() not in ("off", "0", "нет", "no")
PRECHECK_ASK = "Ваш официант подготовил счёт. Будем благодарны, если вы оставите отзыв о визите к нам."
PRECHECK_FW = 20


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
    return {labels[o["table_id"]]: {"waiter": o["waiter"], "status": o.get("status") or ""}
            for o in orders if o["table_id"] in labels}


async def iiko_watch_restaurant(rid):
    opened = await asyncio.to_thread(iiko_open_tables, rid)
    if opened is None:
        return
    for number, info in opened.items():
        key = table_key(rid, number)
        waiter, status = info["waiter"], info["status"]
        _iiko_was_open.add(key)
        before = _iiko_status.get(key)
        _iiko_status[key] = status
        if status == "Bill" and before == "New":
            # официант напечатал пречек (заказ iiko перешёл в «Bill»): Катя предлагает гостям оставить отзыв
            log(f"Стол {number}: в iiko напечатан пречек")
            asyncio.create_task(precheck_review(key))
        for r in [r for r in open_requests if r["kind"] == "guests" and str(r["table"]) == key]:
            log(f"Стол {number}: официант {waiter or '?'} открыл заказ в iiko, вызов «гости сели» снят")
            await close_request(r, "стол открыт в iiko", waiter or "")
    for key in [k for k in _iiko_was_open if key_rid(k) == rid and key_number(k) not in opened]:
        _iiko_was_open.discard(key)
        _iiko_status.pop(key, None)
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
        """Подписки ресторана. Стол открыт в iiko — официанту этого заказа (стол официант берёт себе сам, открывая
        его в iikoWaiter); стол ещё никто не открыл (или официант не подписан) — всем официантам ресторана.
        Закрепление столов за официантами в кабинете не используется: стол за собой закрепляет сам официант."""
        mine = {ep: s for ep, s in self.subs.items() if s.get("rid") == rid}
        own = {ep: s for ep, s in mine.items() if waiter_id and s.get("waiter_id") == waiter_id}
        return own or mine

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

    def key(self, reply, stamp=""):
        """stamp — метка образцов официантов (GoldExamples.stamp): новые образцы — новые варианты ответа."""
        return hashlib.sha1(f"{reply.intent}|{reply.text}".encode("utf-8")).hexdigest()[:16] + (f"-{stamp}" if stamp else "")

    def pick(self, reply, stamp=""):
        v = [t for t in self.data.get(self.key(reply, stamp), []) if len(t) <= spoken_limit(reply.text)]
        return random.choice(v) if len(v) >= WAITER_VARIANTS else None

    def add(self, reply, text, stamp=""):
        v = self.data.setdefault(self.key(reply, stamp), [])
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
    names = [bot.by_id[i].name for i in reply.dish_ids[:3] if i in bot.by_id]
    stamp = gold.stamp(names, reply.intent)
    ready = waiter_phrases.pick(reply, stamp)
    if ready:
        return ready
    cards = "\n".join(dish_card(bot.by_id[i]) for i in reply.dish_ids[:3] if i in bot.by_id)
    must = []
    if reply.intent == "composition" and reply.dish_ids and reply.dish_ids[0] in bot.by_id:
        must = [x.strip() for x in bot.by_id[reply.dish_ids[0]].composition.split(",") if x.strip()]
    text = await llm.waiter(heard, reply.text, cards, [d.name for d in bot.dishes], log, must=must,
                            examples=gold.block(names, reply.intent))
    if text:
        waiter_phrases.add(reply, text, stamp)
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


def full_named_dishes(text):
    """Блюда, названные в тексте целиком, по порядку упоминания. Ответ модели «салат с креветками и командорским
    кальмаром… с авокадо» — это два салата, а не все блюда с редким словом «креветки», «крем», «авокадо» (журнал 25.11)."""
    low = " " + " ".join(tokens(text)) + " "
    found = []
    for d in bot.dishes:
        name = " " + " ".join(tokens(d.name)) + " "
        i = low.find(name) if len(name.strip()) >= 4 else -1
        if i >= 0:
            found.append((i, -len(name), d.id))
    found.sort()
    out = []
    for i, _, did in found:     # «Цезарь с курицей» внутри «Цезарь с курицей и беконом» — одно блюдо, длинное
        if not any(j <= i < j + n for j, n in [(x[0], -x[1]) for x in found if x[2] in out]):
            out.append(did)
    return out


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
        res = await brain.chat(heard, draft, reply.intent, cards, menu_list_text(), history, persona, model, log,
                               examples=gold.block([bot.by_id[i].name for i in ids[:3]], reply.intent))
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


async def think_aloud(ws, table, think, long_=False):
    """Через THINK_DELAY_S без ответа модели — фраза «Секунду, сейчас подскажу» (по очереди, без повторов).
    long_: отвечает лёгкая модель, она думает дольше — фраза длиннее."""
    await asyncio.sleep(THINK_DELAY_S)
    phrases, k = (THINK_PHRASES_LONG, (table, "long")) if long_ else (THINK_PHRASES, table)
    i = _think_next.get(k, random.randrange(len(phrases)))
    _think_next[k] = (i + 1) % len(phrases)
    think["said"] = phrases[i]
    try:
        await speak(ws, think["said"])
    except Exception as err:      # обрыв связи и т. п.: ответ всё равно уйдёт обычным путём
        log("Фраза-пауза не ушла:", err)


async def free_step(heard, reply, state, before, sess, model_key, model=None):
    """Свободный разговор: модель отвечает сама и говорит, что заказать; заказ и аллергены делают правила.
    Возвращает (Reply, via, usage) или (None, via, info): тогда работает обычная схема.
    model: другая модель вместо CHAT_MODELS[model_key] (лёгкая ступень free3)."""
    model = model or CHAT_MODELS.get(model_key)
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
            (reply.intent in CHAT_ECO_DISH - FREE_OWN_WORDS and named_dish(heard, reply)) or
            (reply.intent in ("order", "order_clarify") and said <= {it.get("dish_id") for a in reply.actions
                                                                    for it in a.get("items") or []} |
             {it["dish_id"] for it in (state.get("pending_order") or {}).get("items", [])})):
        return reply, f"chat_{model_key}_skip", {"total_tokens": 0}
    po = before.get("pending_order")
    if (po and not po.get("queue")) or before.get("pending") in WAITER_STEPS:
        if reply.intent not in ("out_of_scope", "unclear", "clarify", "not_in_menu"):
            return reply, f"chat_{model_key}_skip", {"total_tokens": 0}
    if state.get("pending_order") or state.get("pending") in WAITER_STEPS | {"take_order"} or \
            (state.get("pending") == "more_list" and state.get("order_list")):
        # правила только что приняли заказ («…Всё верно?», «Каждому или одну на стол?») или ведут шаг официанта
        # («Пиво у нас разливное, бутылочное…» — ждём выбора): модель их не переписывает, иначе заказ теряется
        if reply.intent not in ("out_of_scope", "unclear", "clarify", "not_in_menu"):
            return reply, f"chat_{model_key}_skip", {"total_tokens": 0}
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
    res = await brain.free_chat(heard, reply.text, cards, free_menu_text(heard), ordered, history, persona, model, log,
                                examples=gold.block([bot.by_id[i].name for i in ids[:3]], reply.intent))
    if not res:
        err = brain.last_error or "нет ответа"
        chat_usage_add(model_key, {}, err)
        if re.match(r"HTTP (401|402|403)", err) and not model_key.endswith("-lite"):
            # закончились деньги или ключ не годен: час по старой схеме (лёгкая ступень просто передаёт фразу Pro)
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
    elif po and po.get("queue"):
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
        head.append(allergy.text)   # про аллергены говорят только правила (и сразу зовут официанта)
        actions += [a for a in allergy.actions if a["type"] in ("suggest_waiter", "call_waiter")]
        state2["allergy_called"] = a_state.get("allergy_called")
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
            # «Прожарка: ...?» или «Цезарь и капучино. Всё верно?» — вопрос в конце; повтор заказа — только последний
            tail = [x for x in tail if "Всё верно?" not in x]
            tail.append(r.text)
            actions += r.actions
        else:
            notes.append(f"правила не заказали {d.name}: {r.intent}")
    say = trim_spoken(" ".join(res["say"].replace("«", "").replace("»", "").split()))
    if say and allergy.intent == "allergy":
        # гость говорит об аллергии: модель молчит, отвечают правила и официант (решение Андрея 12.11.2026)
        notes.append(f"отклонено (разговор об аллергии): {say}")
        say = ""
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
    named = (full_named_dishes(say) or list(named_dishes(say))) if say else []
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


# ступень 3 (Pro): гость просит подумать — сравнить, подобрать под условия, на компанию, к празднику, по бюджету
TIER_PRO_WORDS = ("разниц", "отлича", "сравн", "лучше", "между", "подбер", "подобра", "сочета", "вместо",
                  "компани", "на двоих", "на троих", "на четверых", "на пятерых", "на всех", "бюджет", "уложит",
                  "не дороже", "подешевле", "рубл", "тысяч", "диет", "калор", "белк", "углевод", "веган", "вегетар",
                  "постн", "ребен", "ребён", "детск", "праздн", "день рожд", "юбиле", "свидан", "годовщ",
                  "чтобы", "если ", "почему", "зачем", "объясн", "что выбрать")
TIER_PRO_LEN = 15        # столько слов и больше — фраза сложная
TIER_QUESTION = ("как", "какой", "какая", "какое", "какие", "что", "посоветуй", "посоветуйте", "подскажи", "подскажите",
                 "сколько", "есть", "можно")


def free_tier(heard, reply, before):
    """Какая модель отвечает: ("pro", почему) или ("lite", ""). Решают правила, без отдельного вызова модели."""
    low = " ".join(heard.lower().replace("ё", "е").split()) + " "
    toks = tokens(heard)
    if len(toks) >= TIER_PRO_LEN:
        return "pro", "длинная фраза"
    hit = next((w.strip() for w in TIER_PRO_WORDS if w.replace("ё", "е") in low), "")
    if hit:
        return "pro", f"нужно рассуждать ({hit})"
    if heard.count("?") >= 2:
        return "pro", "несколько вопросов"
    if has_word(toks, "двое", "трое", "четверо", "пятеро", "шестеро"):
        return "pro", "на компанию"
    if sum(1 for t in toks if t in ("без", "не", "но")) >= 2:
        return "pro", "несколько условий"
    if reply.intent in FREE_ORDERISH and set(toks) & set(TIER_QUESTION) and len(toks) >= 6:
        return "pro", "заказ и вопрос в одной фразе"
    return "lite", ""


async def tier_step(heard, reply, state, before, sess, model_key):
    """Три ступени (ключ free3): правила → лёгкая модель → Pro 5.1. Лёгкая модель не справилась
    (ошибка, непонятный ответ, проверка отклонила) — та же фраза сразу уходит в Pro, гость разницы не слышит."""
    tier, why = free_tier(heard, reply, before)
    snap = copy.deepcopy(state)
    if tier == "lite":
        done = await free_step(heard, reply, state, before, sess, model_key + "-lite", model=CHAT_LIGHT_MODEL)
        if done[1].endswith("_skip"):
            chat_usage_add(model_key + "-rules", {})   # ступень 1: ответили правила, модель не звали
            return done[0], f"chat_{model_key}_rules", done[2]
        bad = done[0] is None or "_rejected" in done[1] or "_error" in done[1] or \
            (getattr(done[0], "intent", "") == "chat" and "отклонено" in str((done[2] or {}).get("rejected", "")))
        if not bad:
            return done
        why = "лёгкая не справилась: " + str((done[2] or {}).get("rejected") or (done[2] or {}).get("error") or "")[:120]
        chat_usage_add(model_key + "-up", {})
        log(f"   три ступени: {why} — спрашиваю Pro")
        state.clear()
        state.update(snap)
    done = await free_step(heard, reply, state, before, sess, model_key + "-pro", model=CHAT_MODELS[model_key])
    if done[1].endswith("_skip"):
        chat_usage_add(model_key + "-rules", {})
        return done[0], f"chat_{model_key}_rules", done[2]
    if why:
        log(f"   три ступени: Pro, потому что {why}")
        if done[2] is not None:
            done = (done[0], done[1], dict(done[2], tier_why=why))
    return done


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
    text = act["text"]
    call = touch_open_call(table)
    if call:
        await close_request(call, "дополнен просьбой гостя")
        text = "вызов + " + text
    log(f"*** ЗАЯВКА официанту: стол {table}: order {text} ({why})")
    await new_request(table, "order", text, "", act.get("items"))
    return phrase + " Детали уточнит официант."


def unasked_dishes(heard, reply):
    """Ответ модели называет блюда (не напитки), а гость не назвал ни блюда, ни раздела, ни продукта и ничего не заказал."""
    if reply.intent != "chat" or reply.actions:
        return False
    low = reply.text.lower()
    named = [d for d in bot.dishes if not bot.is_drink(d) and d.category != WINE_CATEGORY and
             len(d.name) >= 6 and d.name.lower()[:14] in low]
    if not named:
        return False
    toks = tokens(heard)
    if bot.match_categories(toks) or bot.best_dishes([t for t in toks if len(t) >= 4]):
        return False
    return not has_word(toks, "мяс", "рыб", "кур", "птиц", "кревет", "морепрод", "салат", "суп", "паст", "пицц", "ролл",
                        "десерт", "закус", "горяч", "овощ", "вегетар", "остр", "сладк", "сытн", "легк", "перекус")


async def reply_to(ws, table, heard, stt_ms, src="voice", dry=False, tts=False, chat=""):
    """dry: проверка (ключ журнала) — заявки официанту не создаются, вместо озвучки только замер её времени."""
    t = time.time()
    sess = sessions.get(table)
    state = sess["state"]
    via = ""
    last_said = next((h["reply"] for h in reversed(sess["history"])
                      if h.get("intent") not in ("goodbye", "repeat", "decline", "thanks") and h.get("reply")), "")
    remark = remark_of(heard, state)
    if remark is not None:
        # «Катя, замечание: …» — записать и продолжить; ни правил, ни модели, ни заявок
        state.pop("remark_wait", None)
        reply = type("R", (), {})()
        reply.actions, reply.ask_review, reply.intent = [], False, "remark"
        if remark:
            rec = save_remark(table, remark, sess, src)
            reply.text, reply.remark, reply.about = REMARK_SAVED, remark, rec["about_reply"]
            log(f"Замечание (стол {table}): {remark!r} к ответу {rec['about_reply']!r}")
        else:
            state["remark_wait"] = 1
            reply.text, reply.remark, reply.about = REMARK_ASK, "", ""
    elif is_repeat(heard) and last_said:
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
            # сумма — в любой момент визита, по открытому заказу стола в iiko; нет данных — не придумываем
            text, intent = (await table_sum_text(table)) or SUM_UNKNOWN, "bill_sum"
        elif WAIT_RE.search(said):
            text, intent = await table_wait_text(table), "wait_time"
        if text:
            reply = type("R", (), {})()
            reply.intent, reply.text, reply.actions, reply.ask_review = intent, text, [], False
    if reply is None and not dry and src in ("voice", "text") and ws in fw_by_ws:
        # свет светильника и автотест: правила, без нейросети, плате сразу команда
        lamp_cmd = autotest_command(heard, lamp_by_ws.get(ws)) or lamp_number_reply(heard, lamp_by_ws.get(ws)) or \
            light_command(heard)
        if lamp_cmd:
            cmd, text = lamp_cmd
            intent = "autotest" if cmd == "/autotest" or (not cmd and ("автотест" in text or "номер" in text)) else "light"
            if cmd:
                await send_json(ws, {"type": "cmd", "cmd": cmd})
                await dev_log_add(table, [f"— голос: {cmd}"])
            reply = type("R", (), {})()
            reply.intent, reply.text, reply.actions, reply.ask_review = intent, text, [], False
    if reply is None and re.search(r"(?<!\w)(?:ты\s+)?передава?л[аи]?(?!\w)", heard.lower()) and \
            not re.search(r"(?<!\w)(?:не\s+)?передавай|передай", heard.lower()):
        # «а настойку ты передала официанту?» (тест Андрея 24.11.2026: Катя начинала выбор настойки заново)
        sent = [o.get("name") or (bot.by_id[o["dish_id"]].name if o.get("dish_id") in bot.by_id else "")
                for o in state.get("orders", [])]
        sent = [x for x in dict.fromkeys(sent) if x]
        reply = type("R", (), {})()
        reply.actions, reply.ask_review, reply.intent = [], False, "orders_sent"
        reply.text = ("Да, передала официанту: " + ", ".join(sent) + ". Что-нибудь ещё?") if sent else \
            "Пока я ничего не передавала официанту. Что вам принести?"
        if sent:
            state["pending"] = "more_help"
    if reply is None and state.get("cart") and is_cart_done(heard):
        reply = cart_reply(state)
    if reply is None and state.get("pending") == "review" and (agent_on(table) or (SCEN and SCENARIO_ON)):
        # ответ на вопрос об отзыве (после счёта или пречека): правила отзыва, нейросеть и сценарий его не теряют
        state.pop("pending", None)
        reply = bot.review_reply(heard, tokens(heard), state)
        if reply is None and state.get("review_source"):
            state.pop("review_source", None)     # гость спросил о другом: отвечаем как обычно
    scen = False
    agent_info = None
    chat_info = None
    if reply is None and agent_on(table):
        # разговор ведёт нейросеть: вся история стола, меню по названиям, карточки по запросу; сервер — запреты и заявки
        global AGENT
        if AGENT is None:
            AGENT = agent_mod.Agent(API_KEY, FOLDER_ID, log)
        pend = state.pop("pending", None)
        quiet = pend == "agent_call" or (not dry and waiter_coming(table))
        note = agent_mod.QUIET_NOTE if quiet else \
            {"agent_open": "Гость только что коснулся светильника, и ты спросила «Чем вам помочь?».",
             "call_ask": "Гость только что коснулся светильника, и ты спросила «Позвать официанта?».",
             "call_extra": "Официант уже вызван и идёт к столу; ты спросила «Что ему передать?»."}.get(pend, "")
        if quiet and agent_mod.CANCEL_RE.search(heard or ""):
            # «не надо», «случайно», «отмена»: касание было случайным — вызов с часов снимаем, без модели
            call = None if dry else touch_open_call(table)
            if call and call["kind"] == "call_waiter":
                await close_request(call, "гость отменил вызов")
            text, intent, acts, agent_info = "Хорошо.", "call_cancel", [], {"model": "", "calls": 0}
        else:
            try:
                text, intent, acts, agent_info = await AGENT.reply(bot, table, heard, state, sess["history"], action,
                                                                   table_note=note,
                                                                   addressed=pend == "agent_call" and
                                                                   bool(agent_mod.ADDRESSED_RE.search(heard or "")))
            except Exception as err:
                log(f"   Катя-ИИ: ошибка {err!r}, отвечают правила")
                text, intent, acts, agent_info = None, "agent_fail", [], {"error": repr(err)[:160]}
        if intent == "ignore":
            # фраза не к Кате (гости говорят между собой): молчим, ничего не передаём, светильник засыпает
            log(f"Гость (стол {table}): {heard!r} -> не к Кате, молчу")
            for a in acts or []:
                if a["type"] == "review" and a.get("feedback") and not dry:
                    save_feedback(table, a["feedback"], a.get("source", "agent"))   # впечатление гостей — собственнику
            dialog_log(table, "reply", guest=heard, intent="ignore", via="agent:" + agent_info.get("model", ""),
                       reply="", src=src, chat_tokens=agent_info.get("total_tokens"))
            await send_json(ws, {"type": "silence"})
            if dry:
                await send_json(ws, {"type": "reply", "heard": heard, "intent": "ignore", "text": "", "actions": [],
                                     "via": "agent"})
                await send_json(ws, {"type": "test_done", "via": "agent", "usage": {"total_tokens": agent_info.get("total_tokens"),
                                                                                    "calls": agent_info.get("calls")}})
            if quiet:
                state["pending"] = "agent_call"     # вызов остаётся, следующая фраза — снова «что передать»
            sessions.save()
            return "ignore"
        if intent == "call_cancel":
            # модель поняла отмену («нет, всё хорошо, не надо»), которую не поймал CANCEL_RE
            call = None if (dry or not quiet) else touch_open_call(table)
            if call and call["kind"] == "call_waiter":
                await close_request(call, "гость отменил вызов")
            text = text or "Хорошо."
        if text and quiet and re.search(r"\b(побыстрее|быстрее|поскорее|поторопи\w*|скорей)\b", heard.lower()) and \
                not any("просьба гостя:" in (x.get("text") or "") for x in acts):
            # «пусть побыстрее придёт»: просьба поторопиться — на часы, даже если модель не записала её словами
            acts = [x for x in acts if x["type"] != "call_waiter"] + \
                [action("call_waiter", "вызов официанта, просьба гостя: подойти быстрее")]
            intent = "call_waiter"
        if text and quiet:
            # тихий вызов (Андрей 30.11.2026): официант уже идёт — просьбу передали, говорим одно слово
            if intent in ("call_waiter", "bill", "order") and any(a["type"] not in ("suggest_waiter", "review") for a in acts) \
                    and not agent_mod.ASK_WAITER_RE.search(text):    # «Уточню у официанта.» — так и говорим
                text = quiet_passed(acts)
            elif intent == "goodbye":
                text = "Хорошо."
        if text and pend == "call_ask" and not any(a["type"] in ("call_waiter", "bill") for a in acts) and \
                re.match(r"\s*(да|ага|угу|конечно|давай|давайте|позови|позовите|зови|пожалуйста)(?!\w)", heard.lower()):
            # «Позвать официанта?» — «да»: вызов уходит всегда, даже если модель забыла его отметить
            acts = [action("call_waiter", "вызов официанта")] + list(acts)
        if text:
            reply = type("R", (), {})()
            reply.intent, reply.text, reply.actions, reply.ask_review = intent, text, acts, False
            reply.dish_ids, reply.via = [], "agent"
            via, scen = "agent:" + agent_info.get("model", ""), True
            chat_info = {"total_tokens": agent_info.get("total_tokens"), "error": agent_info.get("error"),
                         "calls": agent_info.get("calls"), "model": agent_info.get("model")}
            if agent_info.get("light") is not None and ws in fw_by_ws and not dry:
                cmd = light_command({100: "включи свет", 0: "выключи свет", 50: "темнее"}[agent_info["light"]])
                if cmd and cmd[0]:
                    await send_json(ws, {"type": "cmd", "cmd": cmd[0]})
        elif pend:
            state["pending"] = pend
    if reply is None and SCEN and SCENARIO_ON:
        # сценарий ведёт разговор: шаг (вопрос, раздел, что предложено) помнит сервер, модель тему не меняет
        def peek(t):
            st = copy.deepcopy(state)
            st.pop("sc", None)
            try:
                return bot.answer(t, st)
            except Exception:
                return None
        try:
            r = SCEN.handle(bot, heard, state, peek)
        except Exception as err:
            log(f"   сценарий: ошибка {err!r}, отвечают правила")
            r = None
        if r is not None:
            reply, via, scen = r, "scenario", True
    if reply is None:
        before = copy.deepcopy(state) if chat_key else None
        snap = copy.deepcopy(state) if SCEN and SCENARIO_ON else None
        reply = bot.answer(heard, state)
        if snap is not None and reply.intent == "advise" and not state.get("sc"):
            # совет по правилам → дальше ведёт сценарий с этой же фразы («подскажи блюдо» → «плотно или перекусить?»)
            st2 = snap
            st2.pop("pending", None)
            st2["pending"] = "call_help"
            try:
                r = SCEN.handle(bot, heard, st2, lambda t: None)
            except Exception as err:
                log(f"   сценарий: ошибка {err!r}")
                r = None
            if r is not None:
                state.clear()
                state.update(st2)
                reply, via, scen = r, "scenario", True

    usage = None
    if chat_key and not scen and reply.intent not in ("repeat", "bill_sum", "wait_time", "light", "autotest", "remark", "orders_sent"):
        step = tier_step if chat_key == "free3" else free_step if chat_key.startswith("free") else chat_step
        think = {"said": ""}
        filler = None
        if src == "voice" and not dry and THINK_DELAY_S > 0 and USE_TTS and yandex.enabled and \
                reply.intent not in THINK_SKIP and len(words(heard)) >= 3:
            # три ступени: ступень известна до вызова модели — лёгкой (дольше) длинная фраза, Pro короткая
            long_ = chat_key == "free3" and free_tier(heard, reply, before)[0] == "lite"
            filler = asyncio.create_task(think_aloud(ws, table, think, long_))
        try:
            done = await step(heard, reply, state, before, sess, chat_key)
        finally:
            if filler and not think["said"]:
                filler.cancel()       # модель успела раньше: фраза не нужна
        if filler and think["said"]:
            await asyncio.gather(filler, return_exceptions=True)   # дослать звук фразы, потом ответ
        if done and done[0] is None:
            via, chat_info = done[1], done[2]   # модель не ответила: дальше обычная схема
        elif done:
            reply, via, usage = done
            chat_info = usage
        if filler and think["said"]:
            # пометка после ступени: раньше via ступени её затирал, и в журнале фраза-пауза не была видна
            via = (via + "+" if via else "") + "think"
        if usage is not None and unasked_dishes(heard, reply):
            # модель сама советует блюда, о которых гость не спрашивал (тест Андрея 24.11.2026: соте и ризони
            # на «да», «скажи», «продолжаем») — как официант: сначала вопрос
            log(f"   модель советует блюда без запроса гостя: {reply.text!r} -> наводящий вопрос")
            reply.text = "Подсказать блюдо или напиток?"
            state["pending"] = "call_help"
            via += "+ask"
    if usage is not None:
        pass    # разговорная схема уже ответила: старые шаги с моделью не нужны
    # языковая модель 1: непонятную фразу переписываем в простой вопрос, дальше отвечают обычные правила
    elif scen:
        pass    # сценарий ответил сам
    elif llm and LLM_UNDERSTAND and reply.intent not in ("repeat", "remark") and (reply.intent in ("out_of_scope", "not_in_menu", "clarify") or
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
    elif scen:
        pass
    elif getattr(reply, "numbered", False):
        pass    # перечисление по номерам и вопрос «с чем вам?»: модель сливает в строку, говорим как есть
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

    if SCEN and SCENARIO_ON and not scen and state.get("sc"):
        reply = SCEN.after_rules(reply, state)          # вопрос в сторону посреди выбора — вернуть к открытому вопросу
    if SCEN and SCENARIO_ON and not agent_info and reply.intent == "order" and any(x["type"] == "order" for x in reply.actions):
        reply = SCEN.after_order(bot, reply, state)     # одна пара к заказу по стандарту вместо «Что-нибудь ещё?»
    if not dry and IIKO and reply.intent == "orders":
        # «что мы уже заказали?» — всё, что в заказе стола в iiko (и от официанта, и от Кати)
        text = await table_items_text(table)
        if text:
            # заказ через Катю, который официант ещё не внёс в iiko (тест Андрея 24.11.2026: настойки в ответе не было)
            waiting = [it["name"] for r in open_requests if str(r["table"]) == str(table) and r["kind"] == "order"
                       for it in r.get("items") or []]
            if waiting:
                text += " Ещё я передала официанту: " + ", ".join(dict.fromkeys(waiting)) + ", он скоро добавит в заказ."
            reply.text = text
    elif not dry and IIKO and reply.intent == "bill" and await table_sum_text(table):
        reply.text += " Хотите, скажу сумму вашего заказа?"
        state["bill_sum_offer"] = 1
    if not dry:
        coming_reply(table, reply)
    if not dry and IIKO and any(a["type"] in ("call_waiter", "bill", "order", "service") for a in reply.actions):
        reply.text = await name_the_waiter(table, reply.text)     # «позову вашего официанта Аню»

    logic_ms = int((time.time() - t) * 1000)
    if reply.intent != "remark":       # замечание не часть разговора: модель его не видит, «прошлый ответ» остаётся прежним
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
        call = touch_open_call(table)
        if call and a["type"] == "call_waiter":
            continue        # официант уже идёт по касанию светильника
        text = a["text"]
        if call and a["type"] in ("order", "bill", "service"):
            # дозаказ к вызову по касанию: одна заявка на часах вместо двух
            await close_request(call, "дополнен просьбой гостя")
            text = "вызов + " + text
        log(f"*** ЗАЯВКА официанту: стол {table}: {a['type']} {text}")
        req = await new_request(table, a["type"], text, heard, a.get("items") if a["type"] == "order" else None)
        if a.get("touch") or (call and agent_on(table)):
            req["touch"] = True     # к этому вызову прицепится дозаказ; тихий вызов: повторное касание — «уже идёт»
    log(f"Гость (стол {table}): {heard!r}")
    log(f"Помощник [{reply.intent}]: {reply.text}")
    dialog_log(table, "reply", guest=heard, intent=reply.intent, via=via, reply=reply.text, src=src,
               remark=getattr(reply, "remark", None), about=getattr(reply, "about", None),
               orders=[a["text"] for a in reply.actions if a["type"] != "suggest_waiter"] or None,
               stt_ms=stt_ms or None, logic_ms=logic_ms,
               chat_tokens=(chat_info or {}).get("total_tokens"), chat_error=(chat_info or {}).get("error"))
    if src in ("voice", "text") and reply.intent != "remark" and reply.text and grade_on():
        prev = next((h.get("reply", "") for h in reversed(sess["history"][:-1]) if h.get("reply")), "")
        asyncio.create_task(grade_reply(table, heard, reply.text, prev, time.strftime("%H:%M:%S")))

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


# ---------------------------------------------------------------- панель «Платы»
# Платы на столах шлют сюда своё состояние (раз в 5 с) и копию всего, что пишут в Serial.
# Страница https://сервер/devices (пароль ADMIN_TOKEN) показывает это вживую и передаёт платам команды.
# Ключ LOGS_TOKEN открывает то же только для чтения: /devices/api?key=КЛЮЧ (так журнал плат читает Claude).
DEVLOG_DIR = os.path.join(DATA_DIR, "device_logs")     # журнал плат: один файл на день
DEV_LOG_KEEP = 500                                     # столько последних строк каждой платы держим в памяти
DEV_CMD_RE = re.compile(r"^/(status|tone|touch|say|fw|ota|stop|reboot|mic( \d{1,3})?|vol \d{1,3}"
                        r"|sens \d(\.\d{1,3})?|micshift \d{1,2}|speechdb( \d{1,2}(\.\d)?)?|selftest|noise|autovol (on|off)|volmin \d{1,3}"
                        r"|touchcal|led( \d{1,3}( \d{1,3})?)?|micsd \d{1,2}|calib|autotest|fx (on|off)"
                        r"|light( (up|down|on|off|\d{1,3}))?|knock( (on|off|1|2|step \d{1,2}|min \d{4,5}))?|wake( (on|off))?"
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
            if agent_on(table):
                await end_turn("sleep")     # тихий вызов: не «не расслышала», а молча засыпаем (вызов остаётся)
            elif short:
                # короткий звук без слов (стук, эхо, шум зала): не перебиваем гостя «не расслышал»
                await end_turn("listen")
            else:
                await say_and_end(NOT_HEARD, "listen")
            return
        if not heard and convo.get("ask"):
            # светильник спросил сам (пречек), гости молчат: ничего не делаем и засыпаем молча
            await send_json(ws, {"type": "silence"})
            st_ask = sessions.get(table)["state"]
            if st_ask.get("pending") == "review":
                st_ask.pop("pending", None)
                st_ask.pop("review_source", None)
                sessions.save()
            log(f"Стол {table}: на вопрос об отзыве промолчали, засыпаю")
            if convo["turns"]:
                await say_and_end(FAREWELL, "sleep")
            else:
                await end_turn("sleep")
            return
        if not heard:
            convo["silences"] += 1
            await send_json(ws, {"type": "silence"})
            sent = await flush_order(table, "гость промолчал") or await touch_silence(table)
            if sent:
                await say_and_end(sent + " " + FAREWELL, "sleep")
                return
            if agent_on(table):
                # тихий вызов (Андрей 30.11.2026): молчат — больше ничего не говорим, засыпаем
                log(f"Стол {table}: тишина, засыпаю молча")
                await end_turn("sleep")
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
        if remark_of(heard, st_now) is not None:
            # замечание Андрея при обучении: записать, слушать дальше, реплику из лимита не тратить
            convo["prompted"] = False
            convo["silences"] = 0
            convo["unheard"] = 0
            await reply_to(ws, table, heard, stt_ms)
            await end_turn("listen")
            return
        # «нет» на «подсказать, как оплатить?» и «всё отлично, спасибо» на вопрос об отзыве — не прощание
        has_pending_order = bool(st_now.get("pending_order")) or st_now.get("pending") in ("review", "pay_help", "call_ask", "call_extra", "agent_call") or \
            bool(st_now.get("cart"))
        if is_stop(heard) and not has_pending_order:
            # «твою ж мать, стоп» (журнал 09.11): не «Чем могу помочь с меню?», а замолчать до касания
            log(f"Гость (стол {table}): {heard!r} -> просит замолчать, засыпаю")
            sessions.add(table, heard, type("R", (), {"intent": "goodbye", "text": STOP_REPLY})())
            dialog_log(table, "reply", guest=heard, intent="goodbye", reply=STOP_REPLY)
            await say_and_end(STOP_REPLY, "sleep")
            return
        if convo["turns"] > 0 and is_goodbye(heard) and not has_pending_order:
            bye = "Хорошо." if agent_on(table) else FAREWELL      # тихий вызов: без лишних слов
            log(f"Гость (стол {table}): {heard!r} -> прощание, засыпаю")
            sessions.add(table, heard, type("R", (), {"intent": "goodbye", "text": bye})())
            dialog_log(table, "reply", guest=heard, intent="goodbye", reply=bye)
            await say_and_end(bye, "sleep")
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
        if await reply_to(ws, table, heard, stt_ms) == "ignore":
            await end_turn("sleep")          # гости говорят между собой: Катя молчит и засыпает
            return
        hist = sessions.get(table)["history"]
        if convo.get("ask") and hist and hist[-1].get("intent") in ("review", "decline") and \
                sessions.get(table)["state"].get("pending") != "review":
            # отзыв после пречека принят (или гости отказались): разговор окончен, светильник не дёргает гостей дальше
            convo["ask"] = False
            await end_turn("sleep")
        elif convo["turns"] < MAX_TURNS:
            await end_turn("listen")
        else:
            # лимит реплик: раньше разговор молча обрывался сразу после вопроса Кати (тест Андрея 24.11.2026)
            log(f"Стол {table}: {MAX_TURNS} реплик за касание, засыпаю")
            await say_and_end(TURNS_LEFT_SAY, "sleep")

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
                    if str(msg.get("text", "")).strip() == "/касание":
                        # проверка касания светильника без светильника: вызов не уходит (тестовый стол)
                        sessions.reset(t_test)
                        await send_json(ws, {"type": "reply", "heard": "", "intent": "call_extra",
                                             "text": await touch_call(t_test, dry=True)})
                        await send_json(ws, {"type": "test_done", "via": "touch"})
                        continue
                    if str(msg.get("text", "")).strip() == "/гости":
                        # проверка встречи новых гостей без светильника
                        sessions.reset(t_test)
                        await send_json(ws, {"type": "reply", "heard": "", "intent": "welcome",
                                             "text": welcome_table(t_test)})
                        await send_json(ws, {"type": "test_done", "via": "welcome"})
                        continue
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
                    convo.update(on=bool(msg.get("conversation")), turns=0, silences=0, prompted=False, unheard=0,
                                 ask=False)
                elif msg.get("ask"):
                    # светильник сам спросил (пречек: «Не хотите оставить отзыв?») и слушает ответ без касания
                    convo.update(on=True, turns=0, silences=0, prompted=False, unheard=0, ask=True)
                convo["active"] = True
                new_guests = False
                greet_text = ""
                if msg.get("greet") and not msg.get("followup"):
                    new_guests = await guests_arrived(table)
                    # касание = вызов официанта: заявка уходит сразу, ещё до голоса
                    greet_text = welcome_table(table) if new_guests else await touch_call(table)
                if not yandex.enabled:
                    await send_json(ws, {"type": "error", "where": "stt",
                                         "message": "на сервере не задан YC_API_KEY: распознавание речи недоступно"})
                    continue
                if msg.get("greet") and not msg.get("followup"):
                    await speak(ws, greet_text)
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
                        lamp_by_ws[ws] = "".join(ch for ch in str(msg["lamp"])[:8] if ch.isdigit())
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

            elif kind == "tts":
                # плата: озвучить готовую фразу (подсказки автотеста), без нейросети и без логики разговора
                if ws in fw_by_ws:
                    text = " ".join(str(msg.get("text", "")).split())[:300]
                    if text:
                        ok, _ = await speak(ws, text)
                        if not ok:
                            await send_json(ws, {"type": "error", "where": "tts", "message": "озвучка недоступна"})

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
                # официант взял заявку («Иду» / «Через пару минут» на часах, «Принял» на телефоне): остальные видят, что она не их
                rid = msg.get("id")
                by = who or str(msg.get("name") or "официант").strip()[:40] or "официант"
                eta = str(msg.get("eta") or "")
                for r in [r for r in open_requests if r["id"] == rid and key_rid(r["table"]) == rest]:
                    first = not r.get("taken_by")
                    r["taken_by"] = by
                    log(f"Заявку {rid} (стол {r['table']}) принял: {by}" +
                        {"now": " («Иду»)", "soon": " («Через пару минут»)"}.get(eta, ""))
                    if first and eta in ETA_TEXT:
                        asyncio.create_task(eta_announce(r, eta))
                await broadcast_waiters({"type": "request_taken", "id": rid, "by": by}, rest)

            elif kind == "watch_login":
                # общие часы: официант вводит свой PIN из кабинета, и сервер знает, кто их сейчас носит
                pin = "".join(ch for ch in str(msg.get("pin", "")) if ch.isdigit())[:8]
                ticket = str(msg.get("ticket") or "")[:64]
                watch = watch_wearer.get(ws, {}).get("watch") or str(msg.get("watch") or "?")[:12]
                if ticket:
                    # вход по QR: билет выдан, когда официант отсканировал часы своим телефоном
                    rec = ticket_get(ticket)
                    w = cabinet.waiter_by_id(rest, rec["wid"]) if rec and rec["rid"] == rest else None
                    if not w:
                        ticket_drop(ticket)
                        await send_json(ws, {"type": "login_fail", "left": PIN_MAX_FAILS, "wait": 0, "ticket": True})
                        continue
                    who, waiter_id = w["name"], w["id"]
                    watch_wearer[ws] = {"watch": watch, "name": who, "ticket": ticket}
                    log(f"Часы {watch}: вошёл официант {who} (QR)")
                    staff_set(ws, waiter_id, who, rest)
                    await send_json(ws, {"type": "login_ok", "name": who})
                    await watches_changed(rest)
                    continue
                wait = max(pin_lock_left((rest, watch), PIN_MAX_FAILS), pin_lock_left((rest, "*"), PIN_MAX_FAILS_ALL))
                if wait:
                    await send_json(ws, {"type": "login_fail", "left": 0, "wait": wait})
                    continue
                w = cabinet.waiter_by_pin(rest, pin) if len(pin) == PIN_LEN and rest is not None else None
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
                w = None if wait else (cabinet.waiter_by_pin(rest, pin) if len(pin) == PIN_LEN and rest is not None else None)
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
                elif len(pin) != PIN_LEN or len(set(pin)) == 1:
                    ok, text = False, "ПИН — 4 цифры, не одна и та же цифра."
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
                if ws in watch_wearer:
                    ticket_drop(watch_wearer[ws].pop("ticket", None))
                if watch_wearer.get(ws, {}).get("name"):
                    log(f"Часы {watch_wearer[ws]['watch']}: {watch_wearer[ws]['name']} сдал(а) часы")
                    watch_wearer[ws]["name"] = ""
                staff_on.pop(ws, None)
                who, waiter_id = "", None
                await send_json(ws, {"type": "logout_ok"})
                await watches_changed(rest)

            elif kind == "watch_qr":
                # часы без официанта просят QR для входа: ссылка на приложение официанта с одноразовым кодом
                if ws in watch_wearer and rest is not None:
                    code = watch_qr_new(ws, rest)
                    base = PUBLIC_URL or str(msg.get("server") or "").rstrip("/")[:100]
                    await send_json(ws, {"type": "watch_qr", "url": f"{base}/waiter?watch={code}", "ttl": WATCH_QR_S})

            elif kind == "watch_claim":
                # телефон официанта отсканировал QR на общих часах: часы становятся его
                code = str(msg.get("code") or "")[:40]
                rec = watch_qr.get(code)
                if not waiter_id or not who:
                    ok, text = False, "Сначала войдите по ПИН, потом сканируйте часы."
                elif (not rec or rec["exp"] <= time.time() or rec["rid"] != rest or rec["ws"] not in watch_wearer):
                    ok, text = False, "QR на часах устарел. Отсканируйте его ещё раз."
                else:
                    watch_qr.pop(code, None)
                    await send_json(rec["ws"], {"type": "watch_ticket", "ticket": ticket_new(rest, waiter_id)})
                    ok, text = True, "Часы ваши, " + who
                    log(f"Часы {watch_wearer[rec['ws']]['watch']}: {who} отсканировал(а) QR телефоном")
                await send_json(ws, {"type": "watch_claim", "ok": ok, "message": text})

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
        lamp_by_ws.pop(ws, None)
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
    "scope": "/waiter", "display": "standalone", "background_color": "#1e1b22", "theme_color": "#1e1b22",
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


# ---------------------------------------------------------------- фирменный стиль (общий для всех страниц сервера)
# Имя бренда меняется в одном месте: строка BRAND_NAME=... в /etc/waiter/env (или значение по умолчанию здесь).
# Кабинеты, игра и приложение официанта подключают /brand/brand.css: шрифты, знак, имя, анимация.
# Цвета лежат в самих страницах, поэтому без этого файла страницы остаются в фирменных цветах, только с обычным шрифтом.
BRAND_NAME = os.environ.get("BRAND_NAME", "").strip() or "Эмбиант"
if feedback:
    feedback.BRAND_NAME = BRAND_NAME
BRAND_MARK = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
              '<circle cx="32" cy="32" r="9" fill="#E9A85C"/>'
              '<circle cx="32" cy="32" r="17" fill="none" stroke="#E9A85C" stroke-width="1.5" opacity=".6"/>'
              '<circle cx="32" cy="32" r="26" fill="none" stroke="#E9A85C" stroke-width="1" opacity=".3"/></svg>')
_CYR = "U+0301,U+0400-045F,U+0490-0491,U+04B0-04B1,U+2116"
_LAT = ("U+0000-00FF,U+0131,U+0152-0153,U+02BB-02BC,U+02C6,U+02DA,U+02DC,U+0304,U+0308,U+0329,U+2000-206F,U+20AC,"
        "U+2122,U+2191,U+2193,U+2212,U+2215,U+FEFF,U+FFFD")


def brand_css(name=None):
    name = (name or BRAND_NAME).replace("\\", "").replace('"', "")
    face = '@font-face{font-family:"%s";font-weight:%s;font-display:swap;src:url(/brand/%s.woff2) format("woff2");unicode-range:%s}\n'
    return (face % ("Forum", "400", "forum-cyr", _CYR) + face % ("Forum", "400", "forum-lat", _LAT)
            + face % ("Jost", "400 700", "jost-cyr", _CYR) + face % ("Jost", "400 700", "jost-lat", _LAT)
            + ':root{--brand-name:"' + name + '";--font-display:"Forum",Georgia,"Times New Roman",serif;'
            '--font-text:"Jost",system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}\n' + BRAND_CSS_RULES)


BRAND_CSS_RULES = """html,body{font-family:var(--font-text)}
h1,.brand,.display{font-family:var(--font-display);font-weight:400;letter-spacing:.02em}
.brand{display:inline-flex;align-items:center;gap:.45em;letter-spacing:.2em;text-transform:uppercase;white-space:nowrap;line-height:1}
.brand::before{content:"";width:1.7em;height:1.7em;flex:none;background:url(/brand/mark.svg) center/contain no-repeat;
animation:brand-breathe 4.5s ease-in-out infinite}
.brand::after{content:var(--brand-name)}
.brand.mark::after{content:none}
.brand-hd{display:grid;gap:4px;min-width:0}.brand-hd .brand{font-size:15px}.brand-hd .sub{font-size:12px;letter-spacing:.04em;opacity:.65;font-weight:400}
input[type=checkbox],input[type=radio]{accent-color:var(--accent)}
header:has(.brand-hd){border-image:linear-gradient(90deg,transparent,var(--accent,#e9a85c) 18%,var(--accent,#e9a85c) 82%,transparent) 1}
button,.btn{transition:transform .12s ease,box-shadow .25s ease,background-color .2s ease,border-color .2s ease}
button:active,.btn:active{transform:scale(.97)}
.brand-anim .card{animation:brand-rise .45s cubic-bezier(.2,.7,.2,1) both}
.brand-anim .card:nth-child(2){animation-delay:.05s}.brand-anim .card:nth-child(3){animation-delay:.1s}
.brand-anim .card:nth-child(n+4){animation-delay:.15s}
@keyframes brand-breathe{0%,100%{transform:scale(.9);opacity:.8}50%{transform:scale(1.06);opacity:1}}
@keyframes brand-rise{from{opacity:0;transform:translateY(10px)}to{opacity:1;transform:none}}
@media (prefers-reduced-motion:reduce){.brand::before,.brand-anim .card{animation:none}button,.btn{transition:none}}
"""

# шрифты Forum и Jost (лицензия OFL), кириллица и латиница; лежат здесь, чтобы не зависеть от Google
BRAND_FONTS = {
    "forum-cyr": base64.b64decode(
    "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"),
    "forum-lat": base64.b64decode(
    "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"),
    "jost-cyr": base64.b64decode(
    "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"),
    "jost-lat": base64.b64decode(
    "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"),
}


def brand_response(path):
    """/brand/brand.css, /brand/mark.svg, /brand/ШРИФТ.woff2: (статус, тип, тело, заголовки)."""
    name = path.split("?")[0][len("/brand/"):]
    if name == "brand.css":
        return HTTPStatus.OK, "text/css; charset=utf-8", brand_css().encode(), {"Cache-Control": "public, max-age=300"}
    if name == "mark.svg":
        return HTTPStatus.OK, "image/svg+xml", BRAND_MARK.encode(), {"Cache-Control": "public, max-age=3600"}
    if name.endswith(".woff2") and name[:-6] in BRAND_FONTS:
        return HTTPStatus.OK, "font/woff2", BRAND_FONTS[name[:-6]], {"Cache-Control": "public, max-age=2592000, immutable"}
    return HTTPStatus.NOT_FOUND, "text/plain; charset=utf-8", b"not found", {}


# страница «Платы» (лежит прямо здесь, чтобы автообновление не требовало нового файла в списке)
DEVICES_PAGE = r'''<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>Платы на столах</title>
<style>
  :root {
    --bg: #f6efe5; --card: #fffaf2; --text: #1e1b22; --muted: #6f675f; --line: #e3d8c8;
    --accent: #e9a85c; --accent-text: #1e1b22; --warn: #9a5a00; --bad: #b3261e; --sel: #fbe9cf; --log: #fffdf8; --accent-ink: #96591a;
  }
  @media (prefers-color-scheme: dark) {
    :root {
      --bg: #1e1b22; --card: #28242d; --text: #f6efe5; --muted: #a79f95; --line: #3a3541;
      --accent: #e9a85c; --accent-text: #1e1b22; --warn: #f0c27a; --bad: #f2867d; --sel: #3a2f22; --log: #19161c; --accent-ink: #e9a85c;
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
  a { color: var(--accent-ink); }
  #toast { position: fixed; left: 16px; right: 16px; bottom: 16px; max-width: 600px; margin: 0 auto; padding: 12px 14px;
           border-radius: 12px; background: var(--text); color: var(--bg); display: none; z-index: 3; }
</style>
<link rel="stylesheet" href="/brand/brand.css">
<link rel="icon" href="/brand/mark.svg" type="image/svg+xml">
</head>
<body>
<header><div class="brand-hd"><span class="brand"></span><span class="sub">Платы на столах</span></div> <span id="conn" class="dot" title="связь с сервером"></span></header>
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
        <button data-cmd="/touchcal">Перекалибровать сенсор</button>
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
        <b>Светодиоды</b>
        <label>GPIO10 <input id="s_led1" type="range" min="0" max="100" step="5"> <span id="v_led1"></span></label>
        <label>GPIO11 <input id="s_led2" type="range" min="0" max="100" step="5"> <span id="v_led2"></span></label>
        <button data-cmd="/led 0">Выкл</button>
        <button data-cmd="/led 25">25%</button>
        <button data-cmd="/led 50">50%</button>
        <button data-cmd="/led 100">100%</button>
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
  ["mic_shift", "MIC_SHIFT", (v, s) => v + ", микрофонов " + s.mics + (s.mic_sd !== undefined ? ", SD на GPIO" + s.mic_sd : "")],
  ["led1", "Светодиоды", (v, s) => "GPIO10 " + v + "%, GPIO11 " + s.led2 + "%"],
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
  for (const n of ["1", "2"]) {
    const el = $("s_led" + n), v = s["led" + n];
    el.disabled = !canCmd || !d.online || v === undefined;
    if (v !== undefined && document.activeElement !== el) { el.value = v; $("v_led" + n).textContent = v + "%"; }
    if (v === undefined) $("v_led" + n).textContent = "нет в прошивке";
  }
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
for (const n of ["1", "2"]) {
  $("s_led" + n).oninput = () => { $("v_led" + n).textContent = $("s_led" + n).value + "%"; };
  $("s_led" + n).onchange = () => sendCmd("/led " + $("s_led1").value + " " + $("s_led2").value);
}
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


# --------------------------------------------------------------------------
# Автообновление приложения часов (решение Андрея 23.11.2026). Подписанный APK собирает GitHub Actions
# (watch-app.yml) и кладёт в watch/release/ вместе с номером версии; waiter-deploy копирует их в
# /opt/waiter/watch/. Часы спрашивают /watch/latest.json и скачивают /watch/waiter-watch.apk (пароль официанта).
# --------------------------------------------------------------------------
WATCH_APK = os.environ.get("WATCH_APK", os.path.join(HERE, "watch", "waiter-watch.apk"))
WATCH_VERSION_FILE = os.path.join(os.path.dirname(WATCH_APK), "version.txt")
_watch_apk = {"mtime": None, "info": None}


def watch_apk_info():
    """{"version", "sha256", "size", "data"} или None (файла нет или версия не указана)."""
    try:
        mt = (os.stat(WATCH_APK).st_mtime, os.stat(WATCH_VERSION_FILE).st_mtime)
    except OSError:
        return None
    if _watch_apk["mtime"] != mt:
        try:
            with open(WATCH_VERSION_FILE, encoding="utf-8") as f:
                ver = int(f.read().strip())
            with open(WATCH_APK, "rb") as f:
                data = f.read()
        except (OSError, ValueError) as err:
            log("Часы: не читается обновление приложения:", err)
            return None
        ok = data[:2] == b"PK" and ver > 0
        _watch_apk["info"] = {"version": ver, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data),
                              "data": data} if ok else None
        _watch_apk["mtime"] = mt
        if ok:
            log(f"Часы: раздаю приложение версии {ver} ({len(data) // 1024} КБ)")
    return _watch_apk["info"]


def watch_app_response(path):
    """GET /watch/latest.json и /watch/waiter-watch.apk (?token=пароль официанта)."""
    if identify(path)[0] not in ("waiter", "admin"):
        return HTTPStatus.FORBIDDEN, "text/plain; charset=utf-8", b"forbidden", {}
    info = watch_apk_info()
    if not info:
        return HTTPStatus.NOT_FOUND, "text/plain; charset=utf-8", b"no watch app", {}
    if path.split("?")[0] == "/watch/latest.json":
        body = json.dumps({k: info[k] for k in ("version", "sha256", "size")}).encode()
        return HTTPStatus.OK, "application/json", body, {"Cache-Control": "no-store"}
    log(f"Часы: скачивают приложение версии {info['version']}")
    return HTTPStatus.OK, "application/vnd.android.package-archive", info["data"], {}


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
    elif path.split("?")[0] == "/waiter-qr.js":
        # jsQR: сканер QR часов в приложении официанта там, где браузер не читает QR сам (iPhone, Samsung, Яндекс)
        try:
            with open(os.path.join(HERE, "jsqr.js"), "rb") as f:
                status, ctype, body = HTTPStatus.OK, "application/javascript; charset=utf-8", f.read()
            extra = {"Cache-Control": "max-age=86400"}
        except OSError:
            status, ctype, body = HTTPStatus.NOT_FOUND, "text/plain; charset=utf-8", b"not found"
    elif path.startswith("/brand/"):
        status, ctype, body, extra = brand_response(path)
    elif path.split("?")[0] == "/firmware/firmware.bin":
        status, ctype, body, extra = firmware_response(path)
    elif path.split("?")[0] in ("/watch/latest.json", "/watch/waiter-watch.apk"):
        status, ctype, body, extra = watch_app_response(path)
    elif path.split("?")[0] in ("/devices", "/devices/"):
        status, ctype, body = HTTPStatus.OK, "text/html; charset=utf-8", DEVICES_PAGE.encode()
        extra = {"Cache-Control": "no-store"}
    elif path.split("?")[0] == "/devices/api":
        status, ctype, body = devices_api_response(path, headers)
        extra = {"Cache-Control": "no-store"}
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
        if len(body) > BIG_BODY:
            soft_close(a)
        return resp
    return status, [("Content-Type", ctype), ("Content-Length", str(len(body)))] + list(extra.items()), body


BIG_BODY = 64 * 1024


def soft_close(conn):
    """Большой ответ (прошивка 3 МБ) не обрывать на середине.
    websockets ждёт отправки ответа не дольше open_timeout (10 с), потом зовёт transport.abort(), и недоставленная
    часть выбрасывается. Плата качает прошивку дольше 10 с, и загрузка обрывалась на 80-90% («Update error: Aborted»,
    22.11.2026; повторено на копии: медленный клиент получал половину файла). Здесь abort заменяем на close():
    asyncio сначала дошлёт всё из буфера, потом закроет соединение. Через 10 минут — обычный abort,
    чтобы зависший клиент не держал память."""
    tr = getattr(conn, "transport", None)
    if tr is None or not hasattr(tr, "abort"):
        return
    orig = tr.abort

    def hard():
        if not tr.is_closing() or tr.get_write_buffer_size():
            orig()

    def gentle():
        tr.abort = orig
        try:
            tr.close()
            asyncio.get_running_loop().call_later(600, hard)
        except Exception:
            orig()

    try:
        tr.abort = gentle
    except Exception:
        pass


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
    staff_load()                 # рация: сообщения за последние сутки

    async with websockets.serve(handle, HOST, PORT, max_size=2 ** 22, ping_interval=20,
                                process_request=process_request):
        log(f"Сервер слушает ws://{HOST}:{PORT}  (остановить: Ctrl+C)")
        firmware_info()
        asyncio.create_task(firmware_watch())
        asyncio.create_task(guests_watch())
        asyncio.create_task(requests_remind())
        asyncio.create_task(staff_cleanup())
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

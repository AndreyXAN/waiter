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
    VOICE         голос озвучки, по умолчанию marina (ещё: alexander, kirill, julia ...)
    VOICE_ROLE    амплуа голоса, например friendly (необязательно)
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
    LOGS_TOKEN      ключ к журналу: https://сервер/logs?key=КЛЮЧ (только чтение). Не задан = журнал никому не отдаётся
    REPORT_TOKEN, REPORT_EMAIL, SMTP_USER, SMTP_PASSWORD, REPORT_HOUR  отзывы гостей и утренний отчёт собственнику,
                    подробности в feedback.py
    FIRMWARE_FILE   файл прошивки для плат на столах, по умолчанию firmware/firmware.bin рядом с server.py.
                    Платы со старой версией сами скачают его, когда за столом минуту тихо (см. firmware_info)
"""

import array
import asyncio
import collections
import copy
import hashlib
import hmac
import json
import math
import os
import random
import re
import socket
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
from llm import YandexLLM, spoken_limit
from menu_logic import Assistant, load_menu, load_venue, welcome_text, tokens, has_word, REQUEST_VERBS

STT_ENDPOINT = "stt.api.cloud.yandex.net:443"
TTS_ENDPOINT = "tts.api.cloud.yandex.net:443"

HOST = os.environ.get("HOST", "0.0.0.0")
PORT = int(os.environ.get("PORT", "8765"))
MENU_FILE = os.environ.get("MENU_FILE", "menu.xlsx")
if os.path.basename(MENU_FILE) == "menu_test.xlsx" and \
        os.path.exists(os.path.join(os.path.dirname(MENU_FILE), "menu.xlsx")):
    # в старых настройках сервера указано учебное меню; рядом уже лежит настоящее — работаем по нему
    MENU_FILE = os.path.join(os.path.dirname(MENU_FILE), "menu.xlsx")
VOICE = os.environ.get("VOICE", "marina")
VOICE_ROLE = os.environ.get("VOICE_ROLE", "")
TTS_SPEED = os.environ.get("TTS_SPEED", "")
USE_TTS = os.environ.get("USE_TTS", "1") != "0"
TTS_RATE = int(os.environ.get("TTS_RATE", "16000"))
SERVER_TOKEN = os.environ.get("SERVER_TOKEN", "")
DEVICE_TOKEN = os.environ.get("DEVICE_TOKEN", "") or SERVER_TOKEN
WAITER_TOKEN = os.environ.get("WAITER_TOKEN", "") or SERVER_TOKEN
AUTH_ON = bool(DEVICE_TOKEN or WAITER_TOKEN)
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")
# что разрешено только официанту
WAITER_ONLY = {"seat", "new_guests", "request_done", "history"}


def connection_path(ws, path=None):
    """Адрес, по которому подключился клиент (с ?token=...), для старой и новой версии websockets."""
    if path:
        return path
    req = getattr(ws, "request", None)
    if req is not None and getattr(req, "path", None):
        return req.path
    return getattr(ws, "path", "") or ""


def token_rights(path):
    """Возвращает 'waiter', 'device' или None (пароль не подошёл)."""
    if not AUTH_ON:
        return "waiter"
    q = parse_qs(urlparse(path).query)
    tok = (q.get("token") or [""])[0]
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
        deadline = loop.time() + (silence_s or MAX_WAIT_S)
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

    # ---- TTS ----
    def _cache_path(self, text):
        key = hashlib.sha1(f"{VOICE}|{VOICE_ROLE}|{TTS_SPEED}|{TTS_RATE}|{text}".encode("utf-8")).hexdigest()
        return os.path.join(TTS_CACHE_DIR, key + ".pcm")

    async def synthesize(self, text):
        """Возвращает звук PCM 16 бит, моно, TTS_RATE Гц.
        Каждую фразу озвучиваем у Яндекса один раз и сохраняем на диск: повторные ответы бесплатны."""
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
        p = self.tts_pb2
        hints = [p.Hints(voice=VOICE)]
        if VOICE_ROLE:
            hints.append(p.Hints(role=VOICE_ROLE))
        if TTS_SPEED:
            hints.append(p.Hints(speed=float(TTS_SPEED)))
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
        audio = bytes(out)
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
bot = None
llm = None


# --------------------------------------------------------------------------
# Память столов: живёт, пока официант не отметит новых гостей
# --------------------------------------------------------------------------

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
        if key not in self.data:
            self.data[key] = {"started": time.strftime("%Y-%m-%d %H:%M:%S"), "state": {}, "history": []}
        return self.data[key]

    def add(self, table, heard, reply):
        sess = self.get(table)
        sess["history"].append({"time": time.strftime("%H:%M:%S"), "guest": heard,
                                "intent": reply.intent, "reply": reply.text})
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


sessions = None
venue = {}
devices = {}         # номер стола -> {"ws": соединение устройства, "convo": состояние разговора}
fw_by_ws = {}        # соединение устройства -> версия его прошивки
waiters = set()      # соединения приложений официанта
open_requests = []   # заявки, которые официант ещё не отметил выполненными
_req_counter = [0]


async def broadcast_waiters(obj):
    data = json.dumps(obj, ensure_ascii=False)
    for w in list(waiters):
        try:
            await w.send(data)
        except Exception:
            waiters.discard(w)


async def devices_changed():
    await broadcast_waiters({"type": "devices", "tables": sorted(devices, key=lambda x: (len(x), x))})


async def new_request(table, kind, text, guest=""):
    _req_counter[0] += 1
    req = {"id": _req_counter[0], "table": table, "kind": kind, "text": text, "guest": guest,
           "time": time.strftime("%H:%M:%S")}
    open_requests.append(req)
    await broadcast_waiters(dict(req, type="request"))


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
    await new_request(table, "order", act["text"], "")
    return phrase + " Детали уточнит официант."


async def reply_to(ws, table, heard, stt_ms, src="voice", dry=False, tts=False):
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
        reply = bot.answer(heard, state)

    # языковая модель 1: непонятную фразу переписываем в простой вопрос, дальше отвечают обычные правила
    if llm and LLM_UNDERSTAND and reply.intent != "repeat" and (reply.intent in ("out_of_scope", "not_in_menu", "clarify") or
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
    if getattr(reply, "verbatim", False):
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
        await new_request(table, a["type"], a["text"], heard)
    log(f"Гость (стол {table}): {heard!r}")
    log(f"Помощник [{reply.intent}]: {reply.text}")
    dialog_log(table, "reply", guest=heard, intent=reply.intent, via=via, reply=reply.text, src=src,
               orders=[a["text"] for a in reply.actions if a["type"] != "suggest_waiter"] or None,
               stt_ms=stt_ms or None, logic_ms=logic_ms)

    will_speak = USE_TTS and yandex.enabled
    await send_json(ws, {
        "type": "reply", "heard": heard, "intent": reply.intent, "text": reply.text,
        "actions": [dict(a, table=table) for a in reply.actions],
        "ask_review": reply.ask_review, "audio": will_speak, "via": via,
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
        await send_json(ws, {"type": "test_done", "logic_ms": logic_ms, "tts_ms": tts_ms})
        return
    spoken, tts_ms = await speak(ws, reply.text)
    if will_speak and not spoken:
        await send_json(ws, {"type": "audio_end"})  # чтобы клиент не ждал звук
    if spoken:
        log(f"   озвучка: {tts_ms} мс")


async def handle(ws, path=None):
    peer = getattr(ws, "remote_address", None)
    rights = token_rights(connection_path(ws, path))
    if rights is None:
        log("Отклонено подключение с неверным паролем", peer)
        try:
            await send_json(ws, {"type": "error", "where": "auth", "message": "неверный пароль"})
            await ws.close(4001, "auth")
        except Exception:
            pass
        return
    log("Подключился клиент", peer)
    table = "?"
    queue = None
    stt_task = None
    convo = {"on": False, "turns": 0, "silences": 0, "prompted": False, "active": False, "unheard": 0}
    rx = {"bytes": 0, "pcm": bytearray()}   # звук текущего хода (копия до 20 с, для разбора нераспознанного)
    role = {"v": ""}
    test_tables = set()                     # столы «тест-…» этой проверки (ключ журнала)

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
        has_pending_order = bool(st_now.get("pending_order")) or st_now.get("pending") in ("review", "pay_help")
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
            if rights == "tester":
                # ключ журнала: только текстовые вопросы на отдельных столах «тест-…»
                if kind == "text":
                    t_test = "тест-" + str(msg.get("table", "1"))[:20]
                    test_tables.add(t_test)
                    if msg.get("new"):
                        sessions.reset(t_test)
                    await reply_to(ws, t_test, str(msg.get("text", ""))[:300], 0, src="test",
                                   dry=True, tts=bool(msg.get("tts")))
                elif kind == "ping":
                    await send_json(ws, {"type": "pong"})
                continue
            if rights != "waiter" and (kind in WAITER_ONLY or (kind == "hello" and msg.get("role") == "waiter")):
                await send_json(ws, {"type": "error", "where": "auth",
                                     "message": "это может только официант: нужен пароль официанта"})
                continue

            if kind == "start":
                table = msg.get("table", table if msg.get("followup") else "?")
                rate = int(msg.get("rate", 16000))
                await register_device(table)
                if not msg.get("followup"):
                    # новое нажатие кнопки
                    convo.update(on=bool(msg.get("conversation")), turns=0, silences=0, prompted=False, unheard=0)
                convo["active"] = True
                if not yandex.enabled:
                    await send_json(ws, {"type": "error", "where": "stt",
                                         "message": "на сервере не задан YC_API_KEY: распознавание речи недоступно"})
                    continue
                if msg.get("greet") and not msg.get("followup"):
                    await speak(ws, GREETING)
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
                table = msg.get("table", table)
                await register_device(table)
                await reply_to(ws, table, str(msg.get("text", "")), 0, src="text")

            elif kind == "hello":
                # устройство на столе или приложение официанта представилось
                role["v"] = msg.get("role", "")
                if role["v"] == "waiter":
                    waiters.add(ws)
                    await send_json(ws, {"type": "waiter_init", "requests": open_requests,
                                         "tables": sorted(devices, key=lambda x: (len(x), x))})
                    log("Подключилось приложение официанта")
                else:
                    table = msg.get("table", table)
                    await register_device(table)
                    if "fw" in msg:
                        fw_by_ws[ws] = int(msg.get("fw") or 0)
                        note = " (на проверке)" if msg.get("fw_trial") else ""
                        if msg.get("fw_failed"):
                            note += f"; ВНИМАНИЕ: прошивка версии {msg.get('fw_failed')} не прижилась, плата вернулась к прежней"
                        log(f"Стол {table}: прошивка версии {fw_by_ws[ws]}{note}")
                        await offer_firmware(ws, table)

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
                t_new = str(msg.get("table", table))
                sessions.reset(t_new)
                gone = [r for r in open_requests if str(r["table"]) == t_new]
                for r in gone:
                    open_requests.remove(r)
                    await broadcast_waiters({"type": "request_done", "id": r["id"]})
                text = welcome_text(venue)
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
                await send_json(ws, result)
                if dev and dev["ws"] is not ws:
                    await send_json(dev["ws"], {"type": "new_guests_done", "table": t_new})
                if ws not in waiters:
                    await broadcast_waiters(result)

            elif kind == "request_done":
                rid = msg.get("id")
                for r in [r for r in open_requests if r["id"] == rid]:
                    open_requests.remove(r)
                    log(f"Заявка {rid} (стол {r['table']}) выполнена")
                await broadcast_waiters({"type": "request_done", "id": rid})

            elif kind == "history":
                t_h = msg.get("table", table)
                await send_json(ws, {"type": "history", "table": t_h, "items": sessions.get(t_h)["history"]})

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
        fw_by_ws.pop(ws, None)
        gone = [k for k, v in devices.items() if v["ws"] is ws]
        for k in gone:
            devices.pop(k, None)
        if gone:
            await devices_changed()
        log("Клиент отключился", peer)


HERE = os.path.dirname(os.path.abspath(__file__))
PAGES = {"/": "phone_test.html", "/index.html": "phone_test.html", "/phone_test.html": "phone_test.html",
         "/waiter": "waiter.html", "/waiter.html": "waiter.html"}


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
    if token_rights(path) is None:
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
    if path.split("?")[0] == "/firmware/firmware.bin":
        status, ctype, body, extra = firmware_response(path)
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
    global yandex, bot, sessions, venue
    sessions = TableSessions(SESSIONS_FILE)
    if sessions.data:
        log(f"Память столов загружена: {', '.join(sorted(sessions.data))} (сброс: «Новые гости»)")
    dishes = load_menu(MENU_FILE)
    bot = Assistant(dishes)
    log(f"Меню загружено: {len(dishes)} блюд из {MENU_FILE}")
    venue = load_venue(MENU_FILE)
    bot.assistant_name = venue.get("assistant") or "помощник"
    log(f"Заведение: {venue.get('name') or '(не указано)'}, помощник: {venue.get('assistant')}, "
        f"спецпредложений: {len(venue.get('specials', []))}")

    try:
        yandex = Yandex()
    except ImportError as err:
        sys.exit(f"Не установлена библиотека: {err}\nВыполните: py -3.13 -m pip install yandexcloud websockets openpyxl")
    global llm
    if USE_LLM:
        if not (API_KEY and FOLDER_ID):
            log("ВНИМАНИЕ: LLM=1, но не заданы YC_API_KEY и YC_FOLDER_ID: языковая модель выключена.")
        else:
            llm = YandexLLM(API_KEY, FOLDER_ID, LLM_MODEL)
            log(f"Языковая модель: {LLM_MODEL}; понимание фраз: {'вкл' if LLM_UNDERSTAND else 'выкл'}, "
                f"ответы как у официанта: {'вкл' if LLM_WAITER else 'выкл'}, "
                f"старое оформление ответов: {'вкл' if LLM_REPHRASE else 'выкл'}")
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

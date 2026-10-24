"""
Тестовый клиент: заменяет устройство на столе. Подключается к server.py.

Примеры (сервер должен быть запущен в другом окне):
    python test_client.py --chat                 вводите вопросы текстом, ответ приходит текстом и голосом
    python test_client.py --text "Что в борще?"  один вопрос текстом
    python test_client.py --mic                  говорите в микрофон компьютера (ждёт фразу до 10 секунд)
    python test_client.py --wav вопрос.wav       отправить WAV-файл (16 бит, моно)

Общие параметры: --url ws://localhost:8765  --table 5  --greet  --token ПАРОЛЬ
Облачный сервер: --url wss://81-26-176-15.sslip.io --token ПАРОЛЬ (сервер сначала скажет «Чем вам помочь?»)
Ответ сохраняется в reply.wav и воспроизводится, если установлена библиотека sounddevice.
"""

import argparse
import asyncio
import json
import sys
import time
import wave

import websockets


class Session:
    def __init__(self, ws, args):
        self.ws = ws
        self.args = args
        self.audio = bytearray()
        self.rate = 16000
        self.reply = None
        self.done = asyncio.Event()      # ответ получен целиком (текст + звук)
        self.ready = asyncio.Event()
        self.greeting = asyncio.Event()
        self.expect_audio = False

    async def receiver(self):
        async for message in self.ws:
            if isinstance(message, (bytes, bytearray)):
                self.audio += message
                continue
            m = json.loads(message)
            t = m.get("type")
            if t == "ready":
                self.ready.set()
            elif t == "greeting_done":
                self.greeting.set()
            elif t == "partial":
                print(f"   ... {m['text']}")
            elif t == "final":
                print(f"   распознано: {m['text']}")
            elif t == "reply":
                self.reply = m
                print(f"\nПомощник [{m['intent']}]: {m['text']}")
                for a in m["actions"]:
                    if a["type"] != "suggest_waiter":
                        print(f"   >> заявка официанту (стол {a['table']}): {a['type']} {a['text']}")
                if m.get("timing_ms", {}).get("stt"):
                    print(f"   (распознавание: {m['timing_ms']['stt']} мс после конца фразы)")
                self.expect_audio = bool(m.get("audio"))
                if not self.expect_audio:
                    self.done.set()
            elif t == "audio_start":
                self.audio = bytearray()
                self.rate = m["rate"]
            elif t == "audio_end":
                self.finish_audio()
                self.done.set()
            elif t == "error":
                print(f"\nОШИБКА [{m.get('where')}]: {m['message']}")
                if m.get("where") in ("stt", "auth"):
                    self.done.set()
                    self.ready.set()

    def finish_audio(self):
        if not self.audio:
            return
        with wave.open("reply.wav", "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(self.rate)
            w.writeframes(bytes(self.audio))
        print(f"   звук ответа: reply.wav ({len(self.audio) / 2 / self.rate:.1f} с)")
        try:
            import numpy as np
            import sounddevice as sd
            sd.play(np.frombuffer(bytes(self.audio), dtype="int16"), self.rate)
            sd.wait()
        except Exception:
            print("   (чтобы звук проигрывался сам: pip install sounddevice numpy; пока откройте reply.wav)")

    async def wait_reply(self, timeout=30):
        try:
            await asyncio.wait_for(self.done.wait(), timeout)
        except asyncio.TimeoutError:
            print("Ответ не пришёл за", timeout, "секунд.")

    def reset(self):
        self.done.clear()
        self.ready.clear()
        self.reply = None
        self.audio = bytearray()

    # ---- режимы ----
    async def ask_text(self, text):
        self.reset()
        await self.ws.send(json.dumps({"type": "text", "text": text, "table": self.args.table}))
        await self.wait_reply()

    async def start_audio(self):
        self.reset()
        self.greeting.clear()
        await self.ws.send(json.dumps({"type": "start", "table": self.args.table, "rate": 16000,
                                       "greet": self.args.greet}))
        await asyncio.wait_for(self.ready.wait(), 20)
        if self.args.greet:
            await asyncio.wait_for(self.greeting.wait(), 20)
        self.done.clear()   # конец звука приветствия не считается ответом
        self.audio = bytearray()

    async def ask_mic(self, seconds=10):
        import sounddevice as sd
        await self.start_audio()
        if self.reply is not None or self.done.is_set():
            return
        rate, frames = 16000, 3200
        loop = asyncio.get_running_loop()
        print("Говорите...")
        t0 = time.time()
        with sd.RawInputStream(samplerate=rate, channels=1, dtype="int16") as stream:
            while not self.done.is_set() and self.reply is None and time.time() - t0 < seconds:
                data, _ = await loop.run_in_executor(None, stream.read, frames)
                await self.ws.send(bytes(data))
        await self.ws.send(json.dumps({"type": "end"}))
        await self.wait_reply()

    async def ask_wav(self, path):
        await self.start_audio()
        if self.done.is_set():
            return
        with wave.open(path, "rb") as w:
            if w.getnchannels() != 1 or w.getsampwidth() != 2 or w.getframerate() != 16000:
                sys.exit("Нужен WAV: 16 бит, моно, 16000 Гц.")
            while True:
                data = w.readframes(3200)
                if not data:
                    break
                await self.ws.send(data)
                await asyncio.sleep(0.2)
        await self.ws.send(json.dumps({"type": "end"}))
        await self.wait_reply()


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="ws://localhost:8765")
    ap.add_argument("--table", default="5")
    ap.add_argument("--greet", action="store_true")
    ap.add_argument("--token", default="", help="пароль устройства или официанта, если на сервере включены пароли")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--chat", action="store_true")
    g.add_argument("--text")
    g.add_argument("--mic", action="store_true")
    g.add_argument("--wav")
    args = ap.parse_args()

    try:
        url = args.url.rstrip("/") + "/"
        if args.token:
            url += "?token=" + args.token
        ws = await websockets.connect(url, max_size=None)
    except OSError:
        sys.exit(f"Не удалось подключиться к {args.url}. Запущен ли server.py?")

    s = Session(ws, args)
    rx = asyncio.create_task(s.receiver())
    try:
        if args.chat:
            print("Вводите вопросы гостя (пустая строка или Ctrl+C: выход).")
            loop = asyncio.get_running_loop()
            while True:
                line = await loop.run_in_executor(None, lambda: input("\nГость: ").strip())
                if not line:
                    break
                await s.ask_text(line)
        elif args.text:
            await s.ask_text(args.text)
        elif args.mic:
            await s.ask_mic()
        else:
            await s.ask_wav(args.wav)
    except (KeyboardInterrupt, EOFError):
        pass
    finally:
        await ws.close()
        rx.cancel()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass

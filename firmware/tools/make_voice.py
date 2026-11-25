"""
Голосовые подсказки светильника для привязки к столу (firmware/esp32_client_sr/voice_ru.h).

Светильник без Wi-Fi не может спросить голос у сервера, поэтому короткие фразы зашиты в прошивку:
«Светильник», цифры и что делать. Озвучка — Piper (голос ru-irinia-medium, работает без интернета),
звук 8 кГц, μ-law (1 байт на отсчёт), плата сама переводит в 16 кГц.

Запуск (один раз, когда меняются фразы):
    pip install piper-tts
    curl -LO https://github.com/rhasspy/piper/releases/download/v0.0.2/voice-ru-irinia-medium.tar.gz
    tar xzf voice-ru-irinia-medium.tar.gz
    python3 firmware/tools/make_voice.py ru-irinia-medium.onnx
"""
import io
import os
import sys
import wave

import numpy as np
from piper import PiperVoice

RATE = 8000
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "esp32_client_sr", "voice_ru.h")
HOW = "в кабинете ресторана откройте «Столы», выберите стол и нажмите «Привязать светильник»."
PHRASES = [
    ("LAMP", "Светильник"),
    *[("D%d" % i, w) for i, w in enumerate(
        ["ноль", "один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять"])],
    ("UNPAIRED", "Я не привязан к столу: " + HOW + " Моя сеть: Катя и этот номер."),
    ("NOWIFI", "Нет связи с вай-фай. Подключите телефон к сети Катя и этот номер."),
    ("GOT", "Настройки получены. Подключаюсь к вай-фай."),
    ("NET_OK", "Я подключился к новой сети."),
    ("NET_BAD", "Я не могу подключиться к сети, которую вы ввели."),
    ("NET_NOINET", "Я подключился к сети, но в ней нет интернета."),
    ("FAIL", "Не получилось. Нажмите в кабинете «Привязать светильник» ещё раз."),
]


def synth(voice, text):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        voice.synthesize_wav(text, w)
    buf.seek(0)
    with wave.open(buf, "rb") as w:
        rate = w.getframerate()
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float64)
    n = int(len(pcm) * RATE / rate)
    pcm = np.interp(np.arange(n) * rate / RATE, np.arange(len(pcm)), pcm)
    # тишину по краям убираем: фразы склеиваются, паузы плата добавляет сама
    loud = np.nonzero(np.abs(pcm) > 300)[0]
    if len(loud):
        pcm = pcm[max(loud[0] - 200, 0):loud[-1] + 400]
    peak = np.max(np.abs(pcm)) or 1
    return pcm * (26000 / peak)


def ulaw(pcm):
    """Стандартный μ-law G.711 (как в audioop.lin2ulaw)."""
    out = bytearray()
    for s in np.clip(pcm, -32635, 32635).astype(int):
        sign = 0x80 if s < 0 else 0
        s = min(abs(s) + 0x84, 32767)
        exp = 7
        while exp > 0 and not s & (0x4000 >> (7 - exp)):
            exp -= 1
        mant = (s >> (exp + 3)) & 0x0F
        out.append(~(sign | (exp << 4) | mant) & 0xFF)
    return bytes(out)


def main():
    voice = PiperVoice.load(sys.argv[1])
    lines = ["// Сделано firmware/tools/make_voice.py — не править руками. Голос Piper ru-irinia-medium,",
             "// %d Гц, μ-law: 1 байт на отсчёт. Фразы привязки светильника к столу." % RATE,
             "#pragma once", "#include <stdint.h>", "",
             "struct VoiceClip { const uint8_t *data; uint32_t len; };", ""]
    total = 0
    for name, text in PHRASES:
        data = ulaw(synth(voice, text))
        total += len(data)
        lines.append("// %s" % text)
        lines.append("static const uint8_t VC_%s[] = {" % name)
        for i in range(0, len(data), 32):
            lines.append(",".join(str(b) for b in data[i:i + 32]) + ",")
        lines.append("};")
        lines.append("static const VoiceClip VOICE_%s = {VC_%s, sizeof(VC_%s)};" % (name, name, name))
        lines.append("")
    lines.append("static const VoiceClip *const VOICE_DIGIT[10] = {%s};"
                 % ", ".join("&VOICE_D%d" % i for i in range(10)))
    with open(OUT, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("Записано %s: %.1f с звука, %d КБ" % (os.path.normpath(OUT), total / RATE, total // 1024))


if __name__ == "__main__":
    main()

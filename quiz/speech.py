"""
Речь игры — Yandex SpeechKit, тот же ключ YC_API_KEY, что у Кати (роли ai.speechkit-stt.user и ai.speechkit-tts.user).
  recognize(): телефон записывает ответ официанта целиком и присылает звук PCM 16 бит моно; здесь он уходит
               в распознавание (как в кабинете шефа).
  synthesize(): вопрос озвучивается тем же голосом, что у Кати (VOICE, VOICE_ROLE, TTS_SPEED из /etc/waiter/env).
               Каждая фраза озвучивается один раз и хранится на диске: вопросы повторяются, повтор бесплатен.
"""
import hashlib
import os
import struct

STT_ENDPOINT = "stt.api.cloud.yandex.net:443"
TTS_ENDPOINT = "tts.api.cloud.yandex.net:443"
MAX_SECONDS = 60              # ответ официанта: до минуты
TTS_RATE = 22050


class SpeechError(Exception):
    pass


def enabled(env=None):
    return bool((os.environ if env is None else env).get("YC_API_KEY"))


def _api_key(api_key):
    api_key = api_key or os.environ.get("YC_API_KEY") or ""
    if not api_key:
        raise SpeechError("Речь на сервере не настроена.")
    return api_key


def recognize(pcm, rate_hz, api_key=None):
    """Текст ответа (может быть пустым, если ничего не сказали)."""
    api_key = _api_key(api_key)
    try:
        import grpc
        from yandex.cloud.ai.stt.v3 import stt_pb2 as p, stt_service_pb2_grpc
    except ImportError:
        raise SpeechError("На сервере нет библиотеки распознавания (yandexcloud).")
    opts = p.StreamingOptions(recognition_model=p.RecognitionModelOptions(
        audio_format=p.AudioFormatOptions(raw_audio=p.RawAudio(
            audio_encoding=p.RawAudio.LINEAR16_PCM, sample_rate_hertz=rate_hz, audio_channel_count=1)),
        text_normalization=p.TextNormalizationOptions(
            text_normalization=p.TextNormalizationOptions.TEXT_NORMALIZATION_ENABLED,
            profanity_filter=False, literature_text=False),
        language_restriction=p.LanguageRestrictionOptions(
            restriction_type=p.LanguageRestrictionOptions.WHITELIST, language_code=["ru-RU"]),
        audio_processing_type=p.RecognitionModelOptions.REAL_TIME))
    step = rate_hz * 2 // 5          # куски по 0,2 с

    def requests():
        yield p.StreamingRequest(session_options=opts)
        for i in range(0, len(pcm), step):
            yield p.StreamingRequest(chunk=p.AudioChunk(data=pcm[i:i + step]))

    finals, normalized = [], []
    channel = grpc.secure_channel(STT_ENDPOINT, grpc.ssl_channel_credentials())
    try:
        stub = stt_service_pb2_grpc.RecognizerStub(channel)
        for resp in stub.RecognizeStreaming(requests(), metadata=(("authorization", "Api-Key " + api_key),),
                                            timeout=MAX_SECONDS + 15):
            ev = resp.WhichOneof("Event")
            if ev == "final" and resp.final.alternatives and resp.final.alternatives[0].text.strip():
                finals.append(resp.final.alternatives[0].text)
            elif ev == "final_refinement" and resp.final_refinement.normalized_text.alternatives:
                normalized.append(resp.final_refinement.normalized_text.alternatives[0].text)
    except grpc.RpcError as e:
        raise SpeechError("Распознавание речи не ответило: %s" % (e.details() if hasattr(e, "details") else e))
    finally:
        channel.close()
    return " ".join(normalized or finals).strip()


def _synth(text, api_key):
    """PCM 16 бит моно TTS_RATE Гц."""
    try:
        import grpc
        from yandex.cloud.ai.tts.v3 import tts_pb2 as p, tts_service_pb2_grpc
    except ImportError:
        raise SpeechError("На сервере нет библиотеки озвучки (yandexcloud).")
    hints = [p.Hints(voice=os.environ.get("VOICE") or "alena")]
    if os.environ.get("VOICE_ROLE", "neutral"):
        hints.append(p.Hints(role=os.environ.get("VOICE_ROLE", "neutral")))
    if os.environ.get("TTS_SPEED"):
        hints.append(p.Hints(speed=float(os.environ["TTS_SPEED"])))
    req = p.UtteranceSynthesisRequest(
        text=text, hints=hints, unsafe_mode=len(text) > 250,
        output_audio_spec=p.AudioFormatOptions(raw_audio=p.RawAudio(
            audio_encoding=p.RawAudio.LINEAR16_PCM, sample_rate_hertz=TTS_RATE)),
        loudness_normalization_type=p.UtteranceSynthesisRequest.LUFS)
    out = bytearray()
    channel = grpc.secure_channel(TTS_ENDPOINT, grpc.ssl_channel_credentials())
    try:
        stub = tts_service_pb2_grpc.SynthesizerStub(channel)
        for resp in stub.UtteranceSynthesis(req, metadata=(("authorization", "Api-Key " + api_key),), timeout=30):
            out += resp.audio_chunk.data
    except grpc.RpcError as e:
        raise SpeechError("Озвучка не ответила: %s" % (e.details() if hasattr(e, "details") else e))
    finally:
        channel.close()
    return bytes(out)


def wav(pcm, rate_hz=TTS_RATE):
    """PCM 16 бит моно -> файл WAV, который играет любой телефон."""
    return (b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVEfmt " +
            struct.pack("<IHHIIHH", 16, 1, 1, rate_hz, rate_hz * 2, 2, 16) + b"data" + struct.pack("<I", len(pcm)) + pcm)


def synthesize(text, cache_dir, api_key=None):
    """WAV с озвученным текстом; из кэша на диске, если эту фразу уже озвучивали."""
    key = "|".join((os.environ.get("VOICE") or "alena", os.environ.get("VOICE_ROLE", "neutral"),
                    os.environ.get("TTS_SPEED", ""), str(TTS_RATE), text))
    path = os.path.join(cache_dir, hashlib.sha1(key.encode()).hexdigest() + ".wav")
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        pass
    data = wav(_synth(text, _api_key(api_key)))
    try:
        os.makedirs(cache_dir, exist_ok=True)
        with open(path + ".tmp", "wb") as f:
            f.write(data)
        os.replace(path + ".tmp", path)
    except OSError:
        pass
    return data

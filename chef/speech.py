"""
Распознавание речи шефа — Yandex SpeechKit (тот же ключ YC_API_KEY, что у Кати; роль ai.speechkit-stt.user).
Телефон записывает вопрос целиком и присылает звук PCM 16 бит моно; здесь он целиком уходит в распознавание.
"""
import os

STT_ENDPOINT = "stt.api.cloud.yandex.net:443"
MAX_SECONDS = 20


class SpeechError(Exception):
    pass


def enabled(env=None):
    return bool((os.environ if env is None else env).get("YC_API_KEY"))


def recognize(pcm, rate_hz, api_key=None):
    """Текст вопроса (может быть пустым, если ничего не сказали)."""
    api_key = api_key or os.environ.get("YC_API_KEY") or ""
    if not api_key:
        raise SpeechError("Распознавание речи на сервере не настроено.")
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

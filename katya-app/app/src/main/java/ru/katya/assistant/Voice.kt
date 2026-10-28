package ru.katya.assistant

import android.content.Context
import android.content.Intent
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.speech.RecognitionListener
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import java.util.Locale

interface VoiceEvents {
    fun onTtsReady(ok: Boolean)
    fun onSpeakStart()
    fun onSpeakDone()
    fun onWord()
    fun onListening(active: Boolean)
    fun onRms(level: Float)
    fun onPartial(text: String)
    fun onFinal(text: String)
    fun onNothingHeard()
    fun onVoiceError(message: String)
}

/** Голос Кати: синтез речи (TTS) и распознавание (SpeechRecognizer) на самом устройстве. */
class Voice(private val context: Context, private val events: VoiceEvents) {
    private val main = Handler(Looper.getMainLooper())
    private var tts: TextToSpeech? = null
    private var ttsReady = false
    private var recognizer: SpeechRecognizer? = null
    private var listening = false
    var rate = 1.0f
    var voiceName: String? = null

    fun init() {
        tts = TextToSpeech(context.applicationContext) { status ->
            val t = tts
            if (status == TextToSpeech.SUCCESS && t != null) {
                val res = t.setLanguage(Locale("ru", "RU"))
                ttsReady = res != TextToSpeech.LANG_MISSING_DATA && res != TextToSpeech.LANG_NOT_SUPPORTED
                t.setPitch(1.12f)
                t.setSpeechRate(rate)
                applyVoice()
                t.setOnUtteranceProgressListener(object : UtteranceProgressListener() {
                    override fun onStart(utteranceId: String?) { main.post { events.onSpeakStart() } }
                    override fun onDone(utteranceId: String?) { main.post { events.onSpeakDone() } }
                    @Deprecated("Deprecated in Java")
                    override fun onError(utteranceId: String?) { main.post { events.onSpeakDone() } }
                    override fun onError(utteranceId: String?, errorCode: Int) { main.post { events.onSpeakDone() } }
                    override fun onStop(utteranceId: String?, interrupted: Boolean) { main.post { events.onSpeakDone() } }
                    override fun onRangeStart(utteranceId: String?, start: Int, end: Int, frame: Int) { main.post { events.onWord() } }
                })
            } else {
                ttsReady = false
            }
            main.post { events.onTtsReady(ttsReady) }
        }
    }

    /** Русские голоса, установленные на устройстве. */
    fun russianVoices(): List<String> = try {
        tts?.voices?.filter { it.locale.language == "ru" }?.map { it.name }?.sorted() ?: emptyList()
    } catch (e: Exception) { emptyList() }

    fun applyVoice() {
        val t = tts ?: return
        t.setSpeechRate(rate)
        val name = voiceName ?: return
        try {
            t.voices?.firstOrNull { it.name == name }?.let { t.voice = it }
        } catch (_: Exception) { }
    }

    fun speak(text: String) {
        if (!ttsReady) { events.onSpeakDone(); return }
        stopListening()
        val clean = text.replace("₽", "рублей").replace("×", " на ")
        tts?.speak(clean, TextToSpeech.QUEUE_FLUSH, Bundle(), "katya-${System.currentTimeMillis()}")
    }

    fun stopSpeaking() { tts?.stop() }

    fun isRecognitionAvailable() = SpeechRecognizer.isRecognitionAvailable(context)

    fun startListening() {
        if (listening) return
        stopSpeaking()
        if (!isRecognitionAvailable()) {
            events.onVoiceError("На устройстве нет службы распознавания речи. Установите приложение Google.")
            return
        }
        if (recognizer == null) {
            recognizer = SpeechRecognizer.createSpeechRecognizer(context).also { it.setRecognitionListener(listener) }
        }
        val intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
            putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
            putExtra(RecognizerIntent.EXTRA_LANGUAGE, "ru-RU")
            putExtra(RecognizerIntent.EXTRA_LANGUAGE_PREFERENCE, "ru-RU")
            putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, true)
            putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 1)
            putExtra(RecognizerIntent.EXTRA_SPEECH_INPUT_COMPLETE_SILENCE_LENGTH_MILLIS, 1200L)
        }
        listening = true
        events.onListening(true)
        try {
            recognizer?.startListening(intent)
        } catch (e: Exception) {
            listening = false
            events.onListening(false)
            events.onVoiceError("Не получилось включить микрофон")
        }
    }

    fun stopListening() {
        if (!listening) return
        listening = false
        try { recognizer?.cancel() } catch (_: Exception) { }
        events.onListening(false)
    }

    fun isListening() = listening

    private val listener = object : RecognitionListener {
        override fun onReadyForSpeech(params: Bundle?) {}
        override fun onBeginningOfSpeech() {}
        override fun onRmsChanged(rmsdB: Float) { events.onRms(((rmsdB + 2f) / 12f).coerceIn(0f, 1f)) }
        override fun onBufferReceived(buffer: ByteArray?) {}
        override fun onEndOfSpeech() {}
        override fun onError(error: Int) {
            if (!listening) return
            listening = false
            events.onListening(false)
            when (error) {
                SpeechRecognizer.ERROR_NO_MATCH, SpeechRecognizer.ERROR_SPEECH_TIMEOUT -> events.onNothingHeard()
                SpeechRecognizer.ERROR_INSUFFICIENT_PERMISSIONS -> events.onVoiceError("Нет доступа к микрофону")
                SpeechRecognizer.ERROR_NETWORK, SpeechRecognizer.ERROR_NETWORK_TIMEOUT, SpeechRecognizer.ERROR_SERVER ->
                    events.onVoiceError("Проблема со связью при распознавании речи")
                else -> events.onNothingHeard()
            }
        }
        override fun onResults(results: Bundle?) {
            listening = false
            events.onListening(false)
            val text = results?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)?.firstOrNull().orEmpty()
            if (text.isBlank()) events.onNothingHeard() else events.onFinal(text)
        }
        override fun onPartialResults(partialResults: Bundle?) {
            val text = partialResults?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)?.firstOrNull().orEmpty()
            if (text.isNotBlank()) events.onPartial(text)
        }
        override fun onEvent(eventType: Int, params: Bundle?) {}
    }

    fun release() {
        try { recognizer?.destroy() } catch (_: Exception) { }
        recognizer = null
        tts?.stop()
        tts?.shutdown()
        tts = null
    }
}

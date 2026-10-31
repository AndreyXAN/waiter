package ru.waiter.watch

import android.Manifest
import android.annotation.SuppressLint
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.media.AudioAttributes
import android.media.AudioDeviceInfo
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
import android.media.AudioTrack
import android.media.MediaRecorder
import android.media.ToneGenerator
import android.media.session.MediaSession
import android.media.session.PlaybackState
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.view.KeyEvent
import java.io.ByteArrayOutputStream
import kotlin.math.abs

/**
 * Рация на часах. Кнопка Bluetooth-наушника: первое нажатие — сигнал и запись, второе — сигнал и отправка.
 * Голос пишется с микрофона наушника (Bluetooth, если наушник его отдаёт) или часов, копится на часах и уходит
 * на сервер целиком: так тишину (микрофон не выдан) видно сразу, а обрыв связи не отправит пол-фразы.
 * Пришедшее голосовое играет в наушник по кнопке «Прослушать».
 *
 * send(sendJson, sendBytes) — отправка на сервер через соединение службы.
 */
class Radio(
    private val ctx: Context,
    private val sendJson: (String) -> Boolean,
    private val sendBytes: (ByteArray) -> Boolean,
    private val onChanged: () -> Unit,
) {
    private val main = Handler(Looper.getMainLooper())
    private val am = ctx.getSystemService(AudioManager::class.java)
    private val session = MediaSession(ctx, "waiter-radio")
    private var record: AudioRecord? = null
    private var reader: Thread? = null
    private var pcm = ByteArrayOutputStream()
    private var lastToggle = 0L
    private var player: AudioTrack? = null
    private val autoStop = Runnable { if (recording) stop() }

    var recording = false
        private set

    init {
        // кнопка наушника приходит как медиа-кнопка: в «плеер», который последним был активен, — то есть сюда
        session.setCallback(object : MediaSession.Callback() {
            override fun onMediaButtonEvent(intent: Intent): Boolean {
                val ev = keyEvent(intent) ?: return false
                if (ev.keyCode !in BUTTONS) return false
                if (ev.action == KeyEvent.ACTION_DOWN && ev.repeatCount == 0) toggle()
                return true
            }

            // некоторые наушники присылают сразу «играть / пауза», а не нажатие кнопки
            override fun onPlay() = toggle()
            override fun onPause() = toggle()
        }, main)
        session.setPlaybackState(PlaybackState.Builder()
            .setActions(PlaybackState.ACTION_PLAY or PlaybackState.ACTION_PAUSE or PlaybackState.ACTION_PLAY_PAUSE)
            .setState(PlaybackState.STATE_PAUSED, 0, 1f)
            .build())
        session.isActive = true
    }

    fun release() {
        if (recording) cancel()
        player?.release()
        session.release()
    }

    /** Нажатие кнопки наушника или «Говорить» на экране часов. */
    fun toggle() {
        val now = SystemClock.elapsedRealtime()
        if (now - lastToggle < 600) return            // одно нажатие наушники иногда присылают дважды
        lastToggle = now
        if (recording) stop() else start()
    }

    @SuppressLint("MissingPermission")
    private fun start() {
        if (ctx.checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            beep(ToneGenerator.TONE_PROP_NACK)
            Store.radioMsg = "Нет доступа к микрофону: откройте приложение на часах"
            onChanged()
            return
        }
        if (Store.waiter.isEmpty()) {
            beep(ToneGenerator.TONE_PROP_NACK)
            return
        }
        beep(ToneGenerator.TONE_PROP_BEEP)
        useHeadsetMic(true)
        val min = AudioRecord.getMinBufferSize(RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
        val rec = try {
            AudioRecord(MediaRecorder.AudioSource.VOICE_COMMUNICATION, RATE, AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT, maxOf(min, RATE))
        } catch (e: Exception) {
            null
        }
        if (rec == null || rec.state != AudioRecord.STATE_INITIALIZED) {
            rec?.release()
            useHeadsetMic(false)
            beep(ToneGenerator.TONE_PROP_NACK)
            Store.radioMsg = "Микрофон не включился"
            onChanged()
            return
        }
        pcm = ByteArrayOutputStream()
        record = rec
        recording = true
        Store.recording = true
        Store.radioMsg = "Говорите… нажмите ещё раз, чтобы отправить"
        rec.startRecording()
        val out = pcm
        reader = Thread {
            val buf = ByteArray(RATE / 5)            // 0,1 с
            while (recording && out.size() < MAX_S * RATE * 2) {
                val n = rec.read(buf, 0, buf.size)
                if (n > 0) synchronized(out) { out.write(buf, 0, n) }
            }
        }.apply { start() }
        main.postDelayed(autoStop, MAX_S * 1000L)
        onChanged()
    }

    private fun finishRecording(): ByteArray {
        main.removeCallbacks(autoStop)
        recording = false
        Store.recording = false
        reader?.join(500)
        reader = null
        record?.let { r -> try { r.stop() } catch (e: Exception) {}; r.release() }
        record = null
        useHeadsetMic(false)
        return synchronized(pcm) { pcm.toByteArray() }
    }

    private fun stop() {
        val data = finishRecording()
        when {
            data.size < RATE * 2 * 3 / 10 -> {           // меньше 0,3 с — случайное нажатие
                beep(ToneGenerator.TONE_PROP_NACK)
                Store.radioMsg = "Слишком коротко, не отправлено"
            }
            silent(data) -> {
                beep(ToneGenerator.TONE_PROP_NACK)
                Store.radioMsg = "Тишина: часы не дали микрофон. Откройте приложение на часах и повторите"
            }
            send(data) -> {
                Store.radioMsg = "Отправляю…"            // кому ушло, скажет сервер (staff_sent)
            }
            else -> {
                beep(ToneGenerator.TONE_PROP_NACK)
                Store.radioMsg = "Нет связи с сервером, не отправлено"
            }
        }
        onChanged()
    }

    private fun cancel() {
        finishRecording()
        Store.radioMsg = ""
        onChanged()
    }

    private fun send(data: ByteArray): Boolean {
        if (!sendJson("""{"type":"voice_start","rate":$RATE}""")) return false
        var i = 0
        while (i < data.size) {
            val n = minOf(CHUNK, data.size - i)
            if (!sendBytes(data.copyOfRange(i, i + n))) return false
            i += n
        }
        return sendJson("""{"type":"voice_end"}""")
    }

    /** Микрофон не выдан (служба запущена без приложения) — Android присылает одни нули. */
    private fun silent(data: ByteArray): Boolean {
        var peak = 0
        var i = 0
        while (i + 1 < data.size) {
            peak = maxOf(peak, abs((data[i].toInt() and 0xff) or (data[i + 1].toInt() shl 8)))
            i += 2
        }
        return peak < 40
    }

    /** Голос с микрофона Bluetooth-наушника, если он его отдаёт (иначе — микрофон часов). */
    private fun useHeadsetMic(on: Boolean) {
        try {
            if (Build.VERSION.SDK_INT >= 31) {
                if (on) {
                    am.availableCommunicationDevices.firstOrNull { it.type == AudioDeviceInfo.TYPE_BLUETOOTH_SCO }
                        ?.let { am.mode = AudioManager.MODE_IN_COMMUNICATION; am.setCommunicationDevice(it) }
                } else {
                    am.clearCommunicationDevice()
                    am.mode = AudioManager.MODE_NORMAL
                }
            } else {
                useHeadsetMicOld(on)
            }
        } catch (e: Exception) {
            // нет Bluetooth-микрофона — пишем с часов
        }
    }

    @Suppress("DEPRECATION")
    private fun useHeadsetMicOld(on: Boolean) {          // Wear OS 3 (Android 11)
        if (on && am.isBluetoothScoAvailableOffCall) {
            am.mode = AudioManager.MODE_IN_COMMUNICATION
            am.startBluetoothSco()
            am.isBluetoothScoOn = true
        } else if (!on) {
            am.isBluetoothScoOn = false
            am.stopBluetoothSco()
            am.mode = AudioManager.MODE_NORMAL
        }
    }

    /** Пришедшее голосовое (PCM 16 бит моно) — в наушник. */
    fun play(rate: Int, data: ByteArray) {
        if (recording || data.isEmpty()) return
        player?.release()
        val t = AudioTrack.Builder()
            .setAudioAttributes(AudioAttributes.Builder()
                .setUsage(AudioAttributes.USAGE_MEDIA)
                .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build())
            .setAudioFormat(AudioFormat.Builder()
                .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                .setSampleRate(rate)
                .setChannelMask(AudioFormat.CHANNEL_OUT_MONO).build())
            .setTransferMode(AudioTrack.MODE_STATIC)
            .setBufferSizeInBytes(data.size)
            .build()
        t.write(data, 0, data.size)
        t.play()
        player = t
    }

    /** Короткий сигнал в наушник: «пишу», «ушло», «ошибка», «выберите на часах». */
    fun beep(tone: Int) {
        try {
            val g = ToneGenerator(AudioManager.STREAM_MUSIC, 90)
            g.startTone(tone, 200)
            main.postDelayed({ g.release() }, 600)
        } catch (e: Exception) {
        }
    }

    companion object {
        const val RATE = 16000
        private const val MAX_S = 60
        private const val CHUNK = 32000              // 1 с звука в одном сообщении
        private val BUTTONS = setOf(KeyEvent.KEYCODE_HEADSETHOOK, KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE,
            KeyEvent.KEYCODE_MEDIA_PLAY, KeyEvent.KEYCODE_MEDIA_PAUSE)

        @Suppress("DEPRECATION")
        private fun keyEvent(i: Intent): KeyEvent? =
            if (Build.VERSION.SDK_INT >= 33) i.getParcelableExtra(Intent.EXTRA_KEY_EVENT, KeyEvent::class.java)
            else i.getParcelableExtra(Intent.EXTRA_KEY_EVENT)
    }
}

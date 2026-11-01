package ru.waiter.watch

import android.Manifest
import android.annotation.SuppressLint
import android.content.Context
import android.content.pm.PackageManager
import android.media.AudioAttributes
import android.media.AudioDeviceInfo
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
import android.media.AudioTrack
import android.media.MediaRecorder
import android.media.ToneGenerator
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.VibrationEffect
import android.os.Vibrator
import android.os.VibratorManager
import java.io.ByteArrayOutputStream
import kotlin.math.abs

/**
 * Рация на часах: держишь кнопку (на экране или на корпусе часов) — пишется голос, отпустил — уходит на сервер.
 * Голос пишется с микрофона наушника (Bluetooth, если наушник его отдаёт) или часов, копится на часах и уходит
 * целиком: тишину (микрофон не выдан) видно сразу, а обрыв связи не отправит пол-фразы. Во время звонка не пишем.
 * Пришедшее голосовое играет в наушник по кнопке «Прослушать».
 */
class Radio(
    private val ctx: Context,
    private val sendJson: (String) -> Boolean,
    private val sendBytes: (ByteArray) -> Boolean,
    private val onChanged: () -> Unit,
) {
    private val main = Handler(Looper.getMainLooper())
    private val am = ctx.getSystemService(AudioManager::class.java)
    private var record: AudioRecord? = null
    private var reader: Thread? = null
    private var pcm = ByteArrayOutputStream()
    private var player: AudioTrack? = null
    private val autoStop = Runnable { if (recording) stop() }

    var recording = false
        private set

    fun release() {
        if (recording) cancel()
        player?.release()
    }

    /** Кнопку нажали: начинаем запись. */
    @SuppressLint("MissingPermission")
    fun start() {
        if (recording) return
        if (ctx.checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            return fail("Нет доступа к микрофону: откройте приложение и разрешите микрофон")
        }
        if (Store.waiter.isEmpty()) return fail("Сначала войдите по PIN")
        if (am.mode == AudioManager.MODE_IN_CALL || am.mode == AudioManager.MODE_RINGTONE ||
            am.mode == AudioManager.MODE_IN_COMMUNICATION) {
            return fail("Идёт звонок — рация не пишет")
        }
        beep(ToneGenerator.TONE_PROP_BEEP)
        vibrate(60)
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
            return fail("Микрофон не включился")
        }
        pcm = ByteArrayOutputStream()
        record = rec
        recording = true
        Store.recording = true
        Store.radioMsg = "Говорите… отпустите кнопку — отправится"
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

    /** Кнопку отпустили: отправляем (или говорим, почему нет). */
    fun stop() {
        if (!recording) return
        val data = finishRecording()
        when {
            data.size < RATE * 2 * 3 / 10 -> fail("Слишком коротко, не отправлено")    // меньше 0,3 с
            silent(data) -> fail("Тишина: часы не дали микрофон. Откройте приложение и повторите")
            send(data) -> { Store.radioMsg = "Отправляю…"; onChanged() }              // кому — скажет сервер
            else -> fail("Нет связи с сервером, не отправлено")
        }
    }

    private fun fail(msg: String) {
        beep(ToneGenerator.TONE_PROP_NACK)
        Store.radioMsg = msg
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

    /** Короткий сигнал в наушник: «пишу», «ушло», «ошибка», «пришло / выберите на часах». */
    fun beep(tone: Int) {
        try {
            val g = ToneGenerator(AudioManager.STREAM_MUSIC, 90)
            g.startTone(tone, 200)
            main.postDelayed({ g.release() }, 600)
        } catch (e: Exception) {
        }
    }

    private fun vibrate(ms: Long) {
        val v: Vibrator = if (Build.VERSION.SDK_INT >= 31)
            ctx.getSystemService(VibratorManager::class.java).defaultVibrator
        else @Suppress("DEPRECATION") ctx.getSystemService(Vibrator::class.java)
        v.vibrate(VibrationEffect.createOneShot(ms, VibrationEffect.DEFAULT_AMPLITUDE))
    }

    companion object {
        const val RATE = 16000
        private const val MAX_S = 30                 // дольше — почти наверняка забыли отпустить
        private const val CHUNK = 32000              // 1 с звука в одном сообщении
    }
}

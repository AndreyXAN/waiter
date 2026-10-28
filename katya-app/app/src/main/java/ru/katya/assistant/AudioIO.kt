package ru.katya.assistant

import android.annotation.SuppressLint
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.AudioTrack
import android.media.MediaRecorder
import android.media.audiofx.AcousticEchoCanceler
import android.media.audiofx.NoiseSuppressor
import android.os.Handler
import android.os.Looper
import java.util.concurrent.LinkedBlockingQueue
import kotlin.math.sqrt

/** Микрофон: PCM 16 бит, моно, 16 кГц, кусками по 100 мс — как ждёт сервер Кати. */
class MicRecorder(private val onFrame: (ByteArray, Float) -> Unit) {
    @Volatile private var running = false
    private var thread: Thread? = null

    val isRunning get() = running

    @SuppressLint("MissingPermission") // разрешение проверяет MainActivity до вызова
    fun start(): Boolean {
        if (running) return true
        val rate = 16000
        val minBuf = AudioRecord.getMinBufferSize(rate, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
        if (minBuf <= 0) return false
        val rec = try {
            AudioRecord(MediaRecorder.AudioSource.VOICE_RECOGNITION, rate, AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT, maxOf(minBuf, 6400) * 2)
        } catch (e: Exception) { return false }
        if (rec.state != AudioRecord.STATE_INITIALIZED) { rec.release(); return false }
        val aec = if (AcousticEchoCanceler.isAvailable()) AcousticEchoCanceler.create(rec.audioSessionId)?.apply { setEnabled(true) } else null
        val ns = if (NoiseSuppressor.isAvailable()) NoiseSuppressor.create(rec.audioSessionId)?.apply { setEnabled(true) } else null
        running = true
        thread = Thread({
            val buf = ByteArray(3200)
            try {
                rec.startRecording()
                while (running) {
                    var off = 0
                    while (off < buf.size && running) {
                        val n = rec.read(buf, off, buf.size - off)
                        if (n <= 0) break
                        off += n
                    }
                    if (off > 0 && running) onFrame(buf.copyOf(off), rms(buf, off))
                }
            } catch (_: Exception) {
            } finally {
                try { rec.stop() } catch (_: Exception) { }
                aec?.release(); ns?.release()
                rec.release()
            }
        }, "katya-mic").also { it.start() }
        return true
    }

    fun stop() {
        running = false
        thread = null
    }

    companion object {
        fun rms(b: ByteArray, len: Int): Float {
            var sum = 0.0
            var n = 0
            var i = 0
            while (i + 1 < len) {
                val s = ((b[i + 1].toInt() shl 8) or (b[i].toInt() and 0xff)).toShort().toInt()
                sum += s.toDouble() * s
                n++
                i += 2
            }
            if (n == 0) return 0f
            return (sqrt(sum / n) / 32768.0).toFloat()
        }
    }
}

/**
 * Воспроизведение голоса Кати (PCM от сервера). Заранее считает громкость каждых 20 мс,
 * поэтому губы двигаются точно в такт звуку: level() смотрит, какой кусок звучит прямо сейчас.
 */
class VoicePlayer(private val onStart: () -> Unit, private val onIdle: () -> Unit) {
    private val main = Handler(Looper.getMainLooper())
    private val queue = LinkedBlockingQueue<Pair<ByteArray, Int>>()
    @Volatile private var track: AudioTrack? = null
    @Volatile private var envelope = FloatArray(0)
    @Volatile private var envStep = 320  // кадров на одно значение громкости
    @Volatile private var generation = 0
    @Volatile var busy = false
        private set
    private val waiters = mutableListOf<() -> Unit>()

    init {
        Thread({ loop() }, "katya-voice").apply { isDaemon = true; start() }
    }

    fun play(pcm: ByteArray, rate: Int) {
        if (pcm.isEmpty()) return
        busy = true
        queue.put(pcm to rate)
    }

    /** Выполнить, когда Катя договорит (или сразу, если она молчит). */
    fun whenIdle(action: () -> Unit) {
        if (!busy && queue.isEmpty()) action() else synchronized(waiters) { waiters += action }
    }

    fun stop() {
        generation++
        queue.clear()
        try { track?.pause(); track?.flush() } catch (_: Exception) { }
        synchronized(waiters) { waiters.clear() }
    }

    /** Громкость того, что звучит прямо сейчас: 0..1 */
    fun level(): Float {
        val t = track ?: return 0f
        val env = envelope
        if (env.isEmpty()) return 0f
        val pos = try { t.playbackHeadPosition } catch (_: Exception) { return 0f }
        val i = pos / envStep
        return if (i in env.indices) env[i] else 0f
    }

    private fun loop() {
        while (true) {
            val (pcm, rate) = queue.take()
            val gen = generation
            main.post { onStart() }
            val samples = pcm.size / 2
            val step = rate / 50
            val env = FloatArray(samples / step + 1)
            for (k in env.indices) {
                val from = k * step * 2
                val len = minOf(step * 2, pcm.size - from)
                env[k] = if (len > 0) (MicRecorder.rms(pcm.copyOfRange(from, from + len), len) * 6f).coerceIn(0f, 1f) else 0f
            }
            val t = try {
                AudioTrack.Builder()
                    .setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA)
                        .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build())
                    .setAudioFormat(AudioFormat.Builder().setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                        .setSampleRate(rate).setChannelMask(AudioFormat.CHANNEL_OUT_MONO).build())
                    .setTransferMode(AudioTrack.MODE_STREAM)
                    .setBufferSizeInBytes(maxOf(AudioTrack.getMinBufferSize(rate, AudioFormat.CHANNEL_OUT_MONO, AudioFormat.ENCODING_PCM_16BIT), rate / 5))
                    .build()
            } catch (e: Exception) { null }
            if (t != null) {
                envStep = step
                envelope = env
                track = t
                try {
                    t.play()
                    var off = 0
                    while (off < pcm.size && gen == generation) {
                        val n = t.write(pcm, off, minOf(4096, pcm.size - off))
                        if (n <= 0) break
                        off += n
                    }
                    // ждём, пока всё доиграет
                    while (gen == generation && t.playbackHeadPosition < samples - 1) {
                        Thread.sleep(20)
                        if (t.playState != AudioTrack.PLAYSTATE_PLAYING) break
                    }
                } catch (_: Exception) {
                } finally {
                    track = null
                    envelope = FloatArray(0)
                    try { t.stop() } catch (_: Exception) { }
                    t.release()
                }
            }
            if (queue.isEmpty()) {
                busy = false
                main.post {
                    onIdle()
                    if (!busy && queue.isEmpty()) {
                        val list = synchronized(waiters) { waiters.toList().also { waiters.clear() } }
                        list.forEach { it() }
                    }
                }
            }
        }
    }
}

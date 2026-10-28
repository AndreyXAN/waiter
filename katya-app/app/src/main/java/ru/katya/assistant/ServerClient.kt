package ru.katya.assistant

import android.os.Handler
import android.os.Looper
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import okio.ByteString.Companion.toByteString
import org.json.JSONObject
import java.net.URLEncoder
import java.util.concurrent.TimeUnit

interface ServerEvents {
    fun onServerState(connected: Boolean, message: String)
    fun onServerJson(m: JSONObject)
    fun onServerAudio(chunk: ByteArray)
    fun onAuthFailed()
}

/**
 * Связь с сервером Кати (тот же протокол, что у платы ESP32 и страницы phone_test.html).
 * Ключ Яндекса живёт только на сервере: приложение знает лишь адрес сервера и ключ стола из кабинета.
 */
class ServerClient(private val events: ServerEvents) {
    private val main = Handler(Looper.getMainLooper())
    private val http = OkHttpClient.Builder()
        .pingInterval(20, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .build()
    private var ws: WebSocket? = null
    private var url = ""
    private var wanted = false
    private var helloJson: JSONObject? = null
    @Volatile private var gen = 0
    @Volatile var connected = false
        private set

    /** «https://сервер» или «сервер» → wss://сервер/?token=… */
    fun connect(server: String, token: String, hello: JSONObject) {
        val host = server.trim().removeSuffix("/")
        if (host.isBlank()) return
        val base = when {
            host.startsWith("https://") -> "wss://" + host.removePrefix("https://")
            host.startsWith("http://") -> "ws://" + host.removePrefix("http://")
            host.startsWith("ws://") || host.startsWith("wss://") -> host
            else -> "wss://$host"
        }
        val newUrl = "$base/" + if (token.isNotBlank()) "?token=" + URLEncoder.encode(token.trim(), "UTF-8") else ""
        helloJson = hello
        if (newUrl == url && ws != null) { send(hello); return }
        disconnect()
        url = newUrl
        wanted = true
        open()
    }

    private fun open() {
        if (!wanted) return
        val req = try { Request.Builder().url(url).build() } catch (e: Exception) {
            main.post { events.onServerState(false, "Неверный адрес сервера") }
            wanted = false
            return
        }
        main.post { events.onServerState(false, "Подключаюсь…") }
        val my = ++gen
        ws = http.newWebSocket(req, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                if (my != gen) return
                ws = webSocket
                connected = true
                helloJson?.let { webSocket.send(it.toString()) }
                main.post { events.onServerState(true, "На связи") }
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                if (my != gen) return
                val m = try { JSONObject(text) } catch (e: Exception) { return }
                main.post { events.onServerJson(m) }
            }

            override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
                if (my != gen) return
                val data = bytes.toByteArray()
                main.post { events.onServerAudio(data) }
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(1000, null)
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                if (my != gen) return
                lost(code)
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                if (my != gen) return
                lost(response?.code ?: 0)
            }
        })
    }

    private fun lost(code: Int) {
        connected = false
        ws = null
        if (code == 4001) {
            wanted = false
            main.post { events.onAuthFailed() }
            return
        }
        main.post { events.onServerState(false, "Нет связи с сервером, переподключаюсь…") }
        if (wanted) main.postDelayed({ if (wanted && ws == null) open() }, 3000)
    }

    fun send(obj: JSONObject): Boolean = ws?.send(obj.toString()) ?: false

    fun sendAudio(pcm: ByteArray): Boolean = ws?.send(pcm.toByteString()) ?: false

    fun disconnect() {
        gen++
        wanted = false
        connected = false
        ws?.close(1000, "bye")
        ws = null
        url = ""
    }
}

package ru.katya.assistant

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

data class AppSettings(
    val table: String = "1",
    val voiceEnabled: Boolean = true,
    val autoListen: Boolean = true,
    val speechRate: Float = 1.0f,
    val serverUrl: String = DEFAULT_SERVER,
    val deviceKey: String = "",
    val webhookUrl: String = "",
    val staffPin: String = "0000",
) {
    /** Есть сервер и ключ стола — Катя работает через сервер (Яндекс, настоящее меню, заявки официанту). */
    val serverMode get() = serverUrl.isNotBlank() && deviceKey.isNotBlank()

    companion object {
        const val DEFAULT_SERVER = "https://81-26-176-15.sslip.io"
    }
}

class SettingsStore(context: Context) {
    private val p = context.getSharedPreferences("katya", Context.MODE_PRIVATE)

    fun load() = AppSettings(
        table = p.getString("table", "1") ?: "1",
        voiceEnabled = p.getBoolean("voice", true),
        autoListen = p.getBoolean("autoListen", true),
        speechRate = p.getFloat("rate", 1.0f),
        serverUrl = p.getString("server", AppSettings.DEFAULT_SERVER) ?: AppSettings.DEFAULT_SERVER,
        deviceKey = p.getString("deviceKey", "") ?: "",
        webhookUrl = p.getString("webhook", "") ?: "",
        staffPin = p.getString("pin", "0000") ?: "0000",
    )

    fun voiceName(): String? = p.getString("voiceName", null)
    fun saveVoiceName(name: String?) { p.edit().putString("voiceName", name).apply() }

    fun save(s: AppSettings) {
        p.edit()
            .putString("table", s.table)
            .putBoolean("voice", s.voiceEnabled)
            .putBoolean("autoListen", s.autoListen)
            .putFloat("rate", s.speechRate)
            .putString("server", s.serverUrl.trim())
            .putString("deviceKey", s.deviceKey.trim())
            .putString("webhook", s.webhookUrl.trim())
            .putString("pin", s.staffPin.ifBlank { "0000" })
            .apply()
    }
}

/** Заявка для официанта. */
data class WaiterRequest(
    val type: String,          // order | waiter | bill | feedback
    val title: String,
    val items: List<CartItem> = emptyList(),
    val comment: String = "",
    val time: Long = System.currentTimeMillis(),
    var delivered: Boolean? = null,
) {
    fun timeText(): String = SimpleDateFormat("HH:mm", Locale("ru")).format(Date(time))
}

/**
 * Отправка заявок официанту. Пока приложения официанта нет — POST JSON на любой адрес
 * (свой сервер, n8n, Telegram-бот через прокси и т.д.). Пустой адрес = демо-режим.
 */
object Notifier {
    fun send(url: String, table: String, r: WaiterRequest): Boolean {
        if (url.isBlank()) return false
        return try {
            val items = JSONArray()
            r.items.forEach { c ->
                items.put(JSONObject().put("id", c.dish.id).put("name", c.dish.name).put("qty", c.qty).put("price", c.dish.price))
            }
            val body = JSONObject()
                .put("table", table)
                .put("type", r.type)
                .put("title", r.title)
                .put("comment", r.comment)
                .put("items", items)
                .put("total", r.items.sumOf { it.dish.price * it.qty })
                .put("time", r.time)
            val conn = (URL(url).openConnection() as HttpURLConnection).apply {
                requestMethod = "POST"
                connectTimeout = 6000
                readTimeout = 8000
                doOutput = true
                setRequestProperty("Content-Type", "application/json; charset=utf-8")
            }
            conn.outputStream.use { it.write(body.toString().toByteArray(Charsets.UTF_8)) }
            val ok = conn.responseCode in 200..299
            conn.disconnect()
            ok
        } catch (e: Exception) {
            android.util.Log.w("Katya", "webhook error", e)
            false
        }
    }
}

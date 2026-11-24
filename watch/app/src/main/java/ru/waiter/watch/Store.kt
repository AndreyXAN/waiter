package ru.waiter.watch

import android.content.Context
import android.os.Handler
import android.os.Looper
import org.json.JSONObject

/** Заявка от Кати: как её присылает сервер (сообщение "request"). */
data class Req(
    val id: Int,
    val table: String,
    val kind: String,
    val text: String,
    val guest: String,
    val time: String,
    var takenBy: String = "",
    var reminders: Int = 0,
) {
    /** Сервер после перезапуска снова считает заявки с 1, поэтому «ту же самую» узнаём по номеру и времени. */
    val uid get() = "$id|$time"

    val title get() = "Стол $table · " + (KIND[kind] ?: kind)
    val body get() = text.replace(Regex("^заказ:\\s*"), "")
    val alert get() = body.contains("ВНИМАНИЕ")

    companion object {
        val KIND = mapOf(
            "call_waiter" to "Вызов", "bill" to "Счёт", "order" to "Заказ",
            "cancel" to "Отмена заказа", "service" to "Просьба", "review" to "Отзыв",
        )

        fun from(o: JSONObject) = Req(
            id = o.optInt("id"),
            table = o.optString("table", "?"),
            kind = o.optString("kind"),
            text = o.optString("text"),
            guest = o.optString("guest"),
            time = o.optString("time"),
            takenBy = o.optString("taken_by"),
        )
    }
}

/** Общее состояние приложения. Меняется и читается только в главном потоке. */
object Store {
    val requests = mutableListOf<Req>()
    var online = false
        private set
    var status = "Нет связи"
        private set
    var waiter = ""          // кто вошёл на часах по PIN ("" — никто, часы ждут PIN)
    var loginMsg = ""        // ответ на последний PIN: «неверный PIN …», «подождите …»
    var loginBusy = false    // PIN отправлен, ждём ответа сервера
    var qrUrl = ""           // ссылка для QR входа (официант сканирует её своим телефоном), "" — ещё не пришла
    var qrAt = 0L            // когда пришла: код живёт 3 минуты, часы просят новый раньше

    private val main = Handler(Looper.getMainLooper())
    private val listeners = mutableSetOf<() -> Unit>()

    fun listen(l: () -> Unit) { listeners.add(l) }
    fun unlisten(l: () -> Unit) { listeners.remove(l) }
    fun changed() = main.post { listeners.toList().forEach { it() } }

    var badKey = false       // пароль сервера не задан или не подошёл: только тогда видна кнопка «Пароль сервера»

    fun setStatus(online: Boolean, status: String) {
        this.online = online
        this.status = status
        changed()
    }

    fun find(id: Int) = requests.firstOrNull { it.id == id }
}

/** Настройки часов: адрес сервера и пароль сервера (один раз при установке), PIN вошедшего официанта. */
class Prefs(ctx: Context) {
    private val p = ctx.getSharedPreferences("cfg", Context.MODE_PRIVATE)

    var server: String
        get() = p.getString("server", DEFAULT_SERVER) ?: DEFAULT_SERVER
        set(v) = p.edit().putString("server", v.trim().trimEnd('/')).apply()
    var key: String
        get() = p.getString("key", "") ?: ""
        set(v) = p.edit().putString("key", v.trim()).apply()
    var name: String
        get() = p.getString("name", "") ?: ""
        set(v) = p.edit().putString("name", v.trim()).apply()
    // ПИН (или "t:" + билет входа по QR) хранится, только пока официант не сдал часы: чтобы после обрыва связи войти снова самим
    var pin: String
        get() = p.getString("pin", "") ?: ""
        set(v) = p.edit().putString("pin", v).apply()
    val watchId: String
        get() = p.getString("watch_id", null) ?: java.util.UUID.randomUUID().toString().take(6)
            .also { p.edit().putString("watch_id", it).apply() }
    // скачанное обновление (versionCode); 0 — нет. Сам файл — filesDir/update.apk (Updater)
    var updateVersion: Long
        get() = p.getLong("update_version", 0L)
        set(v) = p.edit().putLong("update_version", v).apply()
    var askedBattery: Boolean
        get() = p.getBoolean("asked_battery", false)
        set(v) = p.edit().putBoolean("asked_battery", v).apply()

    companion object {
        const val DEFAULT_SERVER = "https://81-26-176-15.sslip.io"
    }
}

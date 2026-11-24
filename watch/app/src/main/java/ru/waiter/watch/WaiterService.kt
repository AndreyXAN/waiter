package ru.waiter.watch

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.ConnectivityManager
import android.net.Network
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.PowerManager
import android.os.VibrationEffect
import android.os.Vibrator
import android.os.VibratorManager
import android.widget.Toast
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONObject
import java.net.URLEncoder
import java.util.concurrent.TimeUnit

/**
 * Держит постоянную связь с сервером Кати так же, как страница официанта /waiter:
 * WebSocket с паролем официанта, сообщения waiter_init / request / request_taken / request_done.
 * Работает «на переднем плане» (значок в уведомлениях), иначе часы ради батареи рвут связь.
 */
class WaiterService : Service() {

    private val main = Handler(Looper.getMainLooper())
    private val client = OkHttpClient.Builder()
        .pingInterval(20, TimeUnit.SECONDS)      // молча оборванная связь замечается за ~20 с
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .build()
    private var ws: WebSocket? = null
    private var gen = 0                           // ответы старых соединений не учитываем
    private var backoff = 2000L
    private var authFailed = false
    private val seen = mutableSetOf<String>()     // о каких заявках уже вибрировали
    private var netCb: ConnectivityManager.NetworkCallback? = null
    private val onStoreChanged: () -> Unit = { updateStatusNotification() }

    private val reconnect = Runnable { connect() }
    private val remind = object : Runnable {
        override fun run() {
            // никто не взял заявку («Иду» / «Через пару минут») за минуту: напоминаем короткой вибрацией, не больше трёх раз
            val pending = if (Store.waiter.isEmpty()) emptyList()
                          else Store.requests.filter { it.takenBy.isEmpty() && it.reminders < REMINDERS }
            if (pending.isNotEmpty()) {
                pending.forEach { it.reminders++ }
                vibrate(longArrayOf(0, 250, 150, 250))
            }
            main.postDelayed(this, REMIND_MS)
        }
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        createChannels()
        goForeground()
        Store.listen(onStoreChanged)
        val cm = getSystemService(ConnectivityManager::class.java)
        netCb = object : ConnectivityManager.NetworkCallback() {
            override fun onAvailable(network: Network) {
                // появилась сеть (Wi‑Fi, телефон, LTE): подключаемся сразу, не ждём паузы
                main.post { if (!Store.online && !authFailed) reconnectNow() }
            }
        }.also { cm.registerDefaultNetworkCallback(it) }
        main.postDelayed(remind, REMIND_MS)
        connect()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val id = intent?.getIntExtra(EXTRA_ID, -1) ?: -1
        when (intent?.action) {
            ACTION_TAKE -> take(id, "")
            ACTION_GO -> take(id, "now")
            ACTION_SOON -> take(id, "soon")
            ACTION_DONE -> done(id)
            ACTION_RECONNECT -> { authFailed = false; Store.badKey = false; reconnectNow() }
            ACTION_LOGIN -> login(intent.getStringExtra(EXTRA_PIN) ?: "")
            ACTION_LOGOUT -> logout()
            ACTION_QR -> askQr()
        }
        return START_STICKY
    }

    /** Служба на переднем плане: иначе часы ради батареи рвут связь. */
    private fun goForeground() {
        val n = statusNotification()
        if (Build.VERSION.SDK_INT >= 34)
            ServiceCompat.startForeground(this, NOTIF_STATUS, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE)
        else startForeground(NOTIF_STATUS, n)
    }

    override fun onDestroy() {
        main.removeCallbacksAndMessages(null)
        Store.unlisten(onStoreChanged)
        netCb?.let { getSystemService(ConnectivityManager::class.java).unregisterNetworkCallback(it) }
        gen++
        ws?.cancel()
        Store.setStatus(false, "Выключено")
        super.onDestroy()
    }

    // ---------- связь ----------

    private fun connect() {
        main.removeCallbacks(reconnect)
        val cfg = Prefs(this)
        if (cfg.key.isEmpty()) {
            Store.badKey = true
            Store.setStatus(false, "Нужен пароль сервера")
            return
        }
        val my = ++gen
        val base = cfg.server.replaceFirst(Regex("^http"), "ws")
        val url = "$base/?token=" + URLEncoder.encode(cfg.key, "UTF-8")
        Store.setStatus(false, "Подключаюсь…")
        ws = client.newWebSocket(Request.Builder().url(url).build(), object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) = post(my) {
                backoff = 2000L
                webSocket.send(JSONObject().put("type", "hello").put("role", "waiter")
                    .put("watch", Prefs(this@WaiterService).watchId).toString())
                Store.setStatus(true, "На связи")
            }

            override fun onMessage(webSocket: WebSocket, text: String) = post(my) { handle(text) }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(1000, null)
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) = post(my) { lost(code) }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) = post(my) { lost(0) }
        })
    }

    private fun post(my: Int, block: () -> Unit) {
        main.post { if (my == gen) block() }
    }

    private fun lost(code: Int) {
        ws = null
        if (code == 4001) {
            authFailed = true
            Store.badKey = true
            Store.setStatus(false, "Пароль не подошёл")
            return
        }
        if (authFailed) return
        Store.setStatus(false, "Нет связи, повтор через ${backoff / 1000} с")
        main.postDelayed(reconnect, backoff)
        backoff = (backoff * 2).coerceAtMost(30_000L)
    }

    private fun reconnectNow() {
        gen++
        ws?.cancel()
        ws = null
        backoff = 2000L
        connect()
    }

    private fun send(o: JSONObject): Boolean {
        val ok = Store.online && ws?.send(o.toString()) == true
        if (!ok) Toast.makeText(this, "Нет связи с сервером", Toast.LENGTH_SHORT).show()
        return ok
    }

    // ---------- сообщения сервера ----------

    private fun handle(text: String) {
        val m = try { JSONObject(text) } catch (e: Exception) { return }
        when (m.optString("type")) {
            "waiter_init" -> {
                val arr = m.optJSONArray("requests")
                val list = (0 until (arr?.length() ?: 0)).map { Req.from(arr!!.getJSONObject(it)) }
                val nm = getSystemService(NotificationManager::class.java)
                Store.requests.filter { old -> list.none { it.uid == old.uid } }
                    .forEach { nm.cancel(NOTIF_BASE + it.id) }
                Store.requests.clear()
                Store.requests.addAll(list)
                var fresh = false
                list.forEach { r ->
                    if (seen.add(r.uid)) fresh = true
                    if (Store.waiter.isNotEmpty()) showRequest(r, silent = true)
                }
                if (fresh && Store.waiter.isNotEmpty()) alert()
                Updater.check(this)             // заодно: нет ли новой версии приложения (раз в полчаса)
                // после обрыва связи сервер не помнит, кто в часах: входим снова тем же PIN
                val pin = Prefs(this).pin
                if (pin.isNotEmpty()) login(pin, quiet = true) else { Store.waiter = ""; askQr() }
                Store.changed()
            }
            "login_ok" -> {
                val first = Store.waiter.isEmpty()
                Store.waiter = m.optString("name")
                Store.loginBusy = false
                Store.loginMsg = ""
                Prefs(this).pin = pendingPin
                if (first) {
                    Store.requests.forEach { showRequest(it, silent = true) }
                    if (Store.requests.any { it.takenBy.isEmpty() }) alert()
                }
                Store.changed()
            }
            "login_fail" -> {
                Store.loginBusy = false
                Prefs(this).pin = ""
                Store.waiter = ""
                cancelRequestNotifications()
                val wait = m.optInt("wait")
                Store.loginMsg = when {
                    m.optBoolean("ticket") -> "Вход сброшен. Отсканируйте QR снова"
                    wait > 0 -> "Много ошибок. Подождите ${(wait + 59) / 60} мин"
                    else -> "Неверный ПИН. Осталось попыток: ${m.optInt("left")}"
                }
                askQr()
                Store.changed()
            }
            // QR для входа: ссылка на приложение официанта с одноразовым кодом
            "watch_qr" -> {
                Store.qrUrl = m.optString("url")
                Store.qrAt = System.currentTimeMillis()
                Store.changed()
            }
            // официант отсканировал QR своим телефоном: входим выданным билетом
            "watch_ticket" -> {
                val t = m.optString("ticket")
                if (t.isNotEmpty()) login("t:$t")
            }
            "request" -> {
                val r = Req.from(m)
                Store.requests.removeAll { it.id == r.id }
                Store.requests.add(r)
                // часы никто не носит (не вошли по PIN): не вибрируем, заявка видна после входа
                if (Store.waiter.isNotEmpty()) {
                    showRequest(r, silent = false)
                    if (seen.add(r.uid)) alert(r.alert)
                }
                Store.changed()
            }
            "request_taken" -> {
                val r = Store.find(m.optInt("id")) ?: return
                r.takenBy = m.optString("by")
                if (Store.waiter.isNotEmpty()) showRequest(r, silent = true)
                Store.changed()
            }
            "request_done" -> {
                val id = m.optInt("id")
                Store.requests.removeAll { it.id == id }
                getSystemService(NotificationManager::class.java).cancel(NOTIF_BASE + id)
                Store.changed()
            }
            "error" -> if (m.optString("where") == "auth") {
                authFailed = true
                Store.badKey = true
                val msg = m.optString("message")
                Store.setStatus(false, when {
                    msg.contains("попыток") -> "Много неверных паролей, подождите 15 минут"
                    msg.contains("неверный") -> "Пароль не подошёл"
                    else -> "Это не пароль официанта"
                })
                gen++
                ws?.cancel()
            }
        }
    }

    // ---------- вход по PIN и «Сдать часы» ----------

    private var pendingPin = ""

    private fun login(pin: String, quiet: Boolean = false) {
        val ticket = pin.startsWith("t:")
        if (!ticket && pin.length != PIN_LEN) return
        pendingPin = pin
        val msg = JSONObject().put("type", "watch_login")
        if (ticket) msg.put("ticket", pin.removePrefix("t:")) else msg.put("pin", pin)
        if (!Store.online || ws?.send(msg.toString()) != true) {
            if (!quiet) {
                Store.loginMsg = "Нет связи с сервером"
                Store.changed()
            }
            return
        }
        Store.loginBusy = !quiet
        Store.changed()
    }

    private fun logout() {
        Prefs(this).pin = ""
        Store.waiter = ""
        Store.loginMsg = ""
        cancelRequestNotifications()
        if (Store.online) ws?.send(JSONObject().put("type", "watch_logout").toString())
        askQr()
        Store.changed()
    }

    /** Новый QR для входа (часы без официанта). Старый код на сервере сразу перестаёт действовать. */
    private fun askQr() {
        if (Store.waiter.isNotEmpty() || !Store.online) return
        ws?.send(JSONObject().put("type", "watch_qr").put("server", Prefs(this).server).toString())
    }

    private fun cancelRequestNotifications() {
        val nm = getSystemService(NotificationManager::class.java)
        Store.requests.forEach { nm.cancel(NOTIF_BASE + it.id) }
    }

    // ---------- кнопки «Иду», «Через пару минут» и «Выполнено» ----------

    /** Официант взял заявку. eta: "now" — «Иду», "soon" — «Через пару минут»: светильник стола скажет это гостям. */
    private fun take(id: Int, eta: String) {
        val r = Store.find(id) ?: return
        val name = Store.waiter.ifEmpty { "официант" }
        val m = JSONObject().put("type", "request_take").put("id", id).put("name", name)
        if (eta.isNotEmpty()) m.put("eta", eta)
        if (send(m)) {
            r.takenBy = name
            showRequest(r, silent = true)
            Store.changed()
        }
    }

    private fun done(id: Int) {
        if (send(JSONObject().put("type", "request_done").put("id", id))) {
            Store.requests.removeAll { it.id == id }
            getSystemService(NotificationManager::class.java).cancel(NOTIF_BASE + id)
            Store.changed()
        }
    }

    // ---------- уведомления и вибрация ----------

    private fun createChannels() {
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(
            NotificationChannel(CH_REQ, "Заявки гостей", NotificationManager.IMPORTANCE_HIGH).apply {
                enableVibration(false)       // вибрируем сами: так одинаково и в приложении, и вне его
                setSound(null, null)
            })
        nm.createNotificationChannel(
            NotificationChannel(CH_STATUS, "Связь с сервером", NotificationManager.IMPORTANCE_LOW))
    }

    private fun openApp(): PendingIntent = PendingIntent.getActivity(
        this, 0, Intent(this, MainActivity::class.java),
        PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)

    private fun action(act: String, id: Int, code: Int): PendingIntent = PendingIntent.getService(
        this, id * 10 + code,
        Intent(this, WaiterService::class.java).setAction(act).putExtra(EXTRA_ID, id),
        PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)

    private fun showRequest(r: Req, silent: Boolean) {
        val text = buildString {
            append(r.body)
            if (r.guest.isNotEmpty()) append("\nГость: «${r.guest}»")
            if (r.takenBy.isNotEmpty()) append("\nПринял: ${r.takenBy}")
        }
        val b = NotificationCompat.Builder(this, CH_REQ)
            .setSmallIcon(R.drawable.ic_bell)
            .setContentTitle(r.title)
            .setContentText(r.body)
            .setStyle(NotificationCompat.BigTextStyle().bigText(text))
            .setCategory(NotificationCompat.CATEGORY_MESSAGE)
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setContentIntent(openApp())
            .setOnlyAlertOnce(silent)
            .setAutoCancel(false)
        if (r.takenBy.isEmpty()) {
            b.addAction(0, "Иду", action(ACTION_GO, r.id, 1))
            b.addAction(0, "Через пару минут", action(ACTION_SOON, r.id, 3))
        }
        b.addAction(0, "Выполнено", action(ACTION_DONE, r.id, 2))
        try {
            getSystemService(NotificationManager::class.java).notify(NOTIF_BASE + r.id, b.build())
        } catch (e: SecurityException) {
            // уведомления запрещены: заявка всё равно видна в приложении
        }
    }

    private fun alert(urgent: Boolean = false) {
        wakeScreen()
        vibrate(if (urgent) longArrayOf(0, 600, 200, 600, 200, 600, 200, 600)
                else longArrayOf(0, 500, 200, 500, 200, 500))
    }

    @Suppress("DEPRECATION")
    private fun wakeScreen() {
        // заявка пришла: включаем экран на 5 с, чтобы официант сразу увидел номер стола
        val pm = getSystemService(PowerManager::class.java)
        if (pm.isInteractive) return
        pm.newWakeLock(PowerManager.SCREEN_BRIGHT_WAKE_LOCK or PowerManager.ACQUIRE_CAUSES_WAKEUP,
            "waiter:alert").acquire(5_000L)
    }

    private fun vibrate(pattern: LongArray) {
        val v: Vibrator = if (Build.VERSION.SDK_INT >= 31)
            getSystemService(VibratorManager::class.java).defaultVibrator
        else @Suppress("DEPRECATION") getSystemService(Vibrator::class.java)
        v.vibrate(VibrationEffect.createWaveform(pattern, -1))
    }

    private fun statusNotification(): Notification {
        val n = Store.requests.size
        val who = if (Store.waiter.isEmpty()) "Ждут PIN" else Store.waiter
        val text = "$who · " + Store.status + if (n > 0) " · заявок: $n" else ""
        return NotificationCompat.Builder(this, CH_STATUS)
            .setSmallIcon(R.drawable.ic_bell)
            .setContentTitle("Катя: заявки")
            .setContentText(text)
            .setOngoing(true)
            .setSilent(true)
            .setContentIntent(openApp())
            .build()
    }

    private fun updateStatusNotification() {
        try {
            getSystemService(NotificationManager::class.java).notify(NOTIF_STATUS, statusNotification())
        } catch (e: SecurityException) {
        }
    }

    companion object {
        const val ACTION_TAKE = "ru.waiter.watch.TAKE"
        const val ACTION_DONE = "ru.waiter.watch.DONE"
        const val ACTION_RECONNECT = "ru.waiter.watch.RECONNECT"
        const val ACTION_LOGIN = "ru.waiter.watch.LOGIN"
        const val ACTION_LOGOUT = "ru.waiter.watch.LOGOUT"
        const val ACTION_QR = "ru.waiter.watch.QR"
        const val PIN_LEN = 4       // ПИН официанта ровно из 4 цифр, как в приложении на телефоне
        const val ACTION_GO = "ru.waiter.watch.GO"         // «Иду»
        const val ACTION_SOON = "ru.waiter.watch.SOON"     // «Через пару минут»
        const val EXTRA_ID = "id"
        const val EXTRA_PIN = "pin"
        private const val CH_REQ = "requests"
        private const val CH_STATUS = "status"
        private const val NOTIF_STATUS = 1
        private const val NOTIF_BASE = 1000
        private const val REMIND_MS = 60_000L
        private const val REMINDERS = 3

        fun start(ctx: Context, action: String? = null, id: Int = -1, pin: String? = null) {
            val i = Intent(ctx, WaiterService::class.java)
            if (action != null) i.setAction(action).putExtra(EXTRA_ID, id)
            if (pin != null) i.putExtra(EXTRA_PIN, pin)
            ContextCompat.startForegroundService(ctx, i)
        }
    }
}

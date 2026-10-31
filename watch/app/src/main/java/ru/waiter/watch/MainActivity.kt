package ru.waiter.watch

import android.Manifest
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.PowerManager
import android.provider.Settings
import android.widget.LinearLayout
import android.widget.ScrollView

/** Список открытых заявок: новые сверху, у каждой «Принял» и «Выполнено». */
class MainActivity : Activity() {

    private lateinit var list: LinearLayout
    private val render: () -> Unit = { draw() }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        list = Ui.column(this)
        setContentView(ScrollView(this).apply { addView(list); isVerticalScrollBarEnabled = false })
    }

    override fun onResume() {
        super.onResume()
        val cfg = Prefs(this)
        if (cfg.key.isEmpty()) {
            startActivity(Intent(this, SettingsActivity::class.java))
            return
        }
        if (Build.VERSION.SDK_INT >= 33 &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 1)
        } else {
            askBatteryOnce(cfg)
        }
        WaiterService.start(this)
        Store.listen(render)
        draw()
    }

    override fun onPause() {
        Store.unlisten(render)
        super.onPause()
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        askBatteryOnce(Prefs(this))
    }

    /** Один раз просим не «усыплять» приложение: иначе в режиме экономии часы обрывают связь с сервером. */
    private fun askBatteryOnce(cfg: Prefs) {
        val pm = getSystemService(PowerManager::class.java)
        if (cfg.askedBattery || pm.isIgnoringBatteryOptimizations(packageName)) return
        cfg.askedBattery = true
        try {
            startActivity(Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:$packageName")))
        } catch (e: Exception) {
        }
    }

    private fun draw() {
        list.removeAllViews()
        if (Store.waiter.isEmpty()) return drawPin()
        list.addView(Ui.text(this, Store.waiter, 15f, bold = true, center = true))
        list.addView(Ui.text(this, (if (Store.online) "● " else "○ ") + Store.status, 13f,
            if (Store.online) Ui.GREEN else Ui.RED, center = true))

        if (Store.requests.isEmpty()) {
            list.addView(Ui.text(this, "\nНовых заявок нет", 16f, Ui.MUTED, center = true))
        }
        for (r in Store.requests.asReversed()) {
            val c = Ui.card(this)
            c.addView(Ui.text(this, "Стол ${r.table}", 22f, bold = true))
            c.addView(Ui.text(this, (Req.KIND[r.kind] ?: r.kind) + " · " + r.time.take(5), 14f,
                if (r.kind == "call_waiter" || r.kind == "bill") Ui.ORANGE else Ui.MUTED))
            c.addView(Ui.text(this, r.body, 15f, if (r.alert) Ui.RED else android.graphics.Color.WHITE, bold = r.alert))
            if (r.guest.isNotEmpty()) c.addView(Ui.text(this, "Гость: «${r.guest}»", 12f, Ui.MUTED))
            if (r.takenBy.isNotEmpty()) {
                c.addView(Ui.text(this, "Принял: ${r.takenBy}", 13f, Ui.GREEN))
            } else {
                c.addView(Ui.button(this, "Принял", Ui.ORANGE) { WaiterService.start(this, WaiterService.ACTION_TAKE, r.id) })
            }
            c.addView(Ui.button(this, "Выполнено", Ui.GREEN) { WaiterService.start(this, WaiterService.ACTION_DONE, r.id) })
            list.addView(c)
        }

        // «Сдать часы»: второе нажатие подтверждает, чтобы не выйти случайно рукавом
        var armed = false
        list.addView(Ui.button(this, "Сдать часы", Ui.MUTED) {}.also { b ->
            b.setOnClickListener {
                if (!armed) {
                    armed = true
                    b.text = "Точно сдать? Нажмите ещё"
                    b.postDelayed({ armed = false; b.text = "Сдать часы" }, 3000)
                } else {
                    WaiterService.start(this, WaiterService.ACTION_LOGOUT)
                }
            }
        })
        list.addView(Ui.button(this, "Настройки", Ui.MUTED) {
            startActivity(Intent(this, SettingsActivity::class.java))
        })
    }

    // ---------- вход по PIN: 5 цифр, отправляется сам после пятой ----------

    private var typed = ""
    private var pinVisible = false

    private fun drawPin() {
        list.addView(Ui.text(this, "Введите PIN", 14f, bold = true, center = true))
        val dots = (0 until 5).joinToString(" ") {
            if (it >= typed.length) "○" else if (pinVisible) typed[it].toString() else "●"
        }
        list.addView(Ui.text(this, dots, 20f, center = true))
        val (msg, color) = when {
            !Store.online -> Store.status to Ui.RED
            Store.loginBusy -> "Проверяю…" to Ui.MUTED
            Store.loginMsg.isNotEmpty() -> Store.loginMsg to Ui.RED
            else -> "PIN выдаётся в кабинете ресторана" to Ui.MUTED
        }
        list.addView(Ui.text(this, msg, 11f, color, center = true))
        val keys = listOf("1", "2", "3", "4", "5", "6", "7", "8", "9", "⌫", "0", "")
        for (row in keys.chunked(3)) {
            val line = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
            for (k in row) line.addView(Ui.key(this, k) { press(k) })
            list.addView(line)
        }
        list.addView(Ui.button(this, if (pinVisible) "Скрыть PIN" else "Показать PIN", Ui.MUTED) {
            pinVisible = !pinVisible
            draw()
        })
        list.addView(Ui.button(this, "Настройки", Ui.MUTED) {
            startActivity(Intent(this, SettingsActivity::class.java))
        })
    }

    private fun press(k: String) {
        if (Store.loginBusy || k.isEmpty()) return
        typed = if (k == "⌫") typed.dropLast(1) else (typed + k).take(5)
        Store.loginMsg = ""
        if (typed.length == 5) {
            WaiterService.start(this, WaiterService.ACTION_LOGIN, pin = typed)
            typed = ""
        }
        draw()
    }
}

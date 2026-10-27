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

        list.addView(Ui.button(this, "Настройки", Ui.MUTED) {
            startActivity(Intent(this, SettingsActivity::class.java))
        })
    }
}

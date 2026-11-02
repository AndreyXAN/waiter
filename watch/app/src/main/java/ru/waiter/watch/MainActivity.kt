package ru.waiter.watch

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.drawable.GradientDrawable
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.PowerManager
import android.provider.Settings
import android.view.KeyEvent
import android.view.MotionEvent
import android.widget.Button
import android.widget.LinearLayout
import android.widget.ScrollView

/** Список открытых заявок: новые сверху, у каждой «Принял» и «Выполнено». */
class MainActivity : Activity() {

    private lateinit var list: LinearLayout
    private val render: () -> Unit = { if (!holding) draw() }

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
        // уведомления и микрофон (рация) — одним запросом
        val need = listOfNotNull(
            Manifest.permission.POST_NOTIFICATIONS.takeIf { Build.VERSION.SDK_INT >= 33 },
            Manifest.permission.RECORD_AUDIO,
        ).filter { checkSelfPermission(it) != PackageManager.PERMISSION_GRANTED }
        if (need.isNotEmpty()) requestPermissions(need.toTypedArray(), 1) else askBatteryOnce(cfg)
        // приложение на экране: служба поднимается с микрофоном, и кнопка наушника работает при погашенном экране
        WaiterService.start(this, WaiterService.ACTION_MIC)
        Store.listen(render)
        draw()
    }

    override fun onPause() {
        pttUp()                                  // ушли с экрана с зажатой кнопкой — отправляем, что успели
        Store.unlisten(render)
        super.onPause()
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        WaiterService.start(this, WaiterService.ACTION_MIC)      // микрофон только что разрешили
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

        drawRadio()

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

    // ---------- рация: держишь кнопку — говоришь, отпустил — отправилось ----------

    private var holding = false                 // кнопку рации держат: экран не перерисовываем (иначе касание сорвётся)
    private var holdBtn: Button? = null
    private var backHold = false                // «Назад» на корпусе зажали надолго — это рация, а не «назад»

    private fun pttDown() {
        if (holding) return
        holding = true
        WaiterService.start(this, WaiterService.ACTION_PTT_DOWN)
        holdBtn?.let { it.text = "Говорите… отпустите"; (it.background as? GradientDrawable)?.setColor(Ui.RED) }
    }

    private fun pttUp() {
        if (!holding) return
        holding = false
        WaiterService.start(this, WaiterService.ACTION_PTT_UP)
        draw()
    }

    @SuppressLint("ClickableViewAccessibility")
    private fun holdButton(): Button = Ui.button(this, "● Держите и говорите", Ui.GREEN) {}.apply {
        layoutParams.height = Ui.dp(this@MainActivity, 64)
        setOnTouchListener { v, ev ->
            when (ev.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    v.parent.requestDisallowInterceptTouchEvent(true)   // палец сдвинулся — не прокрутка, запись идёт
                    pttDown()
                }
                MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> pttUp()
            }
            true
        }
    }

    // Кнопки на корпусе: многофункциональные (STEM) — сразу рация; «Назад» — рация при долгом нажатии,
    // короткое нажатие остаётся «назад». Работают, пока приложение на экране.
    override fun onKeyDown(keyCode: Int, event: KeyEvent): Boolean {
        if (keyCode in STEMS && Store.waiter.isNotEmpty()) {
            if (event.repeatCount == 0) pttDown()
            return true
        }
        if (keyCode == KeyEvent.KEYCODE_BACK && Store.waiter.isNotEmpty()) {
            event.startTracking()
            return true
        }
        return super.onKeyDown(keyCode, event)
    }

    override fun onKeyLongPress(keyCode: Int, event: KeyEvent): Boolean {
        if (keyCode == KeyEvent.KEYCODE_BACK && Store.waiter.isNotEmpty()) {
            backHold = true
            pttDown()
            return true
        }
        return super.onKeyLongPress(keyCode, event)
    }

    override fun onKeyUp(keyCode: Int, event: KeyEvent): Boolean {
        if (keyCode in STEMS && holding) {
            pttUp()
            return true
        }
        if (keyCode == KeyEvent.KEYCODE_BACK && backHold) {
            backHold = false
            pttUp()
            return true
        }
        return super.onKeyUp(keyCode, event)
    }

    private fun drawRadio() {
        Store.choice?.let { c ->
            val card = Ui.card(this)
            card.addView(Ui.text(this, "Кому отправить?", 15f, Ui.ORANGE, bold = true))
            card.addView(Ui.text(this, c.text, 13f))
            for ((to, name) in c.candidates) {
                card.addView(Ui.button(this, name, Ui.ORANGE) {
                    WaiterService.start(this, WaiterService.ACTION_STAFF_ROUTE, c.id, to = to)
                })
            }
            card.addView(Ui.button(this, "Всем в смене", Ui.MUTED) {
                WaiterService.start(this, WaiterService.ACTION_STAFF_ROUTE, c.id, to = -1)
            })
            list.addView(card)
        }
        holdBtn = holdButton().also { list.addView(it) }
        if (Store.radioMsg.isNotEmpty()) list.addView(Ui.text(this, Store.radioMsg, 12f, Ui.MUTED, center = true))
        // только непрослушанные: прослушал — карточка исчезает сама (свои отправленные здесь не копятся)
        for (s in Store.staff.asReversed()) {
            val card = Ui.card(this)
            card.addView(Ui.text(this, s.title + " · " + s.time, 13f, Ui.ORANGE, bold = true))
            if (s.table.isNotEmpty()) card.addView(Ui.text(this, "Стол ${s.table}", 18f, bold = true))
            card.addView(Ui.text(this, s.text.ifEmpty { "Голосовое сообщение" }, 14f))
            if (s.audio) card.addView(Ui.button(this, "▶ Прослушать", Ui.GREEN) {
                WaiterService.start(this, WaiterService.ACTION_STAFF_PLAY, s.id)
            }) else card.addView(Ui.button(this, "✓ Прочитано", Ui.MUTED) {
                WaiterService.start(this, WaiterService.ACTION_STAFF_READ, s.id)
            })
            list.addView(card)
        }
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

    companion object {
        private val STEMS = setOf(KeyEvent.KEYCODE_STEM_1, KeyEvent.KEYCODE_STEM_2, KeyEvent.KEYCODE_STEM_3)
    }
}

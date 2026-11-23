package ru.waiter.watch

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.Color
import android.graphics.drawable.BitmapDrawable
import android.graphics.drawable.GradientDrawable
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.PowerManager
import android.provider.Settings
import android.view.Gravity
import android.view.KeyEvent
import android.view.MotionEvent
import android.widget.Button
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ScrollView
import com.google.zxing.BarcodeFormat
import com.google.zxing.EncodeHintType
import com.google.zxing.qrcode.QRCodeWriter
import com.google.zxing.qrcode.decoder.ErrorCorrectionLevel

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
        Updater.check(this)
        draw()
    }

    override fun onPause() {
        pttUp()                                  // ушли с экрана с зажатой кнопкой — отправляем, что успели
        Store.unlisten(render)
        list.removeCallbacks(qrTick)
        pinMode = false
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
        // скачанная новая версия: приложение работает дальше только после обновления (просьба Андрея 23.11.2026)
        if (Updater.ready(this) && !(Updater.failed && skipUpdate)) return drawUpdate()
        if (Store.waiter.isEmpty()) return drawPin()
        pinMode = false
        typed = ""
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

    // ---------- обновление: одна кнопка ----------

    private var skipUpdate = false

    private fun drawUpdate() {
        list.addView(Ui.text(this, "Есть новая версия", 15f, bold = true, center = true))
        list.addView(Ui.text(this, "Версия ${Updater.readyVersion(this)}, сейчас ${Updater.current(this)}", 12f, Ui.MUTED, center = true))
        if (Updater.message.isNotEmpty())
            list.addView(Ui.text(this, Updater.message, 12f, if (Updater.failed) Ui.RED else Ui.MUTED, center = true))
        list.addView(Ui.button(this, "Обновить", Ui.GREEN) { askInstall() })
        // установка не удалась (запрет, отмена): смена не должна вставать — можно работать на старой версии
        if (Updater.failed) list.addView(Ui.button(this, "Пока работать на старой", Ui.MUTED) {
            skipUpdate = true
            draw()
        })
    }

    private fun askInstall() {
        // Android спрашивает один раз: разрешить этому приложению ставить обновления
        if (!packageManager.canRequestPackageInstalls()) {
            try {
                startActivity(Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:$packageName")))
                Updater.message = "Разрешите установку и нажмите «Обновить» ещё раз"
            } catch (e: Exception) {
                Updater.fail("На часах нет настройки «установка приложений». Обновите установщиком с компьютера")
            }
            draw()
            return
        }
        Updater.install(this)
    }

    // ---------- вход: QR (сканирует телефон официанта) или ПИН из 4 цифр ----------

    private var typed = ""
    private var pinVisible = false
    private var pinMode = false          // false — на экране QR, true — цифровая клавиатура ПИН
    private val qrTick = object : Runnable {
        override fun run() {
            if (Store.waiter.isEmpty()) {
                // код QR живёт на сервере 3 минуты: просим новый заранее
                if (Store.online && System.currentTimeMillis() - Store.qrAt > QR_REFRESH_MS)
                    WaiterService.start(this@MainActivity, WaiterService.ACTION_QR)
                list.postDelayed(this, 15_000)
            }
        }
    }

    private fun drawPin() {
        list.removeCallbacks(qrTick)
        list.post(qrTick)
        val (msg, color) = when {
            !Store.online -> Store.status to Ui.RED
            Store.loginBusy -> "Проверяю…" to Ui.MUTED
            Store.loginMsg.isNotEmpty() -> Store.loginMsg to Ui.RED
            pinMode -> "ПИН из 4 цифр, как на телефоне" to Ui.MUTED
            else -> "Наведите камеру своего телефона" to Ui.MUTED
        }
        if (!pinMode) {
            list.addView(Ui.text(this, "Войти в часы", 14f, bold = true, center = true))
            val fresh = Store.online && Store.qrUrl.isNotEmpty() && System.currentTimeMillis() - Store.qrAt < QR_LIFE_MS
            if (fresh) list.addView(qrView(Store.qrUrl))
            else list.addView(Ui.text(this, "QR загружается…", 12f, Ui.MUTED, center = true))
            list.addView(Ui.text(this, msg, 11f, color, center = true))
            list.addView(Ui.button(this, "Ввести ПИН", Ui.MUTED) { pinMode = true; draw() })
            list.addView(Ui.button(this, "Настройки", Ui.MUTED) {
                startActivity(Intent(this, SettingsActivity::class.java))
            })
            return
        }
        list.addView(Ui.text(this, "Введите ПИН", 14f, bold = true, center = true))
        val dots = (0 until WaiterService.PIN_LEN).joinToString(" ") {
            if (it >= typed.length) "○" else if (pinVisible) typed[it].toString() else "●"
        }
        list.addView(Ui.text(this, dots, 20f, center = true))
        list.addView(Ui.text(this, msg, 11f, color, center = true))
        val keys = listOf("1", "2", "3", "4", "5", "6", "7", "8", "9", "⌫", "0", "")
        for (row in keys.chunked(3)) {
            val line = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
            for (k in row) line.addView(Ui.key(this, k) { press(k) })
            list.addView(line)
        }
        list.addView(Ui.button(this, "Вход по QR", Ui.MUTED) { pinMode = false; typed = ""; draw() })
        list.addView(Ui.button(this, if (pinVisible) "Скрыть ПИН" else "Показать ПИН", Ui.MUTED) {
            pinVisible = !pinVisible
            draw()
        })
    }

    /** QR-код ссылки: чёрное на белом с полями, крупно — его снимает камера телефона. */
    private fun qrView(url: String): ImageView {
        val m = QRCodeWriter().encode(url, BarcodeFormat.QR_CODE, 0, 0,
            mapOf(EncodeHintType.ERROR_CORRECTION to ErrorCorrectionLevel.M, EncodeHintType.MARGIN to 2))
        val bmp = Bitmap.createBitmap(m.width, m.height, Bitmap.Config.ARGB_8888)
        for (y in 0 until m.height) for (x in 0 until m.width) bmp.setPixel(x, y, if (m.get(x, y)) Color.BLACK else Color.WHITE)
        val side = (resources.displayMetrics.widthPixels * 0.62).toInt()
        return ImageView(this).apply {
            setImageDrawable(BitmapDrawable(resources, bmp).apply { isFilterBitmap = false })
            scaleType = ImageView.ScaleType.FIT_CENTER
            layoutParams = LinearLayout.LayoutParams(side, side).apply {
                gravity = Gravity.CENTER_HORIZONTAL
                topMargin = Ui.dp(this@MainActivity, 4)
            }
        }
    }

    private fun press(k: String) {
        if (Store.loginBusy || k.isEmpty()) return
        typed = if (k == "⌫") typed.dropLast(1) else (typed + k).take(WaiterService.PIN_LEN)
        Store.loginMsg = ""
        if (typed.length == WaiterService.PIN_LEN) {
            WaiterService.start(this, WaiterService.ACTION_LOGIN, pin = typed)
            typed = ""
        }
        draw()
    }

    companion object {
        private val STEMS = setOf(KeyEvent.KEYCODE_STEM_1, KeyEvent.KEYCODE_STEM_2, KeyEvent.KEYCODE_STEM_3)
        private const val QR_REFRESH_MS = 120_000L     // новый QR через 2 минуты (код живёт 3)
        private const val QR_LIFE_MS = 170_000L
    }
}

package ru.waiter.watch

import android.app.Activity
import android.content.Intent
import android.os.Bundle
import android.text.InputType
import android.widget.CheckBox
import android.widget.EditText
import android.widget.ScrollView
import android.widget.Toast

/**
 * Адрес сервера и пароль сервера (WAITER_TOKEN): вводятся один раз при установке часов.
 * Кто носит часы, говорит PIN официанта на главном экране. Пароль удобнее передать с компьютера
 * (так делает установщик): adb shell am start -n ru.waiter.watch/.SettingsActivity --es key ПАРОЛЬ [--es server https://...]
 */
class SettingsActivity : Activity() {

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val cfg = Prefs(this)
        if (saveFromAdb(intent)) return

        val col = Ui.column(this)
        fun field(label: String, value: String, type: Int): EditText {
            col.addView(Ui.text(this, label, 12f, Ui.MUTED))
            return EditText(this).apply { setText(value); inputType = type; textSize = 15f; isSingleLine = true }
                .also { col.addView(it) }
        }
        col.addView(Ui.text(this, "Настройки", 18f, bold = true, center = true))
        // пароль не показываем и не подставляем: на часах его легко случайно стереть; пустое поле = прежний пароль
        val key = field(if (cfg.key.isEmpty()) "Пароль сервера" else "Новый пароль сервера (пусто = не менять)", "",
            InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD)
        // галочка «Показать пароль»: на маленьком экране вслепую легко ошибиться
        col.addView(CheckBox(this).apply {
            text = "Показать пароль"; textSize = 13f; setTextColor(Ui.MUTED)
            setOnCheckedChangeListener { _, on ->
                key.inputType = InputType.TYPE_CLASS_TEXT or
                    if (on) InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD else InputType.TYPE_TEXT_VARIATION_PASSWORD
                key.setSelection(key.text.length)
            }
        })
        val server = field("Сервер", cfg.server, InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI)
        col.addView(Ui.button(this, "Сохранить", Ui.GREEN) {
            if (key.text.isNotBlank()) cfg.key = key.text.toString()
            cfg.server = server.text.toString().ifBlank { Prefs.DEFAULT_SERVER }
            if (cfg.key.isEmpty()) {
                Toast.makeText(this, "Нужен пароль сервера", Toast.LENGTH_SHORT).show()
            } else {
                WaiterService.start(this, WaiterService.ACTION_RECONNECT)
                finish()
            }
        })
        setContentView(ScrollView(this).apply { addView(col) })
    }

    // экран настроек уже открыт, а с компьютера пришли новые: берём их, а не ждём onCreate
    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        saveFromAdb(intent)
    }

    private fun saveFromAdb(i: Intent): Boolean {
        val key = i.getStringExtra("key")?.trim() ?: return false
        val cfg = Prefs(this)
        if (key.isNotEmpty()) cfg.key = key
        i.getStringExtra("name")?.let { cfg.name = it }
        i.getStringExtra("server")?.let { cfg.server = it }
        WaiterService.start(this, WaiterService.ACTION_RECONNECT)
        Toast.makeText(this, if (key.isEmpty()) "Пароль пустой, не сохранён" else "Настройки сохранены",
            Toast.LENGTH_SHORT).show()
        finish()
        return true
    }
}

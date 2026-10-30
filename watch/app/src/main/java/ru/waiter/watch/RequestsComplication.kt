package ru.waiter.watch

import android.app.PendingIntent
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.graphics.drawable.Icon
import androidx.wear.watchface.complications.data.ComplicationData
import androidx.wear.watchface.complications.data.ComplicationText
import androidx.wear.watchface.complications.data.ComplicationType
import androidx.wear.watchface.complications.data.LongTextComplicationData
import androidx.wear.watchface.complications.data.MonochromaticImage
import androidx.wear.watchface.complications.data.NoDataComplicationData
import androidx.wear.watchface.complications.data.PlainComplicationText
import androidx.wear.watchface.complications.data.ShortTextComplicationData
import androidx.wear.watchface.complications.datasource.ComplicationDataSourceService
import androidx.wear.watchface.complications.datasource.ComplicationDataSourceUpdateRequester
import androidx.wear.watchface.complications.datasource.ComplicationRequest

/**
 * Плашка «Заявки Кати» для любого циферблата (в Wear OS это «усложнение»).
 * Маленький слот: число непринятых заявок и стол самой старой («2 / ст.5»). Широкий слот: «Стол 5 · Вызов, ещё 1».
 * Нажатие открывает приложение. Данные берём из Store, плашку обновляет WaiterService, когда меняются заявки.
 */
class RequestsComplication : ComplicationDataSourceService() {

    override fun onComplicationRequest(request: ComplicationRequest, listener: ComplicationRequestListener) {
        // система закрыла приложение ради батареи: плашка (циферблат спрашивает её раз в 5 минут) поднимает связь снова
        if (!WaiterService.running && Prefs(this).key.isNotEmpty()) {
            try { WaiterService.start(this) } catch (e: Exception) { /* Android не разрешил запуск из фона */ }
        }
        // плашка живёт в одном процессе со службой заявок: её ошибка не должна ронять уведомления
        val data = try { build(this, request.complicationType, summary()) } catch (e: Exception) { NoDataComplicationData() }
        listener.onComplicationData(data)
    }

    override fun getPreviewData(type: ComplicationType): ComplicationData? =
        build(this, type, Summary("2", "ст.5", "Стол 5 · Вызов, ещё 1"))

    /** Что показать: короткий текст и подпись для маленького слота, строка для широкого. */
    data class Summary(val short: String, val title: String, val long: String)

    companion object {
        private var last: Summary? = null

        fun summary(): Summary {
            val pending = Store.requests.filter { it.takenBy.isEmpty() }
            return when {
                !Store.online -> Summary("нет", "связи", "Катя: нет связи")
                Store.waiter.isEmpty() -> Summary("PIN", "вход", "Катя: войдите по PIN")
                pending.isNotEmpty() -> {
                    val r = pending.first()
                    val more = if (pending.size > 1) ", ещё ${pending.size - 1}" else ""
                    Summary("${pending.size}", "ст.${r.table}",
                        "Стол ${r.table} · " + (Req.KIND[r.kind] ?: r.kind) + more)
                }
                Store.requests.isNotEmpty() -> Summary("${Store.requests.size}", "принято",
                    "Заявок в работе: ${Store.requests.size}")
                else -> Summary("нет", "заявок", "Новых заявок нет")
            }
        }

        /** Просим циферблат перерисовать плашку, только когда её текст правда изменился: бережём батарею. */
        fun refresh(ctx: Context) {
            val s = summary()
            if (s == last) return
            last = s
            try {
                ComplicationDataSourceUpdateRequester
                    .create(ctx, ComponentName(ctx, RequestsComplication::class.java))
                    .requestUpdateAll()
            } catch (e: Exception) {
                // не вышло: циферблат всё равно спросит плашку сам в течение 5 минут
            }
        }

        private fun build(ctx: Context, type: ComplicationType, s: Summary): ComplicationData {
            val tap = PendingIntent.getActivity(ctx, 0, Intent(ctx, MainActivity::class.java),
                PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
            val icon = MonochromaticImage.Builder(Icon.createWithResource(ctx, R.drawable.ic_bell)).build()
            val desc = text(s.long)
            return when (type) {
                ComplicationType.SHORT_TEXT -> ShortTextComplicationData.Builder(text(s.short), desc)
                    .setTitle(text(s.title))
                    .setMonochromaticImage(icon)
                    .setTapAction(tap)
                    .build()
                ComplicationType.LONG_TEXT -> LongTextComplicationData.Builder(text(s.long), desc)
                    .setMonochromaticImage(icon)
                    .setTapAction(tap)
                    .build()
                else -> NoDataComplicationData()
            }
        }

        private fun text(s: String): ComplicationText = PlainComplicationText.Builder(s).build()
    }
}

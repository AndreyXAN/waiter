package ru.waiter.watch

import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInstaller
import android.os.Build
import okhttp3.OkHttpClient
import okhttp3.Request
import org.json.JSONObject
import java.io.File
import java.net.URLEncoder
import java.security.MessageDigest
import java.util.concurrent.TimeUnit

/**
 * Автообновление приложения с нашего сервера (решение Андрея 23.11.2026).
 * Часы сами спрашивают /watch/latest.json и, если там версия новее, тихо скачивают APK и сверяют sha256.
 * Пока файл не скачан целиком и не сверен, работает старая версия: нет сервера или сети — ничего не блокируется.
 * Скачанное обновление блокирует экран приложения: при запуске видна только кнопка «Обновить» (MainActivity).
 * Поставить без нажатия Android не даёт: кнопка запускает системную установку, человек подтверждает.
 * APK подписан тем же ключом, что и установленный, иначе Android его не поставит поверх.
 */
object Updater {
    private const val CHECK_EVERY_MS = 30 * 60_000L
    private const val ACTION_STATUS = "ru.waiter.watch.INSTALL_STATUS"
    private val client = OkHttpClient.Builder()
        .connectTimeout(15, TimeUnit.SECONDS)
        .readTimeout(60, TimeUnit.SECONDS)
        .build()
    @Volatile private var busy = false
    private var lastCheck = 0L
    var message = ""            // ответ установки для экрана «Обновить»: ошибка или «Ставлю…»
    var failed = false          // установка не удалась: можно работать на старой версии

    fun current(ctx: Context): Long {
        val pi = ctx.packageManager.getPackageInfo(ctx.packageName, 0)
        return if (Build.VERSION.SDK_INT >= 28) pi.longVersionCode else @Suppress("DEPRECATION") pi.versionCode.toLong()
    }

    private fun file(ctx: Context) = File(ctx.filesDir, "update.apk")

    /** Обновление скачано, сверено и новее установленной версии. */
    fun ready(ctx: Context): Boolean {
        val p = Prefs(ctx)
        val f = file(ctx)
        if (p.updateVersion <= current(ctx)) {
            if (f.exists()) f.delete()             // уже стоит эта или новее: файл больше не нужен
            if (p.updateVersion != 0L) p.updateVersion = 0L
            return false
        }
        return f.exists()
    }

    fun readyVersion(ctx: Context) = Prefs(ctx).updateVersion

    /** Проверить сервер не чаще раза в полчаса (force — сразу). Сеть — в отдельном потоке. */
    fun check(ctx: Context, force: Boolean = false) {
        val app = ctx.applicationContext
        val now = System.currentTimeMillis()
        if (busy || (!force && now - lastCheck < CHECK_EVERY_MS)) return
        val cfg = Prefs(app)
        if (cfg.key.isEmpty()) return
        lastCheck = now
        busy = true
        Thread {
            try {
                fetch(app, cfg)
            } catch (e: Exception) {
                // нет сервера, сети или файл битый: остаёмся на старой версии, проверим позже
            } finally {
                busy = false
            }
        }.start()
    }

    private fun fetch(ctx: Context, cfg: Prefs) {
        val tok = URLEncoder.encode(cfg.key, "UTF-8")
        val info = client.newCall(Request.Builder().url("${cfg.server}/watch/latest.json?token=$tok").build()).execute().use {
            if (!it.isSuccessful) return
            JSONObject(it.body?.string() ?: return)
        }
        val ver = info.optLong("version")
        val sha = info.optString("sha256").lowercase()
        if (ver <= current(ctx) || sha.length != 64) return
        if (cfg.updateVersion == ver && file(ctx).exists()) return          // уже скачано
        val tmp = File(ctx.filesDir, "update.part")
        client.newCall(Request.Builder().url("${cfg.server}/watch/waiter-watch.apk?token=$tok").build()).execute().use { r ->
            if (!r.isSuccessful) return
            val md = MessageDigest.getInstance("SHA-256")
            r.body!!.byteStream().use { input ->
                tmp.outputStream().use { out ->
                    val buf = ByteArray(64 * 1024)
                    while (true) {
                        val n = input.read(buf)
                        if (n < 0) break
                        md.update(buf, 0, n)
                        out.write(buf, 0, n)
                    }
                }
            }
            val got = md.digest().joinToString("") { "%02x".format(it) }
            if (got != sha) { tmp.delete(); return }                       // докачалось не то: не ставим
        }
        tmp.renameTo(file(ctx))
        cfg.updateVersion = ver
        Store.changed()                         // экран приложения сразу покажет «Обновить»
    }

    /** Кнопка «Обновить»: системная установка скачанного файла (Android спросит подтверждение). */
    fun install(ctx: Context) {
        failed = false
        message = "Готовлю установку…"
        Store.changed()
        try {
            val pi = ctx.packageManager.packageInstaller
            val params = PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL)
            params.setAppPackageName(ctx.packageName)
            val id = pi.createSession(params)
            pi.openSession(id).use { s ->
                file(ctx).inputStream().use { input ->
                    s.openWrite("update.apk", 0, file(ctx).length()).use { out ->
                        input.copyTo(out)
                        s.fsync(out)
                    }
                }
                val intent = Intent(ctx, InstallReceiver::class.java).setAction(ACTION_STATUS)
                val flags = PendingIntent.FLAG_UPDATE_CURRENT or
                    (if (Build.VERSION.SDK_INT >= 31) PendingIntent.FLAG_MUTABLE else 0)
                s.commit(PendingIntent.getBroadcast(ctx, id, intent, flags).intentSender)
            }
        } catch (e: Exception) {
            fail("Не удалось начать установку: ${e.message ?: e.javaClass.simpleName}")
        }
    }

    fun fail(text: String) {
        failed = true
        message = text
        Store.changed()
    }

    /** Ответы системной установки: показать подтверждение, сообщить об ошибке. */
    class InstallReceiver : BroadcastReceiver() {
        override fun onReceive(ctx: Context, intent: Intent) {
            when (intent.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE)) {
                PackageInstaller.STATUS_PENDING_USER_ACTION -> {
                    @Suppress("DEPRECATION")
                    val confirm = intent.getParcelableExtra<Intent>(Intent.EXTRA_INTENT) ?: return fail("Часы не показали подтверждение")
                    message = "Подтвердите установку на экране"
                    Store.changed()
                    ctx.startActivity(confirm.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
                }
                PackageInstaller.STATUS_SUCCESS -> {
                    message = "Обновлено"
                    Store.changed()
                }
                else -> fail("Обновление не поставилось: " +
                    (intent.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE) ?: "отменено"))
            }
        }
    }

    /** Приложение обновилось: служба снова на связи сама, без ручного запуска. */
    class ReplacedReceiver : BroadcastReceiver() {
        override fun onReceive(ctx: Context, intent: Intent) {
            if (intent.action != Intent.ACTION_MY_PACKAGE_REPLACED) return
            if (Prefs(ctx).key.isNotEmpty()) WaiterService.start(ctx)
        }
    }
}

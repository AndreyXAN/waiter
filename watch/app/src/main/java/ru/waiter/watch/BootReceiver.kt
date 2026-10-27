package ru.waiter.watch

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

/** Часы перезагрузились: снова подключаемся к серверу, если пароль уже задан. */
class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action == Intent.ACTION_BOOT_COMPLETED && Prefs(context).key.isNotEmpty()) {
            WaiterService.start(context)
        }
    }
}

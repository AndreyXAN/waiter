package ru.katya.assistant

import android.Manifest
import android.content.pm.PackageManager
import android.os.Bundle
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.activity.viewModels
import androidx.core.content.ContextCompat

class MainActivity : ComponentActivity() {

    private val vm: KatyaViewModel by viewModels()
    private var voice: Voice? = null

    private val micPermission = registerForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        if (granted) vm.onMicTap() else vm.notice = "Без доступа к микрофону Катя не услышит гостей — можно писать текстом."
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        // планшет стоит на столе — экран не гаснет
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)

        voice = Voice(this, vm).also {
            vm.attachVoice(it)
            it.init()
        }

        setContent {
            KatyaTheme {
                KatyaScreen(vm = vm, onMic = { onMic() })
            }
        }
    }

    private fun onMic() {
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
            vm.onMicTap()
        } else {
            micPermission.launch(Manifest.permission.RECORD_AUDIO)
        }
    }

    override fun onDestroy() {
        vm.detachVoice()
        voice?.release()
        voice = null
        super.onDestroy()
    }
}

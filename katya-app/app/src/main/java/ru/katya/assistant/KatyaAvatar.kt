package ru.katya.assistant

import android.content.Context
import android.graphics.BitmapFactory
import android.graphics.Paint
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.FastOutSlowInEasing
import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.Spring
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.spring
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.withTransform
import androidx.compose.ui.graphics.nativeCanvas
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.IntSize
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlin.math.PI
import kotlin.math.min
import kotlin.math.sin
import kotlin.random.Random

enum class Mood { IDLE, LISTENING, THINKING, TALKING, HAPPY }

/** Слои Кати. Координаты — в пикселях исходной картинки 1024×1536. */
class KatyaSprites(private val context: Context) {
    private fun load(name: String): ImageBitmap =
        context.assets.open("katya/$name").use { BitmapFactory.decodeStream(it) }.asImageBitmap()

    val body = load("body.png")
    val head = load("head.png")
    val eyeLHalf = load("eyeL_half.png")
    val eyeLClosed = load("eyeL_closed.png")
    val eyeRHalf = load("eyeR_half.png")
    val eyeRClosed = load("eyeR_closed.png")
    val mouths = listOf(load("mouth_1.png"), load("mouth_2.png"), load("mouth_3.png"), load("mouth_o.png"))

    companion object {
        const val SRC_LEFT = 240          // обрезаем пустые поля картинки
        const val SRC_W = 750
        const val SRC_H = 1536
        val HEAD = IntOffset(348, 15)
        val EYE_L = IntOffset(408, 200)
        val EYE_R = IntOffset(499, 182)
        val MOUTH = IntOffset(456, 258)
        val NECK = Offset(487f, 318f)     // точка поворота головы
        val FEET = Offset(487f, 1510f)    // точка «опоры» для покачивания
        val TRAY = Offset(812f, 458f)     // куда ставим блюдо на поднос
        val HEAD_CENTER = Offset(470f, 170f)
    }
}

/**
 * Живая Катя: дышит, покачивается, моргает, наклоняет голову, когда слушает,
 * «думает», шевелит губами во время речи и радуется, когда что-то добавили в заказ.
 */
@Composable
fun KatyaAvatar(
    mood: Mood,
    speaking: Boolean,
    micLevel: Float,
    wordPulse: Int,
    happyPulse: Int,
    trayEmoji: String?,
    modifier: Modifier = Modifier,
    voiceLevel: () -> Float = { -1f },
) {
    val context = LocalContext.current
    val sprites = remember { KatyaSprites(context.applicationContext) }

    // --- постоянное «дыхание» и покачивание ---
    val inf = rememberInfiniteTransition(label = "idle")
    val breath by inf.animateFloat(0f, 1f, infiniteRepeatable(tween(3400, easing = FastOutSlowInEasing), RepeatMode.Reverse), label = "breath")
    val sway by inf.animateFloat(-1f, 1f, infiniteRepeatable(tween(5600, easing = FastOutSlowInEasing), RepeatMode.Reverse), label = "sway")
    val headSway by inf.animateFloat(-1f, 1f, infiniteRepeatable(tween(4300, easing = FastOutSlowInEasing), RepeatMode.Reverse), label = "headSway")
    val phase by inf.animateFloat(0f, 1f, infiniteRepeatable(tween(1400, easing = LinearEasing)), label = "phase")

    // --- наклон головы по настроению ---
    val targetTilt = when (mood) {
        Mood.LISTENING -> 4.5f
        Mood.THINKING -> -3.5f
        Mood.HAPPY -> 2f
        else -> 0f
    }
    val tilt by animateFloatAsState(targetTilt, spring(dampingRatio = 0.55f, stiffness = Spring.StiffnessLow), label = "tilt")

    // --- моргание ---
    var eyes by remember { mutableIntStateOf(0) } // 0 открыты, 1 полуприкрыты, 2 закрыты
    LaunchedEffect(Unit) {
        while (isActive) {
            delay(Random.nextLong(2200, 5200))
            val times = if (Random.nextFloat() < 0.2f) 2 else 1
            repeat(times) {
                eyes = 1; delay(55); eyes = 2; delay(95); eyes = 1; delay(55); eyes = 0
                delay(140)
            }
        }
    }
    // радость: на мгновение «улыбающиеся» глаза и подпрыгивание
    val hop = remember { Animatable(0f) }
    LaunchedEffect(happyPulse) {
        if (happyPulse == 0) return@LaunchedEffect
        eyes = 2
        hop.animateTo(1f, tween(170, easing = FastOutSlowInEasing))
        hop.animateTo(0f, spring(dampingRatio = 0.35f, stiffness = Spring.StiffnessMediumLow))
        eyes = 0
    }

    // --- губы во время речи ---
    var mouth by remember { mutableIntStateOf(-1) } // -1 обычная улыбка, 0..3 открытый рот
    LaunchedEffect(speaking) {
        if (!speaking) { mouth = -1; return@LaunchedEffect }
        if (voiceLevel() >= 0f) {
            // настоящий звук: рот открывается по громкости того, что звучит сейчас
            var smooth = 0f
            while (isActive) {
                val lv = voiceLevel()
                smooth = if (lv > smooth) lv else smooth * 0.6f + lv * 0.4f
                mouth = when {
                    smooth < 0.07f -> -1
                    smooth < 0.2f -> 0
                    smooth < 0.38f -> if (Random.nextFloat() < 0.15f) 3 else 1
                    else -> 2
                }
                delay(40)
            }
        }
        while (isActive) {
            val r = Random.nextFloat()
            mouth = when {
                r < 0.16f -> -1
                r < 0.38f -> 0
                r < 0.66f -> 1
                r < 0.88f -> 2
                else -> 3
            }
            delay(Random.nextLong(70, 140))
        }
    }
    LaunchedEffect(wordPulse) {
        if (wordPulse > 0 && speaking) { mouth = 2; delay(80); mouth = 1 }
    }

    // --- блюдо на подносе ---
    val trayScale = remember { Animatable(0f) }
    LaunchedEffect(trayEmoji) {
        trayScale.snapTo(0f)
        if (trayEmoji != null) trayScale.animateTo(1f, spring(dampingRatio = 0.4f, stiffness = Spring.StiffnessMedium))
    }
    val emojiPaint = remember { Paint(Paint.ANTI_ALIAS_FLAG).apply { textAlign = Paint.Align.CENTER } }

    Canvas(modifier) {
        val s = min(size.width / KatyaSprites.SRC_W, size.height / KatyaSprites.SRC_H)
        val dx = (size.width - KatyaSprites.SRC_W * s) / 2f
        val dy = size.height - KatyaSprites.SRC_H * s
        val feet = Offset(KatyaSprites.FEET.x - KatyaSprites.SRC_LEFT, KatyaSprites.FEET.y)
        val neck = Offset(KatyaSprites.NECK.x - KatyaSprites.SRC_LEFT, KatyaSprites.NECK.y)

        // мягкий свет за Катей; когда слушает — пульсирует от громкости голоса
        val headScreen = Offset(dx + (KatyaSprites.HEAD_CENTER.x - KatyaSprites.SRC_LEFT) * s, dy + KatyaSprites.HEAD_CENTER.y * s)
        val glowColor = when (mood) {
            Mood.LISTENING -> Color(0xFF7FC8A9)
            Mood.THINKING -> Color(0xFFB9A6E8)
            Mood.HAPPY -> Color(0xFFFFC56E)
            Mood.TALKING -> Color(0xFFF4B39A)
            Mood.IDLE -> Color(0xFFF2D8C2)
        }
        val glowR = (330f + if (mood == Mood.LISTENING) 120f * micLevel else 0f) * s
        drawCircle(Brush.radialGradient(listOf(glowColor.copy(alpha = 0.55f), Color.Transparent), headScreen, glowR * 1.6f), glowR * 1.6f, headScreen)
        if (mood == Mood.LISTENING) {
            val p = phase
            for (k in 0..1) {
                val q = (p + k * 0.5f) % 1f
                drawCircle(glowColor.copy(alpha = (1f - q) * 0.6f), radius = (230f + 160f * q) * s, center = headScreen, style = Stroke(width = 5f * s + 2f))
            }
        }

        withTransform({
            translate(dx, dy - hop.value * 26f * s + breath * -2f * s)
            scale(s, s, Offset.Zero)
            rotate(sway * 0.7f, feet)
            scale(1f, 1f + breath * 0.006f, feet)
        }) {
            drawImage(sprites.body, dstOffset = IntOffset(-KatyaSprites.SRC_LEFT, 0), dstSize = IntSize(sprites.body.width, sprites.body.height))

            // блюдо на подносе
            if (trayEmoji != null && trayScale.value > 0.01f) {
                val tray = Offset(KatyaSprites.TRAY.x - KatyaSprites.SRC_LEFT, KatyaSprites.TRAY.y)
                drawCircle(Color.Black.copy(alpha = 0.12f * trayScale.value), radius = 46f * trayScale.value, center = tray + Offset(0f, 20f))
                emojiPaint.textSize = 92f * trayScale.value
                drawContext.canvas.nativeCanvas.drawText(trayEmoji, tray.x, tray.y + 18f, emojiPaint)
            }

            // голова
            withTransform({
                rotate(tilt + headSway * 1.1f + (if (speaking) sin(phase * 2 * PI.toFloat()) * 0.8f else 0f), neck)
            }) {
                drawLayer(sprites.head, KatyaSprites.HEAD)
                when (eyes) {
                    1 -> { drawLayer(sprites.eyeLHalf, KatyaSprites.EYE_L); drawLayer(sprites.eyeRHalf, KatyaSprites.EYE_R) }
                    2 -> { drawLayer(sprites.eyeLClosed, KatyaSprites.EYE_L); drawLayer(sprites.eyeRClosed, KatyaSprites.EYE_R) }
                }
                if (mouth >= 0) drawLayer(sprites.mouths[mouth], KatyaSprites.MOUTH)
            }
        }

        // «думаю…» — три точки в облачке
        if (mood == Mood.THINKING) {
            val base = Offset(dx + (600f - KatyaSprites.SRC_LEFT) * s, dy + 70f * s)
            drawCircle(Color.White.copy(alpha = 0.92f), 70f * s + 16f, base + Offset(60f * s, 0f))
            for (i in 0..2) {
                val a = ((phase * 3f - i) % 3f).let { if (it < 0) it + 3f else it }
                val lift = if (a < 1f) sin(a * PI.toFloat()) else 0f
                drawCircle(Color(0xFF8E7CC3), 12f * s + 4f, base + Offset((20f + i * 40f) * s, -lift * 18f * s))
            }
        }
        // искорки радости
        if (hop.value > 0.02f) {
            val c = headScreen
            for (i in 0..5) {
                val ang = i * PI.toFloat() / 3f + phase
                val r = (260f + 60f * hop.value) * s
                val pt = c + Offset(kotlin.math.cos(ang) * r, sin(ang) * r * 0.8f)
                drawCircle(Color(0xFFFFC94D).copy(alpha = hop.value), (10f + 6f * hop.value) * s + 2f, pt)
            }
        }
    }
}

private fun DrawScope.drawLayer(img: ImageBitmap, at: IntOffset) {
    drawImage(img, dstOffset = IntOffset(at.x - KatyaSprites.SRC_LEFT, at.y), dstSize = IntSize(img.width, img.height))
}

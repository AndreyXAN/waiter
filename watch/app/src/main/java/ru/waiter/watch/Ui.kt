package ru.waiter.watch

import android.content.Context
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.view.Gravity
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.widget.Button
import android.widget.CheckBox
import android.widget.LinearLayout
import android.widget.TextView

/** Мелочи для экранов: часы круглые, поэтому по краям широкие поля, всё крупно. */
object Ui {
    const val GREEN = 0xFF4CAF50.toInt()
    const val RED = 0xFFE57373.toInt()
    const val ORANGE = 0xFFFFB74D.toInt()
    const val MUTED = 0xFF9E9E9E.toInt()

    fun dp(ctx: Context, v: Int) = (v * ctx.resources.displayMetrics.density).toInt()

    fun column(ctx: Context): LinearLayout = LinearLayout(ctx).apply {
        orientation = LinearLayout.VERTICAL
        val side = (ctx.resources.displayMetrics.widthPixels * 0.12).toInt()
        setPadding(side, dp(ctx, 28), side, dp(ctx, 40))
    }

    fun text(ctx: Context, s: String, sp: Float = 15f, color: Int = Color.WHITE, bold: Boolean = false,
             center: Boolean = false) = TextView(ctx).apply {
        text = s
        textSize = sp
        setTextColor(color)
        if (bold) typeface = Typeface.DEFAULT_BOLD
        if (center) gravity = Gravity.CENTER_HORIZONTAL
    }

    fun button(ctx: Context, s: String, color: Int, onClick: () -> Unit) = Button(ctx).apply {
        text = s
        textSize = 15f
        isAllCaps = false
        setTextColor(Color.BLACK)
        background = GradientDrawable().apply { cornerRadius = dp(ctx, 22).toFloat(); setColor(color) }
        layoutParams = LinearLayout.LayoutParams(MATCH_PARENT, dp(ctx, 44)).apply { topMargin = dp(ctx, 6) }
        setOnClickListener { onClick() }
    }

    /** Клавиша цифровой клавиатуры PIN: три в ряд помещаются на круглом экране. */
    fun key(ctx: Context, s: String, onClick: () -> Unit) = Button(ctx).apply {
        text = s
        textSize = 17f
        setTextColor(Color.WHITE)
        setPadding(0, 0, 0, 0)
        if (s.isNotEmpty()) {
            background = GradientDrawable().apply { cornerRadius = dp(ctx, 18).toFloat(); setColor(0xFF37474F.toInt()) }
            setOnClickListener { onClick() }
        } else {
            background = null
        }
        layoutParams = LinearLayout.LayoutParams(0, dp(ctx, 36), 1f).apply {
            val m = dp(ctx, 2)
            setMargins(m, m, m, m)
        }
    }

    /** Галочка «Показать пароль / PIN»: без неё введённое скрыто точками. */
    fun showBox(ctx: Context, s: String, checked: Boolean, onChange: (Boolean) -> Unit) = CheckBox(ctx).apply {
        text = s
        textSize = 13f
        setTextColor(Color.WHITE)
        isChecked = checked
        setOnCheckedChangeListener { _, on -> onChange(on) }
    }

    fun card(ctx: Context) = LinearLayout(ctx).apply {
        orientation = LinearLayout.VERTICAL
        val p = dp(ctx, 10)
        setPadding(p, p, p, p)
        background = GradientDrawable().apply { cornerRadius = dp(ctx, 16).toFloat(); setColor(0xFF263238.toInt()) }
        layoutParams = LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply { topMargin = dp(ctx, 8) }
    }
}

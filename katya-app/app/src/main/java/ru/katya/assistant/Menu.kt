package ru.katya.assistant

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject

data class Dish(
    val id: String,
    val name: String,
    val category: String,
    val emoji: String,
    val price: Int,
    val weight: String,
    val description: String,
    val ingredients: String,
    val allergens: List<String>,
    val tags: List<String>,
    val story: String,
    val pairWith: String?,
    val keys: List<String>,
)

data class Menu(val restaurant: String, val currency: String, val dishes: List<Dish>) {
    val byId: Map<String, Dish> = dishes.associateBy { it.id }
    val categories: List<String> = dishes.map { it.category }.distinct()

    fun toCompactText(): String = buildString {
        dishes.forEach { d ->
            append("- id=").append(d.id).append(" | ").append(d.name)
            append(" | ").append(d.category).append(" | ").append(d.price).append(" ₽, ").append(d.weight)
            append(" | состав: ").append(d.ingredients)
            append(" | аллергены: ").append(if (d.allergens.isEmpty()) "нет" else d.allergens.joinToString(", "))
            append(" | метки: ").append(d.tags.joinToString(", "))
            append(" | история: ").append(d.story)
            d.pairWith?.let { append(" | сочетается с: ").append(it) }
            append('\n')
        }
    }

    companion object {
        fun load(context: Context): Menu {
            val text = context.assets.open("menu.json").bufferedReader(Charsets.UTF_8).use { it.readText() }
            return parse(text)
        }

        fun parse(text: String): Menu {
            val root = JSONObject(text)
            val arr = root.getJSONArray("dishes")
            val dishes = (0 until arr.length()).map { i ->
                val o = arr.getJSONObject(i)
                Dish(
                    id = o.getString("id"),
                    name = o.getString("name"),
                    category = o.optString("category", "Блюда"),
                    emoji = o.optString("emoji", "🍽️"),
                    price = o.optInt("price", 0),
                    weight = o.optString("weight", ""),
                    description = o.optString("description", ""),
                    ingredients = o.optString("ingredients", ""),
                    allergens = o.optJSONArray("allergens").toStringList(),
                    tags = o.optJSONArray("tags").toStringList(),
                    story = o.optString("story", ""),
                    pairWith = o.optString("pairWith", "").ifBlank { null },
                    keys = o.optJSONArray("keys").toStringList().map { Fmt.norm(it) },
                )
            }
            return Menu(root.optString("restaurant", ""), root.optString("currency", "₽"), dishes)
        }
    }
}

private fun JSONArray?.toStringList(): List<String> {
    if (this == null) return emptyList()
    return (0 until length()).map { getString(it) }
}

data class CartItem(val dish: Dish, val qty: Int)

object Fmt {
    fun norm(s: String): String = s.lowercase().replace('ё', 'е')

    fun price(p: Int): String {
        val s = p.toString()
        val sb = StringBuilder()
        s.forEachIndexed { i, c ->
            if (i > 0 && (s.length - i) % 3 == 0) sb.append(' ')
            sb.append(c)
        }
        return sb.append(" ₽").toString()
    }

    /** Склонение: 1 позиция, 2 позиции, 5 позиций */
    fun plural(n: Int, one: String, few: String, many: String): String {
        val n10 = n % 10
        val n100 = n % 100
        return when {
            n10 == 1 && n100 != 11 -> one
            n10 in 2..4 && n100 !in 12..14 -> few
            else -> many
        }
    }
}

package ru.katya.assistant

import android.content.Context
import android.graphics.BitmapFactory
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import org.json.JSONObject

/** Блюдо, которое Катя показывает гостю на карточке с фото. */
data class ShowDish(
    val id: String,
    val name: String,
    val price: Int?,
    val category: String,
    val photo: String?,
)

/**
 * Фотографии блюд для теста: свободные снимки с Wikimedia Commons (авторы — в assets/photos/credits.json).
 * Блюду подбирается снимок по словам из названия; позже фото можно будет брать из кабинета ресторана.
 */
object Photos {
    private val cache = HashMap<String, ImageBitmap?>()
    private var credits: JSONObject? = null
    private var available: Set<String>? = null

    // правила по порядку: все слова из списка должны быть в названии (или в разделе)
    private val rules: List<Pair<List<String>, String>> = listOf(
        listOf("пицц", "пеппер") to "pizza_pepperoni",
        listOf("пицц", "кватро") to "pizza_cheese",
        listOf("пицц", "сыр") to "pizza_cheese",
        listOf("пицц", "кревет") to "pizza_seafood",
        listOf("кальцоне") to "calzone",
        listOf("пицц") to "pizza",
        listOf("фокачч") to "focaccia",
        listOf("чиабатта с") to "ciabatta",
        listOf("тар-тар", "говяд") to "tartare",
        listOf("тартар") to "tartare",
        listOf("карпаччо") to "carpaccio",
        listOf("тако") to "tacos_shrimp",
        listOf("огурц") to "cucumber_salad",
        listOf("печен", "перц") to "roasted_peppers",
        listOf("цезар", "кревет") to "caesar_shrimp",
        listOf("цезар") to "caesar",
        listOf("нисуаз") to "nicoise",
        listOf("салат", "лосос") to "salmon_salad",
        listOf("салат", "кальмар") to "seafood_salad",
        listOf("салат", "говяд") to "beef_salad",
        listOf("греческ") to "greek_salad",
        listOf("свекл") to "beet_salad",
        listOf("салат") to "vegetable_salad",
        listOf("панко") to "panko_shrimp",
        listOf("кревет", "чиабат") to "garlic_shrimp",
        listOf("соте") to "squid_stirfry",
        listOf("сыр фри") to "fried_cheese",
        listOf("колбаски фри") to "sausages_sauerkraut",
        listOf("стрипс") to "chicken_strips",
        listOf("камамбер") to "baked_camembert",
        listOf("батат") to "sweet_potato_fries",
        listOf("бекон") to "bacon",
        listOf("прошутто") to "prosciutto",
        listOf("вялен") to "prosciutto",
        listOf("колбас") to "pepperoni",
        listOf("пармезан") to "cheese_plate",
        listOf("горгонзол") to "cheese_plate",
        listOf("маасдам") to "cheese_plate",
        listOf("оливк") to "olives",
        listOf("маслин") to "olives",
        listOf("корнишон") to "pickles",
        listOf("том ям") to "tom_yum",
        listOf("рамен") to "ramen",
        listOf("уха") to "ukha",
        listOf("крем-суп") to "mushroom_soup",
        listOf("борщ") to "borscht",
        listOf("карбонар") to "carbonara",
        listOf("тальятелле") to "tagliatelle",
        listOf("неро") to "squid_ink_pasta",
        listOf("ризони") to "orzo_shrimp",
        listOf("пад-тай") to "pad_thai",
        listOf("пад тай") to "pad_thai",
        listOf("пенне") to "pasta_tomato",
        listOf("паста с томат") to "pasta_tomato",
        listOf("рибай") to "ribeye",
        listOf("красная рыба") to "salmon_steak",
        listOf("индейк") to "turkey",
        listOf("бедро") to "chicken_thigh",
        listOf("куриный стейк") to "chicken_vegetables",
        listOf("свинин") to "pork_steak",
        listOf("стейк") to "steak",
        listOf("дорадо") to "dorado",
        listOf("грибы на углях") to "grilled_mushrooms",
        listOf("мятый") to "baked_potatoes",
        listOf("картофель фри") to "fries",
        listOf("дольки") to "potato_wedges",
        listOf("овощи-гриль") to "grilled_vegetables",
        listOf("пюре") to "mashed_potatoes",
        listOf("чизкейк") to "cheesecake",
        listOf("шоколад") to "chocolate_cake",
        listOf("фисташка-малина") to "pistachio_dessert",
        listOf("меренг") to "meringue_roll",
        listOf("джелато") to "gelato",
        listOf("морожен") to "gelato",
        listOf("медовик") to "medovik",
        listOf("сорбет") to "sorbet",
        listOf(" сет") to "sushi_set",
        listOf("запеч", "ролл") to "roll_baked",
        listOf("дракон") to "roll_dragon",
        listOf("калифорни") to "roll_california",
        listOf("филадельфи") to "roll_philadelphia",
        listOf("вега") to "roll_veg",
        listOf("суши", "лосос") to "sushi_salmon",
        listOf("суши", "тунц") to "sushi_tuna",
        listOf("суши", "угр") to "sushi_eel",
        listOf("ролл") to "roll_philadelphia",
        listOf("лосос") to "salmon_steak",
        listOf("пельмен") to "pelmeni",
        listOf("пиво") to "beer",
        listOf("капучино") to "coffee",
        listOf("кофе") to "coffee",
        listOf("зелен", "чай") to "green_tea",
        listOf("чай") to "tea",
        listOf("лимонад") to "lemonade",
        listOf("морс") to "mors",
    )

    private val byCategory: List<Pair<String, String>> = listOf(
        "соус" to "sauce", "десерт" to "dessert", "ролл" to "roll_philadelphia", "суши" to "sushi_salmon",
        "сеты" to "sushi_set", "суп" to "mushroom_soup", "антипасти" to "charcuterie", "паст" to "carbonara",
    )

    fun slugFor(name: String, category: String): String? {
        val n = " " + Fmt.norm(name) + " "
        val c = Fmt.norm(category)
        if (c.contains("вин")) {
            return when {
                listOf("розов", "прованс").any { n.contains(it) } -> "wine_rose"
                listOf("абрау", "игрист", "брют", "просекко", "мейер").any { n.contains(it) } -> "wine_sparkling"
                listOf("бел", "шардоне", "совиньон блан", "рислинг").any { n.contains(it) } -> "wine_white"
                else -> "wine_red"
            }
        }
        rules.firstOrNull { (keys, _) -> keys.all { n.contains(it) } }?.let { return it.second }
        if (n.contains(" бри ") || n.contains(" фета ")) return "cheese_plate"
        return byCategory.firstOrNull { c.contains(it.first) }?.second
    }

    private fun index(context: Context): Set<String> {
        available?.let { return it }
        val list = try { context.assets.list("photos")?.toSet() ?: emptySet() } catch (e: Exception) { emptySet() }
        return list.also { available = it }
    }

    // похожий снимок, пока своего нет
    private val fallback = mapOf(
        "garlic_shrimp" to "panko_shrimp", "squid_stirfry" to "seafood_salad", "cheese_plate" to "charcuterie",
        "pork_steak" to "steak", "sweet_potato_fries" to "fries", "baked_potatoes" to "potato_wedges",
        "meringue_roll" to "dessert", "pistachio_dessert" to "dessert", "vegetable_salad" to "greek_salad",
        "roasted_peppers" to "grilled_vegetables", "salmon_salad" to "seafood_salad",
    )

    private fun resolve(context: Context, slug: String?): String? = when {
        slug == null -> null
        has(context, slug) -> slug
        else -> fallback[slug]?.takeIf { has(context, it) }
    }

    /** Есть ли такой снимок в приложении. */
    fun has(context: Context, slug: String?) = slug != null && "$slug.jpg" in index(context)

    fun load(context: Context, wanted: String?): ImageBitmap? {
        val slug = resolve(context, wanted) ?: return null
        synchronized(cache) { if (cache.containsKey(slug)) return cache[slug] }
        val bmp = try {
            context.assets.open("photos/$slug.jpg").use { BitmapFactory.decodeStream(it) }?.asImageBitmap()
        } catch (e: Exception) { null }
        synchronized(cache) {
            if (cache.size > 24) cache.remove(cache.keys.first())
            cache[slug] = bmp
        }
        return bmp
    }

    /** «Фото: автор, лицензия» — подпись под снимком (условие свободных лицензий). */
    fun credit(context: Context, wanted: String?): String {
        val slug = resolve(context, wanted) ?: return ""
        val c = credits ?: try {
            JSONObject(context.assets.open("photos/credits.json").bufferedReader().use { it.readText() })
        } catch (e: Exception) { JSONObject() }.also { credits = it }
        val o = c.optJSONObject(slug) ?: return ""
        val artist = o.optString("artist").ifBlank { "автор неизвестен" }
        return "Фото: $artist, ${o.optString("license")}, Wikimedia Commons"
    }
}

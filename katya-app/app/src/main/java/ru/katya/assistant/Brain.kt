package ru.katya.assistant

import kotlin.random.Random

/** Что Катя хочет сделать, кроме того чтобы ответить. */
sealed class Action {
    data class Add(val dishId: String, val qty: Int = 1) : Action()
    data class Remove(val dishId: String) : Action()
    object ClearCart : Action()
    object ShowCart : Action()
    object ShowMenu : Action()
    object SendOrder : Action()
    data class CallWaiter(val reason: String) : Action()
    object Bill : Action()
    data class Allergy(val allergen: String) : Action()
    data class Feedback(val text: String) : Action()
}

/** Чего Катя ждёт от гостя после своего вопроса. */
sealed class Pending {
    data class AddDish(val dishId: String) : Pending()
    data class CallWaiter(val reason: String) : Pending()
    object SendOrder : Pending()
    object Feedback : Pending()
}

data class Reply(
    val say: String,
    val dishIds: List<String> = emptyList(),
    val actions: List<Action> = emptyList(),
    val pending: Pending? = null,
    val mood: Mood = Mood.TALKING,
)

/** Состояние разговора за одним столом (одна компания гостей). */
class Session {
    val cart = mutableListOf<CartItem>()
    val sentItems = mutableListOf<CartItem>()
    val allergies = linkedSetOf<String>()
    var pending: Pending? = null
    var lastDishId: String? = null
    var lastRecommended: List<String> = emptyList()
    var lastSay: String = ""
    val offeredPairing = mutableSetOf<String>()
    val history = mutableListOf<Pair<String, String>>() // role to text, для ИИ

    fun cartTotal(): Int = cart.sumOf { it.dish.price * it.qty }
    fun cartCount(): Int = cart.sumOf { it.qty }
}

/**
 * Офлайн-мозг Кати: понимает свободные фразы по ключевым словам.
 * Работает без интернета и без ключей — как запасной вариант для ИИ.
 */
class Brain(private val menu: Menu) {

    private fun pick(vararg v: String) = v[Random.nextInt(v.size)]
    private fun has(t: String, vararg stems: String) = stems.any { t.contains(it) }

    // --- словари ---
    private val yesWords = listOf("да", "давай", "давайте", "конечно", "ага", "угу", "хорошо", "добавь", "добавьте",
        "добавляй", "можно", "ок", "окей", "беру", "буду", "согласен", "согласна", "отлично", "супер", "отправляй", "отправь", "зови", "позови")
    private val noWords = listOf("нет", "не надо", "не нужно", "не хочу", "потом", "не сейчас", "пока нет", "неа", "не стоит")

    private val allergenVocab = linkedMapOf(
        "орех" to "орехи", "арахис" to "орехи", "миндал" to "орехи",
        "глютен" to "глютен", "пшениц" to "глютен", "мук" to "глютен", "хлеб" to "глютен",
        "лактоз" to "молоко", "молок" to "молоко", "молоч" to "молоко",
        "яйц" to "яйцо", "яичн" to "яйцо",
        "морепрод" to "морепродукты", "кревет" to "морепродукты", "мидии" to "морепродукты", "кальмар" to "морепродукты",
        "рыб" to "рыба",
        "мед" to "мёд",
        "гриб" to "грибы",
        "сульфит" to "сульфиты",
    )

    private data class Filter(val title: String, val test: (Dish) -> Boolean)

    private val filters: List<Pair<List<String>, Filter>> = listOf(
        listOf("морепрод") to Filter("морепродуктов") { "морепродукты" in it.allergens },
        listOf("рыб") to Filter("рыбного") { "рыба" in it.tags },
        listOf("мяс", "мясн") to Filter("мясного") { "мясо" in it.tags },
        listOf("салат") to Filter("салатов") { it.category == "Салаты" },
        listOf("суп", "перво", "супчик") to Filter("супов") { it.category == "Супы" },
        listOf("горяч", "второе") to Filter("горячего") { it.category in setOf("Горячее", "Рыба", "Паста") },
        listOf("паст", "макарон") to Filter("пасты") { it.category == "Паста" },
        listOf("десерт", "сладк", "к чаю", "сладен") to Filter("десертов") { "десерт" in it.tags },
        listOf("вин") to Filter("вин") { "вино" in it.tags },
        listOf("пив") to Filter("пива") { "пиво" in it.tags },
        listOf("кофе", "кофейк") to Filter("кофе") { "кофе" in it.tags },
        listOf("чай", "чаек", "чайк") to Filter("чая") { "чай" in it.tags },
        listOf("безалког", "без алког") to Filter("безалкогольного") { "безалкогольное" in it.tags || ("напиток" in it.tags && "алкоголь" !in it.tags) },
        listOf("напит", "попить", "выпить", "пить", "освеж") to Filter("напитков") { "напиток" in it.tags || "алкоголь" in it.tags },
        listOf("алкогол", "покрепче") to Filter("алкоголя") { "алкоголь" in it.tags },
        listOf("вегет", "без мяса", "постн", "веган") to Filter("вегетарианского") { "вегетарианское" in it.tags },
        listOf("остр", "пикант") to Filter("острого") { "острое" in it.tags },
        listOf("легк", "диет", "не тяжел", "полегче", "фигур") to Filter("лёгкого") { "лёгкое" in it.tags },
        listOf("сытн", "голод", "плотн", "поесть") to Filter("сытного") { "сытное" in it.tags },
        listOf("дет", "ребен", "малыш") to Filter("детского") { "детское" in it.tags },
    )

    private val numberWords = mapOf(
        "одну" to 1, "один" to 1, "одно" to 1, "два" to 2, "две" to 2, "пару" to 2, "три" to 3, "четыре" to 4,
        "пять" to 5, "шесть" to 6, "2" to 2, "3" to 3, "4" to 4, "5" to 5, "6" to 6,
    )

    // --- поиск блюд в тексте: жадно, без пересечений ---
    fun findDishes(t: String): List<Dish> {
        data class Hit(val dish: Dish, val start: Int, val end: Int)
        val hits = mutableListOf<Hit>()
        menu.dishes.forEach { d ->
            (d.keys + Fmt.norm(d.name)).forEach { k ->
                if (k.isNotBlank()) {
                    var idx = t.indexOf(k)
                    while (idx >= 0) {
                        hits += Hit(d, idx, idx + k.length)
                        idx = t.indexOf(k, idx + 1)
                    }
                }
            }
        }
        val used = BooleanArray(t.length + 1)
        val result = mutableListOf<Dish>()
        hits.sortedByDescending { it.end - it.start }.forEach { h ->
            val free = (h.start until h.end).none { used[it] }
            if (free) {
                (h.start until h.end).forEach { used[it] = true }
                if (h.dish !in result) result += h.dish
            }
        }
        return result
    }

    private fun startsWithAny(t: String, words: List<String>): Boolean {
        val clean = t.trim().trimStart(',', '.', '!', ' ')
        return words.any { w -> clean == w || clean.startsWith("$w ") || clean.startsWith("$w,") || clean.startsWith("$w.") || clean.startsWith("$w!") }
    }

    private fun qtyIn(t: String): Int {
        val words = t.split(' ', ',', '.', '!', '?')
        for (w in words) numberWords[w]?.let { return it }
        return 1
    }

    private fun allergensIn(t: String): List<String> {
        val found = linkedSetOf<String>()
        val isStatement = has(t, "аллерг", "не ем", "нельзя", "непереносим", "не переношу", "не употребля")
        if (isStatement) {
            // ищем только после ключевой фразы, чтобы не цеплять названия блюд
            allergenVocab.forEach { (stem, canon) -> if (t.contains(stem)) found += canon }
        }
        Regex("без ([а-я]+)").findAll(t).forEach { m ->
            val w = m.groupValues[1]
            allergenVocab.forEach { (stem, canon) -> if (w.startsWith(stem)) found += canon }
        }
        // «медовик» не должен давать аллергию на мёд
        if ("мёд" in found && Regex("(^|[^а-я])мед(?!ов)").find(t) == null) found.remove("мёд")
        return found.toList()
    }

    private fun safeFor(d: Dish, s: Session) = d.allergens.none { it in s.allergies }

    fun dishInfo(d: Dish, full: Boolean = true): String = buildString {
        append(d.name).append(" — ").append(d.description.replaceFirstChar { it.lowercase() }.trimEnd('.')).append(". ")
        if (full) append("В составе: ").append(d.ingredients).append(". ")
        append(if (d.allergens.isEmpty()) "Аллергенов нет. " else "Аллергены: ${d.allergens.joinToString(", ")}. ")
        append("Порция ").append(d.weight).append(", стоит ").append(Fmt.price(d.price)).append(".")
    }

    fun process(raw: String, s: Session): Reply {
        val t = Fmt.norm(raw).replace(Regex("[«»\"]"), "").trim()
        if (t.isBlank()) return Reply("Я вас не расслышала. Повторите, пожалуйста?", mood = Mood.TALKING)

        val dishes = findDishes(t)
        val pending = s.pending

        // 1) Отзыв после счёта — сохраняем любые слова гостя
        if (pending is Pending.Feedback) {
            if (startsWithAny(t, noWords) && t.length < 12) {
                return Reply(pick("Хорошо! Спасибо, что пришли к нам. Ждём вас снова!", "Поняла. Хорошего вечера и до встречи!"), mood = Mood.HAPPY)
            }
            return Reply(
                pick("Спасибо большое! Я обязательно передам это управляющему.", "Спасибо, что поделились! Ваш отзыв увидит владелец ресторана."),
                actions = listOf(Action.Feedback(raw)), mood = Mood.HAPPY,
            )
        }

        // 2) Аллергии — запоминаем и сразу помогаем
        val allergens = allergensIn(t)
        if (allergens.isNotEmpty() && (dishes.isEmpty() || has(t, "аллерг", "не ем", "нельзя", "непереносим", "не переношу", "не употребля"))) {
            val newOnes = allergens.filter { it !in s.allergies }
            s.allergies.addAll(allergens)
            val badInCart = s.cart.filter { c -> c.dish.allergens.any { it in allergens } }
            val warn = if (badInCart.isNotEmpty())
                " Обратите внимание: в заказе есть ${badInCart.joinToString(", ") { it.dish.name }} — там это есть. Убрать?"
            else ""
            val safe = menu.dishes.filter { safeFor(it, s) && "популярное" in it.tags }.take(3)
            return Reply(
                "Запомнила: ${allergens.joinToString(", ")} — исключаю. Буду предупреждать и предлагать только подходящие блюда." +
                    (if (warn.isEmpty() && safe.isNotEmpty()) " Например, можно ${safe.joinToString(", ") { it.name }}." else warn),
                dishIds = if (warn.isEmpty()) safe.map { it.id } else badInCart.map { it.dish.id },
                actions = newOnes.map { Action.Allergy(it) },
            )
        }

        // 3) Ответ на вопрос Кати «да / нет»
        if (pending != null && dishes.isEmpty()) {
            if (startsWithAny(t, yesWords)) return acceptPending(pending, s)
            if (startsWithAny(t, noWords)) {
                return Reply(when (pending) {
                    is Pending.AddDish -> pick("Хорошо, не добавляю. Хотите, подскажу что-то другое?", "Поняла. Если захотите — скажите.")
                    is Pending.SendOrder -> "Хорошо, подождём. Можно ещё что-нибудь выбрать."
                    is Pending.CallWaiter -> "Хорошо. Если понадоблюсь — нажмите на меня."
                    is Pending.Feedback -> "Хорошо!"
                }, mood = Mood.TALKING)
            }
        }

        // 4) Вызов официанта, счёт, бытовые просьбы
        if (has(t, "официант", "позовите", "позови", "позвать", "живого человека", "менеджер", "администратор")) {
            val reason = if (has(t, "менеджер", "администратор")) "Гости просят менеджера" else "Гости зовут официанта"
            return Reply(pick("Уже зову! Официант подойдёт к вам в ближайшую минуту.", "Конечно, позвала официанта — сейчас подойдёт."),
                actions = listOf(Action.CallWaiter(reason)))
        }
        if (has(t, "счет", "рассчита", "расплат", "оплат", "чек ", "закрыть стол") || t.endsWith("чек")) {
            return Reply(
                "Передала официанту — счёт сейчас принесут. А пока скажите, как вам у нас сегодня? Мне очень важно ваше мнение.",
                actions = listOf(Action.Bill), pending = Pending.Feedback,
            )
        }
        val service = listOf(
            listOf("салфет") to "Принести салфетки",
            listOf("прибор", "вилк", "нож", "ложк", "палочк") to "Принести / поменять приборы",
            listOf("стульчик", "детский стул") to "Нужен детский стульчик",
            listOf("плед") to "Принести плед",
            listOf("зарядк") to "Нужна зарядка для телефона",
            listOf("убрать со стола", "убрать посуд", "унести посуд") to "Убрать со стола",
            listOf("воды", "вода", "водичк", "воду") to "Принести воду",
            listOf("соус", "соль", "перец", "кетчуп", "лед") to "Просьба: ${raw.trim()}",
        )
        if (dishes.isEmpty()) {
            for ((stems, what) in service) if (has(t, *stems.toTypedArray())) {
                return Reply(pick("Сейчас передам официанту!", "Хорошо, официант уже знает и скоро принесёт."),
                    actions = listOf(Action.CallWaiter(what)))
            }
        }

        // 5) Заказ: показать, отправить, очистить, убрать
        if (has(t, "что в заказе", "мой заказ", "что я заказал", "что мы заказали", "что выбрали", "итого", "сколько всего", "сколько выходит", "покажи заказ", "корзин")) {
            return cartSummary(s, offerSend = true)
        }
        if (has(t, "отправ", "оформ", "подтверж", "это все", "больше ничего", "заказываем", "заказ готов", "передай официант",
                "весь заказ", "все заказал", "сделал заказ", "заказ сделал", "сделали заказ") || t == "все" || t == "всё") {
            if (s.cart.isEmpty()) return Reply("Пока в заказе ничего нет. Давайте что-нибудь выберем? Могу посоветовать.")
            return Reply(
                "Отправляю официанту: ${cartLine(s)}. Он подойдёт, всё уточнит, и только после этого заказ уйдёт на кухню.",
                actions = listOf(Action.SendOrder), mood = Mood.HAPPY,
            )
        }
        if (has(t, "очист", "отмени все", "убери все", "удали все", "начать заново", "сначала")) {
            return Reply("Очистила заказ. Начнём заново?", actions = listOf(Action.ClearCart))
        }
        if (has(t, "убер", "удали", "не надо", "отмени", "убрать") && dishes.isNotEmpty()) {
            val inCart = dishes.filter { d -> s.cart.any { it.dish.id == d.id } }
            if (inCart.isEmpty()) return Reply("Этого нет в заказе. ${if (s.cart.isEmpty()) "Заказ пока пуст." else "Сейчас там: ${cartLine(s)}."}")
            return Reply("Убрала ${inCart.joinToString(", ") { it.name }}.", actions = inCart.map { Action.Remove(it.id) })
        }

        // 6) Блюда названы
        if (dishes.isNotEmpty()) {
            val wantsAdd = has(t, "хочу", "буду", "закаж", "давай", "возьм", "добав", "принес", "принеси", "мне ", "нам ", "беру", "можно", "еще")
            val wantsInfo = has(t, "состав", "из чего", "что в ", "что такое", "аллерг", "сколько стоит", "цена", "стоит", "расскаж", "какой", "какая", "какое", "острый", "острая", "вкусн", "порция", "грамм", "что за")
            val d = dishes.first()
            s.lastDishId = d.id
            if (wantsAdd && !wantsInfo) return addDishes(dishes, qtyIn(t), s)
            if (has(t, "истори", "интересн")) {
                return Reply("${d.story} ${pick("Добавить в заказ?", "Хотите попробовать?")}", dishIds = listOf(d.id), pending = Pending.AddDish(d.id))
            }
            if (has(t, "аллерг")) {
                val a = if (d.allergens.isEmpty()) "В ${d.name.lowercase()} аллергенов нет." else "В блюде «${d.name}» есть: ${d.allergens.joinToString(", ")}."
                return Reply("$a Состав: ${d.ingredients}.", dishIds = listOf(d.id), pending = Pending.AddDish(d.id))
            }
            if (has(t, "сколько стоит", "цена", "стоит") && dishes.size > 1) {
                return Reply(dishes.joinToString(". ") { "${it.name} — ${Fmt.price(it.price)}" } + ".", dishIds = dishes.map { it.id })
            }
            val warn = d.allergens.filter { it in s.allergies }
            val warnText = if (warn.isNotEmpty()) " Осторожно: тут есть ${warn.joinToString(", ")}." else ""
            val story = if (has(t, "расскаж", "что такое", "что за") && d.story.isNotBlank()) " ${d.story}" else ""
            return Reply(dishInfo(d) + story + warnText + " " + pick("Добавить в заказ?", "Добавим?", "Записать вам?"),
                dishIds = listOf(d.id), pending = Pending.AddDish(d.id))
        }

        // 7) Повторить
        if (has(t, "повтори", "еще раз", "не расслыш", "не понял")) {
            return Reply(if (s.lastSay.isNotBlank()) s.lastSay else "Я Катя! Помогу выбрать блюда и оформить заказ.")
        }

        // 8) Знакомство и вежливость
        if (has(t, "как тебя зовут", "кто ты", "ты кто", "ты робот", "ты человек")) {
            return Reply("Я Катя — помощница официанта. Расскажу о любом блюде, помогу выбрать и передам заказ официанту.", mood = Mood.HAPPY)
        }
        if (has(t, "что ты умеешь", "что умеешь", "помоги", "помощь", "как это работает", "как пользоваться")) {
            return Reply(capabilities(), mood = Mood.HAPPY)
        }
        if (has(t, "спасибо", "благодар")) {
            return Reply(pick("Пожалуйста! Обращайтесь.", "Всегда рада помочь!", "С удовольствием!"), mood = Mood.HAPPY)
        }
        if (has(t, "привет", "здравств", "добрый день", "добрый вечер", "доброе утро", "хай")) {
            return Reply(pick("Здравствуйте! Я Катя. Подсказать, что у нас сегодня самое вкусное?", "Привет! Чем могу помочь — посоветовать блюдо или рассказать о меню?"),
                mood = Mood.HAPPY)
        }
        val matched = filters.filter { (stems, _) -> stems.any { t.contains(it) } }.map { it.second }
        if (matched.isEmpty() && has(t, "меню", "что есть", "что у вас есть", "ассортимент", "покажи все")) {
            return Reply("Открыла меню. Листайте, а если что-то заинтересует — спросите меня.", actions = listOf(Action.ShowMenu))
        }

        // 9) Рекомендации
        val wantsReco = has(t, "посовет", "рекоменд", "предлож", "что вкусн", "что попроб", "популяр", "хит", "топ", "чаще", "выбрать",
            "не знаю что", "подскаж", "что-нибудь", "что нибудь", "чего-нибудь", "чего нибудь", "что взять", "фирмен", "лучш", "хочу", "есть ли", "какие", "какое", "какой")
        if (matched.isNotEmpty() || wantsReco) return recommend(matched, s)

        // 10) Не поняла — предлагаем официанта
        return Reply(
            pick("Простите, я не совсем поняла. Позвать официанта?", "Кажется, я не разобрала. Позвать официанта, чтобы он помог?"),
            pending = Pending.CallWaiter("Гость задал вопрос, на который Катя не ответила: «${raw.trim()}»"),
            mood = Mood.THINKING,
        )
    }

    fun capabilities() = "Я могу рассказать о любом блюде — состав, аллергены, цену и историю. " +
        "Посоветую мясное, рыбное, вино или десерт, соберу заказ и передам официанту. " +
        "Ещё могу позвать официанта или попросить счёт. Просто нажмите на меня и скажите!"

    fun greeting() = pick(
        "Добрый день! Я Катя, ваша помощница. Могу рассказать о блюдах, посоветовать, что попробовать, и передать заказ официанту. Нажмите на меня, когда будете готовы!",
        "Здравствуйте и добро пожаловать! Меня зовут Катя. Подсказать, что у нас сегодня особенно вкусное? Просто нажмите на кнопку микрофона и спросите.",
    )

    private fun recommend(filtersUsed: List<Filter>, s: Session): Reply {
        var pool = menu.dishes.filter { d -> filtersUsed.all { it.test(d) } }
        if (pool.isEmpty() && filtersUsed.size > 1) pool = menu.dishes.filter { d -> filtersUsed.any { it.test(d) } }
        val safePool = pool.filter { safeFor(it, s) }
        val excludedByAllergy = pool.size - safePool.size
        if (safePool.isEmpty()) {
            return Reply(
                if (pool.isNotEmpty()) "К сожалению, всё подходящее содержит ${s.allergies.joinToString(", ")}. Позвать официанта — он подскажет, что может сделать кухня?"
                else "Такого у нас, к сожалению, нет. Позвать официанта, чтобы он подсказал?",
                pending = Pending.CallWaiter("Гости ищут блюдо, которого нет в меню"),
            )
        }
        val sorted = safePool.sortedByDescending { if ("популярное" in it.tags) 1 else 0 }
        val top = (sorted.take(2) + sorted.drop(2).shuffled().take(1)).distinct()
        s.lastRecommended = top.map { it.id }
        val what = if (filtersUsed.isEmpty()) pick("Наши хиты", "Гости чаще всего берут", "Я бы посоветовала") else
            pick("Из ${filtersUsed.first().title} советую", "Из ${filtersUsed.first().title} гости любят", "Из ${filtersUsed.first().title} рекомендую")
        val first = top.first()
        val text = buildString {
            append(what).append(": ")
            append(top.joinToString("; ") { "${it.name} за ${Fmt.price(it.price)}" }).append(". ")
            append("${first.name} — ${first.description.replaceFirstChar { it.lowercase() }.trimEnd('.')}. ")
            if (excludedByAllergy > 0) append("Блюда с ${s.allergies.joinToString(", ")} я убрала. ")
            append(pick("Что-то из этого добавить?", "Что вам больше нравится?", "Какое добавим?"))
        }
        return Reply(text, dishIds = top.map { it.id }, pending = Pending.AddDish(first.id))
    }

    private fun addDishes(dishes: List<Dish>, qty: Int, s: Session): Reply {
        val risky = dishes.filter { !safeFor(it, s) }
        if (risky.isNotEmpty()) {
            val d = risky.first()
            val bad = d.allergens.filter { it in s.allergies }
            return Reply("Минутку: в «${d.name}» есть ${bad.joinToString(", ")}, а вы говорили, что вам это нельзя. Всё равно добавить?",
                dishIds = listOf(d.id), pending = Pending.AddDish(d.id), mood = Mood.THINKING)
        }
        val q = if (dishes.size == 1) qty else 1
        val names = dishes.joinToString(", ") { if (q > 1) "${it.name} × $q" else it.name }
        // допродажа: предложить пару к первому блюду (один раз)
        val pair = dishes.firstNotNullOfOrNull { d ->
            d.pairWith?.let { menu.byId[it] }?.takeIf { p ->
                d.id !in s.offeredPairing && s.cart.none { it.dish.id == p.id } && dishes.none { it.id == p.id } && safeFor(p, s)
            }?.also { s.offeredPairing += d.id }
        }
        val tail = if (pair != null)
            " ${pick("К этому отлично подойдёт", "Очень советую к нему", "Идеальная пара —")} ${pair.name.lowercase().replaceFirstChar { it.uppercase() }}, ${Fmt.price(pair.price)}. Добавить?"
        else " ${pick("Что-нибудь ещё?", "Что-то ещё?", "Хотите что-нибудь к этому?")}"
        return Reply(
            "${pick("Добавила", "Записала", "Отлично, добавила")}: $names.$tail",
            dishIds = listOfNotNull(pair?.id),
            actions = dishes.map { Action.Add(it.id, q) },
            pending = if (pair != null) Pending.AddDish(pair.id) else null,
            mood = Mood.HAPPY,
        )
    }

    private fun acceptPending(p: Pending, s: Session): Reply = when (p) {
        is Pending.AddDish -> menu.byId[p.dishId]?.let { d ->
            // согласие после предупреждения об аллергене — добавляем без повторного вопроса
            val pair = d.pairWith?.let { menu.byId[it] }?.takeIf { pr ->
                d.id !in s.offeredPairing && s.cart.none { it.dish.id == pr.id } && safeFor(pr, s)
            }?.also { s.offeredPairing += d.id }
            Reply(
                "${pick("Добавила", "Готово, записала")}: ${d.name}." + (pair?.let { " А к нему советую ${it.name.lowercase()}. Добавить?" } ?: " Что-нибудь ещё?"),
                dishIds = listOfNotNull(pair?.id),
                actions = listOf(Action.Add(d.id)),
                pending = pair?.let { Pending.AddDish(it.id) },
                mood = Mood.HAPPY,
            )
        } ?: Reply("Что добавить?")
        is Pending.CallWaiter -> Reply("Зову официанта — он скоро подойдёт.", actions = listOf(Action.CallWaiter(p.reason)))
        is Pending.SendOrder -> Reply(
            "Отправила официанту! Он подойдёт, уточнит детали, и заказ уйдёт на кухню.",
            actions = listOf(Action.SendOrder), mood = Mood.HAPPY,
        )
        is Pending.Feedback -> Reply("Спасибо!")
    }

    fun cartLine(s: Session) = s.cart.joinToString(", ") { if (it.qty > 1) "${it.dish.name} × ${it.qty}" else it.dish.name }

    private fun cartSummary(s: Session, offerSend: Boolean): Reply {
        if (s.cart.isEmpty()) return Reply("Пока в заказе пусто. Подсказать что-нибудь?", actions = listOf(Action.ShowCart))
        val n = s.cartCount()
        return Reply(
            "В заказе $n ${Fmt.plural(n, "позиция", "позиции", "позиций")}: ${cartLine(s)}. Всего ${Fmt.price(s.cartTotal())}." +
                if (offerSend) " Отправить официанту?" else "",
            actions = listOf(Action.ShowCart),
            pending = if (offerSend) Pending.SendOrder else null,
        )
    }
}

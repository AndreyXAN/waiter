package ru.katya.assistant

import android.app.Application
import android.os.Handler
import android.os.Looper
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.ByteArrayOutputStream

data class ChatMsg(
    val id: Long,
    val fromKatya: Boolean,
    val text: String,
    val dishIds: List<String> = emptyList(),
    val system: Boolean = false,
)

/** Шаг разговора с сервером (как у платы на столе). */
enum class Phase { IDLE, WAIT_READY, LISTENING, WAIT_REPLY }

/**
 * Два режима:
 *  • сервер (есть адрес и ключ стола): Катя с сервера — распознавание и голос Яндекса, YandexGPT,
 *    настоящее меню ресторана, заявки уходят в приложение официанта;
 *  • офлайн-демо: встроенное меню, голос и распознавание самого планшета.
 */
class KatyaViewModel(app: Application) : AndroidViewModel(app), VoiceEvents, ServerEvents {

    val menu: Menu = Menu.load(app)
    private val brain = Brain(menu)
    private val store = SettingsStore(app)
    private var session = Session()
    private var voice: Voice? = null
    private var msgId = 0L
    private val main = Handler(Looper.getMainLooper())

    // --- состояние для экрана ---
    var settings by mutableStateOf(store.load())
        private set
    private var localMood by mutableStateOf(Mood.IDLE)
    var speaking by mutableStateOf(false)
        private set
    var listening by mutableStateOf(false)
        private set
    var thinking by mutableStateOf(false)
        private set
    var micLevel by mutableFloatStateOf(0f)
        private set
    var partial by mutableStateOf("")
        private set
    var wordPulse by mutableIntStateOf(0)
        private set
    var happyPulse by mutableIntStateOf(0)
        private set
    var trayEmoji by mutableStateOf<String?>(null)
        private set
    var notice by mutableStateOf<String?>(null)
    var showMenu by mutableStateOf(false)
    var showCart by mutableStateOf(false)
    var showSettings by mutableStateOf(false)
    var ttsOk by mutableStateOf(true)
        private set
    var serverConnected by mutableStateOf(false)
        private set
    var serverStatus by mutableStateOf("")
        private set
    var phase by mutableStateOf(Phase.IDLE)
        private set
    val messages = mutableStateListOf<ChatMsg>()
    val cart = mutableStateListOf<CartItem>()
    val requests = mutableStateListOf<WaiterRequest>()
    val allergies = mutableStateListOf<String>()
    /** Блюда, которые Катя сейчас показывает с фото (Нравится / Не нравится). */
    val showcase = mutableStateListOf<ShowDish>()
    var showIndex by mutableIntStateOf(0)
        private set

    val serverMode get() = settings.serverMode

    /** Настроение Кати для анимации. */
    val mood: Mood
        get() = if (!serverMode) localMood else when {
            phase == Phase.LISTENING -> Mood.LISTENING
            speaking -> if (happyUntil > System.currentTimeMillis()) Mood.HAPPY else Mood.TALKING
            phase == Phase.WAIT_READY || phase == Phase.WAIT_REPLY -> Mood.THINKING
            else -> Mood.IDLE
        }
    private var happyUntil = 0L

    private var autoListenNext = false
    private var greeted = false
    private var moodJob: Job? = null

    // ---------- серверный режим ----------
    private val server = ServerClient(this)
    private val player = VoicePlayer(
        onStart = { speaking = true },
        onIdle = { speaking = false },
    )
    private val mic = MicRecorder { pcm, rms ->
        server.sendAudio(pcm)
        main.post { micLevel = (micLevel * 0.5f + (rms * 8f).coerceIn(0f, 1f) * 0.5f) }
    }
    private val audioBuf = ByteArrayOutputStream()
    private var audioRate = 16000
    private var convoMode = false
    private var greetNext = true
    private var lastTextSent = ""
    private var listenJob: Job? = null
    private var waitJob: Job? = null

    init {
        if (serverMode) {
            connectServer()
            messages += ChatMsg(++msgId, true, "Здравствуйте! Я Катя. Нажмите на меня или на микрофон — и спрашивайте что угодно о меню.")
        }
    }

    /** Громкость голоса Кати прямо сейчас (для губ). -1 — точной громкости нет. */
    fun voiceLevel(): Float = if (serverMode) player.level() else -1f

    fun attachVoice(v: Voice) {
        voice = v
        v.rate = settings.speechRate
        v.voiceName = store.voiceName()
    }

    fun detachVoice() { voice = null }

    // ===================== ввод гостя =====================

    fun onMicTap() {
        if (serverMode) { serverMicTap(); return }
        val v = voice ?: return
        if (listening) { v.stopListening(); return }
        if (speaking) v.stopSpeaking()
        autoListenNext = false
        v.startListening()
    }

    fun onUserText(raw: String, showBubble: Boolean = true) {
        val text = raw.trim()
        if (text.isEmpty()) return
        if (serverMode) { serverText(text); return }
        partial = ""
        if (showBubble) messages += ChatMsg(++msgId, false, text)
        session.history += "user" to text
        markThinking(true)
        viewModelScope.launch {
            delay(350) // чтобы было видно, что Катя «подумала»
            val reply = brain.process(text, session)
            markThinking(false)
            applyReply(reply)
        }
    }

    /** Кнопка «+» на карточке блюда (офлайн-меню). */
    fun quickAdd(dishId: String) {
        val d = menu.byId[dishId] ?: return
        applyReply(brain.process("хочу ${d.name}", session))
    }

    fun askAbout(dishId: String) {
        val d = menu.byId[dishId] ?: return
        showMenu = false
        onUserText("Расскажи про ${d.name}")
    }

    fun changeQty(dishId: String, delta: Int) {
        val i = cart.indexOfFirst { it.dish.id == dishId }
        if (i < 0) return
        val q = cart[i].qty + delta
        if (q <= 0) cart.removeAt(i) else cart[i] = cart[i].copy(qty = q)
        syncCart()
    }

    fun sendOrderFromUi() {
        if (cart.isEmpty()) return
        applyReply(Reply(
            "Отправила официанту! Он подойдёт, уточнит заказ, и только после этого всё уйдёт на кухню.",
            actions = listOf(Action.SendOrder), mood = Mood.HAPPY,
        ))
        showCart = false
    }

    fun menuFromUi() { if (serverMode) onUserText("Что есть в меню?") else showMenu = true }

    fun callWaiterFromUi() {
        if (serverMode) { onUserText("Позовите официанта, пожалуйста"); return }
        applyReply(Reply("Позвала официанта — он уже идёт к вам!", actions = listOf(Action.CallWaiter("Гости зовут официанта"))))
    }

    fun billFromUi() {
        if (serverMode) { onUserText("Принесите, пожалуйста, счёт"); return }
        applyReply(Reply(
            "Попросила официанта принести счёт. А пока — как вам у нас сегодня? Мне очень важно ваше мнение.",
            actions = listOf(Action.Bill), pending = Pending.Feedback,
        ))
    }

    fun recommendFromUi() = onUserText("Что посоветуешь?")

    // ===================== фото блюда: Нравится / Не нравится =====================

    private fun showDishes(list: List<ShowDish>) {
        if (list.isEmpty()) return
        showcase.clear()
        showcase.addAll(list)
        showIndex = 0
    }

    private fun showMenuDishes(ids: List<String>) = showDishes(ids.mapNotNull { menu.byId[it] }.map {
        ShowDish(it.id, it.name, it.price, it.category, Photos.slugFor(it.name, it.category))
    })

    private fun nextShown() {
        if (showIndex + 1 < showcase.size) showIndex++ else { showcase.clear(); showIndex = 0 }
    }

    fun closeShowcase() { showcase.clear(); showIndex = 0 }

    fun likeShown() {
        val d = showcase.getOrNull(showIndex) ?: return
        val dish = if (serverMode) Dish(
            id = d.id, name = d.name, category = d.category, emoji = guessEmoji(d.name) ?: "🍽️",
            price = d.price ?: 0, weight = "", description = "", ingredients = "", allergens = emptyList(),
            tags = emptyList(), story = "", pairWith = null, keys = emptyList(),
        ) else menu.byId[d.id]
        if (dish != null) {
            val i = cart.indexOfFirst { it.dish.id == dish.id }
            if (i >= 0) cart[i] = cart[i].copy(qty = cart[i].qty + 1) else cart += CartItem(dish, 1)
            syncCart()
            trayEmoji = dish.emoji
            happyUntil = System.currentTimeMillis() + 1500
            happyPulse++
            notice = "👍 ${dish.name} — в заказе. Когда всё выберете, скажите: «Всё, я сделал весь заказ»."
        }
        nextShown()
    }

    fun dislikeShown() = nextShown()

    /** Кнопка «Отправить официанту» в окне заказа. */
    fun sendCartFromUi() {
        if (cart.isEmpty()) return
        showCart = false
        if (serverMode) onUserText("Всё, я сделал весь заказ") else sendOrderFromUi()
    }

    // ===================== сервер Кати =====================

    private fun tableNo(): Int = settings.table.trim().toIntOrNull() ?: 0

    private fun connectServer() {
        val s = settings
        if (!s.serverMode) { server.disconnect(); serverConnected = false; return }
        server.connect(s.serverUrl, s.deviceKey, JSONObject().put("type", "hello").put("role", "device").put("table", tableNo()))
    }

    private fun startJson(followup: Boolean): JSONObject {
        val o = JSONObject().put("type", "start").put("table", tableNo()).put("rate", 16000)
        if (followup) o.put("followup", true)
        else o.put("conversation", true).put("greet", greetNext)
        return o
    }

    private fun serverMicTap() {
        if (!serverConnected) { notice = serverStatus.ifBlank { "Нет связи с сервером Кати" }; connectServer(); return }
        when {
            phase == Phase.LISTENING -> {             // гость нажал, пока Катя слушает: закончить разговор
                server.send(JSONObject().put("type", "cancel").put("end", true))
                finishDialog()
            }
            speaking && convoMode -> {                // перебили Катю: замолкает и слушает
                player.stop()
                server.send(JSONObject().put("type", "cancel"))
                followUp()
            }
            phase != Phase.IDLE || speaking -> {
                player.stop()
                server.send(JSONObject().put("type", "cancel").put("end", true))
                finishDialog()
            }
            else -> {
                player.stop()
                convoMode = true
                phase = Phase.WAIT_READY
                partial = ""
                server.send(startJson(followup = false))
                greetNext = false
                armWaitTimeout()
            }
        }
    }

    private fun serverText(text: String) {
        if (!serverConnected) { notice = "Нет связи с сервером Кати"; connectServer(); return }
        if (phase != Phase.IDLE || speaking) {
            player.stop()
            server.send(JSONObject().put("type", "cancel").put("end", true))
            stopMic()
        }
        convoMode = false
        lastTextSent = text
        messages += ChatMsg(++msgId, false, text)
        phase = Phase.WAIT_REPLY
        server.send(JSONObject().put("type", "text").put("table", tableNo()).put("text", text))
        armWaitTimeout()
    }

    private fun followUp() {
        phase = Phase.WAIT_READY
        partial = ""
        server.send(startJson(followup = true))
        armWaitTimeout()
    }

    private fun finishDialog() {
        convoMode = false
        stopMic()
        waitJob?.cancel()
        phase = Phase.IDLE
        partial = ""
    }

    private fun startMic() {
        if (phase != Phase.WAIT_READY) return
        if (!mic.start()) {
            notice = "Микрофон не включился"
            server.send(JSONObject().put("type", "end"))
            finishDialog()
            return
        }
        phase = Phase.LISTENING
        listening = true
        listenJob?.cancel()
        listenJob = viewModelScope.launch {
            delay(12_000)          // дольше одной фразы не слушаем
            if (phase == Phase.LISTENING) {
                server.send(JSONObject().put("type", "end"))
                stopMic()
                phase = Phase.WAIT_REPLY
            }
        }
    }

    private fun stopMic() {
        listenJob?.cancel()
        mic.stop()
        listening = false
        micLevel = 0f
    }

    private fun armWaitTimeout() {
        waitJob?.cancel()
        waitJob = viewModelScope.launch {
            delay(40_000)
            if (phase == Phase.WAIT_READY || phase == Phase.WAIT_REPLY) {
                notice = "Сервер не ответил вовремя"
                finishDialog()
            }
        }
    }

    override fun onServerState(connected: Boolean, message: String) {
        serverConnected = connected
        serverStatus = message
        if (connected && cart.isNotEmpty()) syncCart()
        if (!connected && phase != Phase.IDLE) finishDialog()
    }

    override fun onAuthFailed() {
        serverConnected = false
        serverStatus = "Ключ стола не подошёл"
        notice = "Сервер не принял ключ стола. Проверьте ключ в настройках (долгое нажатие на «Катя»)."
        finishDialog()
    }

    override fun onServerAudio(chunk: ByteArray) { audioBuf.write(chunk) }

    override fun onServerJson(m: JSONObject) {
        when (m.optString("type")) {
            "ready" -> if (phase == Phase.WAIT_READY) player.whenIdle { startMic() }
            "partial" -> partial = m.optString("text")
            "final" -> {
                partial = m.optString("text")
                stopMic()
                if (phase == Phase.LISTENING) phase = Phase.WAIT_REPLY
            }
            "silence" -> {
                stopMic()
                if (phase == Phase.LISTENING) phase = Phase.WAIT_REPLY
            }
            "reply" -> onServerReply(m)
            "say" -> addKatya(m.optString("text"))
            "audio_start" -> { audioBuf.reset(); audioRate = m.optInt("rate", 16000) }
            "audio_end" -> {
                val pcm = audioBuf.toByteArray()
                audioBuf.reset()
                if (pcm.isNotEmpty()) player.play(pcm, audioRate)
                if (!convoMode && phase == Phase.WAIT_REPLY) player.whenIdle { if (!convoMode) finishDialog() }
            }
            "turn_end" -> {
                val next = m.optString("next")
                player.whenIdle {
                    if (next == "listen" && convoMode && phase != Phase.IDLE) followUp() else finishDialog()
                }
            }
            "announce" -> {                          // официант посадил новых гостей
                messages.clear(); allergies.clear(); requests.clear()
                trayEmoji = null
                addKatya(m.optString("text"))
                happyUntil = System.currentTimeMillis() + 2500
                happyPulse++
            }
            "seat_done", "new_guests_done" -> notice = "Память стола очищена: новые гости"
            "error" -> {
                val where = m.optString("where")
                if (where == "auth") { onAuthFailed(); return }
                notice = m.optString("message").ifBlank { "Ошибка сервера" }
                if (where != "tts") { stopMic(); player.whenIdle { finishDialog() } }
            }
        }
    }

    private fun onServerReply(m: JSONObject) {
        waitJob?.cancel()
        stopMic()
        if (phase == Phase.LISTENING || phase == Phase.WAIT_READY) phase = Phase.WAIT_REPLY
        partial = ""
        val heard = m.optString("heard")
        if (heard.isNotBlank() && !(heard == lastTextSent && !convoMode)) messages += ChatMsg(++msgId, false, heard)
        lastTextSent = ""
        addKatya(m.optString("text"))
        val actions = m.optJSONArray("actions")
        var sent = false
        if (actions != null) for (i in 0 until actions.length()) {
            val a = actions.optJSONObject(i) ?: continue
            val type = a.optString("type")
            if (type == "suggest_waiter" || type.isBlank()) continue
            val what = a.optString("text").ifBlank { requestLabel(type) }
            messages += ChatMsg(++msgId, true, "✓ Передала официанту: $what", system = true)
            requests.add(0, WaiterRequest(type, what, delivered = true))
            sent = true
        }
        if (sent) {
            happyUntil = System.currentTimeMillis() + 2500
            happyPulse++
        }
        m.optJSONObject("memory")?.optJSONArray("allergens")?.let { arr ->
            allergies.clear()
            for (i in 0 until arr.length()) allergies += arr.optString(i)
        }
        // блюдо на поднос: ищем знакомое блюдо в ответе (для красоты, эмодзи по разделу)
        trayEmoji = guessEmoji(m.optString("text")) ?: trayEmoji
        if (m.optString("intent") == "cart_order") {
            cart.clear()          // сервер отправил корзину официанту
            session.cart.clear()
            closeShowcase()
        } else {
            val ds = m.optJSONArray("dishes")
            if (ds != null && ds.length() > 0) showDishes((0 until ds.length()).mapNotNull { i ->
                val o = ds.optJSONObject(i) ?: return@mapNotNull null
                val name = o.optString("name")
                val cat = o.optString("category")
                ShowDish(o.optString("id"), name, if (o.has("price") && !o.isNull("price")) o.optInt("price") else null,
                    cat, Photos.slugFor(name, cat))
            })
        }
        if (!m.optBoolean("audio", true) && !convoMode) finishDialog()
        while (messages.size > 80) messages.removeAt(0)
    }

    private fun requestLabel(type: String) = when (type) {
        "call_waiter" -> "позвать официанта"
        "bill" -> "принести счёт"
        "order" -> "заказ"
        "review" -> "отзыв гостей"
        else -> type
    }

    private fun guessEmoji(text: String): String? {
        val t = Fmt.norm(text)
        val map = listOf(
            listOf("стейк", "говядин", "мяс", "шашлык", "рибай") to "🥩",
            listOf("рыб", "лосос", "форел", "судак", "дорадо", "сибас") to "🐟",
            listOf("суп", "борщ", "солянк", "уха") to "🍲",
            listOf("салат") to "🥗",
            listOf("паст", "спагетт") to "🍝",
            listOf("пицц") to "🍕",
            listOf("десерт", "торт", "чизкейк", "мороженое", "медовик") to "🍰",
            listOf("вино") to "🍷",
            listOf("пиво") to "🍺",
            listOf("кофе", "капучино", "латте") to "☕",
            listOf("чай") to "🫖",
            listOf("курин", "цыпл") to "🍗",
            listOf("пельмен", "вареник", "хинкал") to "🥟",
        )
        return map.firstOrNull { (keys, _) -> keys.any { t.contains(it) } }?.second
    }

    private fun addKatya(text: String) {
        if (text.isBlank()) return
        messages += ChatMsg(++msgId, true, text)
    }

    // ===================== офлайн-ответ =====================

    private fun applyReply(r: Reply) {
        session.pending = r.pending
        for (a in r.actions) applyAction(a)
        val show = r.dishIds.filter { menu.byId.containsKey(it) }
        messages += ChatMsg(++msgId, true, r.say, show)
        if (r.actions.any { it is Action.SendOrder }) closeShowcase() else showMenuDishes(show)
        while (messages.size > 80) messages.removeAt(0)
        (show.firstOrNull() ?: (r.actions.firstOrNull { it is Action.Add } as? Action.Add)?.dishId)
            ?.let { trayEmoji = menu.byId[it]?.emoji }
        session.lastSay = r.say
        session.history += "assistant" to r.say
        if (session.history.size > 30) session.history.subList(0, session.history.size - 30).clear()
        if (r.mood == Mood.HAPPY) happyPulse++
        autoListenNext = r.pending != null && settings.autoListen
        say(r.say, r.mood)
    }

    private fun applyAction(a: Action) {
        when (a) {
            is Action.Add -> {
                val d = menu.byId[a.dishId] ?: return
                val i = cart.indexOfFirst { it.dish.id == d.id }
                if (i >= 0) cart[i] = cart[i].copy(qty = cart[i].qty + a.qty) else cart += CartItem(d, a.qty)
                syncCart()
            }
            is Action.Remove -> { cart.removeAll { it.dish.id == a.dishId }; syncCart() }
            Action.ClearCart -> { cart.clear(); syncCart() }
            Action.ShowCart -> showCart = true
            Action.ShowMenu -> showMenu = true
            Action.SendOrder -> {
                if (cart.isEmpty()) return
                val items = cart.toList()
                session.sentItems += items
                cart.clear(); syncCart()
                sendRequest(WaiterRequest("order", "Предзаказ: ${items.sumOf { it.qty }} поз. на ${Fmt.price(items.sumOf { it.dish.price * it.qty })}", items,
                    comment = if (allergies.isEmpty()) "" else "Аллергии: ${allergies.joinToString(", ")}"))
            }
            is Action.CallWaiter -> sendRequest(WaiterRequest("waiter", a.reason))
            Action.Bill -> sendRequest(WaiterRequest("bill", "Гости просят счёт"))
            is Action.Feedback -> sendRequest(WaiterRequest("feedback", "Отзыв гостей", comment = a.text))
            is Action.Allergy -> {
                session.allergies += a.allergen
                if (a.allergen !in allergies) allergies += a.allergen
            }
        }
    }

    private fun syncCart() {
        session.cart.clear()
        session.cart.addAll(cart)
        if (serverMode && serverConnected) {
            val items = org.json.JSONArray()
            cart.forEach { items.put(JSONObject().put("id", it.dish.id).put("qty", it.qty)) }
            server.send(JSONObject().put("type", "cart").put("table", tableNo()).put("items", items))
        }
    }

    private fun sendRequest(r: WaiterRequest) {
        requests.add(0, r)
        val url = settings.webhookUrl
        val table = settings.table
        if (url.isBlank()) {
            notice = "Демо-режим: «${r.title}» (сервер Кати не подключён)"
            return
        }
        viewModelScope.launch {
            val ok = withContext(Dispatchers.IO) { Notifier.send(url, table, r) }
            val idx = requests.indexOfFirst { it.time == r.time && it.title == r.title }
            if (idx >= 0) requests[idx] = r.copy(delivered = ok)
            if (!ok) notice = "Не удалось отправить заявку официанту. Проверьте Wi-Fi."
        }
    }

    private fun say(text: String, m: Mood) {
        val v = voice
        if (v == null || !settings.voiceEnabled || !ttsOk) {
            fakeSpeak(m, text.length)
            return
        }
        localMood = if (m == Mood.HAPPY) Mood.HAPPY else Mood.TALKING
        v.speak(text)
    }

    private fun fakeSpeak(m: Mood, len: Int) {
        moodJob?.cancel()
        moodJob = viewModelScope.launch {
            localMood = if (m == Mood.HAPPY) Mood.HAPPY else Mood.TALKING
            speaking = true
            delay((len * 45L).coerceIn(900L, 6000L))
            speaking = false
            localMood = Mood.IDLE
        }
    }

    private fun markThinking(on: Boolean) {
        thinking = on
        if (on) localMood = Mood.THINKING else if (localMood == Mood.THINKING) localMood = Mood.IDLE
    }

    override fun onTtsReady(ok: Boolean) {
        ttsOk = ok
        if (serverMode) return
        if (!ok) notice = "Русский голос не найден. Установите «Синтезатор речи Google» и русский голос в настройках Android."
        if (!greeted) {
            greeted = true
            greet()
        }
    }

    private fun greet() {
        val r = Reply(brain.greeting(), mood = Mood.HAPPY)
        messages += ChatMsg(++msgId, true, r.say)
        session.lastSay = r.say
        happyPulse++
        autoListenNext = false
        say(r.say, r.mood)
    }

    override fun onSpeakStart() { if (!serverMode) speaking = true }

    override fun onSpeakDone() {
        if (serverMode) return
        speaking = false
        if (localMood == Mood.TALKING || localMood == Mood.HAPPY) localMood = Mood.IDLE
        if (autoListenNext) {
            autoListenNext = false
            voice?.startListening()
        }
    }

    override fun onWord() { wordPulse++ }

    override fun onListening(active: Boolean) {
        listening = active
        if (active) { localMood = Mood.LISTENING; partial = "" }
        else { micLevel = 0f; if (localMood == Mood.LISTENING) localMood = Mood.IDLE }
    }

    override fun onRms(level: Float) { micLevel = micLevel * 0.6f + level * 0.4f }
    override fun onPartial(text: String) { partial = text }
    override fun onFinal(text: String) { onUserText(text) }
    override fun onNothingHeard() { partial = ""; localMood = Mood.IDLE }
    override fun onVoiceError(message: String) { notice = message; localMood = Mood.IDLE }

    // ===================== персонал =====================

    fun saveSettings(s: AppSettings, voiceName: String?) {
        val reconnect = s.serverUrl != settings.serverUrl || s.deviceKey != settings.deviceKey || s.table != settings.table
        val wasServer = settings.serverMode
        settings = s
        store.save(s)
        store.saveVoiceName(voiceName)
        voice?.let { it.rate = s.speechRate; it.voiceName = voiceName; it.applyVoice() }
        if (reconnect || wasServer != s.serverMode) {
            finishDialog()
            player.stop()
            if (s.serverMode) connectServer() else { server.disconnect(); serverConnected = false }
        }
    }

    fun currentVoiceName(): String? = store.voiceName()
    fun availableVoices(): List<String> = voice?.russianVoices() ?: emptyList()
    fun previewVoice(name: String?, rate: Float) {
        voice?.let { it.voiceName = name; it.rate = rate; it.applyVoice(); it.speak("Привет! Меня зовут Катя. Так звучит мой голос.") }
    }

    /** Новые гости за столом: всё очищаем и снова здороваемся. */
    fun newGuests() {
        voice?.stopSpeaking(); voice?.stopListening()
        session = Session()
        messages.clear(); cart.clear(); allergies.clear(); requests.clear()
        closeShowcase()
        syncCart()
        trayEmoji = null; partial = ""
        showCart = false; showMenu = false; showSettings = false
        if (serverMode) {
            player.stop()
            finishDialog()
            // память стола на сервере очищает официант кнопкой «Гости сели»; здесь Катя поздоровается при первом нажатии
            greetNext = true
            messages += ChatMsg(++msgId, true, "Здравствуйте! Я Катя. Нажмите на меня или на микрофон — и спрашивайте что угодно о меню.")
        } else {
            greet()
        }
    }

    override fun onCleared() {
        voice = null
        mic.stop()
        player.stop()
        server.disconnect()
        super.onCleared()
    }
}

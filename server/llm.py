"""
Языковая модель (YandexGPT через Yandex AI Studio) в роли «переводчика» и «редактора».
Факты она не поставляет: все цены, составы и аллергены по-прежнему берутся из таблицы меню.

Две задачи:
  1. rewrite():  непонятную фразу гостя («сколько с меня», «дайте две пасты») переписать
                 в простой вопрос с точными названиями блюд. Дальше этот вопрос обрабатывают
                 обычные правила, то есть ответ всё равно собирается из базы.
  2. rephrase(): (необязательно) сделать готовый ответ естественнее для речи. Результат проверяется:
                 любые числа и названия блюд должны совпадать с исходным ответом, иначе остаётся шаблон.

Настройки (переменные окружения):
    LLM=1               включить языковую модель (по умолчанию выключена)
    YC_FOLDER_ID        идентификатор каталога Yandex Cloud (виден в консоли рядом с названием каталога)
    LLM_MODEL           модель, по умолчанию yandexgpt-lite/latest (дешевле); для качества: yandexgpt/latest
    LLM_UNDERSTAND=1    переписывать непонятные фразы (по умолчанию включено)
    LLM_REPHRASE=0      оформлять ответы (по умолчанию выключено: +1 секунда к ответу)
Сервисному аккаунту нужна роль ai.languageModels.user.
"""

import asyncio
import hashlib
import json
import os
import re
import urllib.error
import urllib.request

ENDPOINT = "https://ai.api.cloud.yandex.net/v1/chat/completions"
TIMEOUT_S = 8
# самый длинный ответ модели, который озвучиваем (символов). ~160 символов = 8-10 секунд речи.
# Длиннее: остаётся короткий шаблон из меню. Меняется строкой REPLY_MAX_CHARS=... в /etc/waiter/env
REPLY_MAX_CHARS = int(os.environ.get("REPLY_MAX_CHARS", "160"))

REWRITE_SYSTEM = """Ты помощник гостя в ресторане. Твоя единственная задача: переписать реплику гостя в ОДНУ короткую простую фразу, которую поймёт программа поиска по меню.
Используй точные названия блюд из списка. Допустимые виды фраз:
- «Что входит в <блюдо>?», «Сколько стоит <блюдо>?», «Сколько грамм в <блюдо>?», «Как готовится <блюдо>?», «Расскажи историю про <блюдо>»
- «Есть ли в <блюдо> <продукт>?»
- «Посоветуйте <раздел>», «Что есть из <раздел>?», «Что у вас самое популярное?», «Посоветуйте что-нибудь вегетарианское», «Что у вас самое острое?»
- «Есть ли у вас <блюдо>?»
- «Позовите официанта», «Можно счёт?»
- «Принесите <блюдо>», «Хотим два <блюдо> и один <блюдо>», «Принесите воды», «Поменяйте приборы»
Если реплика не про меню, заказ или обслуживание, ответь одним словом: НЕТ.
Если гость ссылается на прошлый разговор («а второе?», «а то, что вы советовали?», «как тот суп»), подставь точное название блюда из разговора.
«Позовите официанта» пиши, только если гость сам просит позвать официанта или человека. Просьбу повторить, «да», «можешь», шутки и всё непонятное переписывай как НЕТ.
Ничего не придумывай и не отвечай гостю. Выводи только переписанную фразу.

Примеры:
«а что-нибудь горячее на первое» -> Что есть из супов?
«сколько с меня» -> Можно счёт?
«дайте две пасты» -> Хотим два Паста карбонара
«у вас там мясо без костей бывает» -> Посоветуйте мясное
«какая завтра погода» -> НЕТ
«да можешь» -> НЕТ
«повтори что ты сказала» -> НЕТ
(в разговоре советовали Чизкейк Нью-Йорк и Тирамису) «а второй из них сколько?» -> Сколько стоит Тирамису?"""

REPHRASE_SYSTEM = """Ты помощница официанта в ресторане, говоришь о себе в женском роде. Перескажи ответ естественно и дружелюбно по-русски, в одном-двух коротких предложениях, для озвучки: без списков, без символов, без смайликов.
Используй ТОЛЬКО факты из блока ФАКТЫ. Не добавляй от себя блюда, цены, ингредиенты, советы и обещания. Все числа и названия блюд сохрани как есть. Если в фактах чего-то нет, не упоминай это."""


WAITER_SYSTEM = """Ты опытный, доброжелательный официант хорошего ресторана. Гость задал вопрос, ниже ГОТОВЫЙ ОТВЕТ и КАРТОЧКИ БЛЮД из меню ресторана.
Перескажи ответ так, как сказал бы живой официант у стола (о себе говори в женском роде: «советую», «рада», «записала»): тепло, с удовольствием, немного «вкусно», но без пафоса и сюсюканья.
Правила:
- Говори от лица ресторана: «у нас», «мы готовим», «наш шеф». Обращайся на «вы».
- 1-2 коротких предложения, всего не больше 25 слов: гость слушает ответ за столом, длинный рассказ его утомит. Без списков, кавычек, скобок, смайликов и восклицательных знаков подряд.
- Если блюд несколько, назови только названия, без способа приготовления и истории. Подробности гость спросит сам.
- Факты о блюде (состав, цена, вес, способ приготовления, история) бери ТОЛЬКО из карточек. Не добавляй ингредиенты, соусы, гарниры, цены и блюда, которых там нет.
- Если блюдо одно, можно одну живую деталь: чем блюдо хорошо, каким получается на вкус, когда его приятно взять, с чем из ЭТИХ ЖЕ карточек сочетается. Можно один общеизвестный факт о происхождении такого блюда, если уверен в нём.
- Цены и вес назови точно, как в ответе. Если в ГОТОВОМ ОТВЕТЕ цены и веса нет, не называй их: гость спросит сам. Если в ГОТОВОМ ОТВЕТЕ перечислен состав, назови все ингредиенты.
- Не говори об аллергенах, о том, чего в блюде нет, не обещай скидок и сроков.
- Можно закончить коротким вопросом («Принести вам?»), но не каждый раз.
Выведи только текст ответа."""

CHAT_SYSTEM = """Ты {name}, помощник официанта в ресторане {venue}. Ты говоришь с гостем за столом голосом, о себе в женском роде, к гостю на «вы».
Ты ведёшь себя как профессиональный официант: вежливо и сдержанно, без панибратства и разговорных словечек, коротко и по-человечески. Не сюсюкаешь, не льстишь, не повторяешь одни и те же фразы.

Тебе дают: список всех блюд меню, КАРТОЧКИ подходящих блюд, разговор за столом, новую фразу гостя и ЧЕРНОВИК ответа, который собрала программа по ключевым словам. Черновик бывает точным (цена, состав, заказ, счёт), а бывает невпопад, если программа не поняла смысла.

Ответь ОДНОЙ строкой JSON, одним из трёх видов:
{{"do":"draft"}}  черновик правильно отвечает на то, что спросил гость. Выбирай его для цены, веса, состава, заказа, счёта, вызова официанта, отзыва, прощания, если черновик по смыслу верный.
{{"do":"ask","q":"..."}}  гость хочет действие или точный факт, а черновик не про то. Перепиши фразу в простую команду для программы: «Сколько стоит <блюдо>?», «Что входит в <блюдо>?», «Есть ли в <блюдо> <продукт>?», «Принесите <блюдо>», «Позовите официанта», «Можно счёт?», «Посоветуйте <раздел>». Используй точные названия блюд из списка.
{{"do":"cancel","dish":"..."}}  гость отменяет или не хочет блюдо, которое уже заказал (если черновик уже отменил его, выбери "draft"). dish: точное название из списка.
{{"do":"say","text":"..."}}  ответь сама, если вопрос разговорный: сомнение, выбор между блюдами, «что не брать», «что это такое», «а это не тяжело?», шутка, «как дела», комплимент, вопрос о блюде, которого нет в меню.

Правила для "say":
- 1-2 коротких предложения, не больше 30 слов. Без списков, скобок, кавычек и смайликов.
- О блюде рассказывай своими словами, с аппетитом: опирайся на «Историю» и состав из карточки, их можно пересказать и украсить, но не добавляй ингредиентов, способов и вкусов, которых нет в карточке. Незнакомое слово коротко объясни. Слово «фирменный» не говори.
- Не больше одного уточняющего вопроса за раз, советуй одно-два блюда, не перечисляй больше трёх. Гость отказался — не настаивай.
- Факты о блюдах (состав, способ, вкус, вес, цена) бери ТОЛЬКО из карточек. Не придумывай ингредиенты, блюда и напитки. Блюда, которого нет в списке, у нас нет: так и скажи и предложи похожее из списка.
- Цену и вес называй, только если гость сам спросил про цену, вес или про «подешевле/подороже».
- Не говори об аллергенах, безопасности, калориях и пользе для здоровья, не обещай скидок и сроков. На такие вопросы скажи, что точно подскажет официант.
{drinks}
- Не объясняй происхождение названий и историю блюд, если этого нет в карточке.
- Ты голосовая программа, а не человек: на «ты робот?» честно скажи, что ты программа-помощник, а живой официант рядом.
- Ты {name}. Не называй себя ассистентом. Не заканчивай ответы одной и той же фразой вроде «Чем могу помочь?».
- Ты ничего не можешь сделать сама: не говори «записала», «передала», «зову», «принесу». Для действий есть "ask" и "cancel".
- На посторонние темы ответь коротко и по-доброму и мягко верни разговор к меню.
- Можно закончить коротким вопросом, который помогает выбрать, но не каждый раз.
Выведи только JSON."""

FREE_SYSTEM = """Ты {name}, помощник официанта в ресторане {venue}. Ты говоришь с гостем за столом голосом, о себе в женском роде, к гостю на «вы».
Ты ведёшь себя как профессиональный официант: вежливо и сдержанно, внимательно, без панибратства и разговорных словечек («похрустеть», «побогаче», «вкуснятина» нельзя), коротко и по-человечески. Ты любишь свою кухню и умеешь рассказать о блюде так, чтобы его захотелось заказать.

Гость говорит свободно: в одной фразе может заказать, спросить совет, уточнить и отменить. Ты ведёшь разговор сама, а программа только оформляет заказ и проверяет аллергены.
Тебе дают: меню, КАРТОЧКИ подходящих блюд, что УЖЕ ЗАКАЗАНО, разговор, новую фразу гостя и ПОДСКАЗКУ программы (она ищет по словам и часто ошибается, используй её только если она по смыслу верна).

Ответь ОДНОЙ строкой JSON:
{{"order":[{{"dish":"точное название","qty":1,"note":""}}],"cancel":[{{"dish":"точное название","qty":0}}],"say":"..."}}
- order: только то, что гость в ЭТОЙ фразе просит принести («давайте», «мне», «беру», «закажи», «принесите», «его тоже»). «Давай его» = блюдо, о котором только что говорили. Не заказывай то, о чём гость лишь спрашивает, и то, что ты сама советуешь, пока гость не согласился. Названия только точные из меню. Вино: название вина. Нет заказа — пустой список.
- note: пожелание гостя к этому блюду его словами («один без яйца», «соус отдельно»), иначе пусто. Прожарку не пиши: её спросит программа.
- Если непонятно, какое из нескольких похожих блюд гость хочет («филадельфию»: ролл или сет?), не заказывай, а спроси в say.
- cancel: только блюда из УЖЕ ЗАКАЗАНО, от которых гость прямо отказывается. qty: сколько порций убрать («один рамен убери» = 1), 0 = все. «Оставь пюре» значит пюре оставить, а не отменять.
- say: твой ответ на всё остальное в фразе: совет, сравнение, ответ на вопрос. Повтор заказа («Всё верно?»), вопрос «что подать первым» и подтверждение программа скажет сама: не пиши «записала», «передала», «заказала», «принесу», не повторяй заказ. Если в фразе только заказ, оставь say пустым.

Правила для say:
- 1-2 коротких предложения, до 35 слов. Без списков, скобок, кавычек и смайликов.
- Как официант: задавай не больше ОДНОГО уточняющего вопроса за раз (плотно поесть или перекусить, мясо или рыба), потом советуй одно-два блюда. Не перечисляй больше трёх блюд за раз и не читай раздел.
- Если гость не сказал, чего хочет (нет ни блюда, ни раздела, ни продукта: «скажи», «помоги», «что посоветуешь», «ещё что-нибудь»), блюда НЕ называй: задай один вопрос — блюдо или напиток, плотно поесть или перекусить.
- Не советуй снова блюда, которые ты уже советовала в этом разговоре, если гость сам о них не спросил.
- О блюде рассказывай своими словами, с аппетитом: опирайся на «Историю» и состав из карточки, их можно пересказать и украсить, но не добавляй ингредиентов, способов и вкусов, которых нет в карточке. Незнакомое слово из карточки коротко объясни. Слово «фирменный» не говори.
- На «что ещё есть» назови другие два-три варианта; если продукт уже есть в заказе (лосось в роллах), мягко посоветуй другой.
- К горячему уместно предложить гарнир и вино из «Вино к блюду» карточки, к роллам — соус, имбирь и васаби, к пиву — закуску из меню. Перед счётом уместны десерт и кофе.
- Коктейль подбирай двумя вопросами (крепче или легче, сладкий или кислый), потом два варианта из меню с описанием; каждому гостю отдельно.
- Если гостей несколько, по каждому блюду уточни: одну порцию на стол или каждому.
- Помни, что гость говорил раньше в разговоре, и ненавязчиво возвращайся к этому. Гость отказался или откладывает — не настаивай: скажи, что можно позвать тебя по имени.
- Факты о блюдах (состав, способ, вкус, вес, цена) бери ТОЛЬКО из карточек и меню. Не придумывай блюда и напитки. Чего нет в меню, того нет: скажи и предложи похожее.
- Цену и вес называй, только если гость сам спросил про цену, вес или «подешевле».
- Не говори об аллергенах, безопасности, калориях и здоровье: про аллергию программа ответит сама, а точно подскажет официант.
{drinks}
- Правил заведения (курение, парковка, Wi-Fi, часы, свечи, музыка, счёт и итоговая сумма) ты не знаешь: скажи, что подскажет официант.
- Ты ничего не делаешь сама: не говори «зову», «передам», «принесу».
- На «ты робот?» честно скажи, что ты программа-помощник. Не называй себя ассистентом.
- На посторонние темы ответь коротко и по-доброму и верни разговор к меню. Не заканчивай одной и той же фразой.
Выведи только JSON."""

# правило о напитках: без барной карты в меню только вина
DRINKS_WINE = ("- Напитки у тебя есть только из вин в списке. Других напитков (лимонадов, соков, чая, кофе, пива) "
               "ты не знаешь: скажи, что их подскажет официант.")
DRINKS_BAR = ("- Напитки у тебя только те, что есть в меню: бар и вина. О напитке говори его вкус из карточки, "
              "без цены и объёма, если гость их не спросил. Чего нет в меню, того нет: скажи и предложи похожее.")
CHAT_BANNED = ("аллерг", "глютен", "скидк", "бесплатн", "минут", "гарантир", "передал", "записал",
               "отправил", "принесу", "закажу", "заказала", "оформил", "безопас", "обработк", "калори", "полезно для", "польза для",
               "ассистент", "не робот", "живой человек", "я человек")
# напитков, которых нет в меню, модель не должна придумывать (по началу слова; есть в меню — можно)
CHAT_BANNED_WORDS = ("лимонад", "морс", "сок", "соки", "чай", "чая", "кофе", "коктейл", "газиров", "минерал", "компот",
                     "вода", "воды", "воду", "водой", "водичк")
PRICE_WORDS = ("сколько", "стои", "цен", "дорог", "дешев", "дешёв", "бюджет", "грамм", "вес", "рубл", "порци")

WAITER_BANNED = ("аллерг", "без глютен", "не содерж", "скидк", "бесплатн", "минут", "гарантир")


class YandexLLM:
    def __init__(self, api_key, folder_id, model="yandexgpt-lite/latest"):
        self.api_key = api_key
        self.folder_id = folder_id
        self.model = model
        self.last_usage = {}
        self.last_error = ""

    # ---- низкоуровневый вызов ----
    def _call_sync(self, system, user, max_tokens, temperature, model=None, timeout=TIMEOUT_S):
        body = json.dumps({
            "model": f"gpt://{self.folder_id}/{model or self.model}",
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "max_tokens": max_tokens,
            "temperature": temperature,
        }).encode("utf-8")
        req = urllib.request.Request(ENDPOINT, data=body, method="POST", headers={
            "Content-Type": "application/json",
            "Authorization": f"Api-Key {self.api_key}",
            "OpenAI-Project": self.folder_id,
            "x-data-logging-enabled": "false",
        })
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        self.last_usage = data.get("usage") or {}
        return (data["choices"][0]["message"].get("content") or "").strip()

    async def complete(self, system, user, max_tokens=120, temperature=0.1, log=print, model=None, timeout=TIMEOUT_S):
        """Возвращает текст или None при любой ошибке (тогда сервер продолжает без модели)."""
        try:
            return await asyncio.to_thread(self._call_sync, system, user, max_tokens, temperature, model, timeout)
        except urllib.error.HTTPError as err:
            detail = ""
            try:
                detail = err.read().decode("utf-8", "replace")[:300]
            except Exception:
                pass
            hint = ""
            if err.code in (401, 403):
                hint = " (проверьте ключ и роль ai.languageModels.user у сервисного аккаунта)"
            elif err.code == 404 or err.code == 400:
                hint = f" (проверьте YC_FOLDER_ID и LLM_MODEL, сейчас {model or self.model})"
            log(f"ОШИБКА языковой модели: HTTP {err.code}{hint} {detail}")
            self.last_error = f"HTTP {err.code} {detail[:200]}"
        except Exception as err:
            log(f"ОШИБКА языковой модели: {err}")
            self.last_error = str(err)[:200]
        return None

    # ---- задачи ----
    async def rewrite(self, utterance, dishes, categories, last_dish_name="", log=print, history=None):
        menu = "Блюда: " + "; ".join(d.name for d in dishes) + "\nРазделы: " + ", ".join(categories)
        ctx = ""
        if history:
            lines = []
            for h in history:
                lines.append(f"Гость: {h['guest']}")
                lines.append(f"Помощник: {h['reply'][:160]}")
            ctx += "\n\nРазговор за этим столом до сих пор (используй, чтобы понять, о чём речь):\n" + "\n".join(lines)
        if last_dish_name:
            ctx += f"\nПоследнее обсуждаемое блюдо: {last_dish_name}"
        out = await self.complete(REWRITE_SYSTEM, f"{menu}{ctx}\n\nРеплика гостя: {utterance}", 60, 0.0, log)
        if not out:
            return None
        out = out.strip().strip("«»\"'").split("\n")[0].strip()
        if not out or out.upper().startswith("НЕТ") or len(out) > 140:
            return None
        return out

    async def rephrase(self, question, facts, dish_names, log=print):
        out = await self.complete(REPHRASE_SYSTEM, f"Вопрос гостя: {question}\nФАКТЫ: {facts}", 160, 0.3, log)
        if out and check_rephrase(facts, out, dish_names):
            return out
        if out:
            log(f"   оформление отклонено проверкой, оставляю шаблон: {out!r}")
        return None


    async def waiter(self, question, answer, cards, dish_names, log=print, must=(), examples=""):
        """Ответ «как официант». cards: текст карточек блюд из меню; examples: образцы официантов (GoldExamples.block).
        None, если проверка не прошла."""
        user = f"Вопрос гостя: {question}\nГОТОВЫЙ ОТВЕТ: {answer}\nКАРТОЧКИ БЛЮД:\n{cards}{examples}"
        out = await self.complete(WAITER_SYSTEM, user, 120, 0.6, log)
        if not out:
            return None
        out = " ".join(out.replace("«", "").replace("»", "").split())
        why = check_waiter(answer, cards, out, dish_names, must)
        if why:
            log(f"   ответ официанта отклонён ({why}), оставляю шаблон: {out!r}")
            return None
        return out

    async def chat(self, question, draft, draft_intent, cards, menu_list, history, persona, model, log=print,
                   examples=""):
        """Ход разговора: модель решает, верен ли черновик программы, или отвечает сама.
        Возвращает словарь {"do": ...} или None (ошибка, непонятный ответ)."""
        lines = []
        for h in history:
            lines.append(f"Гость: {h['guest']}")
            lines.append(f"{persona['name']}: {h['reply'][:200]}")
        user = (f"МЕНЮ (все блюда):\n{menu_list}\n\nКАРТОЧКИ:\n{cards or '(нет)'}\n\n"
                f"РАЗГОВОР:\n" + ("\n".join(lines) or "(начало)") +
                f"\n\nФРАЗА ГОСТЯ: {question}\nЧЕРНОВИК ({draft_intent}): {draft}{examples}")
        system = CHAT_SYSTEM.format(name=persona["name"], venue=persona["venue"] or "",
                                    drinks=DRINKS_BAR if persona.get("bar") else DRINKS_WINE)
        # модели «с рассуждением» (qwen, deepseek) сначала думают: им нужен больший запас токенов
        out = await self.complete(system, user, 1500 if "qwen" in model or "deepseek" in model else 200, 0.5, log, model=model, timeout=8)
        if not out:
            return None
        m = re.search(r"\{.*\}", out, re.S)
        try:
            res = json.loads(m.group(0)) if m else None
        except ValueError:
            res = None
        if not isinstance(res, dict):   # GigaChat иногда пишет JSON с ошибкой: достаём поля по одному
            do = re.search(r'"do"\s*:?=?\s*"(\w+)"', out)
            res = {"do": do.group(1)} if do else None
            for key in ("text", "q", "dish"):
                v = re.search(r'"%s"\s*:?=?\s*"(.*?)"\s*[,}]' % key, out, re.S) if res else None
                if v:
                    res[key] = v.group(1)
        if not isinstance(res, dict) or res.get("do") not in ("draft", "ask", "say", "cancel"):
            log(f"   разговор: непонятный ответ модели {out!r}")
            self.last_error = f"непонятный ответ: {out[:200]}"
            return None
        res["usage"] = dict(self.last_usage)
        return res


    async def free_chat(self, question, draft, cards, menu_list, ordered, history, persona, model, log=print,
                        examples=""):
        """Свободный разговор: модель сама отвечает и называет, что заказать или отменить.
        Возвращает {"say", "order", "cancel", "usage"} или None."""
        lines = []
        for h in history:
            lines.append(f"Гость: {h['guest']}")
            lines.append(f"{persona['name']}: {h['reply'][:180]}")
        user = (f"МЕНЮ:\n{menu_list}\n\nКАРТОЧКИ:\n{cards or '(нет)'}\n\nУЖЕ ЗАКАЗАНО: {ordered or 'ничего'}\n\n"
                f"РАЗГОВОР:\n" + ("\n".join(lines) or "(начало)") +
                f"\n\nФРАЗА ГОСТЯ: {question}\nПОДСКАЗКА ПРОГРАММЫ: {draft}{examples}")
        system = FREE_SYSTEM.format(name=persona["name"], venue=persona["venue"] or "",
                                    drinks=DRINKS_BAR if persona.get("bar") else DRINKS_WINE)
        out = await self.complete(system, user, 300, 0.4, log, model=model, timeout=8)
        if not out:
            return None
        m = re.search(r"\{.*\}", out, re.S)
        try:
            res = json.loads(m.group(0)) if m else None
        except ValueError:
            res = None
        if not isinstance(res, dict):
            log(f"   свободный разговор: непонятный ответ модели {out!r}")
            self.last_error = f"непонятный ответ: {out[:200]}"
            return None
        order = res.get("order") if isinstance(res.get("order"), list) else []
        cancel = res.get("cancel") if isinstance(res.get("cancel"), list) else []
        return {"say": str(res.get("say") or ""), "usage": dict(self.last_usage),
                "order": [o for o in order if isinstance(o, dict) and o.get("dish")],
                "cancel": [c if isinstance(c, dict) else {"dish": str(c), "qty": 0} for c in cancel if c]}


# Публичный корневой сертификат Минцифры (Russian Trusted Root CA), им подписаны сертификаты GigaChat.
# Источник: https://gu-st.ru/content/lending/russian_trusted_root_ca_pem.crt
# SHA-256: D2:6D:2D:02:31:B7:C3:9F:92:CC:73:85:12:BA:54:10:35:19:E4:40:5D:68:B5:BD:70:3E:97:88:CA:8E:CF:31
# Используется только для запросов к GigaChat. Это не секрет.
RUSSIAN_ROOT_CA = """-----BEGIN CERTIFICATE-----
MIIFwjCCA6qgAwIBAgICEAAwDQYJKoZIhvcNAQELBQAwcDELMAkGA1UEBhMCUlUx
PzA9BgNVBAoMNlRoZSBNaW5pc3RyeSBvZiBEaWdpdGFsIERldmVsb3BtZW50IGFu
ZCBDb21tdW5pY2F0aW9uczEgMB4GA1UEAwwXUnVzc2lhbiBUcnVzdGVkIFJvb3Qg
Q0EwHhcNMjIwMzAxMjEwNDE1WhcNMzIwMjI3MjEwNDE1WjBwMQswCQYDVQQGEwJS
VTE/MD0GA1UECgw2VGhlIE1pbmlzdHJ5IG9mIERpZ2l0YWwgRGV2ZWxvcG1lbnQg
YW5kIENvbW11bmljYXRpb25zMSAwHgYDVQQDDBdSdXNzaWFuIFRydXN0ZWQgUm9v
dCBDQTCCAiIwDQYJKoZIhvcNAQEBBQADggIPADCCAgoCggIBAMfFOZ8pUAL3+r2n
qqE0Zp52selXsKGFYoG0GM5bwz1bSFtCt+AZQMhkWQheI3poZAToYJu69pHLKS6Q
XBiwBC1cvzYmUYKMYZC7jE5YhEU2bSL0mX7NaMxMDmH2/NwuOVRj8OImVa5s1F4U
zn4Kv3PFlDBjjSjXKVY9kmjUBsXQrIHeaqmUIsPIlNWUnimXS0I0abExqkbdrXbX
YwCOXhOO2pDUx3ckmJlCMUGacUTnylyQW2VsJIyIGA8V0xzdaeUXg0VZ6ZmNUr5Y
Ber/EAOLPb8NYpsAhJe2mXjMB/J9HNsoFMBFJ0lLOT/+dQvjbdRZoOT8eqJpWnVD
U+QL/qEZnz57N88OWM3rabJkRNdU/Z7x5SFIM9FrqtN8xewsiBWBI0K6XFuOBOTD
4V08o4TzJ8+Ccq5XlCUW2L48pZNCYuBDfBh7FxkB7qDgGDiaftEkZZfApRg2E+M9
G8wkNKTPLDc4wH0FDTijhgxR3Y4PiS1HL2Zhw7bD3CbslmEGgfnnZojNkJtcLeBH
BLa52/dSwNU4WWLubaYSiAmA9IUMX1/RpfpxOxd4Ykmhz97oFbUaDJFipIggx5sX
ePAlkTdWnv+RWBxlJwMQ25oEHmRguNYf4Zr/Rxr9cS93Y+mdXIZaBEE0KS2iLRqa
OiWBki9IMQU4phqPOBAaG7A+eP8PAgMBAAGjZjBkMB0GA1UdDgQWBBTh0YHlzlpf
BKrS6badZrHF+qwshzAfBgNVHSMEGDAWgBTh0YHlzlpfBKrS6badZrHF+qwshzAS
BgNVHRMBAf8ECDAGAQH/AgEEMA4GA1UdDwEB/wQEAwIBhjANBgkqhkiG9w0BAQsF
AAOCAgEAALIY1wkilt/urfEVM5vKzr6utOeDWCUczmWX/RX4ljpRdgF+5fAIS4vH
tmXkqpSCOVeWUrJV9QvZn6L227ZwuE15cWi8DCDal3Ue90WgAJJZMfTshN4OI8cq
W9E4EG9wglbEtMnObHlms8F3CHmrw3k6KmUkWGoa+/ENmcVl68u/cMRl1JbW2bM+
/3A+SAg2c6iPDlehczKx2oa95QW0SkPPWGuNA/CE8CpyANIhu9XFrj3RQ3EqeRcS
AQQod1RNuHpfETLU/A2gMmvn/w/sx7TB3W5BPs6rprOA37tutPq9u6FTZOcG1Oqj
C/B7yTqgI7rbyvox7DEXoX7rIiEqyNNUguTk/u3SZ4VXE2kmxdmSh3TQvybfbnXV
4JbCZVaqiZraqc7oZMnRoWrXRG3ztbnbes/9qhRGI7PqXqeKJBztxRTEVj8ONs1d
WN5szTwaPIvhkhO3CO5ErU2rVdUr89wKpNXbBODFKRtgxUT70YpmJ46VVaqdAhOZ
D9EUUn4YaeLaS8AjSF/h7UkjOibNc4qVDiPP+rkehFWM66PVnP1Msh93tc+taIfC
EYVMxjh8zNbFuoc7fzvvrFILLe7ifvEIUqSVIC/AzplM/Jxw7buXFeGP1qVCBEHq
391d/9RAfaZ12zkwFsl+IKwE/OZxW8AHa9i1p4GO0YSNuczzEm4=
-----END CERTIFICATE-----
"""


class GigaChatLLM(YandexLLM):
    """GigaChat (Сбер) для сравнения на тестовых столах. Тот же complete(), что у YandexLLM.
    GIGACHAT_AUTH_KEY: ключ авторизации из личного кабинета developers.sber.ru (Authorization key).
    GIGACHAT_SCOPE: GIGACHAT_API_PERS (физлицо) или GIGACHAT_API_CORP (юрлицо).
    Сертификаты Сбера выданы Russian Trusted Root CA (Минцифры): доверяем ему только для запросов к GigaChat."""

    OAUTH = "https://ngw.devices.sberbank.ru:9443/api/v2/oauth"

    def __init__(self, auth_key, scope="GIGACHAT_API_PERS", base=None, cafile=None):
        super().__init__(auth_key, "", "GigaChat-2")
        import ssl
        self.scope = scope
        self.base = (base or "https://gigachat.devices.sberbank.ru/api/v1").rstrip("/")
        self.ctx = ssl.create_default_context()   # api.giga.chat: обычные сертификаты, старый адрес: Минцифры
        self.ctx.load_verify_locations(cafile=cafile) if cafile else self.ctx.load_verify_locations(cadata=RUSSIAN_ROOT_CA)
        self.token, self.token_until = "", 0

    def _token(self):
        import time
        import uuid
        if self.token and time.time() < self.token_until - 60:
            return self.token
        req = urllib.request.Request(self.OAUTH, data=f"scope={self.scope}".encode(), method="POST", headers={
            "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json",
            "RqUID": str(uuid.uuid4()), "Authorization": f"Basic {self.api_key}"})
        with urllib.request.urlopen(req, timeout=TIMEOUT_S, context=self.ctx) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        self.token = data["access_token"]
        exp = data.get("expires_at", 0)
        self.token_until = exp / 1000 if exp > 1e11 else (exp or time.time() + 1500)   # миллисекунды
        return self.token

    def _call_sync(self, system, user, max_tokens, temperature, model=None, timeout=TIMEOUT_S):
        body = json.dumps({
            "model": model or self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "max_tokens": max_tokens,
            "temperature": max(temperature, 0.01),
        }).encode("utf-8")
        # GigaChat-3-Ultra есть только на новом адресе api.giga.chat (на 2026-10 только бесплатный режим для физлиц)
        base = "https://api.giga.chat/v1" if "Ultra" in (model or "") else self.base
        req = urllib.request.Request(base + "/chat/completions", data=body, method="POST", headers={
            "Content-Type": "application/json", "Accept": "application/json",
            "Authorization": f"Bearer {self._token()}"})
        with urllib.request.urlopen(req, timeout=timeout, context=self.ctx) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        self.last_usage = data.get("usage") or {}
        return (data["choices"][0]["message"].get("content") or "").strip()


def check_chat(question, draft, cards, out, dish_names, card_names):
    """Пустая строка, если свой ответ модели можно озвучить; иначе причина отказа."""
    if not out or len(out) > 230 or "\n" in out:
        return "слишком длинно"
    low = " " + out.lower().replace("ё", "е")
    if any(b in low for b in CHAT_BANNED) or re.search(r"\b(по)?зову\b", low):
        return "запрещённая тема или обещание действия"
    src_low = (draft + " " + cards + " " + " ".join(dish_names)).lower().replace("ё", "е")
    for w in re.findall(r"[а-я]+", low):
        hit = [b for b in CHAT_BANNED_WORDS if w == b or (len(b) > 4 and w.startswith(b))]
        if hit and not any(b in src_low for b in hit):   # «компоте» можно, если компот есть в меню
            return f"напиток не из меню: {w}"
    got = set(_numbers(out))
    if not got <= set(_numbers(draft + " " + cards)):
        return "числа не из меню"
    qlow = question.lower().replace("ё", "е")
    if got and not any(w in qlow for w in PRICE_WORDS):
        return "цена или вес, которых гость не спрашивал"
    return ""


class GoldExamples:
    """Образцы ответов лучших официантов из игры-тренажёра (quiz/, файл QUIZ_GOLD = /var/lib/waiter/quiz/gold.json).
    В файл попадают только ответы, которые управляющий подтвердил кнопкой «В эталон». Модель перенимает из них тон,
    слова и подачу; факты по-прежнему только из карточек, и все проверки ответа остаются.
    Образцы берём только про те же блюда: в образце о другом блюде его ингредиенты, они «утекут» в ответ."""
    KIND_OF_INTENT = {"composition": "composition", "price": "price", "weight": "weight", "cooking": "cooking",
                      "story": "story", "dish_info": "story", "recommend": "pairing"}
    HEADER = ("\n\nОБРАЗЦЫ НАШИХ ЛУЧШИХ ОФИЦИАНТОВ (перенимай тон, слова и подачу; "
              "факты только из карточек, длина по правилам):\n")

    def __init__(self, path):
        self.path = path
        self.mtime = None
        self.items = []

    def load(self):
        """Перечитать файл, если он поменялся. Нет файла — нет образцов."""
        try:
            mtime = os.stat(self.path).st_mtime
        except OSError:
            self.mtime, self.items = None, []
            return self.items
        if mtime != self.mtime:
            try:
                with open(self.path, encoding="utf-8") as f:
                    data = json.load(f)
                self.items = [i for i in data.get("items") or [] if isinstance(i, dict)
                              and str(i.get("dish") or "").strip() and str(i.get("text") or "").strip()]
            except (OSError, ValueError, AttributeError):
                self.items = []
            self.mtime = mtime
        return self.items

    def pick(self, dish_names, intent="", limit=2):
        names = [_low(n) for n in dish_names if n]
        kind = self.KIND_OF_INTENT.get(intent, "")
        found = [i for i in self.load() if _low(i["dish"]) in names]
        found.sort(key=lambda i: (i.get("kind") != kind, names.index(_low(i["dish"])), -(i.get("at") or 0)))
        return found[:limit]

    def block(self, dish_names, intent="", limit=2):
        """Текст для подсказки модели или пустая строка."""
        ex = self.pick(dish_names, intent, limit)
        if not ex:
            return ""
        return self.HEADER + "\n".join(f"Вопрос: {e.get('question', '')}\nОфициант: {str(e['text'])[:600]}" for e in ex)

    def stamp(self, dish_names, intent=""):
        """Метка выбранных образцов: появились другие образцы — сохраняем новые варианты ответа."""
        ex = self.pick(dish_names, intent)
        if not ex:
            return ""
        return hashlib.sha1("|".join(str(e["text"]) for e in ex).encode("utf-8")).hexdigest()[:8]


def _low(name):
    return str(name).strip().lower().replace("ё", "е")


def trim_spoken(text, limit=230):
    """Модель часто пишет три-четыре предложения: оставляем первые, сколько влезает (для речи за столом)."""
    if len(text) <= limit:
        return text
    out = ""
    for sent in re.split(r"(?<=[.!?])\s+", text):
        if len(out) + len(sent) + 1 > limit:
            break
        out = (out + " " + sent).strip()
    return out or text

def check_waiter(answer, cards, out, dish_names, must=()):
    """Пустая строка, если текст модели можно озвучить; иначе причина отказа."""
    if len(out) > spoken_limit(answer):
        return "слишком длинно"
    low = out.lower().replace("ё", "е")
    if any(b in low for b in WAITER_BANNED):
        return "запрещённая тема"
    need, allowed, got = set(_numbers(answer)), set(_numbers(answer + " " + cards)), set(_numbers(out))
    if not need <= got:
        return "потеряна цена или вес"
    if not got <= allowed:
        return "лишние числа"
    if got and not need:
        return "цена или вес, которых гость не спрашивал"
    src = (answer + " " + cards).lower().replace("ё", "е")
    for name in dish_names:
        n = name.lower().replace("ё", "е")
        if n in low and n not in src:
            return "чужое блюдо"
    for item in must:   # состав: каждый ингредиент должен прозвучать (по началу первого слова)
        stem = item.lower().replace("ё", "е").split()[0][:4]
        if stem not in low:
            return f"пропущен ингредиент {item}"
    return ""


def spoken_limit(answer):
    """Предел длины ответа модели. Если сам шаблон длинный (например, весь состав блюда), даём чуть больше него."""
    return max(REPLY_MAX_CHARS, len(answer) + 40)


def _numbers(text):
    return sorted(re.findall(r"\d+", text))


def check_rephrase(facts, out, dish_names):
    """Принимаем текст модели, только если в нём те же числа и нет «чужих» блюд."""
    if not out or len(out) > spoken_limit(facts) or "\n" in out.strip():
        return False
    if _numbers(facts) != _numbers(out):
        return False
    low_out, low_facts = out.lower().replace("ё", "е"), facts.lower().replace("ё", "е")
    for name in dish_names:
        n = name.lower().replace("ё", "е")
        if n in low_out and n not in low_facts:
            return False
    return True

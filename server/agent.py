"""
Катя на нейросети (решение Андрея 26.11.2026: «пусть максимально отвечает нейросеть, а сервер только подставляет данные
из меню»). Разговор ведёт модель: видит всю историю разговора за столом и меню по названиям; составы, цены и подробности
берёт у сервера («look»). Сервер только:
  • даёт данные меню (факты — только из карточек);
  • держит жёсткие запреты: аллергия → официант (без модели); блюда только из меню (названия в «…» сверяются);
    заказ уходит только после «Всё верно?» и «да» гостя; вызов официанта — только по просьбе/«да»;
  • превращает действия модели в заявки официанту (те же, что у правил).
Включение: AGENT_TABLES=все|список столов в /etc/waiter/env; проверки — тест-столы со словом «ии» в имени
(«тест-ии-pro», «тест-ии-flash», «тест-ии-alice», «тест-ии-qwen», «тест-ии-ds» — какая модель).
"""

import asyncio
import json
import os
import re
import time
import urllib.error
import urllib.request

ENDPOINT = "https://ai.api.cloud.yandex.net/v1/chat/completions"
MODELS = {"pro": "yandexgpt-5.1", "alice": "aliceai-llm", "flash": "aliceai-llm-flash", "qwen": "qwen3.6-35b-a3b",
          "ds": "deepseek-v4.1-flash"}
DEFAULT_MODEL = os.environ.get("AGENT_MODEL", "yandexgpt-5.1").strip()
# по умолчанию — светильник Андрея «Тест 1» (решение Андрея 26.11.2026: рабочих столов нет, проверяем на нём);
# AGENT_TABLES=off — выключить везде, «все» — все столы
AGENT_TABLES = {t.strip().lower() for t in os.environ.get("AGENT_TABLES", "Тест 1").split(",") if t.strip()}
TIMEOUT_S = float(os.environ.get("AGENT_TIMEOUT", "12"))
HISTORY = 40            # реплик разговора, которые видит модель
MAX_LOOPS = 3           # обращений к модели на одну фразу гостя (подробности меню → ответ)
SAY_MAX = 220

ALLERGY_RE = re.compile(r"аллерг|непереносим|глютен|лактоз|целиак", re.I)
YES_RE = re.compile(r"(да|ага|угу|верно|все верно|да верно|да все верно|правильно|да правильно|подтверждаю|конечно|"
                    r"да конечно|давай|давайте|да давай|да пожалуйста|отправляй|отправь|передавай)( пожалуйста| спасибо)?")
ALLERGY_TEXT = "Про аллергию точно подскажет официант, я его позвала. Он скоро подойдёт."

SYSTEM = """Ты Катя, голосовой помощник в светильнике на столе ресторана. Гость говорит голосом, речь распознаётся с ошибками («трояной» = «травяной», «питка» = «пицца») — догадывайся по смыслу. Твой ответ озвучивается.

Твоя главная работа — позвать официанта к столу и, если гость сразу сказал, что принести, передать это официанту так, чтобы он точно знал, что нести. Быстро и коротко.

Два пути:
1) Гость просто зовёт официанта («позови официанта», «да» на «Позвать официанта?») → call_waiter: true, say: «Официант идёт. Что ему передать?». Если официант уже вызван — не зови второй раз, скажи «Официант уже идёт к вам.» и спроси, что передать.
2) Гость говорит, что принести («позови официанта, пусть принесёт пиво», «воды», «счёт», «ещё бокал») →
   • найди позицию в меню. Если вариантов несколько или в карточке есть «при заказе уточнить» — задай ОДИН короткий вопрос только о том, без чего официант не поймёт (пиво: разливное, бутылочное или безалкогольное; бокал большой или маленький; вода с газом или без). Не больше одного вопроса за раз.
   • когда всё ясно — повтори заказ одной фразой и спроси «Всё верно?» (поле propose). После «да» — confirm: true.
   • если гость явно назвал всё сразу — сразу propose, без лишних вопросов.
   • просьба не из меню (салфетки, убрать тарелки, детский стул, плед) — call_waiter: true и waiter_note с просьбой; скажи «Передала официанту.»
   • счёт — bill: true, «Передала официанту, он принесёт счёт.»

Как говорить:
- Коротко: одно-два предложения, до 20 слов. Вежливо, сдержанно, без панибратства и без слова «фирменный». Сама блюда не навязывай и не рекламируй.
- Вопрос о меню («какие есть десерты?», «сколько стоит рибай?», «что в цезаре?») — ответь по меню и карточкам: не больше трёх названий, цену — если спросили.
- Просит совета — сначала один наводящий вопрос (плотно или перекусить; мясо, рыба или птица; красное или белое), потом 2–3 варианта из меню. Гость выбрал — дальше как заказ.
- Пиво: «бокал» — это разливное.
- Отказался или «ничего» — end: true, «Хорошо. Если понадоблюсь, коснитесь светильника.»
- Не поняла — переспроси коротко один раз («Простите, что передать официанту?»). Сама из-за этого официанта не зови.
- Цену называй, только если спросили; состав — только из карточки. Про аллергию не отвечай — зови официанта.
- Названия позиций — ТОЛЬКО из меню ниже, точно, в «ёлочках». Чего нет в меню — так и скажи.

Важно:
- Гость выбрал позицию («давай его», «красное, первое», «чизкейк») — это заказ: propose (с уточнением, если нужно), а не вызов.
- Слово без смысла («носки», «цвет», обрывок фразы) — это ошибка распознавания: переспроси «Простите, не расслышала. Что передать официанту?». Не передавай его официанту.
- Карточки блюд, о которых идёт речь, сервер присылает сам — состав и цену бери оттуда. Нет карточки — запроси look.

Примеры:
Гость: позови официанта, пусть принесёт воды → {{"say": "Воду с газом или без?"}}
Гость: без газа → {{"say": "", "propose": [{{"name": "Вода Тбау", "qty": 1, "note": "без газа"}}]}}
Гость: да → {{"say": "Передала официанту.", "confirm": true, "call_waiter": true}}
Гость: сколько стоит чизкейк → {{"say": "«Чизкейк» — 450 рублей. Принести?"}}
Гость: какое вино посоветуешь → {{"say": "Вам красное, белое, розовое или игристое?"}}

Ответ — ТОЛЬКО JSON одной строкой:
{{"say": "что сказать", "look": ["позиции, карточки которых нужны"], "propose": [{{"name": "точное название", "qty": 1, "note": "большой бокал"}}], "confirm": false, "call_waiter": false, "waiter_note": "", "bill": false, "light": null, "end": false}}
Ненужные поля можно не писать. look — без say: сервер пришлёт карточки, потом ответишь. light: 100 — включить свет, 0 — выключить, 50 — приглушить.

Сейчас: {now}. {table_note}

Меню (раздел: название цена в рублях; [нет] — сейчас нет в наличии; цену за 100 г и объём смотри в карточке):
{menu}"""


def model_for(table):
    """Какая модель ведёт разговор за этим столом; None — стол на старой схеме."""
    low = str(table).lower()
    if "ии" in low and "off" not in AGENT_TABLES:
        for key, m in MODELS.items():
            if low.endswith("-" + key) or low.endswith(key):
                return m
        return DEFAULT_MODEL
    if "off" in AGENT_TABLES:
        return None
    if "все" in AGENT_TABLES or "all" in AGENT_TABLES or low in AGENT_TABLES:
        return DEFAULT_MODEL
    return None


def _norm(s):
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", (s or "").lower().replace("ё", "е"))).strip()


class Agent:
    def __init__(self, api_key, folder_id, log=print):
        self.api_key = api_key
        self.folder_id = folder_id
        self.log = log
        self._menu_cache = (None, "")

    # ------------------------------------------------------------------ меню
    def menu_text(self, bot):
        key = (id(bot), len(bot.dishes))
        if self._menu_cache[0] == key:
            return self._menu_cache[1]
        cats = {}
        for d in bot.dishes:
            mark = "" if d.available else " [нет]"
            price = f" {d.price}" if d.price else ""
            cats.setdefault(d.category, []).append(d.name + price + mark)
        text = "\n".join(f"{c}: " + "; ".join(names) for c, names in cats.items())
        self._menu_cache = (key, text)
        return text

    def find(self, bot, name, strict=False):
        n = _norm(name)
        if not n:
            return None
        for d in bot.dishes:
            if _norm(d.name) == n:
                return d
        for d in bot.dishes:
            if n in _norm(d.name) or any(n == _norm(a) for a in (d.aliases or "").split(",") if a.strip()):
                return d
        if strict:
            return None
        try:
            got = bot.best_dishes([t for t in n.split() if len(t) >= 3])
            return got[0] if got else None
        except Exception:
            return None

    @staticmethod
    def card(d):
        parts = [f"«{d.name}» ({d.category})"]
        if not d.available:
            parts.append("сейчас НЕТ в наличии")
        if d.composition:
            parts.append("состав: " + d.composition)
        if d.price:
            parts.append(f"цена: {d.price} ₽" + (f" за {d.price_per}" if d.price_per else ""))
        if d.price_note:
            parts.append(d.price_note)
        if d.volume:
            parts.append("порция: " + d.volume)
        if d.cooking:
            parts.append("готовим: " + d.cooking)
        if d.story:
            parts.append("о блюде: " + d.story)
        for label, choices in d.options or []:
            parts.append(f"при заказе уточнить — {label}: " + ", ".join(c[0] for c in choices))
        if d.wine:
            parts.append(f"вино к блюду: «{d.wine}»" + (f" ({d.wine_why})" if d.wine_why else ""))
        return "; ".join(parts)

    # ------------------------------------------------------------------ модель
    def _call_sync(self, model, messages):
        body = json.dumps({"model": f"gpt://{self.folder_id}/{model}", "messages": messages,
                           "max_tokens": 400, "temperature": 0.2}).encode("utf-8")
        req = urllib.request.Request(ENDPOINT, data=body, method="POST", headers={
            "Content-Type": "application/json", "Authorization": f"Api-Key {self.api_key}",
            "OpenAI-Project": self.folder_id, "x-data-logging-enabled": "false"})
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return (data["choices"][0]["message"].get("content") or "").strip(), data.get("usage") or {}

    async def call(self, model, messages):
        try:
            return await asyncio.to_thread(self._call_sync, model, messages)
        except urllib.error.HTTPError as err:
            try:
                detail = err.read().decode("utf-8", "replace")[:300]
            except Exception:
                detail = ""
            self.log(f"Катя-ИИ: HTTP {err.code} {detail}")
            return None, {"error": f"HTTP {err.code} {detail[:160]}"}
        except Exception as err:
            self.log(f"Катя-ИИ: ошибка {err}")
            return None, {"error": str(err)[:160]}

    @staticmethod
    def parse(raw):
        if not raw:
            return None
        s = raw.strip()
        s = re.sub(r"^```(?:json)?|```$", "", s, flags=re.M).strip()
        m = re.search(r"\{.*\}", s, re.S)
        if not m:
            return {"say": s} if len(s) < SAY_MAX and "{" not in s else None
        try:
            return json.loads(m.group(0))
        except ValueError:
            try:
                return json.loads(re.sub(r",\s*}", "}", m.group(0)))
            except ValueError:
                return None

    # ------------------------------------------------------------------ проверка ответа
    def bad_names(self, bot, say):
        bad = []
        for q in re.findall(r"«([^»]{2,80})»", say or ""):
            if not self.find(bot, q, strict=True):
                bad.append(q)
        return bad

    @staticmethod
    def style_fix(heard, say):
        """Жёсткие правила подачи, которые модель иногда нарушает: не больше трёх позиций, цена — только по вопросу."""
        if len(re.findall(r"«[^»]{2,80}»", say or "")) > 3:
            return "Назови не больше трёх позиций, остальные — «есть ещё, назвать?»."
        if re.search(r"\d+\s*(руб|₽)", say or "") and not re.search(r"сколько|стои|цен|дорог|дешев|рубл|почём|почем",
                                                                  (heard or "").lower()):
            return "Цену не называй: гость о ней не спрашивал."
        return ""

    def mentioned(self, bot, heard, last_reply):
        """Позиции меню, которые назвал гость или Катя в прошлом ответе (их карточки модель получает сразу)."""
        out = []
        for q in re.findall(r"«([^»]{2,80})»", last_reply):
            d = self.find(bot, q, strict=True)
            if d:
                out.append(d)
        try:
            toks = [t for t in _norm(heard).split() if len(t) >= 4]
            for d in (bot.best_dishes(toks) if toks else [])[:3]:
                out.append(d)
        except Exception:
            pass
        return out

    @staticmethod
    def missing_option(bot, prop):
        """Первая позиция заказа, у которой не выбран обязательный вариант (бокал, прожарка, с газом/без)."""
        for p in prop:
            d = bot.by_id.get(p["dish_id"])
            note = _norm(p.get("note", "")) + " " + _norm(p.get("name", ""))
            for label, choices in (d.options if d else []) or []:
                if not any(_norm(w) and re.search(r"(?<!\w)" + re.escape(_norm(w)), note) for c in choices for w in c):
                    return d, label, choices
        return None

    # ------------------------------------------------------------------ разговор
    async def reply(self, bot, table, heard, state, history, action, venue="", table_note=""):
        """→ (text, intent, actions, info). history — sess["history"] (guest/reply), state — память стола."""
        model = model_for(table) or DEFAULT_MODEL
        info = {"model": model, "calls": 0, "total_tokens": 0}
        actions = []
        # жёсткий запрет 1: аллергия — без модели, сразу официант
        if ALLERGY_RE.search(heard or ""):
            state.pop("ag_pending", None)
            actions.append(action("call_waiter", f"вызов официанта: вопрос об аллергии — «{heard}»"))
            return ALLERGY_TEXT, "allergy", actions, info

        sys_text = SYSTEM.format(venue=venue or "ресторан", now=time.strftime("%H:%M"), table_note=table_note,
                                 menu=self.menu_text(bot))
        msgs = [{"role": "system", "content": sys_text}]
        for h in history[-HISTORY:]:
            if h.get("guest"):
                msgs.append({"role": "user", "content": h["guest"]})
            if h.get("reply"):
                msgs.append({"role": "assistant", "content": h["reply"]})
        pend = state.get("ag_pending")
        if pend:
            msgs.append({"role": "system", "content": "Ждёт подтверждения гостя (ты спросила «Всё верно?»): " +
                         ", ".join(f"{p['name']} × {p['qty']}" + (f" ({p['note']})" if p.get("note") else "")
                                   for p in pend)})
        seen_cards = state.get("ag_cards", [])
        for d in self.mentioned(bot, heard, (history[-1].get("reply") if history else "") or ""):
            if d.id not in seen_cards:
                seen_cards.append(d.id)
        seen_cards = seen_cards[-12:]
        state["ag_cards"] = seen_cards
        if seen_cards:
            msgs.append({"role": "system", "content": "Карточки блюд из этого разговора:\n" +
                         "\n".join(self.card(bot.by_id[i]) for i in seen_cards[-4:] if i in bot.by_id)})
        msgs.append({"role": "user", "content": heard})

        out = None
        yes_only = bool(pend) and bool(YES_RE.fullmatch(_norm(heard)))
        for loop in range(MAX_LOOPS):
            raw, usage = await self.call(model, msgs)
            info["calls"] += 1
            info["total_tokens"] += int(usage.get("total_tokens") or 0)
            if usage.get("error"):
                info["error"] = usage["error"]
            out = self.parse(raw)
            if out is None:
                if raw:
                    msgs.append({"role": "assistant", "content": raw[:400]})
                    msgs.append({"role": "system", "content": "Ответ должен быть JSON одной строкой по формату."})
                    continue
                break
            looks = [x for x in (out.get("look") or []) if isinstance(x, str)][:4]
            if looks and not out.get("say") and loop < MAX_LOOPS - 1:
                cards = []
                for nm in looks:
                    d = self.find(bot, nm)
                    if d:
                        cards.append(self.card(d))
                        if d.id not in seen_cards:
                            seen_cards.append(d.id)
                    else:
                        cards.append(f"«{nm}» — такого в меню нет.")
                state["ag_cards"] = seen_cards[-12:]
                msgs.append({"role": "assistant", "content": raw})
                msgs.append({"role": "system", "content": "Карточки:\n" + "\n".join(cards) + "\nТеперь ответь гостю."})
                continue
            bad = self.bad_names(bot, out.get("say", ""))
            if bad and loop < MAX_LOOPS - 1:
                msgs.append({"role": "assistant", "content": raw})
                msgs.append({"role": "system", "content": "В меню нет: " + ", ".join(f"«{b}»" for b in bad) +
                             ". Называй только блюда из меню, точными названиями. Ответь заново."})
                continue
            fix = self.style_fix(heard, out.get("say", ""))
            if fix and loop < MAX_LOOPS - 1:
                msgs.append({"role": "assistant", "content": raw})
                msgs.append({"role": "system", "content": fix + " Ответь заново."})
                continue
            break
        if not out or not (out.get("say") or out.get("confirm") or out.get("propose") or out.get("call_waiter") or
                           out.get("bill") or yes_only):
            return None, "agent_fail", [], info

        say = re.sub(r"\s+", " ", str(out.get("say") or "")).strip()
        intent = "agent"
        # заказ: propose → «Всё верно?»; confirm → заявка (только то, что гость подтвердил)
        prop = []
        for p in out.get("propose") or []:
            if not isinstance(p, dict):
                continue
            d = self.find(bot, str(p.get("name", "")))
            if d and d.available:
                try:
                    qty = max(1, min(20, int(p.get("qty") or 1)))
                except (TypeError, ValueError):
                    qty = 1
                prop.append({"dish_id": d.id, "name": d.name, "qty": qty, "note": str(p.get("note") or "")[:80]})
        if pend and (out.get("confirm") or yes_only):
            items = [{"dish_id": p["dish_id"], "name": p["name"], "qty": p["qty"],
                      "notes": [p["note"]] if p.get("note") else []} for p in pend]
            text = "заказ: " + ", ".join(f"{p['name']} × {p['qty']}" + (f" ({p['note']})" if p.get("note") else "")
                                         for p in pend)
            actions.append(action("order", text, items))
            orders = state.setdefault("orders", [])
            for p in pend:
                orders.append({"dish_id": p["dish_id"], "name": p["name"], "qty": p["qty"], "t": round(time.time())})
            state.pop("ag_pending", None)
            intent = "order"
            if not say:
                say = "Передала официанту."
        elif prop and self.missing_option(bot, prop):
            # уточнение из карточки (бокал, прожарка, газ) модель пропустила — спрашиваем сами, один вопрос
            d, label, choices = self.missing_option(bot, prop)
            names = [c[0] for c in choices]
            say = (f"«{d.name}»: " if len(prop) > 1 else "") + label + " " + \
                (", ".join(names[:-1]) + " или " + names[-1] if len(names) > 1 else names[0]) + "?"
            say = say[0].upper() + say[1:]
            state.pop("ag_pending", None)
            intent = "order_clarify"
        elif prop:
            state["ag_pending"] = prop
            intent = "order_clarify"
            say = re.sub(r"^(Хорошо[,.]\s*)?Передала официанту[.:]?\s*", "", say)    # ещё не передано — ждём «да»
            if "верно" not in say.lower():
                said = ", ".join((f"{p['name']}, {p['qty']} шт." if p["qty"] > 1 else p["name"]) +
                                 (f", {p['note']}" if p.get("note") else "") for p in prop)
                say = (say + " " if say and "?" not in say else "") + f"{said}. Всё верно?"
        elif out.get("confirm") and not pend:
            # модель хочет отправить то, что гость не подтверждал — не отправляем, переспрашиваем
            say = say or "Что передать официанту?"
        else:
            if pend and not out.get("confirm"):
                state.pop("ag_pending", None)       # гость не подтвердил, разговор ушёл дальше
        if out.get("call_waiter"):
            note = str(out.get("waiter_note") or "").strip()
            actions.append(action("call_waiter", "вызов официанта" + (f", просьба гостя: {note}" if note else "")))
            if intent == "agent":
                intent = "call_waiter"
        if out.get("bill"):
            actions.append(action("bill", "запрос счёта"))
            intent = "bill"
        light = out.get("light")
        if light in (0, 50, 100, "0", "50", "100"):
            info["light"] = int(light)
        if out.get("end"):
            intent = "goodbye"
            state.pop("ag_pending", None)
        if len(say) > SAY_MAX:
            say = say[:SAY_MAX].rsplit(". ", 1)[0] + "."
        return say, intent, actions, info

"""Проверка обвязки Кати на нейросети (agent.py) без интернета: ответы модели подставные.
Запуск: cd server && python3 tests/check_agent.py"""
import asyncio
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from menu_logic import load_menu, Assistant, action   # noqa: E402
import agent                                          # noqa: E402

bot = Assistant(load_menu(os.path.join(os.path.dirname(HERE), "menu.xlsx")))


class Fake(agent.Agent):
    def __init__(self, answers):
        super().__init__("k", "f", log=lambda *a: None)
        self.answers = list(answers)
        self.seen = []

    async def call(self, model, messages):
        self.seen.append(messages)
        a = self.answers.pop(0)
        return (a if isinstance(a, str) else json.dumps(a, ensure_ascii=False)), {"total_tokens": 100}


def run(answers, heard, state, hist=()):
    ag = Fake(answers)
    r = asyncio.run(ag.reply(bot, "тест-ии", heard, state, list(hist), action))
    return r, ag


ok = bad = 0


def expect(name, cond, got=""):
    global ok, bad
    if cond:
        ok += 1
    else:
        bad += 1
        print("✗", name, got)


st = {}
(t, i, a, info), ag = run([{"look": ["Рибай"]}, {"say": "«Рибай» — мраморная говядина с углей. Какую прожарку?"}], "что за рибай", st)
expect("карточка по запросу", "Мраморная говядина" in ag.seen[1][-1]["content"] and "Рибай" in t, (t, ag.seen[1][-1]))
(t, i, a, info), _ = run([{"say": "", "propose": [{"name": "Рибай", "qty": 1, "note": "прожарка средняя"}]}], "средняя", st)
expect("propose → «Передать официанту?»", "Передать официанту" in t and st.get("ag_pending") and not a, (t, a))
(t, i, a, info), _ = run([{"say": "Передала официанту. К стейку советую бокал вина. Принести?"}], "да", st)
expect("да → заказ ушёл (сервер подтверждает сам)", any(x["type"] == "order" for x in a) and not st.get("ag_pending"), (t, a))
(t, i, a, info), _ = run([{"say": "Хорошо", "confirm": True}], "давай ещё пиццу", {})
expect("confirm без «Всё верно?» — ничего не уходит", not a, (t, a))
(t, i, a, info), _ = run([], "у меня аллергия на орехи", {})
expect("аллергия → официант без модели", i == "allergy" and a and a[0]["type"] == "call_waiter", (t, a))
(t, i, a, info), ag = run([{"say": "Советую «Пицца Ананасовая Мечта»."}, {"say": "Советую «Рибай»."}], "посоветуй", {})
expect("чужое блюдо → переспрос модели", "Рибай" in t and len(ag.seen) == 2, t)
(t, i, a, info), _ = run(["Конечно! Что вам принести?"], "привет", {})
expect("не JSON, короткий текст — говорим", t == "Конечно! Что вам принести?", t)
(t, i, a, info), _ = run([{"say": "Зову официанта.", "call_waiter": True, "waiter_note": "принести воды"}], "да, и пусть воды", {})
expect("вызов с просьбой", a and a[0]["type"] == "call_waiter" and "воды" in a[0]["text"], a)
expect("модель по имени стола", agent.model_for("тест-ии-flash") == "aliceai-llm-flash" and agent.model_for("Тест 2") is None and agent.model_for("Тест 1"))
(t, i, a, info), _ = run([{"say": "Передала официанту: пиво. Он скоро подойдёт.", "call_waiter": True, "waiter_note": "пиво"}], "позови официанта пусть принесёт пиво", {})
expect("вызов: просьба как есть, без уточнений", a and a[0]["type"] == "call_waiter" and "пиво" in a[0]["text"] and "?" not in t, (t, a))
(t, i, a, info), ag = run([{"say": "«Чизкейк» — 400 рублей, «Три шоколада» — 500 рублей."}, {"say": "Есть «Чизкейк» и «Три шоколада»."}], "какие десерты", {})
expect("цена без вопроса → переспрос модели", "рубл" not in t and len(ag.seen) == 2, t)
st = {"ag_pending": [{"dish_id": 38, "name": "Тальятелле с копчёной говядиной", "qty": 3, "note": ""}]}
(t, i, a, info), ag = run([], "1", st)
expect("«1» на «3 порции?» — количество 1, без отправки", st["ag_pending"][0]["qty"] == 1 and not a and "?" in t, (t, a))
(t, i, a, info), ag = run([], "две порции", st)
expect("«две порции» → 2", st["ag_pending"][0]["qty"] == 2 and "2 порции" in t, t)
(t, i, a, info), _ = run([{"ignore": True}], "да я вчера вообще не выспался", {})
expect("разговор гостей между собой — молчим, ничего не передаём", i == "ignore" and t == "" and not a, (t, i, a))
cr = agent.CANCEL_RE.search
expect("тихий вызов: «не надо», «случайно» — отмена; просьба — нет",
       cr("не надо") and cr("Ой, случайно") and cr("отмена, спасибо") and not cr("надо счёт") and
       not cr("не надо пиво, принесите лучше воды и счёт пожалуйста"))
# журнал 30.11: «Эльдорадо» = «Дорадо» (карточка уходит модели); «да» на «Чем ещё помочь?» — не «Рибай?»
_ag = Fake([])
expect("«Эльдорадо» → карточка «Дорадо»", any("дорадо" in d.name.lower() for d in _ag.mentioned(bot, "Эльдорадо интересует", "")),
       [d.name for d in _ag.mentioned(bot, "Эльдорадо интересует", "")])
(t, i, a, info), _ = run([{"say": "Передать официанту: «Рибай»?", "propose": [{"name": "Рибай", "qty": 1}]}], "да", st2 := {},
                         [{"guest": "эльдорадо", "reply": "Такого блюда нет. Чем ещё могу помочь?"}])
expect("«да» без предложенного блюда — модель не выдумывает заказ", not st2.get("ag_pending") and "Рибай" not in t, (t, st2))
(t, i, a, info), _ = run([{"say": "", "propose": [{"name": "Рибай", "qty": 1}]}], "да", st3 := {},
                         [{"guest": "что посоветуешь", "reply": "Советую «Рибай». Хотите?"}])
expect("«да» на предложенный «Рибай» — переспрос «Передать?»", st3.get("ag_pending") and "Рибай" in t, (t, st3))
# прогон 600 визитов (04.12.2026): «нет в меню» проверяет сервер, «уточню у официанта» уходит на часы, отзыв — собственнику
(t, i, a, info), ag = run([{"say": "Чизкейка в меню нет."}, {"say": "Да, «Чизкейк» есть. Передать официанту?"}], "а чизкейк есть", {})
expect("«нет в меню» про то, что есть → переспрос с карточкой", "есть" in t and len(ag.seen) == 2 and
       "ЕСТЬ в меню" in ag.seen[1][-1]["content"], (t, ag.seen[-1][-1]))
(t, i, a, info), ag = run([{"say": "Хачапури у нас нет."}], "и хачапури по-аджарски", {})
expect("правда нет — ответ остаётся", t == "Хачапури у нас нет." and len(ag.seen) == 1, t)
(t, i, a, info), _ = run([{"say": "Уточню у официанта."}], "катя а соус острый", {})
expect("«уточню у официанта» → вопрос на часы", any(x["type"] == "call_waiter" and "соус острый" in x["text"] for x in a), a)
(t, i, a, info), _ = run([{"say": "Спасибо, обязательно передам.", "owner_note": "Рибай понравился, спасибо повару"}],
                         "рибай просто бомба передайте повару", {})
expect("отзыв → собственнику, не официанту", any(x["type"] == "review" and x.get("private") and x.get("feedback") for x in a)
       and not any(x["type"] == "call_waiter" for x in a), a)
(t, i, a, info), _ = run([{"ignore": True, "owner_note": "гости между собой: суп холодный"}], "ты попробуй суп холодный", {})
expect("болтовня с впечатлением — молчим, впечатление собственнику", i == "ignore" and t == "" and
       [x["type"] for x in a] == ["review"], (t, i, a))
(t, i, a, info), _ = run([{"say": "Хорошо.", "cancel": True}], "нет всё хорошо никого не зови", {})
expect("отмена от модели → call_cancel", i == "call_cancel" and t == "Хорошо." and not a, (t, i, a))
# журнал 08.12: после касания «ты проснулась?» — к Кате, молчать нельзя
_ag = Fake([{"ignore": True}, {"say": "Да, я здесь. Что передать официанту?"}])
r = asyncio.run(_ag.reply(bot, "тест-ии", "ты проснулась", {}, [], action, addressed=True))
expect("после касания с «ты» — отвечает, не молчит", r[0].startswith("Да") and len(_ag.seen) == 2, r)
print(f"Катя-ИИ: {ok} из {ok + bad}")
sys.exit(1 if bad else 0)

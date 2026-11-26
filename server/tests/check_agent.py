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
expect("propose → Всё верно", "Всё верно" in t and st.get("ag_pending") and not a, (t, a))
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
st = {}
(t, i, a, info), _ = run([{"say": "Разливное пиво. Всё верно?", "propose": [{"name": "Разливное пиво", "qty": 1}]}], "разливное", st)
expect("не выбран бокал → сервер спрашивает сам", "маленький или большой" in t.lower() and not st.get("ag_pending"), t)
(t, i, a, info), _ = run([{"say": "", "propose": [{"name": "Вода Тбау", "qty": 2, "note": "без газа"}]}], "две воды без газа", st)
expect("вариант выбран → Всё верно", "Всё верно" in t and st.get("ag_pending"), t)
(t, i, a, info), ag = run([{"say": "«Чизкейк» — 400 рублей, «Три шоколада» — 500 рублей."}, {"say": "Есть «Чизкейк» и «Три шоколада»."}], "какие десерты", {})
expect("цена без вопроса → переспрос модели", "рубл" not in t and len(ag.seen) == 2, t)
print(f"Катя-ИИ: {ok} из {ok + bad}")
sys.exit(1 if bad else 0)

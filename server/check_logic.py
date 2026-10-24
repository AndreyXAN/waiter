"""
Проверка логики ответов (без интернета, без Яндекса). Две части:
  1. 30 тестовых вопросов на учебном меню tests/menu_test.xlsx (проверяет сами правила ответов);
  2. вопросы по настоящему меню menu.xlsx (проверяет, что меню ресторана читается и помощник по нему отвечает).
Автообновление сервера ставит новую версию, только если обе части прошли полностью.
Запуск:  python check_logic.py                         (tests/menu_test.xlsx и menu.xlsx рядом)
         python check_logic.py tests/menu_test.xlsx мое_меню.xlsx
"""
import os
import sys
import openpyxl
from menu_logic import load_menu, Assistant, WINE_CATEGORY

HERE = os.path.dirname(os.path.abspath(__file__))
path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "tests", "menu_test.xlsx")
real_path = sys.argv[2] if len(sys.argv) > 2 else os.path.join(HERE, "menu.xlsx")
dishes = load_menu(path)
bot = Assistant(dishes)

# что должно быть в ответе: intent, строки "has" (обязательно), "no" (не должно быть), типы заявок
CHECKS = {
    1: dict(intent="composition", has=["говядина на кости", "свёкла", "укроп"]),
    2: dict(intent="price", has=["390 рублей", "300 граммов"]),
    3: dict(intent="contains", has=["Да", "молоко", "сметана", "официант"]),
    4: dict(intent="composition", has=["куриное филе", "анчоусы"]),
    5: dict(intent="contains", has=["нет", "глютен", "горчица", "официант"], no=["Да, в блюде"]),
    6: dict(intent="allergy", has=["Салат с грушей и грецкими орехами", "Тирамису", "официант"],
            no=["Борщ", "Цезарь"], actions=["suggest_waiter"]),
    7: dict(intent="allergy", has=["Борщ с говядиной", "Стейк рибай", "Лосось на гриле", "Капучино", "Кьянти", "официант"],
            no=["Цезарь", "Дорадо", "Пицца", "Карбонара"], actions=["suggest_waiter"]),
    8: dict(intent="weight", has=["300 граммов"]),
    9: dict(intent="cooking", has=["гриле", "rare"]),
    10: dict(intent="story", has=["подбодри меня"]),
    11: dict(intent="recommend", has=["Борщ"], no=["Тирамису"]),
    12: dict(intent="recommend", has=["Стейк рибай"], no=["Дорадо", "рублей"]),
    13: dict(intent="recommend", has=["Лосось на гриле", "Дорадо запечённая"], actions=[]),
    14: dict(intent="recommend", has=["Кьянти", "450 рублей"]),
    15: dict(intent="recommend", has=["Салат с грушей", "Маргарита", "Чизкейк"], no=["Борщ", "рублей"]),
    16: dict(intent="availability", has=["нет в наличии", "Лосось"]),
    17: dict(intent="price", has=["350 рублей", "500 миллилитров"]),
    18: dict(intent="contains", has=["нет", "спагетти"], no=["Да, в блюде"]),
    19: dict(intent="recommend", has=["рёбра BBQ"]),
    20: dict(intent="contains", has=["Да", "ликёр", "алкогол"]),
    21: dict(intent="contains", has=["нет", "моцарелла"], no=["Да, в блюде"]),
    22: dict(intent="call_waiter", actions=["call_waiter"]),
    23: dict(intent="order", has=["Пиво"], actions=["order"]),
    24: dict(intent="order_clarify", has=["Борщ", "цезарь", "две порции", "Соус"], actions=["order"]),
    25: dict(intent="bill_offer", has=["метке"], actions=[]),
    26: dict(intent="service", has=["вода", "замена приборов"], actions=["service", "service"]),
    27: dict(intent="out_of_scope", has=["официант"], actions=["suggest_waiter"]),
    28: dict(intent="unclear", has=["официант"], actions=["suggest_waiter"]),
    29: dict(intent="no_data", has=["нет таких данных", "официант"], actions=["suggest_waiter"]),
    30: dict(intent="not_in_menu", has=["не нашла", "Лосось"], actions=["suggest_waiter"]),
}

ws = openpyxl.load_workbook(path)["Тестовые вопросы"]
ok_count = 0
total = 0
for row in ws.iter_rows(min_row=2, values_only=True):
    if not row or row[0] is None:
        continue
    n, q = int(row[0]), str(row[1])
    reply = bot.answer(q, {})
    chk = CHECKS.get(n)
    problems = []
    if chk:
        if reply.intent != chk["intent"]:
            problems.append(f"намерение {reply.intent!r}, ожидалось {chk['intent']!r}")
        for s in chk.get("has", []):
            if s.lower() not in reply.text.lower():
                problems.append(f"нет в ответе: {s!r}")
        for s in chk.get("no", []):
            if s.lower() in reply.text.lower():
                problems.append(f"лишнее в ответе: {s!r}")
        if "actions" in chk:
            got = [a["type"] for a in reply.actions]
            if got != chk["actions"]:
                problems.append(f"заявки {got}, ожидалось {chk['actions']}")
    total += 1
    ok = not problems
    ok_count += ok
    print(f"{'OK ' if ok else 'ОШИБКА'} {n:>2}. {q}")
    print(f"       -> [{reply.intent}] {reply.text}")
    if reply.actions:
        print(f"       заявки: {[ (a['type'], a['text']) for a in reply.actions]}")
    for p in problems:
        print("       !!", p)

print(f"\nПройдено: {ok_count} из {total}")
part1_ok = ok_count == total

# --------------------------------------------------------------------------
# 2. Настоящее меню ресторана
# --------------------------------------------------------------------------
# (вопрос, намерение, что должно быть в ответе, чего не должно быть); «---» = новые гости
REAL = [
    ("Сколько стоит рибай?", "price", ["780 рублей", "100 граммов сырого веса", "от 300 граммов"], []),
    ("Хочу рибай", "order_clarify", ["Прожарка"], []),
    ("средняя", "order", ["Рибай", "средняя"], []),
    ("---",),
    ("Из чего тар-тар?", "composition", ["говяжья вырезка", "желток"], []),
    ("Какое вино к тар-тару?", "wine_pairing", ["Иль Лупо", "770 рублей за бокал"], []),
    ("А сколько бутылка?", "price", ["3850 рублей"], []),
    ("---",),
    ("Какое вино к пицце пепперони?", "wine_pairing", ["Иль Лупо"], ["Колбаса"]),
    ("Какое у вас красное вино?", "recommend", ["Иль Лупо", "Яли"], ["Шардоне", "Красная рыба"]),
    ("У меня аллергия на орехи, что мне нельзя?", "allergy", ["Битые огурцы", "Пад-Тай", "официант"], ["Карбонара"]),
    ("---",),
    ("Есть ли в цезаре с курицей глютен?", "contains", ["Да", "гренки", "официант"], []),
    ("Есть ли в сете Сантоку рыба?", "contains", ["официант"], ["Да, в блюде", "аллергена «рыба» нет"]),
    ("Есть ли в карбонаре сливки?", "contains", ["Да", "сливки"], []),
    ("Посоветуйте что-нибудь вегетарианское", "recommend", ["Салат из свежих овощей"], ["Цезарь", "Тар-тар"]),
    ("Что у вас самое острое?", "recommend", ["Том Ям"], ["Свит чили"]),
    ("Что у вас самое популярное?", "recommend", ["Том Ям"], ["Самон"]),
    ("Есть ли у вас дорадо?", "availability", ["Дорадо с соусом тар-тар"], []),
    ("Тартар", "dish_info", ["ради которого возвращаются"], ["Могу рассказать", "рублей", "граммов"]),
    ("Что у вас за нисуаз?", "availability", ["Лазурного берега"], ["рублей", "граммов"]),
    ("Десерт дня", "dish_info", ["подскажет официант"], ["уточнить на кухне", "расскажу"]),
    ("Сколько стоит бекон?", "price", ["150 рублей", "50 граммов"], ["Пицца"]),
    ("Расскажи про том ям", "story", ["кокосовом молоке"], ["Прованс"]),
    ("Есть ли у вас капучино?", "no_drinks", ["официант"], []),
    ("Принесите две карбонары и воды", "order", ["Карбонара, две порции", "вода"], []),
    ("Есть ли у вас борщ?", "not_in_menu", ["не нашла"], ["Борщ с"]),
    ("---",),
    ("Здравствуйте", "hello", ["Здравствуйте", "меню"], ["официанта?", "кнопк"]),
    ("Что посоветуете?", "recommend", ["Советую", "Ещё советую"], ["рублей"]),
    ("А ещё что посоветуете?", "recommend", ["Советую"], ["Соте из кальмара"]),
    ("Тартар", "dish_info", ["тар-тар"], []),
    ("Сколько стоит борщ?", "not_in_menu", ["не нашла", "Супы"], ["Тар-тар", "рублей"]),
    ("---",),
    ("Карбонара", "dish_info", ["карбонара"], []),
    ("Из чего она?", "composition", ["Карбонара", "бекон"], []),
    ("Чем отличается цезарь с курицей от цезаря с креветками?", "compare",
     ["Цезарь с курицей", "Цезарь с креветками"], ["Пицца"]),
    ("Что посоветуете ребёнку?", "recommend", ["Острого в них нет"], ["Том Ям", "рублей"]),
    ("Хочу что-нибудь лёгкое", "recommend", ["Из лёгкого советую"], ["рублей"]),
    ("Что выпить?", "no_drinks", ["официант", "Из вина советую"], []),
    ("До свидания", "bye", ["Всего доброго"], []),
    ("---",),
    ("А торт есть?", "not_in_menu", ["не нашла", "Десерты"], ["Тори"]),
    ("Тартар", "dish_info", ["тар-тар"], []),
    ("Это сырое мясо?", "contains", ["Тар-тар"], ["сыров", "Кальцоне"]),
    ("А что не острое из супов?", "recommend", ["Рамен"], ["Том Ям"]),
    ("Что посоветуешь из сладкого?", "recommend", ["Советую"], ["Соте", "Том Ям"]),
    ("Где у вас туалет?", "venue", ["официант"], ["блюда"]),
    ("А картошка фри есть?", "availability", ["Картофель фри"], ["Колбаски"]),
    ("Давай цезарь с креветками", "order", ["Цезарь с креветками"], ["Цезарь с курицей"]),
    ("И салфетки", "service", ["салфетки"], []),
    ("---",),
    ("У меня аллергия на орехи", "allergy", ["Пад-Тай"], []),
    ("Можно мне цезарь?", "clarify", ["Цезарь с курицей", "Цезарь с креветками"], ["Записала"]),
    ("Что посоветуете с учётом аллергии?", "recommend", ["Советую"], ["К какому продукту"]),
    ("Позовите официанта", "call_waiter", [], []),
    ("Нет, не надо", "decline", ["Хорошо"], ["расслышала"]),
    ("---",),
    ("Стейк мачете", "dish_info", ["Мачете"], []),
    ("Какое вино к стейку?", "wine_pairing", ["Стейк Мачете"], ["Рибай"]),
    ("Хочу мачете", "order_clarify", ["Прожарка"], []),
    ("С кровью", "order", ["Мачете"], []),
    ("Закажи, пожалуйста", "order_dup", ["уже у официанта"], ["Записала"]),
    ("Ой, нет, я передумал, не хочу", "order_cancel", ["отменила", "Мачете"], []),
    ("Я не хочу стейк мачете", "order_cancel", ["не заказываю"], ["Прожарка"]),
    ("Я не хочу острое, что посоветуете?", "recommend", ["Советую"], ["Том Ям"]),
    ("---",),
    ("Можно счёт?", "bill_offer", ["метке сверху на светильнике", "Подсказать", "официанта"], []),
    ("Да, подскажи", "pay_help", ["поднесите", "NFC"], ["зову официанта"]),
    ("Не получилось", "bill", ["зову официанта", "счёт"], []),
    ("---",),
    ("Счёт, пожалуйста", "bill_offer", ["светильнике"], []),
    ("Нет, позовите официанта", "bill", ["передала, что вы просите счёт"], []),
    ("---",),
    ("Принесите счёт, оплачу картой", "bill", ["зову официанта"], []),
    ("Как оплатить телефоном?", "pay_help", ["метке"], []),
    ("---",),
    ("Позовите официанта", "call_waiter", ["позову"], ["понравилось"]),
    ("Хочу карбонару", "order", ["Карбонара"], []),
    ("Счёт, пожалуйста", "bill_offer", ["метке"], []),
    ("Нет", "bill", ["просите счёт", "всё понравилось?"], []),
    ("Всё отлично, спасибо", "review", ["Спасибо"], []),
    ("---",),
    ("Хочу карбонару", "order", ["Карбонара"], []),
    ("Позовите официанта", "call_waiter", ["всё понравилось?"], []),
    ("Долго ждали и суп холодный", "review", ["жаль", "официант"], []),
]

real_ok = real_total = 0

# пожелание по времени суток (в Москве), «Приятного аппетита» не трогаем
from menu_logic import time_wish
for wish, hour, want in [("Приятного вечера!", 13, "Хорошего дня!"), ("Приятного вечера!", 20, "Приятного вечера!"),
                         ("Приятного вечера!", 9, "Хорошего утра!"), ("Приятного аппетита!", 9, "Приятного аппетита!")]:
    got = time_wish(wish, hour)
    real_total += 1
    real_ok += got == want
    print(f"{'OK ' if got == want else 'ОШИБКА'} пожелание в {hour} ч: {got}")
if os.path.exists(real_path):
    real = load_menu(real_path)
    rbot = Assistant(real)
    print(f"\nНастоящее меню {os.path.basename(real_path)}: {len(real)} позиций")
    problems = []
    if len(real) < 10:
        problems.append("в меню меньше 10 позиций, похоже на ошибку в файле")
    for d in real:
        if d.price <= 0:
            problems.append(f"нет цены: {d.name}")
        if d.wine and d.wine.lower() not in rbot.by_name:
            problems.append(f"вина «{d.wine}» к блюду «{d.name}» нет в разделе «{WINE_CATEGORY}»")
    for p in problems:
        print("   !! данные:", p)
    real_total += 1
    real_ok += not problems
    state = {}
    for case in REAL:
        if case[0] == "---":
            state = {}
            continue
        q, intent, has, no = case
        reply = rbot.answer(q, state)
        bad = []
        if reply.intent != intent:
            bad.append(f"намерение {reply.intent!r}, ожидалось {intent!r}")
        bad += [f"нет в ответе: {s!r}" for s in has if s.lower() not in reply.text.lower()]
        bad += [f"лишнее в ответе: {s!r}" for s in no if s.lower() in reply.text.lower()]
        real_total += 1
        real_ok += not bad
        print(f"{'OK ' if not bad else 'ОШИБКА'} {q}")
        print(f"       -> [{reply.intent}] {reply.text}")
        for b in bad:
            print("       !!", b)
    print(f"\nНастоящее меню: пройдено {real_ok} из {real_total}")
else:
    print(f"\nНастоящего меню {real_path} нет: вторая часть пропущена")

sys.exit(0 if part1_ok and real_ok == real_total else 1)

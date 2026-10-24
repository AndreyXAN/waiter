"""
Черновики «рассказов официанта» о блюдах для колонки «История» в меню.

Языковая модель пишет для каждого блюда 2-3 предложения: откуда такое блюдо, чем оно хорошо,
как его вкуснее есть. Результат НЕ попадает в меню сам: скрипт делает копию таблицы с новой
колонкой «История (черновик)». Вы читаете, правите, лишнее удаляете и переносите в колонку «История».
Почему так: модель иногда ошибается в исторических фактах, а гостю помощник говорит как факт.

Запуск на облачном сервере (ключ берётся из настроек сервера):
    cd ~/server
    sudo bash -c 'set -a; . /etc/waiter/env; /opt/waiter/venv/bin/python make_stories.py menu.xlsx'
Получится menu_черновик.xlsx. Скачать на компьютер (в окне PowerShell на компьютере):
    scp kafeadmin@81.26.176.15:~/server/menu_черновик.xlsx H:\\Ofichi\\stt\\server\\

Запуск на компьютере: задайте $env:YC_API_KEY и $env:YC_FOLDER_ID, затем
    py -3.13 make_stories.py menu.xlsx

Параметры: --model yandexgpt/latest (по умолчанию, лучше пишет)   --only "Борщ"   (одно блюдо для пробы)
"""

import argparse
import asyncio
import os
import sys

import openpyxl

from llm import YandexLLM
from menu_logic import load_menu

STORY_SYSTEM = """Ты шеф и опытный официант хорошего ресторана. Напиши короткий рассказ о блюде, который официант скажет гостю у стола.
2-3 предложения, живо и тепло, без пафоса, для озвучки: без списков, кавычек, скобок и смайликов.
Можно: откуда родом такое блюдо, чем оно славится, каким получается на вкус, как его вкуснее есть.
Исторические факты пиши, только если это широко известно и ты в этом уверен. Не выдумывай легенды, имена, даты и цифры.
Говоря о нашем блюде, упоминай только ингредиенты из его состава. Не называй цены, вес, аллергены.
Выведи только текст рассказа."""


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("menu", nargs="?", default=os.environ.get("MENU_FILE", "menu.xlsx"))
    ap.add_argument("--model", default="yandexgpt/latest")
    ap.add_argument("--only", default="", help="только блюда, в названии которых есть этот текст")
    args = ap.parse_args()

    key, folder = os.environ.get("YC_API_KEY", ""), os.environ.get("YC_FOLDER_ID", "")
    if not key or not folder:
        sys.exit("Нужны YC_API_KEY и YC_FOLDER_ID (на сервере они в /etc/waiter/env, см. команду в начале файла).")
    llm = YandexLLM(key, folder, args.model)

    dishes = load_menu(args.menu)
    wb = openpyxl.load_workbook(args.menu)
    ws = wb["Меню"]
    head = [str(c.value or "").strip() for c in ws[1]]
    col_name = head.index("Название") + 1
    col_new = len(head) + 1
    if "История (черновик)" in head:
        col_new = head.index("История (черновик)") + 1
    ws.cell(row=1, column=col_new, value="История (черновик)")
    ws.column_dimensions[openpyxl.utils.get_column_letter(col_new)].width = 80

    by_name = {d.name: d for d in dishes}
    done = 0
    for row in range(2, ws.max_row + 1):
        name = str(ws.cell(row=row, column=col_name).value or "").strip()
        d = by_name.get(name)
        if not d or (args.only and args.only.lower() not in name.lower()):
            continue
        user = f"Блюдо: {d.name}\nРаздел: {d.category}\nСостав: {d.composition}"
        if d.cooking:
            user += f"\nКак готовим: {d.cooking}"
        if d.story:
            user += f"\nЧто уже известно от ресторана (сохрани смысл): {d.story}"
        text = await llm.complete(STORY_SYSTEM, user, 250, 0.7)
        text = " ".join((text or "").replace("«", "").replace("»", "").split())
        ws.cell(row=row, column=col_new, value=text or "(модель не ответила)")
        ws.cell(row=row, column=col_new).alignment = openpyxl.styles.Alignment(wrap_text=True, vertical="top")
        print(f"{name}:\n   {text}\n")
        done += 1

    base, ext = os.path.splitext(os.path.basename(args.menu))
    out = f"{base}_черновик{ext}"
    wb.save(out)
    print(f"Готово: {done} блюд, файл {out}. Проверьте тексты и перенесите удачные в колонку «История».")


if __name__ == "__main__":
    asyncio.run(main())

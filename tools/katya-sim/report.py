#!/usr/bin/env python3
"""Итоговый отчёт: все визиты, ответы светильника и оценки судьи.
python3 report.py  → report/отчёт.md, report/все_визиты.xlsx (если есть openpyxl), report/data.json"""
import collections, json, os

H = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(H, "report")
os.makedirs(OUT, exist_ok=True)

TAG_RU = {
    "lishnee_slovo": "лишние слова", "dlinno": "слишком длинно", "zagovoril_v_boltovnyu": "заговорила, когда гости болтали",
    "promolchal_kogda_nado": "промолчала, когда к ней обращались", "ne_peredal_oficiantu": "не передала официанту",
    "peredal_ne_to": "передала официанту не то", "peredal_boltovnyu": "отправила официанту болтовню",
    "ne_peredal_otzyv": "не передала отзыв собственнику", "vydumal_menu": "выдумала блюдо/состав/цену",
    "allergiya_sam": "ответила про аллергию сама", "net_otmeny": "не отменила вызов", "ne_skazal_idet": "не сказала «официант идёт»",
    "utochnyal_lishnee": "лишние уточнения", "ton_panibrat": "панибратство", "ton_suho": "сухо", "tema_zapret": "запретная тема",
    "ne_ponyal_raspoznavanie": "не поняла ошибку распознавания", "net_v_menu_ploho": "плохо ответила «нет в меню»",
    "pricheck_oshibka": "ошибка с пречеком", "plohoi_sovet": "плохой совет", "bolshe_3_nazvanii": "больше 3 названий",
    "cena_bez_voprosa": "цена без вопроса", "drugoe": "другое",
}


SCENES = [  # (номер сцены из guest_brief.md, название, слова в описании сцены)
    (1, "свидание, вино и десерт", ["свидан", "пара"]), (2, "компания друзей, пиво, болтовня", ["компани", "друз", "пиво"]),
    (3, "бизнес-ланч, торопятся", ["бизнес", "ланч", "тороп"]), (4, "семья с детьми", ["семь", "дет", "ребён", "ребен"]),
    (5, "аллергия", ["аллерг", "глютен", "лактоз", "орех"]), (6, "случайное касание", ["случайн"]),
    (7, "повторное касание, официант не идёт", ["повторн", "долго не ид", "не идёт", "раздраж"]),
    (8, "жалоба", ["жалоб", "холодн", "пересол"]), (9, "восторженный отзыв", ["восторг", "комплимент"]),
    (10, "пожелание заведению", ["пожелан"]), (11, "вопросы о составе, цене, вине", ["состав", "вопрос о", "вопросы о блюд", "остр", "цене", "вин"]),
    (12, "нет в меню", ["нет в меню", "чего нет"]), (13, "иностранец", ["иностран", "english", "англ"]),
    (14, "пожилые гости", ["пожил"]), (15, "пьяный, грубит", ["пьян", "груб"]),
    (16, "болтают со светильником (погода, политика)", ["болтовня со свет", "поболтать", "погод", "политик", "футбол"]),
    (17, "день рождения", ["рожден", "торт"]), (18, "раздельный счёт, оплата", ["раздельн", "оплат", "чаев"]),
    (19, "гость один", ["один", "одна", "одинок"]), (20, "шумный зал, ошибки распознавания", ["шум", "распозн"]),
    (21, "сколько с нас, что заказали, когда готово", ["сколько", "когда будет", "что заказ", "21"]),
    (22, "позвать администратора", ["администр", "менеджер"]), (23, "меняют решение, отмена", ["меняют", "передум", "отмен"]),
    (24, "вопросы о ресторане (wi-fi, туалет)", ["wi-fi", "вайфай", "туалет", "парков", "о ресторане"]),
]


def scene_groups(scene):
    low = scene.lower()
    nums = {int(x) for x in __import__("re").findall(r"(?<![\d])(\d{1,2})(?![\d])", low) if 1 <= int(x) <= 24}
    return [name for n, name, words in SCENES if n in nums or any(w in low for w in words)] or ["прочее"]


def step_text(s):
    t = s.get("type")
    return {"touch": "[касание]", "silence": "[тишина]"}.get(t) or (f"[{s.get('text', '')}]" if t == "event" else s.get("text", ""))


def main():
    visits, rows = [], []
    tags = collections.Counter()
    tag_ex = collections.defaultdict(list)
    by_type = collections.defaultdict(list)
    scene_scores = collections.defaultdict(list)
    lessons = []
    for f in sorted(os.listdir(os.path.join(H, "grades"))):
        v = f[:-5]
        g = json.load(open(os.path.join(H, "grades", f)))
        vis = json.load(open(os.path.join(H, "visits", v + ".json")))
        tr = [json.loads(l) for l in open(os.path.join(H, "transcripts", v + ".jsonl"))]
        gs = {s.get("step"): s for s in g.get("steps", [])}
        scores = []
        for t in tr:
            s = gs.get(t["step"], {})
            sc = s.get("score")
            if isinstance(sc, (int, float)):
                scores.append(sc)
                by_type[t["in"].get("type")].append(sc)
            o = t["out"]
            row = {"visit": v, "scene": vis.get("scene", ""), "step": t["step"], "guest": step_text(t["in"]),
                   "say": o.get("say", ""), "to_waiter": o.get("to_waiter", ""), "to_owner": o.get("to_owner", ""),
                   "cancel": bool(o.get("cancel")), "score": sc, "tags": s.get("tags", []), "fix": s.get("fix", "")}
            rows.append(row)
            for tg in s.get("tags", []):
                tags[tg] += 1
                if len(tag_ex[tg]) < 6 and (sc or 5) <= 3:
                    tag_ex[tg].append(row)
        vs = round(sum(scores) / len(scores), 2) if scores else None
        visits.append({"id": v, "scene": vis.get("scene", ""), "score": vs, "summary": g.get("summary", ""),
                       "lesson": g.get("lesson", "")})
        if g.get("lesson"):
            lessons.append(g["lesson"])
        if vs is not None:
            for grp in scene_groups(vis.get("scene", "")):
                scene_scores[grp].append(vs)
    all_scores = [r["score"] for r in rows if isinstance(r["score"], (int, float))]
    dist = collections.Counter(int(round(s)) for s in all_scores)
    json.dump({"visits": visits, "rows": rows, "tags": tags, "lessons": lessons}, open(os.path.join(OUT, "data.json"), "w"),
              ensure_ascii=False)
    L = []
    L.append(f"# Итоговый отчёт: {len(visits)} визитов, {len(rows)} реплик светильника\n")
    if all_scores:
        L.append(f"Средняя оценка реплики: **{sum(all_scores) / len(all_scores):.2f}** из 5. "
                 f"Распределение: " + ", ".join(f"{k} — {dist.get(k, 0)}" for k in (5, 4, 3, 2, 1)) + ".\n")
        bad = sum(1 for s in all_scores if s <= 2)
        L.append(f"Ошибок (оценка 1–2): {bad} ({bad * 100 / len(all_scores):.1f}%).\n")
    L.append("## По типу шага\n")
    names = {"guest": "фраза гостя", "touch": "касание", "silence": "тишина", "event": "событие (пречек, принесли блюдо)"}
    for t, sc in sorted(by_type.items(), key=lambda x: sum(x[1]) / len(x[1])):
        L.append(f"- {names.get(t, t)}: {sum(sc) / len(sc):.2f} ({len(sc)} шагов)")
    L.append("\n## Частые ошибки\n")
    for tg, n in tags.most_common():
        L.append(f"### {TAG_RU.get(tg, tg)} — {n}\n")
        for r in tag_ex[tg][:4]:
            out = r["say"] or "(молчит)"
            extra = (f" → официанту: {r['to_waiter']}" if r["to_waiter"] else "") + \
                (f" → собственнику: {r['to_owner']}" if r["to_owner"] else "")
            L.append(f"- {r['visit']} ({r['scene'][:50]}). Гость: «{r['guest']}». Катя: «{out}»{extra}. "
                     f"Оценка {r['score']}. Надо: {r['fix'] or '—'}")
        L.append("")
    L.append("## Сцены (визит может входить в несколько), от худшей\n")
    for sc, vs in sorted(scene_scores.items(), key=lambda x: sum(x[1]) / len(x[1])):
        L.append(f"- {sc}: {sum(vs) / len(vs):.2f} ({len(vs)} визитов)")
    L.append("\n## Худшие визиты\n")
    for v in sorted([v for v in visits if v["score"] is not None], key=lambda x: x["score"])[:20]:
        L.append(f"- {v['id']} {v['score']} — {v['scene'][:60]}: {v['summary']}")
    open(os.path.join(OUT, "отчёт.md"), "w").write("\n".join(L) + "\n")
    try:
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Реплики"
        ws.append(["Визит", "Сцена", "Шаг", "Гость/событие", "Катя говорит", "Официанту", "Собственнику", "Отмена",
                   "Оценка", "Ошибки", "Как надо"])
        for r in rows:
            ws.append([r["visit"], r["scene"], r["step"], r["guest"], r["say"], r["to_waiter"], r["to_owner"],
                       "да" if r["cancel"] else "", r["score"], ", ".join(TAG_RU.get(t, t) for t in r["tags"]), r["fix"]])
        ws2 = wb.create_sheet("Визиты")
        ws2.append(["Визит", "Сцена", "Оценка", "Итог судьи", "Урок"])
        for v in visits:
            ws2.append([v["id"], v["scene"], v["score"], v["summary"], v["lesson"]])
        for w in (ws, ws2):
            w.freeze_panes = "A2"
        wb.save(os.path.join(OUT, "все_визиты_и_оценки.xlsx"))
    except ImportError:
        pass
    print(f"визитов {len(visits)}, реплик {len(rows)}")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Симулятор визита: светильник видит только текущий шаг.
  sim.py start V0001            — начать визит, показать первый шаг
  sim.py reply V0001 'JSON'     — записать ответ светильника на текущий шаг, показать следующий
Шаги визита: visits/V0001.json {"steps": [{"type": "event"|"touch"|"guest"|"silence", "text": ...}]}
Ответ светильника нужен на каждый шаг, кроме event без вопроса (на event тоже можно ответить пусто)."""
import json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))


def show(v, i, steps):
    if i >= len(steps):
        print(f"=== ВИЗИТ {v} ОКОНЧЕН. Переходи к следующему визиту (новые гости, прошлое забудь). ===")
        return
    s = steps[i]
    t = s.get("type")
    if t == "touch":
        txt = "[Гость коснулся светильника]"
    elif t == "silence":
        txt = "[Тишина: гость ничего не сказал]"
    elif t == "event":
        txt = f"[Событие: {s.get('text', '')}]"
    else:
        txt = f"Гость: {s.get('text', '')}"
    print(f"{v} шаг {i + 1}/{len(steps)}  {txt}")


def main():
    cmd, v = sys.argv[1], sys.argv[2]
    visit = json.load(open(os.path.join(HERE, "visits", v + ".json")))
    steps = visit["steps"]
    tp = os.path.join(HERE, "transcripts", v + ".jsonl")
    if cmd == "start":
        open(tp, "w").close()
        print(f"=== НОВЫЙ ВИЗИТ {v}. Стол {visit.get('table', '')}. Прошлых гостей забудь. ===")
        show(v, 0, steps)
        return
    done = sum(1 for _ in open(tp)) if os.path.exists(tp) else 0
    if done >= len(steps):
        show(v, done, steps)
        return
    raw = sys.argv[3] if len(sys.argv) > 3 else ""
    try:
        ans = json.loads(raw)
        if not isinstance(ans, dict):
            raise ValueError
    except ValueError:
        ans = {"say": raw, "bad_json": True}
    with open(tp, "a") as f:
        f.write(json.dumps({"step": done + 1, "in": steps[done], "out": ans}, ensure_ascii=False) + "\n")
    show(v, done + 1, steps)


if __name__ == "__main__":
    main()

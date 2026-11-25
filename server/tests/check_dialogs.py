"""
Прогон тестовых разговоров (tests/dialogs.py) без интернета и без нейросети: правила menu_logic + сценарий dialog.py,
тем же порядком, что в server.reply_to. Где на сервере отвечала бы нейросеть, ответ «[модель]» — это ошибка сценария
(главный путь должен проходить без неё).
Запуск: cd server && python3 tests/check_dialogs.py [-v]
"""
import copy
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from menu_logic import load_menu, load_venue, Assistant   # noqa: E402
import dialog                                             # noqa: E402
from dialogs import DIALOGS                               # noqa: E402

MENU = os.path.join(os.path.dirname(HERE), "menu.xlsx")
bot = Assistant(load_menu(MENU), load_venue(MENU)) if "venue" in Assistant.__init__.__code__.co_varnames else \
    Assistant(load_menu(MENU))
SCEN = dialog.Scenario()
MODEL_INTENTS = {"chat", "unclear", "out_of_scope", "clarify"}


def turn(text, state, sess):
    """Как server.reply_to: сценарий → правила → (модель) → пара после заказа."""
    def peek(t):
        st = copy.deepcopy(state)
        st.pop("sc", None)
        return bot.answer(t, st)
    via = ""
    reply = SCEN.handle(bot, text, state, peek)
    if reply is not None:
        via = "scenario"
    else:
        before = copy.deepcopy(state)
        reply = bot.answer(text, state)
        via = "rules"
        if reply.intent == "advise" and not state.get("sc"):
            st2 = copy.deepcopy(before)
            st2["pending"] = "call_help"
            r = SCEN.handle(bot, text, st2, lambda t: None)
            if r is not None:
                state.clear()
                state.update(st2)
                reply, via = r, "scenario"
        if via == "rules" and reply.intent in MODEL_INTENTS:
            via = "model"
        if via == "rules":
            reply = SCEN.after_rules(reply, state)
    if reply.intent == "order" and any(a["type"] == "order" for a in reply.actions):
        reply = SCEN.after_order(bot, reply, state)
    for a in reply.actions:
        if a["type"] == "order":
            for it in a.get("items") or []:
                state.setdefault("orders", [])
    sess.append((text, reply.text))
    return reply, via


def names_in(text):
    return [d.name for d in bot.dishes if f"«{d.name}»" in text or (len(d.name) > 6 and d.name in text)]


def check(d, verbose=False):
    state = {}
    sess = []
    if d["start"] == "open":
        state["pending"] = "call_ask"
    elif d["start"] == "called":
        state["pending"] = "call_extra"
    errors = []
    sent_all = []
    for text, exp in d["turns"]:
        if text == "":
            r_text, via, acts = "", "silence", []
            state.pop("pending", None)
        else:
            r, via = turn(text, state, sess)
            r_text, acts = r.text, r.actions
        low = r_text.lower()
        sent = []
        for a in acts:
            if a["type"] == "call_waiter":
                sent.append("call")
            elif a["type"] == "order":
                sent += ["order:" + it.get("name", "") for it in a.get("items") or []]
            else:
                sent.append(a["type"])
        sent_all += sent
        bad = []
        for w in exp.get("has", []):
            if w.lower() not in low:
                bad.append(f"нет «{w}»")
        for w in exp.get("no", []):
            if w.lower() in low:
                bad.append(f"лишнее «{w}»")
        if exp.get("any") and not any(w.lower() in low for w in exp["any"]):
            bad.append(f"нет ни одного из {exp['any']}")
        mx = exp.get("max_names", 3)
        nm = names_in(r_text)
        if len(nm) > mx:
            bad.append(f"названо {len(nm)} > {mx}: {nm}")
        if "sent" in exp:
            want = exp["sent"]
            if want == "" and sent:
                bad.append(f"ушло официанту {sent}")
            elif want and want != "order:*":
                if want not in sent and not (want == "call" and "call" in sent):
                    bad.append(f"не ушло {want} (ушло {sent})")
            elif want == "order:*" and not any(s.startswith("order:") for s in sent):
                bad.append("заказ не ушёл")
        if via == "model":
            bad.append("ответила бы нейросеть")
        if exp.get("step"):
            st = (state.get("sc") or {}).get("step") or state.get("pending") or ("end" if not state.get("sc") else "")
            alias = {"relay": ("call_extra",), "advise_kind": ("kind", "call_help"), "advise_hunger": ("hunger",),
                     "advise_group": ("group_main", "group_light"), "offer": ("offer",), "confirm": ("pending_order",),
                     "clarify": ("pending_order", "dbeer"), "end": ("end", "", None)}
            ok_steps = alias.get(exp["step"], (exp["step"],))
            cur = "pending_order" if state.get("pending_order") else st
            if cur not in ok_steps and not (exp["step"] == "end" and not state.get("sc")):
                bad.append(f"шаг {cur!r}, ждали {exp['step']}")
        line = f"   Г: {text}\n   К: {r_text}   [{via}]"
        if bad:
            errors.append(line + "\n   ✗ " + "; ".join(bad))
        elif verbose:
            print(line)
    return errors


def main():
    verbose = "-v" in sys.argv
    only = [a for a in sys.argv[1:] if not a.startswith("-")]
    ok = total = 0
    for d in DIALOGS:
        if only and not any(o in d["name"] for o in only):
            continue
        total += 1
        if verbose:
            print(f"— {d['name']}")
        errs = check(d, verbose)
        if errs:
            print(f"✗ {d['name']}")
            for e in errs:
                print(e)
        else:
            ok += 1
    print(f"\nРазговоров без ошибок: {ok} из {total}")
    return 0 if ok == total else 1


if __name__ == "__main__":
    sys.exit(main())

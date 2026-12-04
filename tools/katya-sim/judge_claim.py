#!/usr/bin/env python3
"""Выдать N готовых (светильник прошёл все шаги) и ещё не оценённых визитов. python3 judge_claim.py 10"""
import fcntl, json, os, sys
H = os.path.dirname(os.path.abspath(__file__))
n = int(sys.argv[1]) if len(sys.argv) > 1 else 10
with open(os.path.join(H, "judge.lock"), "w") as lk:
    fcntl.flock(lk, fcntl.LOCK_EX)
    cp = os.path.join(H, "judged_claimed.txt")
    claimed = set(open(cp).read().split()) if os.path.exists(cp) else set()
    out = []
    for f in sorted(os.listdir(os.path.join(H, "transcripts"))):
        v = f[:-6]
        if v in claimed:
            continue
        steps = len(json.load(open(os.path.join(H, "visits", v + ".json")))["steps"])
        if sum(1 for _ in open(os.path.join(H, "transcripts", f))) >= steps:
            out.append(v)
        if len(out) >= n:
            break
    open(cp, "a").write("".join(v + "\n" for v in out))
    print(" ".join(out) if out else "НЕТ")

#!/usr/bin/env python3
"""Выдать следующий непройденный визит (с блокировкой). Печатает номер или НЕТ."""
import fcntl, os
H = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(H, "claim.lock"), "w") as lk:
    fcntl.flock(lk, fcntl.LOCK_EX)
    cp = os.path.join(H, "claimed.txt")
    claimed = set(open(cp).read().split()) if os.path.exists(cp) else set()
    if len(claimed) >= 600:
        print("НЕТ"); raise SystemExit
    for f in sorted(os.listdir(os.path.join(H, "visits"))):
        v = f[:-5]
        if f.endswith(".json") and v not in claimed:
            open(cp, "a").write(v + "\n")
            print(v)
            break
    else:
        print("НЕТ")

"""
Рейтинг игры по месяцам и разбор одной игры. Общий для игры (quiz.py) и кабинета управляющего (manager/):
кабинет открывает базу игры только на чтение и берёт отсюда те же таблицы.
Каждый месяц — своя таблица; прошлые месяцы хранятся. Считаются только законченные игры (10 из 10 с разбором).
"""
import json
import sqlite3


def connect_ro(path):
    con = sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    return con


def months(con):
    """Месяцы, в которых были законченные игры, от нового к старому: ["2026-11", "2026-10", ...]."""
    return [r[0] for r in con.execute("SELECT DISTINCT month FROM games WHERE status = 'done' ORDER BY month DESC")]


def table(con, month):
    """Таблица месяца: [{"player_id", "name", "best", "avg", "games", "last"}], лучшие сверху."""
    rows = con.execute(
        "SELECT p.id AS player_id, p.name, MAX(g.score) AS best, ROUND(AVG(g.score), 1) AS avg, COUNT(*) AS games, "
        "MAX(g.finished) AS last FROM games g JOIN players p ON p.id = g.player_id "
        "WHERE g.status = 'done' AND g.month = ? GROUP BY p.id ORDER BY best DESC, avg DESC, games DESC, p.name",
        (month,)).fetchall()
    return [dict(r) for r in rows]


def games(con, month=None, player_id=None, limit=200):
    """Законченные игры (новые сверху): [{"id", "player_id", "name", "score", "finished", "model"}]."""
    where, args = ["g.status = 'done'"], []
    if month:
        where.append("g.month = ?")
        args.append(month)
    if player_id:
        where.append("g.player_id = ?")
        args.append(player_id)
    rows = con.execute("SELECT g.id, g.player_id, p.name, g.score, g.finished, g.model FROM games g "
                       "JOIN players p ON p.id = g.player_id WHERE " + " AND ".join(where) +
                       " ORDER BY g.finished DESC LIMIT ?", (*args, limit)).fetchall()
    return [dict(r) for r in rows]


def game(con, gid):
    """Игра с разбором по вопросам или None."""
    g = con.execute("SELECT g.*, p.name FROM games g JOIN players p ON p.id = g.player_id WHERE g.id = ?",
                    (gid,)).fetchone()
    if not g:
        return None
    out = {k: g[k] for k in ("id", "player_id", "name", "status", "score", "started", "finished", "month", "model")}
    out["answers"] = []
    for a in con.execute("SELECT * FROM answers WHERE game_id = ? ORDER BY n", (gid,)):
        r = json.loads(a["review"] or "{}")
        out["answers"].append({"n": a["n"], "kind": a["kind"], "dish": a["dish"], "question": a["question"],
                               "heard": a["heard"], "score": a["score"], "review": r})
    return out

"""
Проверка игры-тренажёра без интернета: поднимает игру на свободном порту с временной базой, подставным списком
сотрудников iiko, подставным ИИ, распознаванием и озвучкой и проходит сценарии через API: приглашение и ПИН,
10 вопросов по карточкам меню, ответы голосом и текстом, разбор, рейтинг по месяцам, история.
Автообновление ставит новую версию, только если проверка прошла.

Запуск:  python3 check_quiz.py
"""
import contextlib
import http.client
import io
import json
import os
import random
import re
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ.setdefault("WAITER_SERVER_DIR", os.path.join(HERE, "..", "server"))
TEST_MENU = os.path.join(os.environ["WAITER_SERVER_DIR"], "tests", "menu_test.xlsx")
REAL_MENU = os.path.join(os.environ["WAITER_SERVER_DIR"], "menu.xlsx")
os.environ["MENU_FILE"] = TEST_MENU
os.environ["CABINET_DB"] = os.path.join(tempfile.gettempdir(), "нет-такой-базы", "cabinet.db")
for k in ("YC_API_KEY", "YC_FOLDER_ID", "GIGACHAT_AUTH_KEY"):
    os.environ.pop(k, None)
import game             # noqa: E402
import quiz             # noqa: E402
import rating           # noqa: E402
import speech           # noqa: E402

failed = []
total = 0


def check(cond, what):
    global total
    total += 1
    if not cond:
        failed.append(what)
        print("  НЕ ПРОЙДЕНО:", what)


class Client:
    def __init__(self, port):
        self.port = port
        self.cookie = ""

    def call(self, method, path, body=None, csrf=True, raw=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        h = {}
        if self.cookie:
            h["Cookie"] = self.cookie
        if csrf and method != "GET":
            h["X-Quiz"] = "1"
        data = None
        if raw is not None:
            data = raw
            h["Content-Type"] = "application/octet-stream"
        elif body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        c.request(method, "/quiz/api/" + path, body=data, headers=h)
        r = c.getresponse()
        payload = r.read()
        sc = r.getheader("Set-Cookie")
        if sc:
            val = sc.split(";")[0]
            self.cookie = "" if val.endswith("=") else val
        if r.getheader("Content-Type", "").startswith("application/json"):
            payload = json.loads(payload)
        c.close()
        return r.status, payload


STAFF = [{"id": "e-anna", "name": "Анна Смирнова", "role": "Официант"},
         {"id": "e-oleg", "name": "Олег Петров", "role": "Официант"},
         {"id": "e-olga", "name": "Ольга Петрова", "role": "Администратор"}]


class FakeLLM:
    """Подставная модель: ставит баллы по тому, совпал ли ответ с карточкой, и иногда «выдумывает» цифры."""

    def __init__(self, broken=False, invent=False):
        self.broken = broken
        self.invent = invent
        self.calls = []

    def _call_sync(self, system, user, max_tokens, temperature, model=None, timeout=None):
        self.calls.append(user)
        if self.broken:
            raise OSError("нет связи")
        assert "КАРТОЧКА МЕНЮ" in user and "ОТВЕТ ОФИЦИАНТА" in user and "ТОЛЬКО из карточки" in system
        heard = re.search(r"ОТВЕТ ОФИЦИАНТА: «(.*)»", user, re.S).group(1)
        good = "правильно" in heard
        return "Вот разбор:\n" + json.dumps({
            "верно": "Названо главное." if good else "", "упущено": "" if good else "Не названы факты карточки.",
            "совет": "Предложите гостю вино к блюду.",
            "пример": "Это блюдо стоит 99999 рублей." if self.invent else "Рекомендую это блюдо, оно прекрасно.",
            "точность": 4 if good else 1, "полнота": 3 if good else 9, "продажа": 2 if good else 0,
            "вежливость": 1}, ensure_ascii=False)


def wait_done(cl, gid, seconds=20):
    end = time.time() + seconds
    while time.time() < end:
        st, g = cl.call("GET", "game?id=%d" % gid)
        if st == 200 and g.get("status") == "done":
            return g
        time.sleep(0.1)
    return None


def play(cl, pin, answers):
    """Сыграть игру: answers(n, вопрос) -> ("voice"|"text", текст). Возвращает (id, разбор)."""
    st, g = cl.call("POST", "game/start", {"pin": pin})
    assert st == 200, g
    for q in g["questions"]:
        how, text = answers(q["n"], q)
        if how == "voice":
            HEARD[0] = text
            st, r = cl.call("POST", "game/answer?id=%d&n=%d" % (g["id"], q["n"]), raw=b"\x01\x00" * 16000)
        else:
            st, r = cl.call("POST", "game/answer?id=%d&n=%d" % (g["id"], q["n"]), {"text": text})
        assert st == 200, r
    st, r = cl.call("POST", "game/finish", {"id": g["id"]})
    assert st == 200, r
    return g["id"], wait_done(cl, g["id"])


HEARD = [""]


def main():
    tmp = tempfile.mkdtemp(prefix="quiz-check-")
    try:
        print("Вопросы по карточкам меню")
        check_questions()
        print("Разбор ответа")
        check_grader()
        srv = quiz.make_server("127.0.0.1", 0, data=tmp)
        import threading
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            run(srv.server_address[1], tmp)
        finally:
            srv.shutdown()
    finally:
        quiz.work.set()
        shutil.rmtree(tmp, ignore_errors=True)
    print("Итог: %d из %d проверок пройдено" % (total - len(failed), total))
    if failed:
        sys.exit(1)


def check_questions():
    for path, name in ((REAL_MENU, "меню ресторана"), (TEST_MENU, "учебное меню")):
        dishes = game.load_dishes(path)
        for seed in range(30):
            qs = game.pick_questions(dishes, rnd=random.Random(seed))
            if len(qs) != 10 or len({q["dish"] for q in qs if q["kind"] != "allergy"}) != len([q for q in qs if q["kind"] != "allergy"]):
                check(False, "%s: 10 вопросов, блюда не повторяются (seed %d)" % (name, seed))
                break
        else:
            check(True, name)
        kinds = {q["kind"] for s in range(30) for q in game.pick_questions(dishes, rnd=random.Random(s))}
        check(kinds >= set(game.KINDS) - ({"cooking"} if not any(d.cooking for d in dishes) else set()),
              "%s: встречаются все виды вопросов (%s)" % (name, ", ".join(sorted(set(game.KINDS) - kinds)) or "все"))
    dishes = game.load_dishes(REAL_MENU)
    by = {d.name: d for d in dishes}
    rnd = random.Random(1)
    for d in dishes:
        for kind in ("composition", "weight", "price", "allergens", "story", "pairing"):
            if not game.able(kind, d):
                continue
            q = game.make_question(kind, d, dishes, rnd)
            if d.name not in q["card"] or d.name not in q["text"] or not q["example"] or not q["keys"]:
                check(False, "вопрос «%s» по «%s» собран из карточки" % (kind, d.name))
                return
            if not game.numbers_ok(q["example"], q["card"]):
                check(False, "в образце ответа только цифры карточки: %s / %s" % (kind, d.name))
                return
    q = game.make_question("price", by["Иль Лупо"], dishes, rnd)
    check(str(by["Иль Лупо"].price) in q["card"] and "бокал" in q["example"], "цена вина: за бокал и бутылка из карточки")
    q = game.make_question("pairing", next(d for d in dishes if d.wine and d.food), dishes, rnd)
    d = next(d for d in dishes if d.wine and d.food)
    check(all(n in by for n in q["keys"]) and q["keys"][0] == d.wine and "Можно предложить из меню: «%s»" % d.wine in q["card"],
          "«что предложить» — только блюда меню, вино из карточки первым")
    for d, a in game.allergy_choices(dishes)[:40]:
        q = game.make_question("allergy", d, dishes, rnd, a)
        safe = [x for x in dishes if x.category == d.category and x.food and x.allergens_known and a not in x.allergens]
        if not safe or any(a in by[n].allergens for n in q["keys"]) or set(q["keys"]) != {x.name for x in safe}:
            check(False, "гость с аллергией на %s: советуем только блюда без неё (%s)" % (a, d.category))
            return
    check(True, "гость с аллергией: советуем только блюда без аллергена")
    check(game.make_question("allergy", d, dishes, rnd, a)["text"].count("«") == 1,
          "вопрос про аллергию называет раздел меню")


def check_grader():
    dishes = game.load_dishes(REAL_MENU)
    d = next(x for x in dishes if x.food and x.composition and x.price)
    q = game.make_question("composition", d, dishes, random.Random(2))
    good = FakeLLM()
    g = game.Grader([("Модель", good, "m")], log=lambda *a: None)
    r = g.grade(q, "правильно")
    check(game.score_of(r) == 10 and r["model"] == "Модель" and r["good"], "хороший ответ — 10 баллов")
    r = g.grade(q, "что-то не то")
    check(r["completeness"] == 3 and game.score_of(r) == 1 + 3 + 0 + 1, "баллы модели обрезаются до предела критерия")
    r = game.Grader([("Выдумщик", FakeLLM(invent=True), "m")], log=lambda *a: None).grade(q, "правильно")
    check(r["example"] == q["example"] and "99999" not in json.dumps(r, ensure_ascii=False),
          "придуманная моделью цифра не показывается: образец из карточки")
    broken, spare = FakeLLM(broken=True), FakeLLM()
    r = game.Grader([("Сломанная", broken, "a"), ("Запасная", spare, "b")], log=lambda *a: None).grade(q, "правильно")
    check(r["model"] == "Запасная" and broken.calls and spare.calls, "не ответила первая модель — разбирает запасная")
    r = game.Grader([("Сломанная", FakeLLM(broken=True), "a")], log=lambda *a: None).grade(q, d.composition)
    check(r["model"] == "" and r["accuracy"] == 4 and r["completeness"] == 3 and r["example"] == q["example"],
          "модели не ответили — разбор программой по карточке")
    calls = len(good.calls)
    r = g.grade(q, "  ")
    check(game.score_of(r) == 0 and len(good.calls) == calls and "Ответа не было" in r["missed"],
          "«не знаю» — 0 баллов без запроса к модели")
    pq = game.make_question("price", d, dishes, random.Random(2))
    r = game.plain_review(pq, "Стоит %d рублей, рекомендую, пожалуйста" % d.price)
    check(game.score_of(r) == 10, "разбор программой: верная цена, предложение и вежливость")
    r = game.plain_review(pq, "Стоит %d рублей" % (d.price + 1))
    check(r["accuracy"] == 0 and r["completeness"] == 0, "разбор программой: неверная цена — 0 за точность")


def run(port, tmp):
    db = quiz.db
    model = FakeLLM()
    quiz.GRADER = game.Grader([("Модель", model, "m")], log=lambda *a: None)
    quiz.RECOGNIZE = lambda pcm, rate: HEARD[0]
    spoken = []
    quiz.SYNTHESIZE = lambda text, cache: (spoken.append(text), speech.wav(b"\x00\x00" * 100))[1]
    quiz.STAFF = STAFF
    os.environ["YC_API_KEY"] = "проверка"

    print("Приглашения из списка iiko")
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        quiz.main(["staff"])
    check("1. Анна Смирнова — Официант" in out.getvalue(), "список сотрудников iiko с номерами")
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        quiz.main(["invite", "1", "Олег"])
    links = dict(re.findall(r"^(.+?): \S+/quiz/#invite=([\w-]+)$", out.getvalue(), re.M))
    check(set(links) == {"Анна Смирнова", "Олег Петров"}, "приглашения по номеру и по имени")
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            quiz.main(["invite", "Петров"])
        check(False, "неоднозначное имя не принимается")
    except SystemExit as e:
        check("подходят 2" in str(e), "неоднозначное имя не принимается")
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        quiz.main(["staff"])
    check("Анна Смирнова — Официант  [играет]" in out.getvalue(), "в списке видно, кто уже играет")
    quiz.db = db

    anna, oleg, stranger = Client(port), Client(port), Client(port)
    st, r = anna.call("GET", "invite?token=" + links["Анна Смирнова"])
    check(st == 200 and r["name"] == "Анна Смирнова", "приглашение показывает имя")
    st, r = anna.call("POST", "invite/accept", {"token": links["Анна Смирнова"], "pin": "12a"})
    check(st == 400 and "ПИН" in r["error"], "ПИН — только 4–6 цифр")
    st, _ = anna.call("POST", "invite/accept", {"token": links["Анна Смирнова"], "pin": "2580"}, csrf=False)
    check(st == 403, "запрос без заголовка X-Quiz отклоняется")
    st, _ = anna.call("POST", "invite/accept", {"token": links["Анна Смирнова"], "pin": "2580"})
    check(st == 200 and anna.cookie, "приглашение принято, телефон привязан")
    st, _ = stranger.call("POST", "invite/accept", {"token": links["Анна Смирнова"], "pin": "1111"})
    check(st == 404, "приглашение одноразовое")
    st, _ = oleg.call("POST", "invite/accept", {"token": links["Олег Петров"], "pin": "777777"})
    st, r = stranger.call("GET", "me")
    check(st == 401, "без приглашения игра не открывается")
    st, r = anna.call("GET", "me")
    check(st == 200 and r["name"] == "Анна Смирнова" and r["voice"] and r["game"] is None, "телефон помнит игрока")

    print("Игра")
    st, r = anna.call("POST", "game/start", {"pin": "0000"})
    check(st == 403 and "ПИН" in r["error"], "неверный ПИН — игра не начинается")
    st, g = anna.call("POST", "game/start", {"pin": "2580"})
    check(st == 200 and len(g["questions"]) == 10 and all(q["text"] and q["kind"] for q in g["questions"]),
          "игра: 10 вопросов")
    gid = g["id"]
    st, r = anna.call("GET", "me")
    check(r["game"] == gid, "незаконченная игра продолжается")
    st, wav = anna.call("GET", "game/audio?id=%d&n=3" % gid)
    check(st == 200 and wav[:4] == b"RIFF" and spoken[-1] == "Вопрос 3. " + g["questions"][2]["text"],
          "вопрос озвучивается (WAV)")
    st, _ = oleg.call("GET", "game/audio?id=%d&n=3" % gid)
    check(st == 404, "чужая игра недоступна")
    HEARD[0] = "правильно, рекомендую"
    st, r = anna.call("POST", "game/answer?id=%d&n=1" % gid, raw=b"\x01\x00" * 16000)
    check(st == 200 and r["heard"] == "правильно, рекомендую", "ответ голосом распознан")
    HEARD[0] = ""
    st, r = anna.call("POST", "game/answer?id=%d&n=2" % gid, raw=b"\x01\x00" * 16000)
    check(st == 422, "тишина — просим ответить ещё раз")
    st, r = anna.call("POST", "game/answer?id=%d&n=2" % gid, raw=b"\x01\x00" * 100)
    check(st == 400, "слишком короткая запись не отправляется в распознавание")
    st, r = anna.call("POST", "game/finish", {"id": gid})
    check(st == 400 and "осталось 9" in r["error"], "закончить можно только после всех 10 ответов")
    for n in range(2, 11):
        anna.call("POST", "game/answer?id=%d&n=%d" % (gid, n), {"text": "правильно" if n % 2 else ""})
    deadline = time.time() + 10
    while time.time() < deadline and db.one("SELECT COUNT(*) AS c FROM answers WHERE game_id = ? AND graded = 0", gid)["c"]:
        time.sleep(0.05)
    check(db.one("SELECT COUNT(*) AS c FROM answers WHERE game_id = ? AND graded = 1", gid)["c"] == 10,
          "ответы разбираются, пока официант отвечает на следующие")
    st, r = anna.call("POST", "game/answer?id=%d&n=10" % gid, {"text": "правильно"})
    check(st == 200, "ответ можно перезаписать до конца игры")
    st, r = anna.call("GET", "rating")
    check(st == 200 and r["table"] == [], "до конца игры её нет в рейтинге")
    st, _ = anna.call("POST", "game/finish", {"id": gid})
    rev = wait_done(anna, gid)
    check(rev is not None, "после 10 вопросов — общий разбор")
    if not rev:
        return
    by_n = {a["n"]: a for a in rev["answers"]}
    check(len(rev["answers"]) == 10 and all(set(a["review"]) >= {"good", "missed", "advice", "example", "accuracy"}
                                            for a in rev["answers"]), "по каждому вопросу: верно, упущено, совет, пример")
    check(by_n[1]["score"] == 10 and by_n[10]["score"] == 10 and by_n[2]["score"] == 0 and by_n[3]["score"] == 10,
          "баллы за вопросы: верно 10, «не знаю» 0, перезаписанный ответ разобран заново")
    check(rev["score"] == sum(a["score"] for a in rev["answers"]) == 60, "итог — сумма баллов (до 100)")
    st, r = anna.call("POST", "game/answer?id=%d&n=1" % gid, {"text": "ещё"})
    check(st == 409, "законченную игру менять нельзя")

    print("Рейтинг по месяцам")
    play(oleg, "777777", lambda n, q: ("text", "правильно"))
    play(oleg, "777777", lambda n, q: ("text", "правильно" if n <= 5 else ""))
    st, r = anna.call("GET", "rating")
    t = {x["name"]: x for x in r["table"]}
    check(r["table"][0]["name"] == "Олег Петров" and t["Олег Петров"]["best"] == 100 and t["Олег Петров"]["avg"] == 75
          and t["Олег Петров"]["games"] == 2 and t["Анна Смирнова"]["games"] == 1,
          "таблица месяца: лучший результат, средний балл, число игр")
    check(r["me"] == t["Анна Смирнова"]["player_id"], "в рейтинге видно себя")
    db.run("UPDATE games SET month = '2026-01' WHERE id = ?", gid)
    st, r = anna.call("GET", "rating")
    check([x["name"] for x in r["table"]] == ["Олег Петров"] and "2026-01" in r["months"],
          "каждый месяц — новая таблица, прошлый месяц в списке")
    st, r = oleg.call("GET", "rating?month=2026-01")
    check(st == 200 and [x["name"] for x in r["table"]] == ["Анна Смирнова"], "прошлый месяц открывается всем")
    st, r = anna.call("GET", "history")
    check(st == 200 and [x["id"] for x in r["games"]] == [gid], "мои игры: только свои")
    st, r = anna.call("GET", "game?id=%d" % gid)
    check(st == 200 and r["score"] == 60, "старый разбор открывается")

    print("Без ИИ, старые и брошенные игры")
    quiz.GRADER = game.Grader([], log=lambda *a: None)
    gid2, rev = play(anna, "2580", lambda n, q: ("text", ""))
    check(rev and rev["score"] == 0 and rev["model"] == "без ИИ", "без моделей игра всё равно заканчивается разбором")
    quiz.GRADER = game.Grader([("Модель", model, "m")], log=lambda *a: None)
    st, g = anna.call("POST", "game/start", {"pin": "2580"})
    db.run("UPDATE games SET started = started - ? WHERE id = ?", quiz.GAME_HOURS * 3600 + 5, g["id"])
    st, r = anna.call("GET", "me")
    check(r["game"] is None, "брошенная игра через 3 часа не продолжается")
    st, g2 = anna.call("POST", "game/start", {"pin": "2580"})
    st, g3 = anna.call("POST", "game/start", {"pin": "2580"})
    check(db.one("SELECT status FROM games WHERE id = ?", g2["id"])["status"] == "abandoned", "новая игра бросает прежнюю")
    for _ in range(quiz.PIN_LIMIT[0]):
        oleg.call("POST", "game/start", {"pin": "1"})
    st, r = oleg.call("POST", "game/start", {"pin": "777777"})
    check(st == 429, "подбор ПИН: после 8 ошибок пауза 15 минут")
    quiz.PIN_FAILS.clear()

    print("Кабинет управляющего читает базу игры")
    con = rating.connect_ro(db.path)
    try:
        months = rating.months(con)
        table = rating.table(con, time.strftime("%Y-%m"))
        detail = rating.game(con, gid)
    finally:
        con.close()
    check(months[-1] == "2026-01" and table and detail["answers"][0]["question"], "рейтинг и разбор открываются только на чтение")

    print("Приглашения из кабинета управляющего")
    check_internal(port)

    print("Страница и доступ")
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request("GET", "/quiz/")
    r = c.getresponse()
    page = r.read().decode()
    check(r.status == 200 and "Тренажёр официанта" in page and "game/answer" in page, "страница игры открывается")
    c.request("GET", "/quiz/manifest.json")
    r = c.getresponse()
    check(r.status == 200 and json.loads(r.read())["start_url"] == "/quiz/", "игра ставится на телефон (манифест)")
    c.close()
    with contextlib.redirect_stdout(io.StringIO()):
        quiz.main(["remove", "Анна"])
    quiz.db = db
    st, _ = anna.call("GET", "me")
    check(st == 401, "убранный игрок больше не входит")
    st, r = oleg.call("GET", "rating?month=2026-01")
    check([x["name"] for x in r["table"]] == ["Анна Смирнова"], "результаты убранного игрока остаются в истории")
    st, _ = oleg.call("POST", "logout")
    st, _ = oleg.call("GET", "me")
    check(st == 401, "телефон можно отвязать")
    os.environ.pop("YC_API_KEY", None)
    quiz.GRADER = quiz.STAFF = None


def internal(port, method, what, body=None, token="секрет-проверки", fwd=False):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    h = {"X-Quiz-Internal": token, "Content-Type": "application/json"}
    if fwd:
        h["X-Forwarded-For"] = "203.0.113.5"
    c.request(method, "/quiz/internal/" + what, body=json.dumps(body).encode() if body is not None else None, headers=h)
    r = c.getresponse()
    data = json.loads(r.read() or b"{}")
    c.close()
    return r.status, data


def check_internal(port):
    quiz.INTERNAL_TOKEN = ""
    st, _ = internal(port, "GET", "staff", token="")
    check(st == 404, "без общего секрета приглашений нет")
    quiz.INTERNAL_TOKEN = "секрет-проверки".encode("utf-8").hex()
    st, _ = internal(port, "GET", "staff", token="чужой".encode().hex())
    check(st == 404, "чужой секрет не подходит")
    st, _ = internal(port, "GET", "staff", token=quiz.INTERNAL_TOKEN, fwd=True)
    check(st == 404, "приглашения не открываются снаружи (через Caddy)")
    st, r = internal(port, "GET", "staff", token=quiz.INTERNAL_TOKEN)
    state = {p["name"]: p["state"] for p in r.get("staff", [])}
    check(st == 200 and state == {"Анна Смирнова": "playing", "Олег Петров": "playing", "Ольга Петрова": ""},
          "кабинет видит сотрудников iiko и кто уже играет")
    st, r = internal(port, "POST", "invite", {"id": "e-olga"}, token=quiz.INTERNAL_TOKEN)
    check(st == 200 and r["name"] == "Ольга Петрова" and "/quiz/#invite=" in r["link"], "приглашение из кабинета — ссылка")
    st, r = internal(port, "GET", "staff", token=quiz.INTERNAL_TOKEN)
    check({p["name"]: p["state"] for p in r["staff"]}["Ольга Петрова"] == "invited", "приглашённый отмечен")
    st, _ = internal(port, "POST", "invite", {"id": "нет"}, token=quiz.INTERNAL_TOKEN)
    check(st == 404, "приглашение только сотруднику из iiko")
    st, _ = internal(port, "POST", "remove", {"id": "e-olga"}, token=quiz.INTERNAL_TOKEN)
    st, r = internal(port, "GET", "staff", token=quiz.INTERNAL_TOKEN)
    check(st == 200 and {p["name"]: p["state"] for p in r["staff"]}["Ольга Петрова"] == "", "игрока можно убрать из кабинета")
    print("Образцы для Кати")
    check_gold(port)
    quiz.INTERNAL_TOKEN = ""


def check_gold(port):
    import llm                       # server/llm.py: так образцы читает Катя
    tok = quiz.INTERNAL_TOKEN
    path = os.path.join(quiz.DATA, "gold.json")
    examples = llm.GoldExamples(path)
    st, r = internal(port, "GET", "gold", token=tok)
    cands = r.get("candidates") or []
    check(st == 200 and cands and r["gold"] == [] and examples.load() == [], "кандидаты в образцы есть, образцов пока нет")
    check(all(c["score"] >= quiz.GOLD_MIN and c["kind"] in quiz.GOLD_KINDS for c in cands),
          "кандидаты: балл от 8, без вопросов про аллергены")
    st, _ = internal(port, "GET", "gold", token=tok, fwd=True)
    check(st == 404, "образцы не открываются снаружи")
    c, other = cands[0], cands[1]
    st, r = internal(port, "POST", "gold/add", {"game_id": c["game_id"], "n": c["n"], "text": "Стоит 99999 рублей"}, token=tok)
    check(st == 400 and "карточк" in r.get("error", ""), "образец с числами не из карточки не принимается")
    text = "Правильно, рекомендую: это блюдо у нас очень любят."
    st, _ = internal(port, "POST", "gold/add", {"game_id": c["game_id"], "n": c["n"], "text": "  " + text + " "}, token=tok)
    st2, _ = internal(port, "POST", "gold/skip", {"game_id": other["game_id"], "n": other["n"]}, token=tok)
    st3, r = internal(port, "GET", "gold", token=tok)
    left = {(x["game_id"], x["n"]) for x in r["candidates"]}
    check(st == st2 == st3 == 200 and [g["text"] for g in r["gold"]] == [text] and
          not left & {(c["game_id"], c["n"]), (other["game_id"], other["n"])},
          "«В эталон» (текст поправлен) и «Не подходит»: ответ уходит из кандидатов")
    with open(path, encoding="utf-8") as f:
        items = json.load(f)["items"]
    check([(i["dish"], i["kind"], i["text"]) for i in items] == [(c["dish"], c["kind"], text)], "эталон записан для Кати (gold.json)")
    block = examples.block([c["dish"]], "")
    check("ОБРАЗЦЫ НАШИХ ЛУЧШИХ ОФИЦИАНТОВ" in block and text in block and c["question"] in block,
          "Катя видит образец про это блюдо")
    check(examples.block(["Блюдо, которого нет"]) == "" and examples.stamp(["Блюдо, которого нет"]) == "",
          "образцы про другие блюда Кате не подсказываются")
    stamp = examples.stamp([c["dish"]])
    a = quiz.db.one("SELECT game_id, n FROM answers a JOIN games g ON g.id = a.game_id WHERE g.status = 'done' "
                    "AND a.n != ? ORDER BY a.game_id LIMIT 1", c["n"])
    quiz.db.run("UPDATE answers SET kind = 'allergy' WHERE game_id = ? AND n = ?", a["game_id"], a["n"])
    st, r = internal(port, "POST", "gold/add", {"game_id": a["game_id"], "n": a["n"], "text": text}, token=tok)
    check(st == 400 and "аллерген" in r.get("error", ""), "ответ про аллергены в образцы не берётся")
    gid = quiz.db.one("SELECT id FROM gold WHERE status = 'gold'")["id"]
    st, _ = internal(port, "POST", "gold/remove", {"id": gid}, token=tok)
    st2, _ = internal(port, "POST", "gold/remove", {"id": gid}, token=tok)
    time.sleep(0.05)
    check(st == 200 and st2 == 404 and examples.load() == [] and examples.stamp([c["dish"]]) != stamp,
          "образец можно убрать — Катя его больше не видит")


if __name__ == "__main__":
    main()

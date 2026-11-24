"""Истории о винах для Кати (просьба Андрея 24.11.2026): готовые тексты, без нейросети.

Где лежат:
  wine_stories.json рядом с этим файлом — истории по умолчанию (факты собраны по производителю и вину,
      а если о вине почти ничего нет — про регион и сорт, такие помечены basis = «регион и сорт»);
  <папка ресторана в кабинете>/wine_stories.json — правки ресторана: {"Название вина": "текст"}.
      Пустой текст = вернуть историю по умолчанию. Пишет только кабинет (Меню → «Истории о винах»).

К тексту программа сама добавляет 1–2 блюда из колонки «Вино к блюду» меню, поэтому пары всегда из меню.
Цену и объём история не называет: их гость спросит сам.
"""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_FILE = os.path.join(HERE, "wine_stories.json")
OWN_NAME = "wine_stories.json"
MAX_TEXT = 1200


def norm(name):
    return " ".join(str(name or "").lower().replace("ё", "е").replace("’", "'").split())


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def defaults(path=DEFAULT_FILE):
    """{норм. название: {"name", "text", "basis", "check", "sources"}}"""
    data = _read(path).get("wines") or {}
    return {norm(k): dict(v, name=k) for k, v in data.items() if isinstance(v, dict) and v.get("text")}


def own(path):
    """Правки ресторана: {норм. название: текст}."""
    data = _read(path) if path else {}
    return {norm(k): str(v).strip() for k, v in data.items() if isinstance(v, str) and str(v).strip()}


def pairing(wine, dishes):
    """Блюда, к которым меню советует это вино (колонка «Вино к блюду»), не больше двух."""
    key = norm(wine.name)
    hit = [d.name for d in dishes if d.available and d.wine and norm(d.wine) == key]
    return hit[:2]


def with_pairing(text, wine, dishes):
    names = pairing(wine, dishes)
    if not names:
        return text
    pair = " и ".join(f"«{n}»" for n in names)
    return f"{text.rstrip()} {'Из нашего меню к нему хорошо подойдут' if len(names) > 1 else 'Из нашего меню к нему хорошо подойдёт'} {pair}."


def texts(dishes, own_path=None, default_path=DEFAULT_FILE, category="Вино"):
    """{id вина: готовый текст истории} для вин меню. Своё у ресторана главнее."""
    base, mine = defaults(default_path), own(own_path)
    out = {}
    for d in dishes:
        if d.category != category:
            continue
        k = norm(d.name)
        if k in mine:
            out[d.id] = mine[k]          # ресторан написал сам: как есть, без добавок
        elif k in base:
            out[d.id] = with_pairing(base[k]["text"], d, dishes)
    return out


def table(dishes, own_path=None, default_path=DEFAULT_FILE, category="Вино"):
    """Для кабинета: по каждому вину меню — исходный текст, свой текст, пометки и источники."""
    base, mine = defaults(default_path), own(own_path)
    rows = []
    for d in dishes:
        if d.category != category:
            continue
        k = norm(d.name)
        b = base.get(k) or {}
        rows.append({"name": d.name, "about": d.composition,
                     "default": with_pairing(b["text"], d, dishes) if b else "",
                     "own": mine.get(k, ""), "basis": b.get("basis", ""), "check": b.get("check", ""),
                     "sources": b.get("sources", [])})
    return rows


def save_own(path, name, text):
    """Записать (или убрать, если текст пустой) свою историю вина ресторана."""
    data = {k: v for k, v in _read(path).items() if isinstance(v, str)}
    text = " ".join(str(text or "").split())[:MAX_TEXT]
    for k in [k for k in data if norm(k) == norm(name)]:
        del data[k]
    if text:
        data[name] = text
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)
    return data

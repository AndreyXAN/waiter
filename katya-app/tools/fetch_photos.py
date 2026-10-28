"""Кандидаты фотографий блюд со свободной лицензией с Wikimedia Commons (запускается в GitHub Actions)."""
import json, os, re, sys, time, urllib.error, urllib.parse, urllib.request

UA = "KatyaWaiterApp/0.1 (restaurant assistant prototype; github.com/AndreyXAN)"
OUT = sys.argv[1] if len(sys.argv) > 1 else "photo_candidates"
os.makedirs(OUT, exist_ok=True)
FREE = re.compile(r"^(cc0|cc[- ]by(-sa)?[- ]?[0-9.]*|public domain|pd.*)$", re.I)

QUERIES_ALL = {
    "tartare": "beef tartare plate", "carpaccio": "beef carpaccio", "tacos_shrimp": "shrimp tacos",
    "cucumber_salad": "smashed cucumber salad", "roasted_peppers": "roasted bell peppers dish",
    "caesar": "caesar salad", "caesar_shrimp": "caesar salad shrimp", "beef_salad": "beef salad warm",
    "seafood_salad": "seafood salad squid shrimp", "vegetable_salad": "fresh vegetable salad feta",
    "nicoise": "salade nicoise", "salmon_salad": "salmon salad", "panko_shrimp": "fried shrimp panko",
    "garlic_shrimp": "grilled shrimp ciabatta", "squid_stirfry": "stir fried squid", "fried_cheese": "fried cheese sticks",
    "sausages_sauerkraut": "sausages sauerkraut fries", "chicken_strips": "chicken strips sauce",
    "baked_camembert": "baked camembert", "charcuterie": "charcuterie board", "prosciutto": "prosciutto slices",
    "bacon": "bacon slices plate", "pepperoni": "pepperoni sausage slices", "cheese_plate": "cheese platter",
    "olives": "olives bowl", "pickles": "cornichons", "tom_yum": "tom yum soup", "ramen": "tonkotsu ramen",
    "ukha": "ukha fish soup", "mushroom_soup": "mushroom cream soup", "carbonara": "spaghetti carbonara",
    "tagliatelle": "tagliatelle beef", "squid_ink_pasta": "squid ink pasta seafood", "orzo_shrimp": "orzo shrimp",
    "pad_thai": "pad thai shrimp", "ribeye": "ribeye steak", "salmon_steak": "grilled salmon steak",
    "steak": "skirt steak grilled", "turkey": "grilled turkey fillet", "chicken_thigh": "grilled chicken thigh",
    "pork_steak": "pork steak grilled", "dorado": "grilled gilt-head bream", "grilled_mushrooms": "grilled mushrooms skewers",
    "sauce": "chimichurri sauce", "sweet_potato_fries": "sweet potato fries", "baked_potatoes": "smashed potatoes rosemary",
    "fries": "french fries", "potato_wedges": "potato wedges", "grilled_vegetables": "grilled vegetables plate",
    "mashed_potatoes": "mashed potatoes", "pizza_cheese": "quattro formaggi pizza", "pizza_seafood": "seafood pizza",
    "pizza_pepperoni": "pepperoni pizza", "pizza": "neapolitan pizza", "focaccia": "focaccia bread",
    "ciabatta": "ciabatta bread", "calzone": "calzone", "cheesecake": "new york cheesecake",
    "chocolate_cake": "chocolate cake slice", "pistachio_dessert": "pistachio raspberry dessert",
    "meringue_roll": "meringue roulade", "gelato": "vanilla gelato", "dessert": "plated dessert",
    "roll_philadelphia": "philadelphia roll sushi", "roll_california": "california roll", "roll_dragon": "dragon roll sushi",
    "roll_baked": "baked sushi roll", "roll_veg": "avocado maki roll", "sushi_salmon": "salmon nigiri",
    "sushi_tuna": "tuna nigiri", "sushi_eel": "unagi nigiri", "sushi_set": "sushi platter",
    "wine_red": "glass of red wine", "wine_white": "glass of white wine", "wine_rose": "glass of rose wine",
    "wine_sparkling": "glass of sparkling wine", "beer": "glass of lager beer", "coffee": "cappuccino cup",
    "tea": "teapot black tea cup", "green_tea": "jasmine green tea cup", "lemonade": "lemonade mint glass",
    "mors": "cranberry juice drink", "borscht": "borscht", "pelmeni": "pelmeni sour cream",
    "greek_salad": "greek salad", "beet_salad": "beetroot goat cheese salad", "medovik": "medovik honey cake",
    "sorbet": "mango sorbet", "pasta_tomato": "penne tomato basil", "chicken_vegetables": "chicken grilled vegetables",
}

# второй заход: блюда, для которых в первый раз не нашлось хорошего снимка
QUERIES = {
    "tartare": "steak tartare", "orzo_shrimp": "orzo pasta shrimp", "pad_thai": "pad thai",
    "dorado": "dorade royale grilled fish plate", "pelmeni": "pelmeni", "mors": "mors berry drink",
    "salmon_salad": "salad with smoked salmon", "sweet_potato_fries": "sweet potato fries plate",
    "pistachio_dessert": "pistachio cake raspberry", "roasted_peppers": "roasted red peppers",
}


def get(url):
    """GET с паузами: Wikimedia отвечает 429, если спрашивать слишком часто."""
    for attempt in range(6):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=60) as r:
                data = r.read()
            time.sleep(1.5)
            return data
        except urllib.error.HTTPError as e:
            wait = int(e.headers.get("Retry-After") or 0) or 10 * (attempt + 1)
            print("   HTTP", e.code, "жду", wait)
            time.sleep(min(wait, 90))
        except Exception as e:
            print("   ошибка", e)
            time.sleep(5)
    raise RuntimeError("не получилось: " + url)


def api(params):
    return json.loads(get("https://commons.wikimedia.org/w/api.php?" + urllib.parse.urlencode(params)))


cred_file = os.path.join(OUT, "credits.json")
credits = json.load(open(cred_file)) if os.path.exists(cred_file) else {}
for slug, q in QUERIES.items():
    if any(k.startswith(slug + "_") and k[len(slug) + 1:-4].isdigit() for k in credits):
        continue
    try:
        d = api({"action": "query", "format": "json", "generator": "search", "gsrsearch": q + " filetype:bitmap",
                 "gsrnamespace": 6, "gsrlimit": 12, "prop": "imageinfo", "iiprop": "url|extmetadata|size",
                 "iiurlwidth": 960})
    except Exception as e:
        print(slug, "ERR", e); continue
    pages = sorted(d.get("query", {}).get("pages", {}).values(), key=lambda p: p.get("index", 99))
    n = 0
    for p in pages:
        ii = (p.get("imageinfo") or [{}])[0]
        meta = ii.get("extmetadata", {})
        lic = re.sub("<[^>]+>", "", meta.get("LicenseShortName", {}).get("value", "")).strip()
        if not FREE.match(lic) or ii.get("width", 0) < 600 or not ii.get("thumburl"):
            continue
        artist = re.sub("<[^>]+>", "", meta.get("Artist", {}).get("value", "")).strip()[:120]
        fn = f"{slug}_{n}.jpg"
        try:
            data = get(ii["thumburl"])
            with open(os.path.join(OUT, fn), "wb") as f:
                f.write(data)
        except Exception as e:
            print(slug, "dl ERR", e); continue
        credits[fn] = {"title": p["title"], "page": ii.get("descriptionurl"), "license": lic, "artist": artist}
        n += 1
        json.dump(credits, open(cred_file, "w"), ensure_ascii=False, indent=1)
        if n >= 3:
            break
    print(slug, n)
json.dump(credits, open(os.path.join(OUT, "credits.json"), "w"), ensure_ascii=False, indent=1)

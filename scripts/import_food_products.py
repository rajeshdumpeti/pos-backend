"""Fill food_products from the official USDA list of packaged foods.

    python -m scripts.import_food_products <FoodData_Central_branded_food_csv_....zip>

The file is public: https://fdc.nal.usda.gov/download-datasets (Branded Foods, CSV). Reads
DATABASE_URL like the server. All or nothing: the old list stays until the new one is complete.
Run it after `alembic upgrade head`, and again whenever a newer file is wanted.
"""

from collections import Counter
from collections.abc import Iterable, Iterator
import csv
import io
import re
import sys
import zipfile

from app.domain.food import (
    MAX_ENERGY_CALORIES,
    MAX_NUTRIENT_MILLIGRAMS,
    plain_letters,
)

COLUMNS = (
    "gtin",
    "name",
    "search_text",
    "picture_code",
    "unit_name",
    "unit_name_many",
    "unit_milligrams",
    "energy_calories",
    "protein_milligrams",
    "carbs_milligrams",
    "fat_milligrams",
    "fiber_milligrams",
    "label_year",
)
# USDA's own numbers for energy, protein, carbohydrate, fat and fiber, in that order.
NUTRIENTS = {"1008": 0, "1003": 1, "1005": 2, "1004": 3, "1079": 4}
NUTRIENTS |= {"208": 0, "203": 1, "205": 2, "204": 3, "291": 4}
# A smaller file is a broken download, so the old list stays.
FEWEST = 100_000
# A unit that only a few labels use is mostly a typing mistake ("cvontainer").
COMMON_UNIT = 20

SMALL_WORDS = {"and", "or", "with", "in", "of", "the", "a", "no", "for", "to"}
UNITS = {
    "tbsp": "tablespoon",
    "thsp": "tablespoon",
    "tsp": "teaspoon",
    "pcs": "piece",
    "pkg": "package",
    "pc": "piece",
}
KEEP_IE = {"cookies", "brownies", "smoothies", "pies", "veggies", "pierogies"}
# These say nothing about how it is eaten.
NO_UNIT = re.compile(
    r"\b(onz|oza|ozs?|ounces?|grm?|grams?|gr|g|mlt|ml|none|amount|per|serving|about|lb)\b"
)
PICTURES = (
    ("pizza", r"pizza"),
    ("burger", r"burger|hotdog|hot dog"),
    ("shake", r"protein & muscle|milk additives|protein powder|shake"),
    ("bar", r"granola bars|\bbar\b"),
    ("drink", r"soda|tea|coffee|drink|water|alcohol|beverage"),
    ("fruit", r"juice|fruit|jam|tomato"),
    (
        "sweet",
        r"candy|chocolate|cookie|cake|dessert|sugar|syrup|honey|gum|pudding|pastr|gelatin",
    ),
    ("dairy", r"cheese|yogurt|milk|cream|butter & spread"),
    ("nuts", r"nut|seeds"),
    ("chicken", r"chicken|poultry|turkey"),
    ("fish", r"fish|seafood|tuna|salmon"),
    ("meat", r"meat|sausage|bacon|salami|beef|pork|ham\b"),
    ("egg", r"\beggs?\b"),
    ("beans", r"bean|lentil|hummus"),
    ("rice", r"rice"),
    ("bread", r"bread|bun|cracker|biscuit|muffin|waffle|tortilla|dough|crust|pretzel"),
    ("grain", r"cereal|pasta|noodle|chips|snack|popcorn|grain|flour|potato"),
    ("fatty", r"oil|dressing|mayonnaise|sauce|dip"),
    ("mixed", r"dinner|entree|soup|chili|meal|sandwich|burrito|sides|appetizer"),
    ("veg", r"vegetable|pickle|salad"),
)


def title(text: str) -> str:
    """ "PROTEIN BAR, S'MORES" is "Protein Bar, S'mores". Mixed letters stay as they are."""
    text = " ".join(text.replace("\ufffd", "").split())
    if text != text.upper():
        return text
    words = text.lower().split(" ")
    return " ".join(
        word
        if index and word in SMALL_WORDS
        else re.sub(r"[a-z]", lambda one: one.group().upper(), word, count=1)
        for index, word in enumerate(words)
    )


def full_name(name: str, brand: str) -> str:
    """ "Protein Bar, Rocky Road (Quest)", unless the brand is in the name already."""
    name, brand = title(name), title(brand)
    if not brand or plain_letters(brand) in plain_letters(name):
        return name[:80].strip()
    ending = f" ({brand[:30].strip()})"
    return name[: 80 - len(ending)].strip(" ,") + ending


def one_of(unit: str) -> str:
    if not unit.endswith("s") or unit.endswith("ss"):
        return unit
    if unit in KEEP_IE:
        return unit[:-1]
    if unit.endswith("ies"):
        return unit[:-3] + "y"
    return unit[:-2] if re.search(r"(ch|sh|x)es$", unit) else unit[:-1]


def many_of(unit: str) -> str:
    if re.search(r"(s|x|ch|sh)$", unit):
        return unit + "es"
    return unit[:-1] + "ies" if re.search(r"[^aeiou]y$", unit) else unit + "s"


def unit_of(household: str) -> tuple[str, float]:
    """The unit, and how many of them are one serving. "2 COOKIES (30g)" is ("cookie", 2)."""
    serving = ("serving", 1.0)
    text = re.split(r"[(|,]", household.lower())[0].strip().rstrip(".")
    match = re.fullmatch(
        r"(?:(\d+) )?(\d+)/(\d+) ([a-z][a-z ]+)|(\d+(?:\.\d+)?) ([a-z][a-z ]+)", text
    )
    if not match or NO_UNIT.search(text):
        return serving
    if match[5]:
        count, unit = float(match[5]), match[6]
    else:
        if int(match[3]) == 0:
            return serving
        count, unit = int(match[1] or 0) + int(match[2]) / int(match[3]), match[4]
    unit = unit.strip()
    unit = UNITS.get(unit, one_of(unit))
    # Nobody counts 28 chips one by one.
    if not 0.1 <= count <= 4 or not 3 <= len(unit) <= 20:
        return serving
    return unit, count


def picture_of(category: str, name: str) -> str:
    for text in (category.lower(), name.lower()):
        for picture, words in PICTURES:
            if re.search(words, text):
                return picture
    return "own"


def row_of(
    food: dict,
    name: str,
    per100: list[float | None],
    units: frozenset[str] | None = None,
) -> tuple | None:
    """One row for the table, or None when the label cannot be right."""
    energy, protein, carbs, fat, fiber = per100
    if None in (energy, protein, carbs, fat):
        return None
    if energy > 905 or max(protein, carbs, fat, fiber or 0) > 101:
        return None
    if protein * 4 + carbs * 4 + fat * 9 > energy * 1.4 + 40:
        return None
    try:
        serving = float(food["serving_size"])
    except ValueError:
        return None
    if not 0.5 <= serving <= 1500 or not name.strip():
        return None
    unit, count = unit_of(food["household_serving_fulltext"])
    if units is not None and unit not in units:
        unit, count = "serving", 1.0
    amount = serving / count
    is_liquid = food["serving_size_unit"].lower() in {"ml", "mlt"}
    many = many_of(unit)
    if is_liquid and unit == "serving":
        # "1 serving" of a drink says nothing without its size.
        unit, many = (f"{word} of {serving:.0f} ml" for word in (unit, many))
    nutrients = [
        None if value is None else round(value * amount * 10) for value in per100
    ]
    if nutrients[0] > MAX_ENERGY_CALORIES or any(
        value is not None and value > MAX_NUTRIENT_MILLIGRAMS for value in nutrients[1:]
    ):
        return None
    brand = food["brand_name"].strip() or food["brand_owner"].strip()
    shown = full_name(name, brand)
    return (
        food["gtin"],
        shown,
        plain_letters(f"{brand} {name}")[:160].strip(),
        picture_of(food["branded_food_category"], name),
        unit,
        many,
        # The weight of a drink is not known, only its volume.
        None if is_liquid else round(amount * 1000),
        *nutrients,
        int(food["day"][:4]) if food["day"][:4].isdigit() else 2019,
    )


def read(archive: zipfile.ZipFile, name: str) -> Iterator[dict]:
    path = next(one for one in archive.namelist() if one.endswith(f"/{name}.csv"))
    with archive.open(path) as file:
        yield from csv.DictReader(io.TextIOWrapper(file, "utf-8-sig", newline=""))


def newest(rows: Iterable[dict]) -> dict[str, dict]:
    """The newest label of each US product that is still sold, by its FDC ID."""
    chosen: dict[str, dict] = {}
    for row in rows:
        gtin = re.sub(r"\D", "", row["gtin_upc"]).lstrip("0")
        if (
            row["discontinued_date"]
            or row["market_country"] not in {"United States", "US", ""}
            or not 1 <= len(gtin) <= 14
            or "baby" in row["branded_food_category"].lower()
        ):
            continue
        day = row["available_date"] or row["modified_date"]
        old = chosen.get(gtin)
        if old and (old["day"], int(old["fdc_id"])) >= (day, int(row["fdc_id"])):
            continue
        chosen[gtin] = {
            key: row[key]
            for key in (
                "fdc_id",
                "brand_name",
                "brand_owner",
                "serving_size",
                "serving_size_unit",
                "household_serving_fulltext",
                "branded_food_category",
            )
        } | {"gtin": gtin, "day": day}
    return {food["fdc_id"]: food for food in chosen.values()}


def products(archive: zipfile.ZipFile) -> list[tuple]:
    foods = newest(read(archive, "branded_food"))
    names = {
        row["fdc_id"]: row["description"]
        for row in read(archive, "food")
        if row["fdc_id"] in foods
    }
    numbers: dict[str, list[float | None]] = {}
    for row in read(archive, "food_nutrient"):
        place = NUTRIENTS.get(row["nutrient_id"])
        if place is not None and row["fdc_id"] in foods and row["amount"]:
            numbers.setdefault(row["fdc_id"], [None] * 5)[place] = float(row["amount"])
    seen = Counter(
        unit_of(food["household_serving_fulltext"])[0] for food in foods.values()
    )
    units = frozenset(unit for unit, times in seen.items() if times >= COMMON_UNIT)
    rows: dict[str, tuple] = {}
    # The same food in several package sizes is one line. The newest label stays.
    for fdc_id, food in sorted(foods.items(), key=lambda one: one[1]["day"]):
        row = row_of(
            food, names.get(fdc_id, ""), numbers.get(fdc_id, [None] * 5), units
        )
        if row:
            rows[row[1].lower()] = row
    return list(rows.values())


def save(connection, rows: list[tuple]) -> None:
    """In one transaction, on a psycopg connection."""
    names = ", ".join(COLUMNS)
    with connection.transaction(), connection.cursor() as cursor:
        cursor.execute(
            "CREATE TEMP TABLE new_food_products ON COMMIT DROP AS "
            f"SELECT {names} FROM food_products WITH NO DATA"
        )
        with cursor.copy(f"COPY new_food_products ({names}) FROM STDIN") as copy:
            for row in rows:
                copy.write_row(row)
        cursor.execute("TRUNCATE food_products")
        cursor.execute(
            f"INSERT INTO food_products ({names}, search_vector) "
            f"SELECT {names}, to_tsvector('simple', "
            "regexp_replace(search_text, '[^a-z0-9]+', ' ', 'g')) FROM new_food_products"
        )
    with connection.cursor() as cursor:
        cursor.execute("ANALYZE food_products")


def main(path: str) -> None:
    from app.config import load_database_settings
    from app.infrastructure.database import (
        create_database_engine,
        dispose_database_engine,
    )
    from migrations.runtime import require_database_url

    with zipfile.ZipFile(path) as archive:
        rows = products(archive)
    if len(rows) < FEWEST:
        raise SystemExit(f"Only {len(rows)} foods. This file is not complete.")
    settings = load_database_settings()
    engine = create_database_engine(require_database_url(settings), settings=settings)
    try:
        with engine.connect() as connection:
            driver = connection.connection.driver_connection
            driver.execute("SET statement_timeout = 0")
            driver.commit()
            save(driver, rows)
            driver.commit()
    finally:
        dispose_database_engine(engine)
    print(f"{len(rows)} packaged foods saved.")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Give the path of the USDA Branded Foods zip file.")
    main(sys.argv[1])

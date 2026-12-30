"""Packaged foods: reading USDA labels, the search contract and the off switch."""

import csv
import io
import zipfile

import pytest

from app.domain.food import FoodProduct, Nutrients, search_words
from scripts.import_food_products import (
    full_name,
    many_of,
    picture_of,
    products,
    row_of,
    title,
    unit_of,
)
from tests.test_food import INVALID, PATH, make, refused

SEARCH = PATH + "/products/search"
BAR = {
    "gtin": "888849000012",
    "brand_name": "QUEST",
    "brand_owner": "Quest Nutrition",
    "serving_size": "60",
    "serving_size_unit": "GRM",
    "household_serving_fulltext": "1 BAR",
    "branded_food_category": "Snack, Energy & Granola Bars",
    "day": "2023-05-01",
}
LABEL = [350.0, 33.33, 33.33, 13.0, 21.7]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1 BAR", ("bar", 1)),
        ("2 COOKIES (30g)", ("cookie", 2)),
        ("3/4 cup (28g)", ("cup", 0.75)),
        ("1 1/2 cups", ("cup", 1.5)),
        ("2 Tbsp.", ("tablespoon", 2)),
        ("3 patties", ("patty", 3)),
        ("2 PIECES | ABOUT", ("piece", 2)),
        ("28 CHIPS", ("serving", 1)),
        ("0.353 ONZ", ("serving", 1)),
        ("1 oz", ("serving", 1)),
        ("AMOUNT PER SERVING", ("serving", 1)),
        ("1/0 cup", ("serving", 1)),
        ("39", ("serving", 1)),
        ("", ("serving", 1)),
    ],
)
def test_reads_the_portion_of_a_label(text, expected):
    assert unit_of(text) == expected


def test_writes_names_like_a_person():
    assert title("PROTEIN BAR WITH S'MORES") == "Protein Bar with S'mores"
    assert title("Cheerios Cereal") == "Cheerios Cereal"
    assert full_name("ROCKY ROAD", "QUEST") == "Rocky Road (Quest)"
    assert full_name("Cheerios Cereal", "CHEERIOS") == "Cheerios Cereal"
    assert len(full_name("A" * 90, "B" * 60)) <= 80
    assert [many_of(one) for one in ("bar", "box", "patty", "tray")] == [
        "bars",
        "boxes",
        "patties",
        "trays",
    ]
    assert picture_of("Yogurt", "PROTEIN") == "dairy"


def test_a_label_becomes_one_unit():
    row = row_of(BAR, "PROTEIN BAR, ROCKY ROAD", LABEL)
    assert row == (
        "888849000012",
        "Protein Bar, Rocky Road (Quest)",
        "quest protein bar, rocky road",
        "bar",
        "bar",
        "bars",
        60_000,
        210_000,
        19_998,
        19_998,
        7_800,
        13_020,
        2023,
    )


def test_a_rare_unit_is_a_typing_mistake_and_a_drink_says_its_size():
    typo = BAR | {"household_serving_fulltext": "2 CVONTAINER"}
    row = row_of(typo, "YOGURT", LABEL, frozenset({"container"}))
    assert row[4:7] == ("serving", "servings", 60_000)
    drink = BAR | {
        "serving_size": "355",
        "serving_size_unit": "MLT",
        "household_serving_fulltext": "12 OZA",
    }
    assert row_of(drink, "COLA", [40, 0, 10, 0, None])[4:7] == (
        "serving of 355 ml",
        "servings of 355 ml",
        None,
    )


def test_missing_fiber_stays_unknown_and_a_drink_has_no_weight():
    drink = BAR | {"serving_size_unit": "ml", "household_serving_fulltext": "1 Bottle"}
    row = row_of(drink, "SHAKE", [60, 10, 3, 1, None])
    assert (row[4], row[6], row[11]) == ("bottle", None, None)


@pytest.mark.parametrize(
    ("label", "change"),
    [
        ([None, 1, 1, 1, 1], {}),
        ([350, None, 1, 1, 1], {}),
        # 100 g of protein can't have 20 kcal.
        ([20, 100, 0, 0, 0], {}),
        ([5000, 1, 1, 1, 1], {}),
        (LABEL, {"serving_size": "0"}),
        (LABEL, {"serving_size": ""}),
    ],
)
def test_a_label_that_cannot_be_right_is_left_out(label, change):
    assert row_of(BAR | change, "BAR", label) is None


def _archive(**files):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        for name, rows in files.items():
            text = io.StringIO()
            writer = csv.DictWriter(text, list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
            archive.writestr(f"folder/{name}.csv", text.getvalue())
    return zipfile.ZipFile(data)


def test_keeps_the_newest_us_label_that_is_still_sold():
    base = {key: value for key, value in BAR.items() if key not in ("gtin", "day")} | {
        "modified_date": "",
        "market_country": "United States",
        "discontinued_date": "",
    }

    def label(fdc_id, gtin, day, **change):
        return (
            base | {"fdc_id": fdc_id, "gtin_upc": gtin, "available_date": day} | change
        )

    foods = [
        label("1", "0011", "2020-01-01"),
        label("2", "11", "2024-01-01"),
        label("3", "12", "2024-01-01", market_country="New Zealand"),
        label("4", "13", "2024-01-01", discontinued_date="2024-02-01"),
        label("5", "14", "2021-01-01"),
        label("6", "15", "2024-01-01", branded_food_category="Baby/Infant Foods"),
    ]
    names = {"2": "NEW BAR", "5": "new bar"}
    archive = _archive(
        branded_food=foods,
        food=[
            {"fdc_id": one["fdc_id"], "description": names.get(one["fdc_id"], "OTHER")}
            for one in foods
        ],
        food_nutrient=[
            {"fdc_id": one["fdc_id"], "nutrient_id": nutrient, "amount": amount}
            for one in foods
            for nutrient, amount in zip(
                ("1008", "1003", "1005", "1004", "1079"), LABEL, strict=True
            )
        ],
    )
    # The same name and brand once, with the newest label.
    assert [(row[0], row[1], row[-1]) for row in products(archive)] == [
        ("11", "New Bar (Quest)", 2024)
    ]


def test_search_words_are_letters_only():
    assert search_words("Reese's  Häagen-Dazs bars & 7up | !:*") == (
        "reese",
        "haagen",
        # One ending is dropped, the search looks for beginnings.
        "daz",
        "bar",
        "7up",
    )
    assert search_words("  ") == ()
    assert len(search_words("a b c d e f g h")) == 6


def test_the_search_contract():
    client, store = make()
    store.products = [
        FoodProduct(
            "888849000012",
            "Protein Bar, Rocky Road (Quest)",
            "bar",
            "bar",
            "bars",
            60_000,
            Nutrients(210_000, 19_998, 19_998, 7_800, None),
            2023,
        )
    ]
    answer = client.post(SEARCH, json={"text": "quest bar"})
    assert answer.status_code == 200
    [found] = answer.json()["products"]
    assert found["food_reference"] == "usda:gtin-888849000012"
    assert found["nutrients"]["fiber_milligrams"] is None
    assert found["label_year"] == 2023
    # Too short to be useful: not even asked.
    store.asked.clear()
    assert client.post(SEARCH, json={"text": "qu"}).json()["products"] == []
    assert store.asked == []
    for wrong in ({}, {"text": ""}, {"text": "x" * 61}, {"text": "bar", "more": 1}):
        assert refused(client.post(SEARCH, json=wrong)) == INVALID


def test_the_search_is_behind_sign_in_and_the_off_switch():
    client, _ = make("false")
    assert refused(client.post(SEARCH, json={"text": "bar"})) == (
        404,
        "food_not_enabled",
    )
    client.headers.pop("Authorization")
    assert client.post(SEARCH, json={"text": "bar"}).status_code == 401

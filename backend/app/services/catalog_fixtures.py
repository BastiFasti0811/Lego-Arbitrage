"""Drei Sets fuer den Katalog-Mock, im Antwortformat der Rebrickable-API v3.

Werte aus den oeffentlichen CSV-Downloads von Rebrickable (sets, themes,
inventory_minifigs; https://rebrickable.com/downloads/), abgerufen am
24.12.2026. Kein Mitschnitt der API: dafuer braucht es einen Key.
"""

SETS = {
    "42055-1": {
        "set_num": "42055-1",
        "name": "Bucket Wheel Excavator",
        "year": 2016,
        "theme_id": 1,
        "num_parts": 3929,
        "set_img_url": "https://cdn.rebrickable.com/media/sets/42055-1/6538.jpg",
        "set_url": "https://rebrickable.com/sets/42055-1/",
    },
    "75192-1": {
        "set_num": "75192-1",
        "name": "Millennium Falcon",
        "year": 2017,
        "theme_id": 171,
        "num_parts": 7541,
        "set_img_url": "https://cdn.rebrickable.com/media/sets/75192-1/30881.jpg",
        "set_url": "https://rebrickable.com/sets/75192-1/",
    },
    "75251-1": {
        "set_num": "75251-1",
        "name": "Darth Vader's Castle",
        "year": 2018,
        "theme_id": 158,
        "num_parts": 1060,
        "set_img_url": "https://cdn.rebrickable.com/media/sets/75251-1/14461.jpg",
        "set_url": "https://rebrickable.com/sets/75251-1/",
    },
}

THEMES = {
    1: {"id": 1, "parent_id": None, "name": "Technic"},
    158: {"id": 158, "parent_id": None, "name": "Star Wars"},
    171: {"id": 171, "parent_id": 158, "name": "Ultimate Collector Series"},
}

MINIFIGS = {
    "42055-1": [],
    "75192-1": [
        {"set_num": "fig-001714", "quantity": 1},
        {"set_num": "fig-001810", "quantity": 1},
        {"set_num": "fig-002057", "quantity": 1},
        {"set_num": "fig-002514", "quantity": 1},
        {"set_num": "fig-002544", "quantity": 1},
        {"set_num": "fig-002549", "quantity": 1},
        {"set_num": "fig-002550", "quantity": 1},
        {"set_num": "fig-002551", "quantity": 1},
        {"set_num": "fig-014404", "quantity": 2},
    ],
    "75251-1": [
        {"set_num": "fig-002515", "quantity": 1},
        {"set_num": "fig-002521", "quantity": 2},
        {"set_num": "fig-004437", "quantity": 1},
        {"set_num": "fig-004439", "quantity": 1},
        {"set_num": "fig-010479", "quantity": 1},
    ],
}

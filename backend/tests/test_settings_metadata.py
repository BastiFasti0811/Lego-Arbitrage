from app.api.routes.settings import describe_stored_value


def test_metadata_flags_trailing_whitespace():
    assert describe_stored_value("4711 ") == (5, True)


def test_metadata_flags_invisible_paste_artifacts():
    # Zero-Width-Space beim Kopieren aus einer Webseite — sieht aus wie sauber.
    assert describe_stored_value("4711\u200b") == (5, True)


def test_metadata_for_clean_and_empty_values():
    assert describe_stored_value("4711") == (4, False)
    assert describe_stored_value(None) == (0, False)
    assert describe_stored_value("") == (0, False)

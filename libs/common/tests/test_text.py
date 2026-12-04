from common.text import slugify


def test_slugify_makes_lowercase_dashes():
    assert slugify("Hello World") == "hello-world"


def test_slugify_drops_symbols():
    assert slugify("  Notes: v2!  ") == "notes-v2"

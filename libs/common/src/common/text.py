import re


def slugify(text: str) -> str:
    """Turn a title into a URL slug: lowercase words joined by dashes."""
    words = re.findall(r"[a-z0-9]+", text.lower())
    return "-".join(words)

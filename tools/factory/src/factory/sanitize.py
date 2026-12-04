"""Remove text that a person does not see but a model reads: a common way to inject a prompt."""

import re

HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
DETAILS = re.compile(r"<details\b.*?</details>", re.DOTALL | re.IGNORECASE)
ZERO_WIDTH = re.compile("[​‌‍⁠﻿­]")


def strip_hidden(text: str) -> str:
    text = HTML_COMMENT.sub("", text)
    text = DETAILS.sub("", text)
    text = ZERO_WIDTH.sub("", text)
    return re.sub(r"[ \t]+", " ", text).strip()

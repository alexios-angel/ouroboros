"""Text that comes out of a program, made harmless for the terminal and the lists it goes to.

A name in a program can hold any sign. Printed as it is, it could move the cursor, clear the
screen or fill the clipboard of whoever looks, and a line end in it adds a line of its own to
what we report. It can also be as long as the file, and a few bytes of code use it again: then
a small program would have more text than there is memory for.
"""

from __future__ import annotations

import re
from hashlib import blake2b

# How long a name may be. The longest of about 1.6 million in real programs has 2,914 letters.
LONGEST_NAME = 4096

# Controls, and the signs that turn the direction in which a text is read. Line ends and tabs
# are none of them.
STEERING = re.compile("[\0-\x08\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069]")


def visible(text: str) -> str:
    """The text with each sign that steers a terminal as Python writes it: `\\x1b`."""
    return STEERING.sub(lambda sign: sign[0].encode("unicode_escape").decode(), text)


def one_line(text: str) -> str:
    """`visible`, and each line end written as well: for a name, or an entry of a list."""
    return visible(text).replace("\n", "\\n")


def as_name(text: str) -> str:
    """`one_line`, for a name. Of one that is too long the end is left out, and a sum of all its
    letters stands there instead: so two names stay two."""
    name = one_line(text)
    if len(name) <= LONGEST_NAME:
        return name
    summed = blake2b(name.encode(errors="replace"), digest_size=8).hexdigest()
    return f"{name[: LONGEST_NAME - len(summed) - 1]}_{summed}"


def in_comment(text: str) -> str:
    """`one_line`, for a comment that neither ends in the text nor begins again in it."""
    return one_line(text).replace("*/", "* /").replace("/*", "/ *")

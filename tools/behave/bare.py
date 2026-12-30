"""What has to stand before a function whose C says nothing but the function itself."""

from __future__ import annotations

from collections.abc import Mapping
from itertools import pairwise

from ouroboros.codegen.helpers import helpers, is_defined
from ouroboros.codegen.names import identifiers, tokens

HEAD = """\
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef uint64_t code();
typedef struct locale *locale_t;
typedef unsigned _BitInt(256) uint256_t;
typedef unsigned _BitInt(512) uint512_t;
/* One code runs at a time, so nobody has to be kept out. */
#define LOCK()
#define UNLOCK()
#define isnan(x) __builtin_isnan(x)
"""
# What a bracket may stand after that is not called, or that is written out above.
NOT_CALLED = {"if", "while", "for", "switch", "return", "sizeof", "LOCK", "UNLOCK", "isnan"}


def head_of(text: str, headings: Mapping[str, str]) -> tuple[str, set[str]]:
    """What lets a function compile by itself, and which of the names in there are operations
    that C has no sign for. `headings` are those of the functions that there is C for.

    Nothing is said of what a function takes: a call may pass more or less than its C does.
    """
    called = {
        name
        for (kind, name), (_, after) in pairwise(tokens(text))
        if kind == "IDENT" and after == "("
    } - NOT_CALLED
    operations = {name for name in called - headings.keys() if is_defined(name)}
    told = []
    for name in sorted((called | headings.keys()) - operations):
        # What is said to give nothing back may be used as if it did.
        gives = headings.get(name, "").partition(f"{name}(")[0].replace("void ", "uint64_t ")
        told.append(f"{gives or 'uint64_t '}{name}();")
    named = set(identifiers("\n".join([text, *told])))
    return "\n".join([HEAD, *helpers(operations, named), *told]), operations

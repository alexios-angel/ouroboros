"""Which passes run for which output, as data.

A front end names the passes that make a function of its kind of code plain: machine code
has `DEFAULT_PASSES`. What an emitter needs beyond those is its `Road` (`core/interfaces.py`),
which says what runs in place of a named pass, what runs after them all, and with which
options. The lists are written out whole, so that what an output goes through is read in one
place, and a language added is one more list beside its emitter.
"""

from __future__ import annotations

from ouroboros.core.interfaces import Road

DEFAULT_PASSES = (
    "heritage",
    "double_prec",
    "mba",
    "known_bits",
    "unflatten",
    "atomics",
    "system",
    "types",
    "shared",
    "structuring",
    "merge",
)

# The passes that raise a function to the syntax tree of C's family and make it read well as
# C or C++ (`ouro decompile --high`).
HIGH_PASSES = (
    "to_clike",
    "copies",
    "outline",
    "returns",
    "coalesce",
    "pointers",
    "narrow",
    "c_library",
    "operators",
    "c_casts",
    "loops",
    "c_main",
    "branches",
    "guards",
    "declare",
    "c_convert",
)
# The same with the abstractions programmers name found (`ouro decompile --abstract`), and deep
# parts of a function made functions of their own: before the declarations are placed, so that
# a variable a `swap` or a rotation takes the place of is gone by then, and each function
# declares its own. A test that stood alone in another but for work that is taken out is
# joined to it after that.
ABSTRACT_PASSES = (
    "to_clike",
    "copies",
    "outline",
    "returns",
    "coalesce",
    "pointers",
    "narrow",
    "c_library",
    "operators",
    "c_casts",
    "loops",
    "tables",
    "abstractions",
    "c_fills",
    "c_main",
    "branches",
    "usual",
    "parts",
    "branches",
    "guards",
    "declare",
    "c_convert",
)


# What a Java method goes through. The passes in the middle are those of C's family that ask
# nothing of a machine.
JAVA_PASSES = (
    "jvm_to_clike",
    "copies",
    "returns",
    "coalesce",
    "operators",
    "loops",
    "branches",
    "guards",
    "labelled",
    "declare",
    "java_convert",
)


def c_road(cplusplus: bool, abstract: bool) -> Road:
    """What C or C++ printed from the syntax tree is given. Division by a constant is read back,
    and parameters and results that are none are taken away; the default list leaves these out
    because they change the C of committed goldens. The first pass of the tree makes
    statements of blocks itself, so those that do it for the other output are left out."""
    options = {
        "types": {"structures": True, "structure_arrays": True},
        # Which casts are needed is a question of the language.
        "c_convert": {"cplusplus": cplusplus},
    }
    if abstract:
        # Work written out in place is tried against the algorithms programmers name.
        options["outline"] = {"abstractions": True}
    return Road(
        instead={
            "known_bits": ("known_bits", "idioms"),
            "types": ("unread", "results", "types"),
            "structuring": (),
            "merge": (),
        },
        after=ABSTRACT_PASSES if abstract else HIGH_PASSES,
        options=options,
    )

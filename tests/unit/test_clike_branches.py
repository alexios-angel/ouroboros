"""Branches made fewer and shallower, with every function run to see that it still does what
its blocks did."""

from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from tests.unit.test_c_source import needs_clang
from tests.unit.test_clike_passes import U32, Built, either
from tests.unit.test_to_clike import high
from xdsl.ir import Block, Region, SSAValue

from ouroboros.dialects import clike

# The statements of a function that takes two numbers, and those of its high-level C.
ASKED = {
    # A test that is all an `if` holds is asked with that of the `if`,
    "h = 1; if (a > 3) { g = b * 3; if (g > 9) h = a; } return h;": (
        "h = 1; if (param_1 > 3 && (int32_t)(g = param_2 * 3) > 9) { h = param_1; } return "
        "(int32_t)h;"
    ),
    "h = 1; if (a > 3) { g = b * 3; if (g > 9 || g < 2) h = a; } return h;": (
        "h = 1; if (param_1 > 3 && ((int32_t)(g = param_2 * 3) > 9 || (int32_t)g < 2)) { h = "
        "param_1; } return (int32_t)h;"
    ),
    # and so is the next one in it,
    "g = 1; if (a > 3) { h = b * 3; if (h > 9) { h = a ^ 5; if (h < 99) g = 4; } } return g;": (
        "g = 1; if (param_1 > 3 && (int32_t)(h = param_2 * 3) > 9 && (int32_t)(h = param_1 ^ "
        "0x5) < 99) { g = 4; } return (int32_t)g;"
    ),
    # but not where one of the two has more to do,
    "h = 1; if (a > 3) { g = b * 3; if (g > 9) h = a; else g = 5; } return h;": (
        "h = 1; if (param_1 <= 3) return (int32_t)h; g = param_2 * 3; if ((int32_t)g > 9) { h"
        " = param_1; } else { g = 5; } return (int32_t)h;"
    ),
    "h = 1; if (a > 3) { g = b * 3; if (g > 9) h = a; h += g; } return h;": (
        "h = 1; if (param_1 <= 3) return (int32_t)h; g = param_2 * 3; if ((int32_t)g > 9) { h"
        " = param_1; } h += g; return (int32_t)h;"
    ),
    # nor where the test cannot do what comes before it.
    "h = 1; if (a > 3) { g = b * 3; if (b > 2 && g < 99) h = a; } return h;": (
        "h = 1; if (param_1 <= 3) return (int32_t)h; g = param_2 * 3; if (param_2 > 2 && "
        "(int32_t)g < 99) { h = param_1; } return (int32_t)h;"
    ),
    "h = 1; if (a > 3) { g = b * 3; h = a * 5; if (g > 9) h = a; } return h;": (
        "h = 1; if (param_1 <= 3) return (int32_t)h; g = param_2 * 3; h = param_1 * 5; if "
        "((int32_t)g > 9) { h = param_1; } return (int32_t)h;"
    ),
    # What adds to a sum is work, and stays a statement.
    "h = g = 1; if (a > 3) { g += b * 3; if (g > 9) h = a; } return h;": (
        "g = 1; h = 1; if (param_1 <= 3) return (int32_t)h; g += param_2 * 3; if ((int32_t)g "
        "> 9) { h = param_1; } return (int32_t)h;"
    ),
    # The way out a loop begins with is a part of its test,
    "g = a; h = 0; while (h < b) { g = h ^ a; if (g > 90) break; h += 3; } return h;": (
        "g = param_1; h = 0; while ((int32_t)h < param_2 && (int32_t)(g = h ^ param_1) <= 90)"
        " { h += 3; } return (int32_t)h;"
    ),
    "g = a; h = 0; while (h < b) { int v = g; g = v - 1; if (v < 1) break; h += 2; } return h;": (
        "g = param_1; h = 0; while ((int32_t)h < param_2 && (int32_t)g-- >= 1) { h += 2; } "
        "return (int32_t)h;"
    ),
    "h = 0; for (int i = 0; i < b; i++) { if ((g = a * i) > 90) break; h += g; } return h;": (
        "h = 0; for (int32_t local_1 = 0; local_1 < param_2 && (int32_t)(g = param_1 * "
        "local_1) <= 90; local_1++) { h += g; } return (int32_t)h;"
    ),
    # and so is the next one,
    "g = h = 0; for (int i = 0; i < b; i++) { if ((g = a * i) > 90) break; "
    "if ((h = g ^ 5) > 40) break; g ^= h; } return h + g;": (
        "h = 0; g = 0; for (int32_t local_1 = 0; local_1 < param_2 && (int32_t)(g = param_1 *"
        " local_1) <= 90 && (int32_t)(h = g ^ 0x5) <= 40; local_1++) { g ^= h; } return "
        "(int32_t)(h + g);"
    ),
    "int abs(int); if (a != 77) return b; h = 0; while ((h += b) < 40) if (abs(h) == 5) break; "
    "return h;": (
        "if (param_1 != 77) return param_2; h = 0; while ((int32_t)(h += param_2) < 40 && "
        "(uint32_t)abs(h) != 5) { } return (int32_t)h;"
    ),
    # where it does no more than leave, and does it before all else.
    "h = 0; for (int i = 0; i < b; i++) { if ((g = a * i) > 90) { h = 5; break; } h += g; } "
    "return h;": (
        "h = 0; for (int32_t local_1 = 0; local_1 < param_2; local_1++) { g = param_1 * "
        "local_1; if ((int32_t)g > 90) { h = 5; break; } h += g; } return (int32_t)h;"
    ),
    "h = 0; for (int i = 0; i < b; i++) { h += i; if ((g = a * i) > 90) break; h += g; } "
    "return h;": (
        "h = 0; for (int32_t local_1 = 0; local_1 < param_2; local_1++) { h += local_1; g = "
        "param_1 * local_1; if ((int32_t)g > 90) break; h += g; } return (int32_t)h;"
    ),
    "g = a; h = 0; while (g < b) { g += a | 1; if (g > 90) break; h += g; } return h;": (
        "g = param_1; h = 0; while ((int32_t)g < param_2) { g += param_1 | 0x1; if "
        "((int32_t)g > 90) break; h += g; } return (int32_t)h;"
    ),
    # and leaves the loop something to do.
    "h = 0; do { h += b | 1; if (h == 40) break; } while ((g = h * a) < b); return h;": (
        "h = 0; while ((h += param_2 | 0x1) != 40) { g = h * param_1; if ((int32_t)g >= "
        "param_2) break; } return (int32_t)h;"
    ),
    # The one a `do` ends with is too,
    "int abs(int); if (a != 77) return b; h = 0; do { h += b; g = h * 3; if (g == 41) break; } "
    "while (abs(h) < b); return h;": (
        "if (param_1 != 77) return param_2; h = 0; do { h += param_2; g = h * 3; } while (g "
        "!= 41 && abs(h) < param_2); return (int32_t)h;"
    ),
    # but not where a `continue` goes past it.
    "h = 1; int i = 0; do { i++; if (a > i) { h += 2; if (h == b) continue; h *= 3; } h += i; "
    "if (h > 90) break; } while (i < b); return h;": (
        "h = 1; int32_t local_1 = 0; do { local_1++; if (local_1 < param_1) { h += 2; if (h "
        "== param_2) continue; h *= 3; } h += local_1; if ((int32_t)h > 90) break; } while "
        "(local_1 < param_2); return (int32_t)h;"
    ),
}
ROWS = {
    # What the second arm asks is asked by an `else if`, once what is set right before is set
    # in its test,
    "h = 1; if (a > 3) { h = b * 5; g = 2; } else { g = b * 3; if (g > 9) h = a; } return h;": (
        "h = 1; if (param_1 > 3) { h = param_2 * 5; g = 2; } else if ((int32_t)(g = param_2 *"
        " 3) > 9) { h = param_1; } return (int32_t)h;"
    ),
    # and what the first arm asks as well, with the arms the other way round,
    "h = 1; if (a > 3) { g = b * 3; if (g > 9) h = a; } else h = b; return h;": (
        "h = 1; if (param_1 <= 3) { h = param_2; } else if ((int32_t)(g = param_2 * 3) > 9) {"
        " h = param_1; } return (int32_t)h;"
    ),
    "h = 1; if (a > 3) { if (b > 4) { if (a > 60) h = a; else g = 5; } else h = 7; } else h = b; "
    "return h;": (
        "h = 1; if (param_1 <= 3) { h = param_2; } else if (param_2 <= 4) { h = 7; } else if "
        "(param_1 > 60) { h = param_1; } else { g = 5; } return (int32_t)h;"
    ),
    # unless there is more to do.
    "h = 1; if (a > 3) { if (b > 4) h = a; else g = 5; h += b; } else h = b; return h;": (
        "h = 1; if (param_1 <= 3) { h = param_2; return (int32_t)h; } if (param_2 > 4) { h = "
        "param_1; } else { g = 5; } h += param_2; return (int32_t)h;"
    ),
    "h = 1; if (a > 3) { g = 9; if (b > 4) h = a; else g = 5; } else h = b; return h;": (
        "h = 1; if (param_1 <= 3) { h = param_2; return (int32_t)h; } g = 9; if (param_2 > 4)"
        " { h = param_1; } else { g = 5; } return (int32_t)h;"
    ),
    # Where both ask, the one that holds more comes second.
    "h = 1; if (a > 3) { if (b > 4) { h = a; if (b > 60) { g = 2; h++; } } else g = 5; } "
    "else { if (b > 9) h = 8; else g = 6; } return h;": (
        "h = 1; if (param_1 <= 3) { if (param_2 > 9) { h = 8; } else { g = 6; } return "
        "(int32_t)h; } if (param_2 <= 4) { g = 5; return (int32_t)h; } h = param_1; if "
        "(param_2 > 60) { g = 2; h++; } return (int32_t)h;"
    ),
    "h = 1; if (a > 3) { if (b > 4) h = 8; else g = 5; } "
    "else { if (b > 9) { h = a; if (b > 60) { g = 2; h++; } } else g = 6; } return h;": (
        "h = 1; if (param_1 > 3) { if (param_2 > 4) { h = 8; } else { g = 5; } return "
        "(int32_t)h; } if (param_2 <= 9) { g = 6; return (int32_t)h; } h = param_1; if "
        "(param_2 > 60) { g = 2; h++; } return (int32_t)h;"
    ),
    "h = 1; if (a > 3) { if (b > 4) h = 8; else g = 5; } "
    "else { if (b > 9) h = a; else g = 6; } return h;": (
        "h = 1; if (param_1 > 3) { if (param_2 > 4) { h = 8; } else { g = 5; } } else if "
        "(param_2 > 9) { h = param_1; } else { g = 6; } return (int32_t)h;"
    ),
}
CHOICES = {
    # A choice that leaves a variable as it is on one side is an `if`,
    "int x = 0; for (int i = 0; i < b; i++) x = i & a ? x + i : x; return x;": (
        "int32_t local_2 = 0; for (int32_t local_1 = 0; local_1 < param_2; local_1++) { if "
        "((local_1 & param_1) != 0) { local_2 += local_1; } } return local_2;"
    ),
    "int x = 0; for (int i = 0; i < b; i++) x = i & a ? x + 1 : x; return x;": (
        "int32_t local_2 = 0; for (int32_t local_1 = 0; local_1 < param_2; local_1++) { if "
        "((local_1 & param_1) != 0) { local_2++; } } return local_2;"
    ),
    "int x = 5; for (int i = 0; i < b; i++) { g = i; x = i & a ? x : i; h = x; } return x;": (
        "int32_t local_2 = 5; for (int32_t local_1 = 0; local_1 < param_2; local_1++) { g = "
        "local_1; if ((local_1 & param_1) == 0) { local_2 = local_1; } h = local_2; } return "
        "local_2;"
    ),
    # and so is one that leaves a place in memory as it is.
    "m[1] = 6; m[a & 3] = b > 7 ? a : m[a & 3]; return m[1];": (
        "((uint32_t *)m)[1] = 6; if (param_2 > 7) { ((uint32_t *)m)[param_1 & 0x3] = param_1;"
        " } return (int32_t)((uint32_t *)m)[1];"
    ),
    # What is all the second arm does is an `else if`,
    "g = 1; if (a > 3) { g = 4; h = b; } else h = b > 7 ? a : 9; return g;": (
        "g = 1; if (param_1 > 3) { g = 4; h = param_2; } else if (param_2 > 7) { h = param_1;"
        " } else { h = 9; } return (int32_t)g;"
    ),
    "g = h = 1; if (a > 3) { g = 4; h = b; } else h = b > 7 ? a : h; return g * h;": (
        "h = 1; g = 1; if (param_1 > 3) { g = 4; h = param_2; } else if (param_2 > 7) { h = "
        "param_1; } return (int32_t)(g * h);"
    ),
    "char c = 0; g = 1; if (a > 3) g = 4; else c = b > 7 ? a : 9; return c * 5 + g;": (
        "g = 1; int8_t local_1; if (param_1 > 3) { g = 4; local_1 = 0; } else if (param_2 > "
        "7) { local_1 = (uint8_t)param_1; } else { local_1 = 9; } return "
        "(int32_t)((int32_t)local_1 * 5 + g);"
    ),
    # and so is what is all the first arm does,
    "g = 1; if (a > 3) h = b > 7 ? a : 9; else { g = 4; h = b; } return g;": (
        "g = 1; if (param_1 <= 3) { g = 4; h = param_2; } else if (param_2 > 7) { h = "
        "param_1; } else { h = 9; } return (int32_t)g;"
    ),
    # but not with something else to do, or in an `if` with one arm.
    "g = 1; if (a > 3) { g = 4; h = b; } else { h = b > 7 ? a : 9; g = 2; } return g;": (
        "g = 1; if (param_1 > 3) { g = 4; h = param_2; return (int32_t)g; } h = param_2 > 7 ?"
        " param_1 : 9; g = 2; return (int32_t)g;"
    ),
    "g = 1; if (a > 3) { g = 4; h = b; } else { g = 2; h = b > 7 ? a : 9; } return g;": (
        "g = 1; if (param_1 > 3) { g = 4; h = param_2; return (int32_t)g; } g = 2; h = "
        "param_2 > 7 ? param_1 : 9; return (int32_t)g;"
    ),
    "h = 1; if (a > 3) h = b > 7 ? a * 3 : 9; return h;": (
        "h = 1; if (param_1 <= 3) return (int32_t)h; h = param_2 > 7 ? param_1 * 3 : 9; "
        "return (int32_t)h;"
    ),
}
ALIKE = {
    # What both arms end with comes after them,
    "g = 1; if (a > 3) { g = 4; h = b * 3; } else { m[1] = b; g = a * 5; h = b * 3; } return g;": (
        "g = 1; if (param_1 > 3) { g = 4; } else { ((uint32_t *)m)[1] = param_2; g = param_1 "
        "* 5; } h = param_2 * 3; return (int32_t)g;"
    ),
    "g = 1; if (a > 3) { g = 4; m[2] = 7; h = b * 3; } else { m[1] = b; m[2] = 7; h = b * 3; } "
    "return g;": (
        "g = 1; if (param_1 > 3) { g = 4; } else { ((uint32_t *)m)[1] = param_2; } ((uint32_t"
        " *)m)[2] = 7; h = param_2 * 3; return (int32_t)g;"
    ),
    "g = 1; if (a > 3) h = b * 3; else { m[1] = b; h = b * 3; } return g;": (
        "g = 1; if (param_1 <= 3) { ((uint32_t *)m)[1] = param_2; } h = param_2 * 3; return "
        "(int32_t)g;"
    ),
    # but not where that would take an `else if` a level deeper.
    "g = 1; if (a > 3) h = 2; else if (a < 1) { m[2] = b; g = 6; h = b * 3; } "
    "else { g = 7; h = b * 3; } return g;": (
        "g = 1; if (param_1 > 3) { h = 2; } else if (param_1 < 1) { ((uint32_t *)m)[2] = "
        "param_2; g = 6; h = param_2 * 3; } else { g = 7; h = param_2 * 3; } return "
        "(int32_t)g;"
    ),
    # Two tests that lead to the same are one,
    "g = 1; if (a > 3) { m[1] = b; h = b * 3; } else if (b < 1) { m[1] = b; h = b * 3; } "
    "else { g = 6; } return g;": (
        "g = 1; if (param_1 > 3 || param_2 < 1) { ((uint32_t *)m)[1] = param_2; h = param_2 *"
        " 3; } else { g = 6; } return (int32_t)g;"
    ),
    # and so are those of which the second is asked where the first did not leave,
    "int abs(int); if (a != 77) return b; h = 0; while (h < 90) { if (h == b) break; "
    "if (abs(h - b) == 5) break; h += 2; } return h;": (
        "if (param_1 != 77) return param_2; h = 0; while ((int32_t)h < 90 && h != param_2 && "
        "(uint32_t)abs(h - param_2) != 5) { h += 2; } return (int32_t)h;"
    ),
    "void exit(int); int abs(int); g = 4; while (a == 77) { if (b > g) { h = 3; exit(3); } "
    "if (b < 9) { if (abs(b) == 5) { h = 3; exit(3); } } g++; } return g;": (
        "g = 4; while (param_1 == 77) { if ((int32_t)g < param_2 || param_2 < 9 && "
        "(uint32_t)abs(param_2) == 5) { h = 3; exit(3); } g++; } return (int32_t)g;"
    ),
    "g = 1; if (a > 3) { h = 7; return 4; } if (b < 1) { h = 7; return 4; } "
    "if (a + b == 0) { h = 7; return 4; } g = 6; return g;": (
        "g = 1; if (param_1 > 3 || param_2 < 1 || param_1 + param_2 == 0) { h = 7; return 4; "
        "} g = 6; return (int32_t)g;"
    ),
    # but not where it is asked in any case, or more comes before it,
    "g = 1; if (a > 3) { g += b; h = g; } if (b < 1) { g += b; h = g; } return g;": (
        "g = 1; if (param_1 > 3) { g += param_2; h = g; } if (param_2 < 1) { g += param_2; h "
        "= g; } return (int32_t)g;"
    ),
    "g = 1; if (a > 3) { h = 7; return 4; } g = 2; if (b < 1) { h = 7; return 4; } g = 6; "
    "return g;": (
        "g = 1; if (param_1 <= 3) { g = 2; if (param_2 >= 1) { g = 6; return (int32_t)g; } } "
        "h = 7; return 4;"
    ),
    # or where they do not do quite the same.
    "g = 1; if (a > 3) { h = 7; return 4; } if (b < 1) { g = 5; h = 7; return 4; } g = 6; "
    "return g;": (
        "g = 1; if (param_1 > 3) { h = 7; return 4; } if (param_2 >= 1) { g = 6; return "
        "(int32_t)g; } g = 5; h = 7; return 4;"
    ),
    "g = 1; if (a > 3) { h = 7; m[1] = 4; } else if (b < 1) { h = 7; m[1] = 4; g = 3; } "
    "else g = 6; return g;": (
        "g = 1; if (param_1 > 3) { h = 7; ((uint32_t *)m)[1] = 4; } else if (param_2 < 1) { h"
        " = 7; ((uint32_t *)m)[1] = 4; g = 3; } else { g = 6; } return (int32_t)g;"
    ),
}
BEGUN = {
    # What both arms begin with comes before the test,
    "g = 1; if (a > 3) { h = b; m[1] = 4; } else { h = b; m[2] = b; g = 7; } return g;": (
        "g = 1; h = param_2; if (param_1 > 3) { ((uint32_t *)m)[1] = 4; } else { ((uint32_t "
        "*)m)[2] = param_2; g = 7; } return (int32_t)g;"
    ),
    "g = 1; if (a > 3) { h = b * 3; m[1] = 5; g = 4; } else { h = b * 3; m[1] = 5; m[2] = b; } "
    "return g;": (
        "g = 1; h = param_2 * 3; ((uint32_t *)m)[1] = 5; if (param_1 > 3) { g = 4; } else { "
        "((uint32_t *)m)[2] = param_2; } return (int32_t)g;"
    ),
    "g = 1; if (a > 3) { h = b; } else { h = b; m[2] = b; g = 7; } return g;": (
        "g = 1; h = param_2; if (param_1 <= 3) { ((uint32_t *)m)[2] = param_2; g = 7; } return "
        "(int32_t)g;"
    ),
    "h = a; if (h > 3) { g = b; m[1] = 4; } else { g = b; m[2] = b; h = 7; } return h;": (
        "h = param_1; g = param_2; if ((int32_t)h > 3) { ((uint32_t *)m)[1] = 4; } else { "
        "((uint32_t *)m)[2] = param_2; h = 7; } return (int32_t)h;"
    ),
    # after which what is left may be one test,
    "g = 1; if (a > 3) { h = b; } else { h = b; if (b < 1) { m[2] = b; g = 7; } } return g;": (
        "g = 1; h = param_2; if (param_1 <= 3 && param_2 < 1) { ((uint32_t *)m)[2] = param_2; "
        "g = 7; } return (int32_t)g;"
    ),
    # but not where the test asks what it sets, or that would take an `else if` a level deeper.
    "g = a; h = 1; if (g > 3) { g = b; m[1] = 4; } else { g = b; m[2] = b; h = 7; } return h;": (
        "g = param_1; h = 1; if ((int32_t)g > 3) { g = param_2; ((uint32_t *)m)[1] = 4; } else "
        "{ g = param_2; ((uint32_t *)m)[2] = param_2; h = 7; } return (int32_t)h;"
    ),
    "g = 1; if (a > 3) { h = 2; } else if (a < 1) { h = b; m[2] = b; g = 6; } else { h = b; g = "
    "7; } return g;": (
        "g = 1; if (param_1 > 3) { h = 2; } else if (param_1 < 1) { h = param_2; ((uint32_t "
        "*)m)[2] = param_2; g = 6; } else { h = param_2; g = 7; } return (int32_t)g;"
    ),
}
REPEATED = {
    # Two tests of which the first and the last way do the same are one, turned round,
    "g = 1; if (a > 3) { m[1] = b; h = 4; } else if (b < 1) { g = 6; } else { m[1] = b; h = 4; "
    "} return g;": (
        "g = 1; if (param_1 > 3 || param_2 >= 1) { ((uint32_t *)m)[1] = param_2; h = 4; } else "
        "{ g = 6; } return (int32_t)g;"
    ),
    "g = 1; if (a > 3) { h = 4; return 2; } if (b < 1) { g = 6; } else { h = 4; return 2; } "
    "return g;": (
        "g = 1; if (param_1 > 3 || param_2 >= 1) { h = 4; return 2; } g = 6; return (int32_t)g;"
    ),
    # but not where these do not do quite the same.
    "g = 1; if (a > 3) { m[1] = b; h = 4; } else if (b < 1) { g = 6; } else { m[1] = b; h = 5; "
    "} return g;": (
        "g = 1; if (param_1 > 3) { ((uint32_t *)m)[1] = param_2; h = 4; } else if (param_2 < 1) "
        "{ g = 6; } else { ((uint32_t *)m)[1] = param_2; h = 5; } return (int32_t)g;"
    ),
}
SAME = {
    # A way that adds nothing, or sets a place to what it is, is not written,
    "g = a; int x = 0; if (a > 3) x = b; else if (a == 0) x = b + 1; g += x; return g;": (
        "g = param_1; if (param_1 == 0) { g += param_2 + 1; } else if (param_1 > 3) { g += "
        "param_2; } return (int32_t)g;"
    ),
    "g = a; int x = a > 3 ? b : 1; g *= x; return g;": (
        "g = param_1; if (param_1 > 3) { g *= param_2; } return (int32_t)g;"
    ),
    "g = b; int x; if (a > 3) x = g; else { h = a; x = 7; } g = x; return g;": (
        "g = param_2; if (param_1 <= 3) { h = param_1; g = 7; } return (int32_t)g;"
    ),
    "g = a; int x = a > 3 ? b > 7 ? a * b : 0 : 5; g += x; return g;": (
        "g = param_1; if (param_1 <= 3) { g += 5; } else if (param_2 > 7) { g += param_1 * "
        "param_2; } return (int32_t)g;"
    ),
    # with something else done between as well,
    "g = a; int x = g > 3 ? b : 0; h = 5; g += x; return g;": (
        "g = param_1; if ((int32_t)g > 3) { g += param_2; } h = 5; return (int32_t)g;"
    ),
    # but not where every way changes the place,
    "g = a; int x = a > 3 ? b : 2; g += x; return g;": (
        "g = param_1; g += param_1 > 3 ? param_2 : 2; return (int32_t)g;"
    ),
    "g = a; int x = a > 3 ? b : 0; g &= x; return g;": (
        "g = param_1; g &= param_1 > 3 ? param_2 : 0; return (int32_t)g;"
    ),
    "g = a; int x; if (a > 3) { h = 1; x = b * 3; } else x = 2; g += x; return g * b;": (
        "g = param_1; uint32_t local_1 = 2; if (param_1 > 3) { h = 1; local_1 = param_2 * 3; "
        "} g += local_1; return (int32_t)(g * param_2);"
    ),
    # what is added is read again, or the place is set or read between.
    "g = a; int x; if (a > 3) { h = 1; x = b * 3; } else x = 0; g += x; h = x; return g * b;": (
        "g = param_1; uint32_t local_1 = 0; if (param_1 > 3) { h = 1; local_1 = param_2 * 3; "
        "} g += local_1; h = local_1; return (int32_t)(g * param_2);"
    ),
    "g = a; int x = a > 3 ? b : 0; g += x; h = x; return g;": (
        "g = param_1; uint32_t local_1 = param_1 > 3 ? param_2 : 0; g += local_1; h = "
        "local_1; return (int32_t)g;"
    ),
    "g = a; int x = a > 3 ? b : 0; g ^= 5; g += x; return g;": (
        "g = param_1; uint32_t local_1 = param_1 > 3 ? param_2 : 0; g ^= 5; g += local_1; "
        "return (int32_t)g;"
    ),
    "g = a; int x = a > 3 ? b : 0; h = g; g += x; return g;": (
        "g = param_1; uint32_t local_1 = param_1 > 3 ? param_2 : 0; h = g; g += local_1; "
        "return (int32_t)g;"
    ),
}
KNOWN = {
    # A number a compiler worked out where it knew `a` is what the other arm works out,
    "int v; if (a != 448) { h = b; v = a - 1; } else v = 447; g = v; return v * v;": (
        "if (param_1 != 448) { h = param_2; } uint32_t local_1 = param_1 - 1; g = local_1; "
        "return (int32_t)(local_1 * local_1);"
    ),
    "int v; if (a == 448) { h = b; v = 447; } else { m[1] = 3; v = a - 1; } g = v; return v * v;": (
        "if (param_1 == 448) { h = param_2; } else { ((uint32_t *)m)[1] = 3; } uint32_t "
        "local_1 = param_1 - 1; g = local_1; return (int32_t)(local_1 * local_1);"
    ),
    "int v; if (a != 7) { h = b; v = (a ^ 5) * 3 + 1; } else v = 7; g = v; return v * v;": (
        "if (param_1 != 7) { h = param_2; } uint32_t local_1 = (param_1 ^ 0x5) * 3 + 1; g = "
        "local_1; return (int32_t)(local_1 * local_1);"
    ),
    "int v; if (a != -1) { h = b; v = (unsigned char)a; } else v = 255; g = v; return v * v;": (
        "if (param_1 != 0xffffffff) { h = param_2; } uint32_t local_1 = (uint8_t)param_1; g ="
        " local_1; return (int32_t)(local_1 * local_1);"
    ),
    # but not another number, one known of another test, or one made of more than `a`.
    "int v; if (a != 448) { h = b; v = a - 1; } else v = 446; g = v; return v * v;": (
        "uint32_t local_1 = 446; if (param_1 != 448) { h = param_2; local_1 = param_1 - 1; } "
        "g = local_1; return (int32_t)(local_1 * local_1);"
    ),
    "int v; if (a < 448) { h = b; v = a - 1; } else v = 447; g = v; return v * v;": (
        "uint32_t local_1 = 447; if (param_1 < 448) { h = param_2; local_1 = param_1 - 1; } g"
        " = local_1; return (int32_t)(local_1 * local_1);"
    ),
    "int v; if (a != 448) { h = b; v = a - b; } else v = 0; g = v; return v * v;": (
        "uint32_t local_1 = 0; if (param_1 != 448) { h = param_2; local_1 = param_1 - "
        "param_2; } g = local_1; return (int32_t)(local_1 * local_1);"
    ),
}
BEFORE = {
    # What an inner test cannot set itself is set before the outer one, where only they ask,
    "g = b; h = 1; if (a > 3) { int v = a ^ b; if ((v < g) != (v < 7)) h = v; } return h;": (
        "g = param_2; h = 1; int32_t local_1 = param_1 ^ param_2; if (param_1 > 3 && "
        "(uint32_t)(local_1 < (int32_t)g) != (uint32_t)(local_1 < 7)) { h = local_1; } return "
        "(int32_t)h;"
    ),
    # but not what is read behind them, or by the next turn of a loop,
    "g = b; h = 1; int v = 5; if (a > 3) { v = a ^ b; if ((v < g) != (v < 7)) h = 2; } return h +"
    " v;": (
        "g = param_2; h = 1; int32_t local_1 = 5; if (param_1 > 3) { local_1 = param_1 ^ param_2;"
        " if ((uint32_t)(local_1 < (int32_t)g) != (uint32_t)(local_1 < 7)) { h = 2; } } return "
        "(int32_t)(h + local_1);"
    ),
    "int v = 5; h = 0; for (int i = 0; i < b; i++) if (a > i) { int w = v + 1; v = i ^ b; if ((v "
    "< w) != (v < 7)) h += w * v; } return h;": (
        "h = 0; int32_t local_2 = 5; for (int32_t local_1 = 0; local_1 < param_2; local_1++) { if"
        " (local_1 >= param_1) continue; int32_t local_3 = local_2 + 1; local_2 = local_1 ^ "
        "param_2; if ((uint32_t)(local_2 < local_3) != (uint32_t)(local_2 < 7)) { h += local_3 * "
        "local_2; } } return (int32_t)h;"
    ),
    # or what a test may have to keep the program from.
    "g = b; h = 1; if (a != 0) { int v = b / a; if ((v < g) != (v < 7)) h = v; } return h;": (
        "g = param_2; h = 1; if (param_1 == 0) return (int32_t)h; int32_t local_1 = param_2 / "
        "param_1; if ((uint32_t)(local_1 < (int32_t)g) != (uint32_t)(local_1 < 7)) { h = local_1;"
        " } return (int32_t)h;"
    ),
    "g = b; m[0] = m[1] = a; h = 1; if (a > 3) { int v = m[a & 1]; if ((v < g) != (v < 7)) h = v;"
    " } return h;": (
        "g = param_2; ((uint32_t *)m)[1] = param_1; *(uint32_t *)m = param_1; h = 1; if (param_1 "
        "<= 3) return (int32_t)h; int32_t local_1 = ((uint32_t *)m)[param_1 & 0x1]; if "
        "((uint32_t)(local_1 < (int32_t)g) != (uint32_t)(local_1 < 7)) { h = local_1; } return "
        "(int32_t)h;"
    ),
    "g = b; h = 1; if (a > 3) { g = 4; int v = a ^ b; if ((v < h) != (v < 7)) h = v; } return h;": (
        "g = param_2; h = 1; if (param_1 <= 3) return (int32_t)h; g = 4; int32_t local_1 = "
        "param_1 ^ param_2; if ((uint32_t)(local_1 < (int32_t)h) != (uint32_t)(local_1 < 7)) { h "
        "= local_1; } return (int32_t)h;"
    ),
    # An `else if` stays one.
    "g = b; h = 1; if (a > 3) g = 5; else if (b > 3) { int v = a ^ b; if ((v < g) != (v < 7)) h ="
    " v; } return h;": (
        "g = param_2; h = 1; if (param_1 > 3) { g = 5; return (int32_t)h; } if (param_2 <= 3) "
        "return (int32_t)h; int32_t local_1 = param_1 ^ param_2; if ((uint32_t)(local_1 < "
        "(int32_t)g) != (uint32_t)(local_1 < 7)) { h = local_1; } return (int32_t)h;"
    ),
}
TABLES = {
    "asked": ASKED,
    "rows": ROWS,
    "choices": CHOICES,
    "alike": ALIKE,
    "begun": BEGUN,
    "repeated": REPEATED,
    "same": SAME,
    "known": KNOWN,
    "before": BEFORE,
}


@needs_clang
@pytest.mark.parametrize("wanted", TABLES.values(), ids=TABLES)
def test_what_stands_one_in_another_stands_side_by_side(
    tmp_path: Path, wanted: dict[str, str]
) -> None:
    assert high(tmp_path, wanted) == wanted


def known_arm(between: Callable[[Built, SSAValue], object]) -> str:
    """`if (x == 7) { ...; v = 6; } else { g(); v = x - 1; }`, printed flat."""
    f = Built()
    x, v = f.local("x"), f.local("v")

    def equal() -> None:
        between(f, x)
        f.statement(f.assign(v, f.const(6)))

    def other() -> None:
        f.statement(f.call("g"))
        f.statement(f.assign(v, f.binary("-", f.read(x), f.const(1))))

    either(f, f.binary("==", f.read(x), f.const(7)), equal, other)
    f.statement(f.call("h", f.read(v)))
    return f.printed("branches")


def test_a_number_known_only_where_nothing_sets_the_variable_or_jumps_in() -> None:
    assert "v = 6" not in known_arm(lambda f, x: f.statement(f.call("g", f.read(x))))
    assert "v = 6" in known_arm(lambda f, x: f.statement(f.assign(x, f.call("g"))))
    assert "v = 6" in known_arm(lambda f, x: f.label("L"))


def test_a_variable_is_set_before_two_tests_only_where_nothing_else_reads_it() -> None:
    def tested(behind: bool = False, before: bool = False) -> str:
        """`if (x) { v = x + 3; if (v != v) s(); }`, `v` read `behind` it or `before` that."""
        f = Built()
        x, v, w = (f.local(name) for name in "xvw")
        with f.branch(f.read(x)):
            if before:
                f.statement(f.assign(w, f.binary("+", f.read(v), f.const(1))))
            f.statement(f.assign(v, f.binary("+", f.read(x), f.const(3))))
            with f.branch(f.binary("!=", f.read(v), f.read(w if before else v))):
                f.statement(f.call("s"))
        if behind:
            f.statement(f.call("t", f.read(v)))
        return f.printed("branches")

    assert "    v = x + 3;\n    if (x && v != v) {" in tested()
    assert "    if (x) {\n        v = x + 3;\n" in tested(behind=True)
    assert "    if (x) {\n        w = v + 1;\n        v = x + 3;\n" in tested(before=True)


def asked_and_begun(asks: str, sets: str) -> bool:
    """Whether what both arms begin with comes before the test: `asks` says what the test
    reads or calls, and `sets` what they set or call."""
    f = Built()
    kept, shared = f.local("v"), f.local("w")
    f.statement(
        f.call("h", f.add(clike.AddrOp(operands=[shared], result_types=[clike.PointerType(U32)])))
    )
    test = f.call("t") if asks == "calls" else f.read({"v": kept, "w": shared}[asks])

    def arm(callee: str) -> None:
        if sets == "calls":
            f.statement(f.call("s"))
        else:
            f.statement(f.assign({"v": kept, "w": shared}[sets], f.const(3)))
        f.statement(f.call(callee))

    either(f, test, partial(arm, "a"), partial(arm, "b"))
    return "else { b(); }" in " ".join(f.printed("branches").split())


def test_what_both_arms_begin_with_comes_first_where_the_test_cannot_tell() -> None:
    # A variable that something else was told of may be what a call changes.
    assert asked_and_begun("v", "w") and asked_and_begun("w", "v") and asked_and_begun("v", "calls")
    assert not asked_and_begun("v", "v") and not asked_and_begun("w", "w")
    assert not asked_and_begun("w", "calls")
    assert not asked_and_begun("calls", "v") and not asked_and_begun("calls", "calls")


def ways_out() -> Built:
    """Loops that begin or end with a `break`, and either have no test of their own or do
    something else where they stay."""
    f = Built()

    def leave() -> None:
        f.jump(clike.BreakOp)

    def stay() -> None:
        f.statement(f.call("s"))

    with f.loop(f.const(1)):
        with f.branch(f.call("a")):
            leave()
        stay()
    body = Block()
    with f.inside(body):
        with f.branch(f.call("a")):
            leave()
        stay()
    f.block.add_op(clike.ForOp(regions=[Region(), Region(), Region(), Region(body)]))
    with f.loop(f.call("t")):
        either(f, f.call("a"), leave, stay)
    return f


def test_a_way_out_stays_where_there_is_no_test_or_more_to_do() -> None:
    assert ways_out().printed("branches") == ways_out().printed()


class Search(Built):
    """A function with two variables."""

    def __init__(self) -> None:
        super().__init__(returns=U32)
        self.x, self.y = self.local("x"), self.local("y")


def searched(
    question: Callable[[Search], SSAValue] = lambda f: f.read(f.x),
    then: Callable[[Search], object] = lambda f: f.statement(f.call("s")),
    second: Callable[[Search], SSAValue] = lambda f: f.read(f.y),
    leaving: Callable[[Search], object] = lambda f: None,
) -> str:
    """`while (1) { if (x) return 7; if (y) break; s(); }`, or with something else in it."""
    f = Search()
    with f.loop(f.const(1)):
        with f.branch(question(f)):
            leaving(f)
            f.returning(f.const(7))
        with f.branch(second(f)):
            f.jump(clike.BreakOp)
        then(f)
    f.returning(f.const(0))
    return " ".join(f.printed("branches").split()).partition("y; ")[2]


def test_two_ways_out_of_a_loop_are_its_test() -> None:
    assert searched() == "while (!x && !y) { s(); } if (x) return 7; return 0; }"


def total(f: Search) -> SSAValue:
    return f.binary("+", f.read(f.x), f.read(f.y))


def left_again(f: Search) -> None:
    f.statement(f.call("r"))
    with f.branch(f.call("s")):
        f.jump(clike.BreakOp)


def on_again(f: Search) -> None:
    with f.branch(f.call("s")):
        f.jump(clike.ContinueOp)


@pytest.mark.parametrize(
    "changes",
    [
        {"question": lambda f: f.call("a")},
        {"second": lambda f: f.call("b")},
        {"question": lambda f: f.binary("==", total(f), total(f))},
        {"then": left_again},
        {"then": lambda f: None},
        {"leaving": on_again},
    ],
    ids=[
        "a call",
        "a call after it",
        "a long question",
        "a third way out",
        "nothing to do",
        "a way on in the first way out",
    ],
)
def test_two_ways_out_stay_where_asking_again_may_not_do(changes: dict[str, Any]) -> None:
    assert searched(**changes).startswith("while (1) { if (")


def test_a_side_of_a_choice_keeps_the_type_of_the_choice() -> None:
    f = Built()
    wide, x = f.local("wide", clike.IntType.of(64)), f.local("x", clike.IntType.of(32, signed=True))
    either(
        f,
        f.call("a"),
        lambda: f.statement(f.call("s")),
        lambda: f.statement(f.assign(wide, f.select(f.call("t"), f.read(x), f.const(5)))),
    )
    assert "wide = (uint32_t)x;" in f.printed("branches")


def test_a_choice_between_values_of_which_one_changes_nothing_is_a_row_of_tests() -> None:
    f = Built()
    x, y = f.local("x"), f.local("y")
    inner = f.select(f.call("b"), f.read(y), f.const(0))
    f.statement(f.assign(x, f.select(f.call("a"), inner, f.const(5)), "+"))
    text = " ".join(f.printed("branches").split())
    assert text.endswith("if (!a()) { x += 5; } else if (b()) { x += y; } }")


def left_in_the_middle(f: Built, last: Callable[[Built], object]) -> None:
    f.statement(f.call("r"))
    with f.branch(f.call("a")):
        f.jump(clike.BreakOp)
    last(f)


def left_deep(f: Built) -> None:
    f.statement(f.call("s"))
    with f.branch(f.call("b")):
        f.jump(clike.BreakOp)
    f.statement(f.call("r"))


def two_loops(
    after: Callable[[Built], object] = lambda f: f.statement(f.call("t")),
    last: Callable[[Built], object] = lambda f: f.statement(f.call("s")),
    outer: Callable[[Built], SSAValue] = lambda f: f.const(1),
    inner: Callable[[Built], SSAValue] = lambda f: f.const(1),
) -> str:
    """`while (1) { while (1) { r(); if (a()) break; s(); } t(); }`, or with something else
    in it."""
    f = Built()
    with f.loop(outer(f)):
        with f.loop(inner(f)):
            left_in_the_middle(f, last)
        after(f)
    return " ".join(f.printed("branches").split()).partition("{ ")[2]


def asked(f: Built) -> None:
    with f.branch(f.call("b")):
        f.statement(f.call("t"))


def leaping(f: Built) -> None:
    with f.branch(f.call("b")):
        f.leap("L")


def met(f: Built) -> None:
    f.label("L")
    f.statement(f.call("t"))


def test_an_endless_loop_that_begins_with_another_is_one_loop() -> None:
    assert two_loops() == "while (1) { r(); if (a()) { t(); continue; } s(); } }"


def test_what_leaves_the_outer_loop_leaves_the_one_loop() -> None:
    text = two_loops(after=lambda f: f.jump(clike.BreakOp))
    assert text == "while (1) { r(); if (a()) { break; } s(); } }".replace("{ break; }", "break;")


@pytest.mark.parametrize(
    "changes",
    [
        {"outer": lambda f: f.call("o")},
        {"inner": lambda f: f.call("i")},
        {"last": left_again},
        {"after": asked},
        {"last": leaping, "after": met},
    ],
    ids=["an outer test", "an inner test", "a second way out", "more work after it", "a goto"],
)
def test_two_loops_stay_where_one_would_not_do_the_same_or_be_deeper(
    changes: dict[str, Any],
) -> None:
    assert two_loops(**changes).count("while (") == 2


def test_work_as_deep_as_the_rest_of_the_loop_may_stand_deeper() -> None:
    assert two_loops(after=asked, last=asked).count("while (") == 1


def test_a_way_out_from_a_branch_in_the_inner_loop_keeps_both_loops() -> None:
    f = Built()
    with f.loop(f.const(1)):
        with f.loop(f.const(1)), f.branch(f.call("a")):
            left_deep(f)
        f.statement(f.call("t"))
    assert f.printed("branches").count("while (") == 2

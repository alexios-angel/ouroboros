"""The functions a listing defines for operations C has no sign for.

A processor adds with a carry, counts the bits of a number, or takes the greater number in
each lane of two vectors. The printer writes such an operation as a call. A file that is to
be compiled needs a definition of each, which is written out here in plain C.
"""

from __future__ import annotations

from collections.abc import Collection, Iterator

# The operations on numbers, by the name they are printed under before the width in bits.
# `N` stands for that width, and `M` for one less.
OPERATIONS = {
    "carry": "bool carryN(uintN_t a, uintN_t b) { return (uintN_t)(a + b) < a; }",
    "scarry": "bool scarryN(uintN_t a, uintN_t b) { return (~(a ^ b) & (a ^ (a + b))) >> M & 1; }",
    "sborrow": "bool sborrowN(uintN_t a, uintN_t b) { return ((a ^ b) & (a ^ (a - b))) >> M & 1; }",
    "popcount": "int popcountN(uintN_t a) { return __builtin_popcountll(a); }",
    "lzcount": "int lzcountN(uintN_t a) { return a ? __builtin_clzll(a) - (64 - N) : N; }",
    "clz": "int clzN(uintN_t a) { return a ? __builtin_clzll(a) - (64 - N) : N; }",
    "ctz": "int ctzN(uintN_t a) { return a ? __builtin_ctzll(a) : N; }",
    "bswap": "uintN_t bswapN(uintN_t a) { return __builtin_bswapN(a); }",
    "rotl": "uintN_t rotlN(uintN_t a, int by) { return a << (by & M) | a >> (-by & M); }",
    "rotr": "uintN_t rotrN(uintN_t a, int by) { return a >> (by & M) | a << (-by & M); }",
}
# Those that count bits, for a number of 128: the compiler's own counts take 64 at most.
_HIGHEST = "a >> 64 ? __builtin_clzll(a >> 64) : a ? 64 + __builtin_clzll(a) : N"
_LOWEST = "(uint64_t)a ? __builtin_ctzll(a) : a ? 64 + __builtin_ctzll(a >> 64) : N"
WIDE_COUNTS = {
    "popcount": (
        "int popcountN(uintN_t a)"
        " { return __builtin_popcountll(a) + __builtin_popcountll(a >> 64); }"
    ),
    "lzcount": f"int lzcountN(uintN_t a) {{ return {_HIGHEST}; }}",
    "clz": f"int clzN(uintN_t a) {{ return {_HIGHEST}; }}",
    "ctz": f"int ctzN(uintN_t a) {{ return {_LOWEST}; }}",
}
# The other abstractions a function may be written with, by their names. One the program has
# something of its own by is written in capitals, as `NAME` stands for here.
ABSTRACTIONS = {
    "swap": """\
#define NAME(a, b) \\
    do { __typeof__(a) _a = (a); (a) = (b); (b) = _a; } while (0)""",
    "gcd": """\
static inline uint64_t NAME(uint64_t a, uint64_t b)
{
    while (b) {
        uint64_t rest = a % b;
        a = b;
        b = rest;
    }
    return a;
}""",
    "fnv1a32": """\
static inline uint32_t NAME(const void *text)
{
    uint32_t hash = 0x811c9dc5;
    for (const uint8_t *at = (const uint8_t *)text; *at; at++) hash = (hash ^ *at) * 0x1000193;
    return hash;
}""",
}
# Those that compare numbers, each defined once for every type it is used on. `TYPE` stands
# for that type.
COMPARING = {
    "min": """\
static inline TYPE NAME(TYPE a, TYPE b)
{
    return a < b ? a : b;
}""",
    "max": """\
static inline TYPE NAME(TYPE a, TYPE b)
{
    return a > b ? a : b;
}""",
    "clamp": """\
static inline TYPE NAME(TYPE x, TYPE low, TYPE high)
{
    if (x < low) return low;
    return x > high ? high : x;
}""",
}
# The types, by what `cs.kind_of` puts after a name.
KINDS = {"": "int"} | {
    f"_{sign}{bits}": f"{'u' * (sign == 'u')}int{bits}_t"
    for sign, bits in (("u", 32), ("i", 64), ("u", 64), ("i", 128), ("u", 128))
}
ABSTRACTIONS |= {
    f"{word}{kind}": text.replace("TYPE", held)
    for word, text in COMPARING.items()
    for kind, held in KINDS.items()
}
# How many bits wide the floating-point numbers are whose bits are looked at.
REALS = {"float": 32, "double": 64}
# C has no name for its 128-bit numbers, and those of a program need not be aligned.
WIDE = {
    "uint128_t": "typedef unsigned __int128 uint128_t __attribute__((aligned(1)));",
    "int128_t": "typedef __int128 int128_t __attribute__((aligned(1)));",
}
# What glibc keeps for each thread, which no header shows: a function that guards its stack
# reads the guard from there.
THREAD = {
    "tcbhead_t": """\
typedef struct {
    void *tcb, *dtv;
    uint64_t self;
    int multiple_threads, gscope_flag;
    uint64_t sysinfo, stack_guard, pointer_guard;
} tcbhead_t;""",
}
# The operations on vectors, by what they make of a lane of each input: `x` and `y` as signed
# numbers of so many `bits`, `u` and `v` as unsigned ones, and how far to shift, `by`.
BY_LANE = {
    "NEON_smax": "x > y ? x : y",
    "NEON_smin": "x < y ? x : y",
    "NEON_umax": "u > v ? u : v",
    "NEON_umin": "u < v ? u : v",
    "NEON_sshl": "by < 0 ? x >> (by > -bits ? -by : bits - 1) : by < bits ? u << by : 0",
    "NEON_ushl": "by < 0 ? (by > -bits ? u >> -by : 0) : by < bits ? u << by : 0",
}
# Those that make one number of all the lanes of a vector: what they make of two.
ACROSS_LANES = {
    "NEON_smaxv": BY_LANE["NEON_smax"],
    "NEON_sminv": BY_LANE["NEON_smin"],
    "NEON_umaxv": BY_LANE["NEON_umax"],
    "NEON_uminv": BY_LANE["NEON_umin"],
    "NEON_addv": "u + v",
}
LANE = """\
/* The number in the lane of a vector that starts so many bits into it. */
static inline uint64_t lane(uint128_t all, int at, int bits)
{
    return (uint64_t)(all >> at) << (64 - bits) >> (64 - bits);
}

static inline int64_t signed_lane(uint128_t all, int at, int bits)
{
    return (int64_t)(lane(all, at, bits) << (64 - bits)) >> (64 - bits);
}
"""
BY_LANE_MACRO = """\
/* Defines the operation on two vectors that makes `made` of each two lanes of `size` bytes. */
#define BY_LANE(name, made) \\
static inline uint128_t name(uint128_t a, uint128_t b, int size) \\
{ \\
    uint128_t all = 0; \\
    int bits = 8 * size; \\
    for (int at = 0; at < 128; at += bits) { \\
        uint64_t u = lane(a, at, bits), v = lane(b, at, bits); \\
        int64_t x = signed_lane(a, at, bits), y = signed_lane(b, at, bits); \\
        int by = (int8_t)v; \\
        (void)u, (void)x, (void)y, (void)by; \\
        all |= (uint128_t)lane((uint64_t)(made), 0, bits) << at; \\
    } \\
    return all; \\
}"""
ACROSS_MACRO = """\
/* Defines the operation on one vector, `wide` bytes long, that makes `made` of two lanes of
   `size` bytes until one number is left. */
#define ACROSS_LANES(name, made) \\
static inline uint64_t name(uint128_t a, int size, int wide) \\
{ \\
    int bits = 8 * size; \\
    uint64_t u = lane(a, 0, bits); \\
    for (int at = bits; at < 8 * wide; at += bits) { \\
        uint64_t v = lane(a, at, bits); \\
        int64_t x = signed_lane(u, 0, bits), y = signed_lane(v, 0, bits); \\
        (void)x, (void)y; \\
        u = lane((uint64_t)(made), 0, bits); \\
    } \\
    return u; \\
}"""


def is_defined(name: str) -> bool:
    """Whether `helpers` has a definition of the function `name`."""
    word = name.rstrip("0123456789")
    looks = {f"as_{real}" for real in REALS} | {f"as_uint{bits}" for bits in REALS.values()}
    return (
        (word in OPERATIONS and word != name)
        or name in looks
        or name in BY_LANE
        or name in ACROSS_LANES
        or _abstraction(name) in ABSTRACTIONS
    )


def _abstraction(name: str) -> str:
    """The abstraction a call of `name` is of, if it is of one."""
    return name.lower() if name.isupper() else name


def helpers(called: Collection[str], mentioned: Collection[str]) -> Iterator[str]:
    """The definitions of what is `called`, and of the types that are `mentioned`, in the
    order C needs them."""
    vectors = [name for name in sorted(called) if name in BY_LANE or name in ACROSS_LANES]
    wide = {*mentioned, "uint128_t"} if vectors else mentioned
    yield "\n".join(line for name, line in (WIDE | THREAD).items() if name in wide)
    lines = []
    for name in sorted(called):
        word = name.rstrip("0123456789")
        if word in OPERATIONS and word != name:
            bits = int(name[len(word) :])
            line = OPERATIONS[word] if bits <= 64 else WIDE_COUNTS.get(word, OPERATIONS[word])
            line = line.replace("N", str(bits)).replace("M", str(bits - 1))
            lines.append(f"static inline {line}")
    for real, bits in REALS.items():
        whole = f"uint{bits}_t"
        if f"as_{real}" in called:
            lines.append(_reads_as(f"as_{real}", whole, real))
        if f"as_uint{bits}" in called:
            lines.append(_reads_as(f"as_uint{bits}", real, whole))
    yield "\n".join(lines)
    for name in sorted(called):
        if _abstraction(name) in ABSTRACTIONS:
            yield ABSTRACTIONS[_abstraction(name)].replace("NAME", name)
    if vectors:
        yield LANE
        yield from _vector_operations(vectors)


def _reads_as(name: str, given: str, wanted: str) -> str:
    return (
        f"static inline {wanted} {name}({given} from)"
        f" {{ union {{ {given} from; {wanted} to; }} both = {{ from }}; return both.to; }}"
    )


def _vector_operations(names: list[str]) -> Iterator[str]:
    by_lane = [f"BY_LANE({name}, {BY_LANE[name]})" for name in names if name in BY_LANE]
    if by_lane:
        yield "\n".join([BY_LANE_MACRO, *by_lane])
    across = [name for name in names if name in ACROSS_LANES]
    if across:
        lines = [ACROSS_MACRO]
        for name in across:
            plain = name.lower()
            lines.append(f"ACROSS_LANES({plain}, {ACROSS_LANES[name]})")
            # How long the vector is shows in the type of what is passed.
            lines.append(f"#define {name}(a, size) {plain}(a, size, sizeof(a))")
        yield "\n".join(lines)

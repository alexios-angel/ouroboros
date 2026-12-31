"""Whether instructions on vectors do in `tools/behave` what they do in a processor.

What one of those did from some states is recorded (`tools/behave/ask_processor.py`). Two things are
held against that: what the tool makes of an instruction, and what the C in `ouro.h` does for it.
Then the tool is given C for small functions that use such instructions, some right and some wrong.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

import pytest
from tests.support import analysed

pytest.importorskip("unicorn")
pytestmark = pytest.mark.skipif(
    shutil.which("clang") is None or shutil.which("gcc") is None, reason="needs clang and gcc"
)

from tools.behave import pair  # noqa: E402
from tools.behave.ask_processor import (  # noqa: E402
    FEW,
    HEADER,
    RECORDED,
    Compiled,
    Emulated,
    Processor,
    digest,
    snippets,
    states,
    understood,
)
from tools.behave.jobs import Job, judged  # noqa: E402
from tools.behave.vectors import AT_ONCE, BY_LANE, LEAVES  # noqa: E402

ASKED = snippets()


@pytest.fixture(scope="module")
def recorded() -> dict[str, str]:
    lines = RECORDED.read_text(encoding="utf-8").splitlines()
    return {text: made for made, _, text in (line.partition(" ") for line in lines)}


def test_every_instruction_is_recorded(recorded: dict[str, str]) -> None:
    assert recorded.keys() == ASKED.keys()
    assert {text.split()[0] for text in ASKED} == {*BY_LANE, *AT_ONCE, *LEAVES}
    texts = " ".join(ASKED.values()), HEADER.read_text(encoding="utf-8")
    written, known = (set(re.findall(r"\bv\w+_avx\w*(?=\()", text)) for text in texts)
    assert written == known


def test_the_tool_does_what_the_processor_did(recorded: dict[str, str], tmp_path: Path) -> None:
    program = understood(Processor(tmp_path, list(ASKED)).path, tmp_path)
    runs = {text: Emulated(program, number, states(text, FEW)) for number, text in enumerate(ASKED)}
    assert not {text: run.end for text, run in runs.items() if digest(run.made) != recorded[text]}


@pytest.mark.parametrize("compiler", ["clang", "gcc"])
def test_the_c_does_what_the_processor_did(
    recorded: dict[str, str], tmp_path: Path, compiler: str
) -> None:
    compiled = Compiled(tmp_path, list(ASKED.values()), compiler)
    given = {number: text for number, text in enumerate(ASKED) if ASKED[text]}
    made = {text: digest(compiled.made(at, states(text, FEW))) for at, text in given.items()}
    assert len(made) > 10
    assert not {text for text, one in made.items() if one != recorded[text]}


@pytest.mark.parametrize("language", ["c", "c++"])
@pytest.mark.parametrize("compiler", ["clang", "gcc"])
def test_every_compiler_takes_the_header(compiler: str, language: str) -> None:
    options = ["-x", language, "-fsyntax-only", "-Wall", "-Wextra", "-Werror", "-include", HEADER]
    subprocess.run([compiler, *options, "/dev/null"], check=True)


# What each function is there for is said by the cases below.
ORIGINAL = """
#include <immintrin.h>
#include "ouro.h"

uint64_t first(const char *a)
{
    const __m256i all = _mm256_set1_epi8('Z');
    for (uint64_t at = 0;; at += 32) {
        __m256i now = _mm256_loadu_si256((const __m256i *)(a + at));
        uint32_t found = _mm256_movemask_epi8(_mm256_cmpeq_epi8(now, all));
        if (found) return at + __builtin_ctz(found);
    }
}
void smaller(__m256i_u *to, const __m256i_u *a, const __m256i_u *b)
{
    _mm256_storeu_si256(to, _mm256_min_epu8(*a, *b));
}
void clears(uint8_t *to)
{
    __asm__("vpxor %%xmm1, %%xmm1, %%xmm1\\n\\tvmovdqu %%ymm1, (%0)\\n\\tvmovdqu %%ymm1, 32(%0)"
            : : "r"(to) : "xmm1", "memory");
}
/* The second instruction is an old one: it leaves alone what is above 128 bits. */
void halves(uint8_t *to, const uint8_t *from)
{
    __asm__("vmovdqu (%1), %%ymm1\\n\\tmovdqu 32(%1), %%xmm1\\n\\tvmovdqu %%ymm1, (%0)"
            : : "r"(to), "r"(from) : "xmm1", "memory");
}
void leaks(uint8_t *to)
{
    __asm__("vmovdqu %%ymm0, (%0)" : : "r"(to) : "memory");
}
uint64_t keeps_flags(uint64_t a, uint64_t b)
{
    uint8_t below;
    __asm__("cmp %2, %1\\n\\tvpaddb %%ymm1, %%ymm1, %%ymm1\\n\\tsetb %0"
            : "=q"(below) : "r"(a), "r"(b) : "xmm1", "cc");
    return below;
}
uint64_t aligned(const uint8_t *a)
{
    uint64_t low;
    __asm__("vmovdqa (%1), %%ymm1\\n\\tvmovq %%xmm1, %0" : "=r"(low) : "r"(a) : "xmm1");
    return low;
}
uint64_t far(const uint8_t *a, uint8_t at)
{
    uint64_t low;
    __asm__("vmovq 5(%1,%2,4), %%xmm1\\n\\tvmovq %%xmm1, %0"
            : "=r"(low) : "r"(a), "r"((uint64_t)at) : "xmm1");
    return low;
}
const uint64_t kept[] = {2, 3, 5, 7};
uint64_t beside(void)
{
    uint64_t low;
    __asm__("vmovq 8 + kept(%%rip), %%xmm1\\n\\tvmovq %%xmm1, %0" : "=r"(low) : : "xmm1");
    return low;
}
uint64_t looks_below(void)
{
    uint64_t low;
    __asm__("vmovdqu -96(%%rsp), %%ymm1\\n\\tvmovq %%xmm1, %0" : "=r"(low) : : "xmm1");
    return low;
}
void unknown(__m256i_u *to, const __m256i_u *a)
{
    _mm256_storeu_si256(to, _mm256_sad_epu8(*a, *a));
}
void passes(__m256i a, uint8_t *to) { *to = 1; }
/* It asks three times: for a flag that is cleared, as the header does, and as gcc does. */
__attribute__((target("rtm"))) uint64_t asks(uint64_t a)
{
    uint8_t carry;
    __asm__("cmp $-1, %1\\n\\txtest\\n\\tsetc %0" : "=q"(carry) : "r"(a) : "cc");
    return xtest() && !_xtest() ? a : carry;
}
void insists(void) { for (;;) xtest(); }
"""
# The right C, with what makes it wrong: some of it, and what stands there instead.
RIGHT = {
    "a loop": (
        "uint64_t first(const char *a)\n{\n"
        "    uint256_t all = ~(uint256_t)0 / 255 * 'Z';\n\n"
        "    for (uint64_t at = 0;; at += 32) {\n"
        "        uint256_t found = vpcmpeqb_avx2(*(const uint256_t *)(a + at), all);\n"
        "        for (int i = 0; i < 32; i++)\n"
        "            if (found >> 8 * i & 255) return at + i;\n    }\n}\n",
        ("'Z'", "'Y'"),
    ),
    "each byte by itself": (
        "void smaller(uint256_t *to, const uint256_t *a, const uint256_t *b)\n{\n"
        "    *to = vpminub_avx2(*a, *b);\n}\n",
        ("vpminub", "vpminud"),
    ),
    "the rest of a register that is cleared": (
        "void clears(uint256_t *to)\n{\n    to[0] = 0;\n    to[1] = 0;\n}\n",
        ("to[1] = 0", "to[1] = (uint256_t)1 << 128"),
    ),
    "the rest of a register that is not": (
        "void halves(uint256_t *to, const uint256_t *from)\n{\n"
        "    *to = from[0] >> 128 << 128 | (uint128_t)from[1];\n}\n",
        ("from[0] >> 128 << 128 | ", ""),
    ),
    "flags that an instruction leaves alone": (
        "uint64_t keeps_flags(uint64_t a, uint64_t b)\n{\n    return a < b;\n}\n",
        ("a < b", "a > b"),
    ),
    "an address that has to be aligned": (
        "uint64_t aligned(const uint64_t *a)\n{\n    return (uint64_t)a % 32 ? 0 : *a;\n}\n",
        ("% 32", "% 64"),
    ),
    "an address that is a sum": (
        "uint64_t far(const uint8_t *a, uint8_t at)\n{\n"
        "    return *(const uint64_t *)(a + 4 * at + 5);\n}\n",
        ("4 * at", "at"),
    ),
    "an address that is counted from the instruction": (
        "uint64_t beside(void)\n{\n    return 3;\n}\n",
        ("3", "2"),
    ),
    "a question to the processor": (
        "uint64_t asks(uint64_t a)\n{\n"
        "    xtest();\n    if (!xtest()) return 0;\n    return xtest() ? a : 0;\n}\n",
        ("!xtest()", "xtest()"),
    ),
}
# What nothing can be told of, and why.
NOT_TOLD = {
    "an instruction that nobody knows": (
        "void unknown(uint256_t *to, const uint256_t *a)\n{\n    *to = *a;\n}\n",
        "nobody says what `vpsadbw` does",
    ),
    "what was on the stack": (
        "uint64_t looks_below(void)\n{\n    return 5;\n}\n",
        "reads from the stack what nobody has written",
    ),
    "a vector that is passed": (
        "void passes(uint256_t a, uint8_t *to)\n{\n    *to = 1;\n}\n",
        "`unsigned _BitInt(256)` is passed",
    ),
    "a question without end": (
        "void insists(void)\n{\n    for (;;) xtest();\n}\n",
        "makes 1,000 calls",
    ),
}
# What is wrong in no way that is easily seen.
WRONG = {
    "what a register held above 128 bits": (
        "void leaks(uint256_t *to)\n{\n    uint128_t in_XMM0;\n    *to = in_XMM0;\n}\n"
    ),
    "a wide variable that nobody has set": (
        "void clears(uint256_t *to)\n{\n    uint512_t a;\n"
        "    to[0] = 0;\n    to[1] = a >> 256;\n}\n"
    ),
}


@pytest.fixture(scope="module")
def told(tmp_path_factory: pytest.TempPathFactory) -> Callable[..., pair.Verdict]:
    """What the tool says of one function, given as C that includes the header, or as C alone."""
    scratch = tmp_path_factory.mktemp("vectors")
    source, built = scratch / "small.c", scratch / "small"
    source.write_text(ORIGINAL, encoding="utf-8")
    options = ["-O1", "-w", "-mavx2", "-nostdlib", "-static", "-Wl,-e,first"]
    options += [f"-I{HEADER.parent}"]
    subprocess.run(["gcc", *options, "-o", built, source], check=True)
    with analysed(scratch, built):
        pass

    def tell(text: str, *, alone: bool = False) -> pair.Verdict:
        folder = Path(tempfile.mkdtemp(dir=scratch))
        name = text.partition("(")[0].split()[-1]
        if not alone:
            shutil.copy(HEADER, folder)
            text = f'#include "ouro.h"\n\n{text}'
        (folder / "one.c").write_text(text, encoding="utf-8")
        return judged(Job(built, folder, scratch / "small.ouro"), name)

    return tell


@pytest.mark.parametrize("case", RIGHT)
def test_right_c_is_the_same_and_wrong_c_is_not(
    told: Callable[[str], pair.Verdict], case: str
) -> None:
    right, (some, other) = RIGHT[case]
    found = told(right)
    assert (found.said, found.share) == (pair.SAME, 1), found
    assert right.count(some) == 1
    assert told(right.replace(some, other)).said == pair.DIFFERENT


def test_c_without_the_header_asks_the_same(told: Callable[..., pair.Verdict]) -> None:
    """It does not say how wide the answer is."""
    right, (some, other) = RIGHT["a question to the processor"]
    assert told(right, alone=True).said == pair.SAME
    assert told(right.replace(some, other), alone=True).said == pair.DIFFERENT


@pytest.mark.parametrize("case", WRONG)
def test_what_nobody_has_set_is_not_zero(told: Callable[[str], pair.Verdict], case: str) -> None:
    assert told(WRONG[case]).said == pair.DIFFERENT


@pytest.mark.parametrize("case", NOT_TOLD)
def test_what_cannot_be_told_has_a_reason(told: Callable[[str], pair.Verdict], case: str) -> None:
    text, why = NOT_TOLD[case]
    found = told(text)
    assert found.said == pair.NOT_TOLD, found
    assert why in found.why

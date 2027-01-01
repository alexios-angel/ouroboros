"""Asks the processor of this computer what instructions do, and holds two things against that:
what `vectors.py` and the emulator make of them, and what the C in `ouro.h` does for them.

    uv run --with unicorn --with capstone -m tools.behave.ask_processor

Each instruction in the list below runs by itself, from states that are made up: what is in the
registers and in memory. Most numbers are at the edges of what fits, or are there more than once,
so that some are equal. No code of any program runs here.

The processor has to know AVX-512. With `--save`, a digest of what it did is written down for the
tests, which run on others as well.
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import mmap
import random
import re
import subprocess
import sys
import tempfile
from collections.abc import Iterator, Sequence
from contextlib import closing
from itertools import accumulate, chain, product
from pathlib import Path

from ouroboros.analysis.session import Analysis
from ouroboros.loaders.common import load_binary

from .jobs import follow_code
from .program import Program
from .run import RSP, Code, Run, Setting, named
from .start import Start
from .vectors import STATUS, Place, whole

HERE = Path(__file__).resolve().parents[2]
HEADER = HERE / "crates/ouro-engine/src/project/ouro.h"
RECORDED = HERE / "tests/recorded/vectors.txt"
# How many states the digests are of.
FEW = 20

State = dict[str, int]
# What a state consists of, and how many bytes each has. They lie in memory in this order.
SIZES = {
    **{f"zmm{number}": 64 for number in range(4)},
    "memory": 64,
    **dict.fromkeys(("rax", "rcx", "rdx", "eflags"), 8),
    "zmm17": 64,
    **dict.fromkeys(("k1", "k2", "k3"), 8),
}
PLACES = dict(zip(SIZES, accumulate(SIZES.values(), initial=0), strict=False))
# How far behind the state at the start the one at the end is.
BEHIND = 1024
# Where the emulator has the memory that is part of a state, and how far behind that `rsi` leads.
# What is taken from it is a part of the instruction that has to be read as well.
MEMORY, AWAY = 0x6200_0000_0000, 64
BITS = {"x": 128, "y": 256, "z": 512, "k": 64, "e": 32}
# How wide the C takes what is in a state, by the letter that its name starts with.
WIDE = {"z": "xyz", "m": "xyz", "k": "k", "r": "e"}

# What is asked: some instructions, for how wide vectors (128, 256 and 512 bits are x, y and z),
# their operands in one way after the other, and what the C has for the first of these. `V` stands
# for a vector of that size, and `M` for as much of memory.
OLD = (
    ("vpaddb vpand vpandn vpcmpeqb vpcmpeqd vpcmpgtb vpminub vpminud vpor vpshufb vpxor", "xy",
     "V0, V1, V2; V1, V1, M", "V0 = NAME(V1, V2)"),
    ("vmovaps vmovdqa vmovdqu vmovups", "xy", "V0, V1; V0, M; M, V1", ""),
    ("vmovntdq", "xy", "M, V1", "M = vmovntdq_avx(V1)"),
    ("vbroadcastss vpbroadcastb vpbroadcastd", "xy", "V0, xmm1; V0, M", ""),
    ("vpmovmskb", "xy", "eax, V1", ""),
    ("vmovd", "x", "xmm0, eax; eax, xmm1; xmm0, M; M, xmm1", ""),
    ("vmovq", "x", "xmm0, rax; rax, xmm1; xmm0, M; M, xmm1; xmm0, xmm1", ""),
    ("vzeroall vzeroupper", "x", "", ""),
    ("kmovd", "x", "k1, eax; eax, k1; k1, k2; k1, M; M, k1", ""),
    ("kmovq", "x", "k1, rax; rax, k1; k1, k2; k1, M; M, k1", ""),
    ("kord kxnorq", "x", "k1, k2, k3; k1, k1, k2", ""),
    ("kortestd kortestq", "x", "k1, k2; k1, k1", ""),
    ("bzhi", "x", "eax, ecx, edx; ecx, M, eax; rcx, rcx, rdx; rdx, M, rax", ""),
    *((name, "x", "eax, xmm1", f"eax = {name}(eax, xmm1)") for name in ("movmskpd", "movmskps")),
)  # fmt: skip
# Those with an EVEX prefix, which can name more vectors and take a mask. First all ways to make
# a vector of two and to make a mask of two, `#` being a number that some take as well.
TO_VECTOR = (
    "V17, V1, V2#; V0, V17, M#; V0{k1}, V1, V2#; V17{k1}, V1, M#; V17{k2}{z}, V1, V2#;"
    " V0{k2}{z}, V17, M#"
)
TO_MASK = "k1, V1, V2#; k1, V17, M#; k2{k2}, V1, V2#; k1{k2}, V17, M#"
NEW = (
    ("vpaddb vpminub vpminud vpsubb", "xyz", TO_VECTOR.replace("#", ""), "V17 = NAME(V1, V2)"),
    ("vpcmpeqb vpcmpeqd vpcmpgtb vptestmb vptestnmb vptestnmd", "xyz", TO_MASK.replace("#", ""),
     "k1 = NAME(V1, V2) & ALL"),
    *(("vpcmpub", "xyz", TO_MASK.replace("#", f", {how}"), f"k1 = NAME(V1, V2, {how}) & ALL")
      for how in (0, 1, 2, 4, 5, 6)),
    *(("vpcmpb vpcmpd", "xyz", TO_MASK.replace("#", f", {how}"), "") for how in (0, 4)),
    ("vpternlogd", "xyz", TO_VECTOR.replace("#", ", 222"), "V17 = NAME(V17, V1, V2, 222)"),
    *(("vpternlogd", "y", f"V17, V1, V2, {1 << at}", f"V17 = NAME(V17, V1, V2, {1 << at})")
      for at in range(8)),
    ("vmovaps vmovdqa64 vmovdqu64 vmovups", "xyz", "M, V17; V17, V1; V0, M", "M = NAME(V17)"),
    ("vmovdqu8", "xyz", "M, V17; V17, V1; V0, M; M{k2}, V1; V17{k1}, V1; V0{k2}, M; V0{k1}{z}, V1;"
     " V17{k1}{z}, M", "M = NAME(V17)"),
    ("vmovntdq", "xyz", "M, V17", "M = NAME(V17)"),
    ("vbroadcastss", "xyz", "V17, xmm1; V17, M", "V17 = NAME(xmm1)"),
    ("vpbroadcastb vpbroadcastd", "xyz", "V17, eax; V17, xmm1; V17, M", ""),
    ("vpshufb vpxorq", "xyz", "V17, V1, V2; V0, V17, M", ""),
    ("vmovd", "x", "xmm17, eax; ecx, xmm17; xmm17, M; M, xmm17", ""),
    ("vmovq", "x", "xmm17, rax; rcx, xmm17; xmm17, M; M, xmm17; xmm17, xmm1", ""),
)  # fmt: skip
# How the names of functions in the C end for these.
ENDS = {"x": ("avx", "avx512vl"), "y": ("avx2", "avx512vl"), "z": ("", "avx512f")}


def snippets() -> dict[str, str]:
    """The instructions, each with what the C has for it, if that is a function of `ouro.h`."""
    found = {}
    for is_new, (names, kinds, ways, c) in [*((0, row) for row in OLD), *((1, row) for row in NEW)]:
        for name, kind in product(names.split(), kinds):
            found |= _ways(name, kind, ways, c.replace("NAME", f"{name}_{ENDS[kind][is_new]}"))
    known = set(re.findall(r"\w+", HEADER.read_text(encoding="utf-8")))
    called = {text: c.partition(" = ")[2].partition("(")[0] for text, c in found.items()}
    return {text: c if called[text] in known else "" for text, c in found.items()}


def _ways(name: str, kind: str, ways: str, c: str) -> Iterator[tuple[str, str]]:
    """An instruction with its operands in each way, the first with what the C has for it."""
    lanes = BITS[kind] // (8 if name.endswith("b") else 32)
    c = c.replace("ALL", hex((1 << lanes) - 1)).replace("M", f"m{BITS[kind]}")
    for way in ways.split("; "):
        text = f"{name} {way}".strip().replace("M", f"[rsi - {AWAY}]")
        yield text.replace("V", f"{kind}mm"), c.replace("V", f"{kind}mm")
        c = ""


def states(text: str, rounds: int) -> list[State]:
    """States to start an instruction from, the same ones each time."""
    return [_state(random.Random(f"{text} {number}")) for number in range(rounds)]


def _state(dice: random.Random) -> State:
    size = dice.choice((1, 2, 4, 8, 16))
    bits = 8 * size
    known = [0, 1, (1 << bits) - 1, 1 << bits - 1, (1 << bits - 1) - 1]
    known += [dice.getrandbits(bits), dice.getrandbits(bits)]

    def number(length: int) -> int:
        some = (dice.choice([*known, dice.getrandbits(bits)]) for _ in range(0, length, size))
        return int.from_bytes(b"".join(one.to_bytes(size, "little") for one in some)[:length])

    state = {name: number(length) for name, length in SIZES.items()}
    return {**state, "eflags": state["eflags"] & STATUS}


def packed(state: State) -> bytes:
    return b"".join(number.to_bytes(SIZES[name], "little") for name, number in state.items())


def unpacked(data: bytes) -> State:
    held = {name: data[at : at + SIZES[name]] for name, at in PLACES.items()}
    state = {name: int.from_bytes(one, "little") for name, one in held.items()}
    return {**state, "eflags": state["eflags"] & STATUS}


def digest(made: Sequence[State]) -> str:
    return hashlib.sha256(b"".join(map(packed, made))).hexdigest()[:16]


class Processor:
    """The instructions as functions, and a way to go through each from a state."""

    def __init__(self, scratch: Path, texts: Sequence[str]) -> None:
        self.path = scratch / "asked.so"
        source = self.path.with_suffix(".s")
        source.write_text("\n".join(self._assembly(texts)) + "\n", encoding="utf-8")
        subprocess.run(["gcc", "-shared", "-nostdlib", "-o", self.path, source], check=True)

    def _assembly(self, texts: Sequence[str]) -> Iterator[str]:
        yield ".intel_syntax noprefix"
        functions = {f"snippet_{number}": [text] for number, text in enumerate(texts)}
        for name, code in {**functions, "ask": self._ask()}.items():
            yield from (f".globl {name}", f".type {name}, @function", f"{name}:", *code, "ret")
            yield f".size {name}, . - {name}"
        yield '.section .note.GNU-stack, "", @progbits'

    def _ask(self) -> Iterator[str]:
        """Goes through a code from the state in a page, and puts what comes of it behind that.
        What is in memory stays where it is."""
        yield from ("push rbx", "push rbp", "mov rbx, rdi", "mov rbp, rsi")
        moves = {"z": "vmovdqu64", "r": "mov", "k": "kmovq"}
        held = {name: at for name, at in PLACES.items() if name not in ("memory", "eflags")}
        yield from (f"{moves[name[0]]} {name}, [rbx + {at}]" for name, at in held.items())
        yield from (f"push [rbx + {PLACES['eflags']}]", "popfq")
        yield from (f"lea rsi, [rbx + {PLACES['memory'] + AWAY}]", "call rbp")
        yield from ("pushfq", f"pop [rbx + {BEHIND + PLACES['eflags']}]")
        yield from (f"{moves[name[0]]} [rbx + {BEHIND + at}], {name}" for name, at in held.items())
        yield from ("vzeroupper", "pop rbp", "pop rbx")

    def made(self, number: int, given: Sequence[State]) -> list[State]:
        """What the processor makes of states."""
        library = ctypes.CDLL(str(self.path))
        code = ctypes.cast(getattr(library, f"snippet_{number}"), ctypes.c_void_p)
        found = []
        with mmap.mmap(-1, mmap.PAGESIZE) as page:
            start = (ctypes.c_char * mmap.PAGESIZE).from_buffer(page)
            for state in given:
                start[: sum(SIZES.values())] = packed(state)
                library.ask(ctypes.c_void_p(ctypes.addressof(start)), code)
                memory = unpacked(start.raw)["memory"]
                found.append({**unpacked(start.raw[BEHIND:]), "memory": memory})
            del start
        return found


class Emulated(Run):
    """An instruction that runs in the emulator, from one state after the other."""

    def __init__(self, program: Program, number: int, given: Sequence[State]) -> None:
        self.given, self.made = given, list[State]()
        code = Code.of(program, program.places[f"snippet_{number}"])
        super().__init__(Setting(program, ()), code, Start.of(0, ()))

    def _go(self) -> None:
        places = {name: Place(8 * size, name) for name, size in SIZES.items()}
        places["memory"] = Place(512, number=MEMORY)
        for state in self.given:
            for name, number in state.items():
                self._hold(places[name], number)
            self.uc.reg_write(named("rsi"), MEMORY + AWAY)
            self.uc.reg_write(RSP, self.start.top)
            self.end = ""
            super()._go()
            made = {name: self._held(place) for name, place in places.items()}
            self.made.append({**made, "eflags": made["eflags"] & STATUS})


class Compiled:
    """What the C has for the instructions."""

    def __init__(self, scratch: Path, written: Sequence[str], compiler: str) -> None:
        # A gcc before 14 does not make a wide vector of a narrow one.
        self.written = [
            "" if compiler == "gcc" and re.search(r"512vl\(xmm", text) else text for text in written
        ]
        self.path = scratch / f"{compiler}.so"
        source = scratch / "asked.c"
        source.write_text("\n".join(self._source()) + "\n", encoding="utf-8")
        options = ("-O1", "-shared", "-fPIC", "-fno-strict-aliasing", f"-I{HEADER.parent}")
        subprocess.run([compiler, *options, "-o", self.path, source], check=True)

    def _source(self) -> Iterator[str]:
        yield '#include "ouro.h"'
        for name, at in PLACES.items():
            for kind in WIDE.get(name[0], ""):
                bits = BITS[kind]
                part = f"m{bits}" if name == "memory" else f"{kind}{name[1:]}"
                yield f"#define {part} (*(uint{bits}_t *)(state + {at}))"
        for number, text in enumerate(self.written):
            yield f"void c_{number}(uint8_t *state) {{ {text}; }}"

    def made(self, number: int, given: Sequence[State]) -> list[State]:
        """What the C makes of states. It says nothing of the rest of a register, and the
        instruction clears that."""
        run = getattr(ctypes.CDLL(str(self.path)), f"c_{number}")
        to = self.written[number].partition(" = ")[0]
        found = []
        for state in given:
            page = ctypes.create_string_buffer(packed(state))
            run(page)
            made = unpacked(page.raw)
            if not to.startswith("m"):
                made[whole(to)] &= (1 << BITS[to[0]]) - 1
            found.append(made)
        return found


def differs(real: Sequence[State], made: Sequence[State]) -> str:
    """Where what was made is not what the processor made, nothing if it is."""
    wrong = [(one, other) for one, other in zip(real, made, strict=True) if one != other]
    if not wrong:
        return ""
    one, other = wrong[0]
    name = next(name for name in one if one[name] != other[name])
    return f"{len(wrong)} of {len(real)}: {name} is {one[name]:#x}, and here {other[name]:#x}"


def understood(code: Path, scratch: Path) -> Program:
    """What `tools/behave` knows of a code."""
    project = scratch / "asked.ouro"
    with load_binary(code, project) as db, closing(Analysis(db)) as analysis:
        follow_code(analysis)
    return Program(project)


def answers(scratch: Path, asked: dict[str, str], rounds: int) -> Iterator[tuple[str, list[str]]]:
    """For each instruction the digest of what the processor did, and who does something else."""
    processor = Processor(scratch, [*asked])
    compiled = [Compiled(scratch, [*asked.values()], one) for one in ("clang", "gcc")]
    program = understood(processor.path, scratch)
    for number, text in enumerate(asked):
        given = states(text, max(rounds, FEW))
        real = processor.made(number, given)
        made = {"the emulator": Emulated(program, number, given).made}
        in_c = [one for one in compiled if one.written[number]]
        made |= {f"the C by {one.path.stem}": one.made(number, given) for one in in_c}
        wrong = {who: differs(real, its) for who, its in made.items()}
        yield digest(real[:FEW]), [f"{text}: {who}: {why}" for who, why in wrong.items() if why]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n\n")[0])
    parser.add_argument("--rounds", type=int, default=1000, help="states for each instruction")
    parser.add_argument("--save", action="store_true", help=f"write {RECORDED.name} for the tests")
    options = parser.parse_args()
    if "avx512bw" not in Path("/proc/cpuinfo").read_text(encoding="utf-8"):
        parser.error("this processor does not know AVX-512")
    asked = snippets()
    with tempfile.TemporaryDirectory() as scratch:
        digests, wrong = zip(*answers(Path(scratch), asked, options.rounds), strict=True)
    if options.save:
        lines = (f"{one} {text}\n" for one, text in zip(digests, asked, strict=True))
        RECORDED.write_text("".join(lines), encoding="utf-8")
    print(*chain(*wrong), sep="\n")
    in_c = sum(map(bool, asked.values()))
    print(f"{len(asked)} instructions, {in_c} of them in C too, {options.rounds:,} states each")
    print(f"{sum(map(bool, wrong))} of them wrong")
    return any(wrong)


if __name__ == "__main__":
    sys.exit(main())

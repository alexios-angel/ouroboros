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
import subprocess
import sys
import tempfile
from collections.abc import Iterator, Sequence
from contextlib import closing
from itertools import accumulate, chain
from pathlib import Path

from ouroboros.analysis.session import Analysis
from ouroboros.loaders.common import load_binary

from .jobs import follow_code
from .program import Program
from .run import RSP, Code, Run, Setting, named
from .start import Start
from .vectors import Place, whole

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
}
PLACES = dict(zip(SIZES, accumulate(SIZES.values(), initial=0), strict=False))
# How far behind the state at the start the one at the end is.
BEHIND = 1024
# The flags that say something of a number.
FLAGS = 0x8D5
# Where the emulator has the memory that is part of a state.
MEMORY = 0x6200_0000_0000
BITS = {"x": 128, "y": 256, "z": 512, "e": 32, "r": 64}

# Those that make a vector of two.
OF_TWO = ("vpaddb", "vpand", "vpandn", "vpcmpeqb", "vpcmpeqd", "vpcmpgtb", "vpminub", "vpminud",
          "vpor", "vpxor")  # fmt: skip
OTHERS = """
vmovd xmm0, eax; vmovd eax, xmm1; vmovd xmm0, [rsi]; vmovd [rsi], xmm1
vmovq xmm0, rax; vmovq rax, xmm1; vmovq xmm0, [rsi]; vmovq [rsi], xmm1; vmovq xmm0, xmm1
vzeroall; vzeroupper
"""


def snippets() -> dict[str, str]:
    """The instructions, each with what the C has for it, if that is a function of `ouro.h`."""
    found = {}
    for kind, version, bits in (("x", "avx", 128), ("y", "avx2", 256)):
        to, one, other = (f"{kind}mm{number}" for number in range(3))
        for name in OF_TWO:
            found[f"{name} {to}, {one}, {other}"] = f"{to} = {name}_{version}({one}, {other})"
            found[f"{name} {one}, {one}, [rsi]"] = ""
        for name in ("vmovdqa", "vmovdqu"):
            found |= dict.fromkeys(
                (f"{name} {to}, {one}", f"{name} {to}, [rsi]", f"{name} [rsi], {one}"), ""
            )
        for name in ("vpbroadcastb", "vpbroadcastd"):
            found |= dict.fromkeys((f"{name} {to}, xmm1", f"{name} {to}, [rsi]"), "")
        found[f"vpmovmskb eax, {one}"] = ""
        found[f"vmovntdq [rsi], {one}"] = f"m{bits} = vmovntdq_avx({one})"
    found |= dict.fromkeys(OTHERS.strip().replace("\n", "; ").split("; "), "")
    known = HEADER.read_text(encoding="utf-8")
    called = {text: c.partition(" = ")[2].partition("(")[0] for text, c in found.items()}
    return {text: c if f" {called[text]}(" in known else "" for text, c in found.items()}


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
    return {**state, "eflags": state["eflags"] & FLAGS}


def packed(state: State) -> bytes:
    return b"".join(number.to_bytes(SIZES[name], "little") for name, number in state.items())


def unpacked(data: bytes) -> State:
    held = {name: data[at : at + SIZES[name]] for name, at in PLACES.items()}
    state = {name: int.from_bytes(one, "little") for name, one in held.items()}
    return {**state, "eflags": state["eflags"] & FLAGS}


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
        moves = {"z": "vmovdqu64", "r": "mov"}
        held = {name: at for name, at in PLACES.items() if name not in ("memory", "eflags")}
        yield from (f"{moves[name[0]]} {name}, [rbx + {at}]" for name, at in held.items())
        yield from (f"push [rbx + {PLACES['eflags']}]", "popfq")
        yield from (f"lea rsi, [rbx + {PLACES['memory']}]", "call rbp")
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
            self.uc.reg_write(named("rsi"), MEMORY)
            self.uc.reg_write(RSP, self.start.top)
            self.end = ""
            super()._go()
            made = {name: self._held(place) for name, place in places.items()}
            self.made.append({**made, "eflags": made["eflags"] & FLAGS})


class Compiled:
    """What the C has for the instructions."""

    def __init__(self, scratch: Path, written: Sequence[str], compiler: str) -> None:
        self.written, self.path = written, scratch / f"{compiler}.so"
        source = scratch / "asked.c"
        source.write_text("\n".join(self._source()) + "\n", encoding="utf-8")
        options = ("-O1", "-shared", "-fPIC", "-fno-strict-aliasing", f"-I{HEADER.parent}")
        subprocess.run([compiler, *options, "-o", self.path, source], check=True)

    def _source(self) -> Iterator[str]:
        yield '#include "ouro.h"'
        for name, at in PLACES.items():
            for kind in "xyz" if SIZES[name] == 64 else "":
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
        if asked[text]:
            made |= {f"the C by {one.path.stem}": one.made(number, given) for one in compiled}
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

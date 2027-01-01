"""Loads compiled Python modules (`.pyc`).

A `.pyc` is a short header and one marshalled code object, which holds the
code objects of the functions and classes inside it. The file is read by a
reader of the marshal format written here, not by `marshal.loads`: that
function is documented as unsafe on data that was not made by Python itself.
Nothing in the file is ever run.

Instructions are decoded by the standard library's `dis`, which knows the
bytecode of the Python it ships with and no other, so a `.pyc` must come from
the same Python version `ouro` is running under.
"""

from __future__ import annotations

import dis
import importlib.util
import inspect
import struct
import sys
import types
from collections.abc import Iterator
from dataclasses import dataclass, replace
from typing import Any, cast

from ouroboros.core.io import BinaryBuffer
from ouroboros.core.registry import register_loader
from ouroboros.db.program import ProgramDB
from ouroboros.loaders.bytecode import READERS, Instruction, Unit, load_units
from ouroboros.loaders.common import LoaderError, made_by

HEADER = 16
THIS_PYTHON = f"CPython {sys.version_info.major}.{sys.version_info.minor}"
REF_FLAG = 0x80
# How deep constants may nest, and how large a file is read. The texts of the instructions of
# one function are no longer than that either.
DEPTH = 100
LARGEST = 64 << 20
# How many times the file all that it refers to again may be, written out in each place. In
# what Python writes that is about once.
AGAIN = 16
# The kind of a code object's variables that are its own (CPython's `CO_FAST_LOCAL`).
LOCAL = 0x20
NULL = object()

# Python's own way of sharing: one interpreter lock for its threads, separate
# processes with separate objects, and functions that give control back by
# themselves. What each tells a reader, in a few plain words.
MODULES = {
    "threading": "uses threads (they share every object; one runs Python code at a time)",
    "_thread": "uses threads (they share every object; one runs Python code at a time)",
    "concurrent.futures": "hands work to a pool of threads or processes",
    "multiprocessing": "starts processes (each has its own objects)",
    "subprocess": "starts other programs",
    "asyncio": "runs coroutines on an event loop (one thread, turns taken at each await)",
    "signal": "sets signal handlers",
}
KINDS = {
    0x20: "generator: stops at each yield and goes on when asked",
    0x80: "coroutine: gives control back at each await",
    0x200: "asynchronous generator: stops at each yield and each await",
}
JUMPS = set(getattr(dis, "hasjump", ())) | set(dis.hasjrel) | set(dis.hasjabs)
ALWAYS = {
    "JUMP_FORWARD", "JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT", "JUMP_ABSOLUTE", "JUMP",
    "JUMP_NO_INTERRUPT",
}  # fmt: skip
LEAVES = {"RETURN_VALUE", "RETURN_CONST", "RAISE_VARARGS", "RERAISE", "INTERPRETER_EXIT"}


@dataclass(frozen=True, slots=True, repr=False)
class Code:
    """A code object as the file holds it, under the names that Python's own has: `dis` reads
    it by those. No object of Python's own is made of it, because the C of Python trusts what
    is in one: that its last instruction is whole, and that its tables end where they say."""

    co_argcount: int
    co_posonlyargcount: int
    co_kwonlyargcount: int
    co_stacksize: int
    co_flags: int
    co_code: bytes
    co_consts: tuple[Any, ...]
    co_names: tuple[str, ...]
    localsplus: tuple[str, ...]
    kinds: bytes
    co_filename: str
    co_name: str
    co_qualname: str
    co_firstlineno: int
    linetable: bytes
    exceptiontable: bytes

    def __repr__(self) -> str:
        return f"<code {self.co_qualname}>"

    @property
    def co_varnames(self) -> tuple[str, ...]:
        kinds = zip(self.localsplus, self.kinds, strict=True)
        return tuple(name for name, kind in kinds if kind & LOCAL)

    def is_sound(self) -> bool:
        """Whether its instructions are whole, which have two bytes each, every variable has its
        kind, the parameters are among them, and all names are text."""
        stars = (self.co_flags & star for star in (inspect.CO_VARARGS, inspect.CO_VARKEYWORDS))
        given = self.co_argcount + self.co_kwonlyargcount + sum(map(bool, stars))
        return (
            len(self.co_code) % 2 == 0
            and len(self.localsplus) == len(self.kinds)
            and 0 <= self.co_posonlyargcount <= self.co_argcount
            and self.co_kwonlyargcount >= 0
            and given <= len(self.co_varnames)
            and all(isinstance(name, str) for name in (*self.co_names, *self.localsplus))
        )

    def spelled(self) -> Code:
        """The same with every name as Python could have it."""
        names, slots = (tuple(map(named, names)) for names in (self.co_names, self.localsplus))
        own, whole = named(self.co_name), named(self.co_qualname)
        return replace(self, co_names=names, localsplus=slots, co_name=own, co_qualname=whole)

    def _varname_from_oparg(self, index: int) -> str:
        return self.localsplus[index]

    def co_lines(self) -> Iterator[Any]:
        """Nobody asks for the lines, nor for the columns in them."""
        return iter(())

    co_positions = co_lines


# Python's own, which a compiler made here, and one out of a file.
CODES = (types.CodeType, Code)


class Marshal:
    """Reads marshalled values. Every length is checked against what is left."""

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.at = 0
        # Each value that can be referred to, and how many bytes it takes written out.
        self.refs: list[tuple[Any, int]] = []
        # How many bytes all references take so far, written out.
        self.referred = 0

    def take(self, size: int) -> bytes:
        if size < 0 or self.at + size > len(self.data):
            raise LoaderError("the marshalled data ends early")
        self.at += size
        return self.data[self.at - size : self.at]

    def i32(self) -> int:
        return int(struct.unpack("<i", self.take(4))[0])

    def many(self, count: int, depth: int) -> list[Any]:
        if count < 0 or count > len(self.data) - self.at:
            raise LoaderError("a marshalled container is longer than the file")
        return [self.value(depth) for _ in range(count)]

    def text(self, size: int, encoding: str) -> str:
        return self.take(size).decode(
            encoding, "surrogatepass" if encoding == "utf-8" else "strict"
        )

    def value(self, depth: int = 0) -> Any:
        if depth > DEPTH:
            raise LoaderError("the marshalled data nests too deeply")
        byte = self.take(1)[0]
        kind = chr(byte & ~REF_FLAG)
        slot, start = None, self.at + self.referred
        if byte & REF_FLAG:
            # A value that others refer back to gets its number before its parts are read.
            slot = len(self.refs)
            self.refs.append((None, 0))
        made = self.one(kind, depth + 1)
        if slot is not None:
            self.refs[slot] = made, self.at + self.referred - start
        return made

    def one(self, kind: str, depth: int) -> Any:
        simple = {"0": NULL, "N": None, "F": False, "T": True, "S": StopIteration, ".": Ellipsis}
        if kind in simple:
            return simple[kind]
        if kind in "iIlgfy":
            return self.number(kind)
        if kind in "stuaAzZ":
            return self.letters(kind)
        if kind == "r":
            return self.reference()
        if kind == "c":
            return self.code(depth)
        return self.container(kind, depth)

    def number(self, kind: str) -> complex:
        if kind == "i":
            return self.i32()
        if kind == "I":
            return int(struct.unpack("<q", self.take(8))[0])
        if kind == "l":
            return self.long()
        if kind == "g":
            return float(struct.unpack("<d", self.take(8))[0])
        if kind == "f":
            return float(self.take(self.take(1)[0]).decode("ascii"))
        return complex(*struct.unpack("<dd", self.take(16)))

    def long(self) -> int:
        count = self.i32()
        digits = struct.unpack(f"<{abs(count)}H", self.take(2 * abs(count)))
        if max(digits, default=0) >> 15:
            raise LoaderError("a marshalled number is not one that Python writes")
        # Each has 15 bits: five digits to the base 8, which Python reads in one go.
        number = int("".join(f"{digit:05o}" for digit in reversed(digits)) or "0", 8)
        return -number if count < 0 else number

    def letters(self, kind: str) -> str | bytes:
        size = self.take(1)[0] if kind in "zZ" else self.i32()
        if kind == "s":
            return self.take(size)
        return self.text(size, "utf-8" if kind in "tu" else "ascii")

    def container(self, kind: str, depth: int) -> Any:
        if kind == ")":
            return tuple(self.many(self.take(1)[0], depth))
        if kind == "{":
            pairs = {}
            while (key := self.value(depth)) is not NULL:
                pairs[key] = self.value(depth)
            return pairs
        if kind == ":":
            return slice(*self.many(3, depth))
        makers = {"(": tuple, "[": list, "<": frozenset, ">": frozenset}
        if kind not in makers:
            raise LoaderError(f"unknown marshal type {kind!r}")
        return makers[kind](self.many(self.i32(), depth))

    def reference(self) -> Any:
        index = self.i32()
        if not 0 <= index < len(self.refs):
            raise LoaderError("a marshalled reference points nowhere")
        made, size = self.refs[index]
        self.referred += size
        if self.referred > AGAIN * len(self.data):
            raise LoaderError("the marshalled data refers to too much")
        return made

    def code(self, depth: int) -> Code:
        numbers = [self.i32() for _ in range(5)]
        parts = self.many(8, depth)
        fields: list[Any] = [*numbers, *parts, self.i32(), *self.many(2, depth)]
        shapes = (bytes, tuple, tuple, tuple, bytes, str, str, str, int, bytes, bytes)
        fit = all(isinstance(part, shape) for part, shape in zip(fields[5:], shapes, strict=True))
        if not fit or not (code := Code(*fields)).is_sound():
            raise LoaderError("a code object's fields are not what a code object holds")
        return code.spelled()


def module_code(buf: BinaryBuffer) -> Code:
    """The module's code object, from a `.pyc` made by this Python."""
    if len(buf) > LARGEST:
        raise LoaderError("the file is too large to be one compiled module")
    data = buf.read(0, len(buf))
    if data[:4] != importlib.util.MAGIC_NUMBER:
        number = int.from_bytes(data[:2], "little")
        raise LoaderError(
            f"this .pyc was compiled by another Python (magic number {number}); "
            "its instructions can only be read by running ouro under that Python"
        )
    code = Marshal(data[HEADER:]).value()
    if not isinstance(code, Code):
        raise LoaderError("the file does not hold a code object")
    return code


def named(name: str) -> str:
    """A name as Python can write it. A file can have any text for one, a piece of a program
    too: each sign that no name has is written as its number. `<lambda>` is one it makes."""
    if name.isidentifier():
        return name
    fits = {sign for sign in name if f"_{sign}".isidentifier() or sign in "<.>"}
    return "".join(sign if sign in fits else f"u{ord(sign):04x}" for sign in name)


def listed(code: types.CodeType) -> Iterator[dis.Instruction]:
    """What `dis` says of the code. Each instruction has a text of its own, also where many
    load the same long constant."""
    letters = 0
    for one in dis.get_instructions(code):
        letters += len(one.argrepr)
        if letters > LARGEST:
            raise LoaderError(f"{code.co_qualname}: its instructions are too long to write out")
        yield one


def decoded(code: types.CodeType) -> Iterator[Instruction]:
    found = list(listed(code))
    for index, one in enumerate(found):
        stop = found[index + 1].offset if index + 1 < len(found) else len(code.co_code)
        target = one.argval if one.opcode in JUMPS else None
        targets = (int(target),) if isinstance(target, int) else ()
        flow, falls = "", True
        if one.opname in ALWAYS:
            flow, falls = "j", False
        elif one.opname in LEAVES:
            flow, falls = "r", False
        elif targets:
            flow = "b"
        elif one.opname.startswith("CALL"):
            flow = "c"
        string = one.argval if one.opname == "LOAD_CONST" and isinstance(one.argval, str) else None
        # A code object's own text holds where it sat in memory, and a jump's a
        # label; both are written as what they point at instead.
        made = one.argval.co_qualname if isinstance(one.argval, CODES) else None
        if made is not None:
            argument = f"<code {made}>"
        elif targets:
            argument = str(targets[0])
        else:
            argument = one.argrepr or ("" if one.arg is None else str(one.arg))
        text = f"{one.opname} {argument}".strip()
        told = MODULES.get(str(one.argval)) if one.opname == "IMPORT_NAME" else None
        yield Instruction(
            one.offset, stop - one.offset, text, flow, falls, targets, made, string, told
        )


def is_compiled(buf: BinaryBuffer) -> bool:
    """Whether the file is a compiled module and not Python source."""
    return len(buf) > HEADER and buf.read(2, 2) == b"\r\n"


def module(buf: BinaryBuffer) -> types.CodeType:
    """The module's code object: read from a `.pyc`, or compiled from source.

    Compiling turns text into a code object and runs none of it.
    """
    if is_compiled(buf):
        # It has all that is asked of it here and in `dis`.
        return cast(types.CodeType, module_code(buf))
    if len(buf) > LARGEST:
        raise LoaderError("the file is too large to be one module")
    return compile(buf.read(0, len(buf)), buf.path.name, "exec", dont_inherit=True, optimize=0)


def heading(code: types.CodeType) -> str:
    """How a function is declared: `async` if it is a coroutine, and its parameters."""
    names = list(code.co_varnames)
    plain = code.co_argcount + code.co_kwonlyargcount
    given = names[: code.co_argcount]
    if code.co_posonlyargcount:
        given.insert(code.co_posonlyargcount, "/")
    if code.co_flags & inspect.CO_VARARGS:
        given.append("*" + names[plain])
    elif code.co_kwonlyargcount:
        given.append("*")
    given += names[code.co_argcount : plain]
    if code.co_flags & inspect.CO_VARKEYWORDS:
        given.append("**" + names[plain + bool(code.co_flags & inspect.CO_VARARGS)])
    coroutine = code.co_flags & (inspect.CO_COROUTINE | inspect.CO_ASYNC_GENERATOR)
    return f"{'async ' if coroutine else ''}({', '.join(given)})"


def units(buf: BinaryBuffer) -> Iterator[Unit]:
    """The module and every function, class body and lambda in it, outermost first."""
    problems = (
        ValueError, TypeError, IndexError, SyntaxError, struct.error, RecursionError, MemoryError,
    )  # fmt: skip
    try:
        waiting = [module(buf)]
    except problems as problem:
        raise LoaderError(f"not readable Python: {problem}") from None
    while waiting:
        code = waiting.pop(0)
        try:
            instructions = tuple(decoded(code))
        except (IndexError, ValueError, TypeError) as problem:
            raise LoaderError(
                f"{code.co_qualname}: bytecode that does not decode: {problem}"
            ) from None
        kinds = tuple(what for flag, what in KINDS.items() if code.co_flags & flag)
        yield Unit(
            code.co_qualname, code.co_qualname, code.co_code, instructions, kinds, heading(code)
        )
        waiting += [const for const in code.co_consts if isinstance(const, CODES)]


READERS["python"] = units


@register_loader
class PycLoader:
    name = "pyc"

    def sniff(self, buf: BinaryBuffer) -> int:
        if len(buf) <= HEADER:
            return 0
        head = buf.read(0, HEADER + 1)
        return 90 if head[2:4] == b"\r\n" and head[HEADER] & ~REF_FLAG == ord("c") else 0

    def load(self, buf: BinaryBuffer, program: ProgramDB) -> None:
        load_units(program, "python", "pyc", buf)
        version = int.from_bytes(buf.read(0, 2), "little")
        program.set_meta("compiler", f"cpython magic {version}")
        made_by(program, f"{THIS_PYTHON} (magic number {version})")


@register_loader
class PythonSourceLoader:
    """Python source, read by compiling it here. Nothing in it is run."""

    name = "py"

    def sniff(self, buf: BinaryBuffer) -> int:
        return 80 if buf.path.suffix == ".py" and not is_compiled(buf) else 0

    def load(self, buf: BinaryBuffer, program: ProgramDB) -> None:
        load_units(program, "python", "py", buf)
        made_by(program, f"Python source, compiled for reading by {THIS_PYTHON}")

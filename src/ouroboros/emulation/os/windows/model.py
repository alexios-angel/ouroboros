"""Windows: the thread and process blocks, the loader's module lists, and how a call is
answered. The models of its functions are in the files beside this one, by what they are about.

The blocks are laid out for 32-bit and 64-bit programs from the tables below,
which hold the same fields the decompiler names (`abi/profiles.py`). Every
value is a model's: the answers to "am I watched" come from `hide.py`, the
build is the one below, and each answer is on the record.
"""

from __future__ import annotations

import json
import struct
from copy import deepcopy
from dataclasses import MISSING, dataclass, field, fields
from functools import cache
from importlib.resources import files
from pathlib import Path
from typing import Any

import ouroboros.emulation.os.windows.hide as hide
from ouroboros.emulation.engine import FAULT, Engine
from ouroboros.emulation.memory import EXECUTE, READ, WRITE, Fault
from ouroboros.emulation.os.process import (
    HEAP,
    KERNEL,
    LIBRARY,
    RETURNED,
    STACK_TOP,
    Process,
    table,
)
from ouroboros.emulation.os.windows.exceptions import ACCESS_VIOLATION, BREAKPOINT, raise_exception
from ouroboros.emulation.vm import Value
from ouroboros.sleigh.types import RawPcodeOp

SERVICES, service = table()

# High in the address space, between the stack and the shared page, where Windows keeps
# them: lower addresses stay free, and a program that asks for one by number is given it.
TEB, PEB, LOADER, PARAMETERS, RAISED, ENTRIES = (
    0x7FFD_0000,
    0x7FFD_2000,
    0x7FFD_3000,
    0x7FFD_4000,
    0x7FFD_6000,
    0x7FFD_8000,
)
SHARED = 0x7FFE_0000
# Three words the C runtime hands out pointers to: argc, argv and the environment; and
# further on the seed of its `rand`.
CELLS = PARAMETERS + 0x300
SEED = CELLS + 0x60
# What the program is told about the system it is on: Windows 10, build 19045.
MAJOR, MINOR, BUILD = 10, 0, 19045

# Offsets that differ between 32-bit and 64-bit programs, by word size.
LAYOUT = {
    8: {
        "stack": 0x08, "self": 0x30, "ids": 0x40, "peb": 0x60, "last_error": 0x68,
        "image": 0x10, "ldr": 0x18, "parameters": 0x20, "heap": 0x30,
        "version": 0x118, "build": 0x120, "lists": 0x10,
        "base": 0x30, "full_name": 0x48, "base_name": 0x58, "entry_size": 0x80,
        "image_path": 0x60, "command_line": 0x70, "modules": 0x7FF8_0000_0000,
    },
    4: {
        "stack": 0x04, "self": 0x18, "ids": 0x20, "peb": 0x30, "last_error": 0x34,
        "image": 0x08, "ldr": 0x0C, "parameters": 0x10, "heap": 0x18,
        "version": 0xA4, "build": 0xAC, "lists": 0x0C,
        "base": 0x18, "full_name": 0x24, "base_name": 0x2C, "entry_size": 0x60,
        "image_path": 0x38, "command_line": 0x40, "modules": 0x7000_0000,
    },
}  # fmt: skip
# Libraries whose functions leave their arguments on the stack for the caller (C's convention);
# on 32-bit Windows every other library's functions take them off themselves.
THISCALL = ("@@QAE", "@@AAE", "@@UAE", "@@IAE", "@@QBE", "@@ABE", "@@UBE", "@@IBE")
C_RUNTIME = ("msvcr", "msvcp", "ucrt", "api-ms-win-crt", "vcruntime", "crtdll")


@cache
def arity() -> dict[str, int]:
    """How many arguments each Win32 function takes, harvested from the import libraries.

    A 32-bit caller's stack is right again only if this is known, model or no model.
    """
    text = files("ouroboros.emulation.os.windows").joinpath("win32_arity.json").read_text()
    # Three the import libraries leave to the compiler, which old programs still import.
    extra = {
        "InterlockedIncrement": 1, "InterlockedDecrement": 1, "InterlockedExchange": 2,
        "InterlockedExchangeAdd": 2, "InterlockedCompareExchange": 3,
    }  # fmt: skip
    return json.loads(text) | extra


@cache
def exports() -> dict[str, list[str]]:
    """The names each system library exports, harvested from the import libraries."""
    return json.loads(
        files("ouroboros.emulation.os.windows").joinpath("win32_exports.json").read_text()
    )


@cache
def c_names() -> frozenset[str]:
    """The C functions the system library exports, which leave their arguments to the caller."""
    return frozenset(exports().get("ntdllcrt", ()))


# Where a library's image keeps its export table and the places its functions are at,
# from its base, and how much room an image takes.
EXPORTS, GATES, IMAGE = 0x1000, 0x8_0000, 0x10_0000


@dataclass
class Store:
    """What a program made or opened: files and registry keys, kept in the model only."""

    # A made file's bytes by its lower-cased path, and directories made.
    files: dict[str, bytearray] = field(default_factory=dict)
    # Bytes written to the made-up disk, which is that much less free.
    used: int = 0
    folders: set[str] = field(default_factory=set)
    # An open file's handle to its path and position.
    opened: dict[int, list[Any]] = field(default_factory=dict)
    # Keys the program made or changed, each value's type and bytes; open keys by handle.
    keys: dict[str, dict[str, tuple[int, bytes]]] = field(default_factory=dict)
    keys_open: dict[int, str] = field(default_factory=dict)
    # The process each handle `OpenProcess` gave stands for, by its id.
    processes: dict[int, int] = field(default_factory=dict)
    # The made-up id of each program the program asked to start, by its process handle.
    started: dict[int, int] = field(default_factory=dict)
    # Events, mutexes and semaphores the program named, each by its handle.
    named: dict[str, int] = field(default_factory=dict)
    # The table of gates made for each COM interface handed out.
    vtables: dict[str, int] = field(default_factory=dict)
    # A COM object's first face and interface; what was put on it; the object it was got
    # from; and the faces and property objects already made for it, by name.
    objects: dict[int, tuple[int, str]] = field(default_factory=dict)
    properties: dict[int, dict[str, str]] = field(default_factory=dict)
    parents: dict[int, int] = field(default_factory=dict)
    kept: dict[tuple[int, str], int] = field(default_factory=dict)
    # Work made for the thread pool by its handle: the callback, its context, its threads.
    pool: dict[int, list[Any]] = field(default_factory=dict)
    # Keys and hashes of the cryptographic provider, by handle.
    crypto: dict[int, Any] = field(default_factory=dict)
    # A completion port's queue of (bytes, key, overlapped, error) by its handle, and the
    # port and key each file or socket was tied to.
    ports: dict[int, list[tuple[int, int, int, int]]] = field(default_factory=dict)
    bound: dict[int, tuple[int, int]] = field(default_factory=dict)
    # How far along the process list each snapshot has been read.
    walks: dict[int, int] = field(default_factory=dict)
    # What each open search of a directory found, as (name, attributes, size) rows.
    searches: dict[int, list[tuple[str, int, int]]] = field(default_factory=dict)
    # Files of the made-up disk the program deleted or moved away, by lower-cased path.
    gone: set[str] = field(default_factory=set)
    # The service each open handle stands for (the manager itself is the empty name),
    # and the state of each service the program made, started, stopped or found.
    services: dict[int, str] = field(default_factory=dict)
    service_states: dict[str, int] = field(default_factory=dict)
    # Attributes a file was given, by lower-cased path; processes ended, by lower-cased
    # name; and what commands made or changed that has no model of its own (a task, an
    # account, a boot setting): a kind to each name and what was said of it.
    attributes: dict[str, int] = field(default_factory=dict)
    ended: set[str] = field(default_factory=set)
    made: dict[str, dict[str, str]] = field(default_factory=dict)


class Windows(Process):
    system = "windows"
    services = SERVICES
    functions = LIBRARY.new_child()
    techniques = hide.TECHNIQUES

    main_thread = 1004

    def hold(self) -> tuple[Any, ...]:
        return (*super().hold(), self.last_error, self.teb)

    def take(self, held: tuple[Any, ...]) -> None:
        super().take(held)
        self.last_error, self.teb = held[5:7]

    def fresh(self) -> tuple[Any, ...]:
        return (*super().fresh(), 0, self.teb)

    def thread_block(self, identity: int, low: int, high: int) -> None:
        """A thread block for a new thread: its own stack limits, number and empty slots."""
        engine, word, at = self.engine, self.word, self.at
        block = self.allocate(0x2000)
        self.teb = block
        self.words(block + at["stack"], high, low)
        self.words(block + at["self"], block)
        self.words(block + at["ids"], 1000, identity)
        self.words(block + at["peb"], PEB)
        if word == 4:
            self.words(block, 0xFFFFFFFF)  # the end of the chain of exception handlers
        engine.reg_write("GS_OFFSET" if word == 8 else "FS_OFFSET", block)

    def save(self) -> tuple[Any, ...]:
        mine = (self.last_error, deepcopy(self.store), dict(self.modules), self.teb)
        return (*super().save(), *mine, list(self.vectored), self.unhandled)

    def remap(self, held: tuple[Any, ...]) -> None:
        for key, base in held[-4].items():
            if self.engine.memory.region_at(base) is None:
                self.image(key, base)

    def reload(self, held: tuple[Any, ...]) -> None:
        *shared, self.last_error, store, modules, self.teb, vectored, self.unhandled = held
        self.vectored = list(vectored)
        super().reload(tuple(shared))
        self.store, self.modules = deepcopy(store), dict(modules)
        # A machine kept by an older build has a store without the newer fields.
        for one in fields(Store):
            if not hasattr(self.store, one.name) and one.default_factory is not MISSING:
                setattr(self.store, one.name, one.default_factory())

    def start(self, arguments: tuple[str, ...]) -> None:
        engine, word = self.engine, self.word
        at = LAYOUT[word]
        self.at = at
        self.build = str(BUILD)
        self.last_error = 0
        # The running thread's block.
        self.teb = TEB
        self.store = Store()
        # Handlers the program added for every exception, in the order they are asked,
        # and the filter it set for one nobody handled.
        self.vectored: list[int] = []
        self.unhandled = 0
        self.modules: dict[str, int] = {}
        # Functions the program found in a library's export table and called.
        self.found: set[str] = set()
        program = self.analysis.program
        base = int(program.meta("base", 0))
        self.base = base
        self.record, self.vector = RAISED, 0
        if word == 8:
            engine.hook_add(FAULT, self._fault)
        # The file's headers sit at the image base, before the first section; start-up
        # code and anything that finds its own exports or resources reads them there.
        first = program.segments()[0].start
        binary = Path(str(program.meta("binary", "")))
        if base < first and engine.memory.region_at(base) is None and binary.is_file():
            with binary.open("rb") as file:
                headers = file.read(first - base)
            engine.map(
                base, first - base, READ, "headers", lambda at, size: headers[at - base :][:size]
            )
        engine.map(TEB, 0x10000, READ | WRITE, "thread and process blocks")
        engine.map(SHARED, 0x1000, READ, "KUSER_SHARED_DATA")
        self.words(TEB + at["stack"], STACK_TOP, STACK_TOP - 0x10_0000)
        self.words(TEB + at["self"], TEB)
        self.words(TEB + at["ids"], 1000, 1004)  # process and thread ids
        self.words(TEB + at["peb"], PEB)
        if word == 4:
            self.words(TEB, 0xFFFFFFFF)  # the end of the chain of exception handlers
        self.words(PEB + at["image"], base)
        self.words(PEB + at["ldr"], LOADER)
        self.words(PEB + at["parameters"], PARAMETERS)
        self.words(PEB + at["heap"], HEAP)
        engine.write(PEB + at["version"], MAJOR.to_bytes(4, "little") + MINOR.to_bytes(4, "little"))
        engine.write(PEB + at["build"], BUILD.to_bytes(2, "little"))
        # The process heap's header, whose flags differ under a debugger; what a program
        # allocates comes after it.
        for offset, plain, _ in hide.HEAP_FLAGS[word]:
            engine.write(HEAP + offset, plain.to_bytes(4, "little"))
        self.top = HEAP + 0x1000
        # The C runtime's random numbers start from a seed of one.
        engine.write(SEED, (1).to_bytes(4, "little"))
        for offset, size, question, watched in hide.FIELDS[word]:
            self.watch_field(PEB + offset, size, question, watched)
        for offset, _, watched in hide.HEAP_FLAGS[word]:
            self.watch_field(HEAP + offset, 4, "the process heap's flags", watched)
        # The loader's three lists: the program first, then the system's own libraries and
        # the ones the program imports, each with a base and a name.
        names = [binary.name or "program.exe", "ntdll.dll", "KERNEL32.DLL", "KERNELBASE.dll"]
        names += sorted({lib for _, _, lib in program.imports() if lib}, key=str.lower)
        self.lists = [LOADER + at["lists"] + 2 * word * index for index in range(3)]
        for head in self.lists:
            self.words(head, head, head)
        self.path = f"C:\\Users\\{hide.USER}\\{names[0]}"
        self.modules[names[0].lower()] = base
        self.link(names[0], base)
        for name in names[1:]:
            self.module(name)
        line = " ".join(arguments).encode("utf-16-le") + b"\0\0"
        engine.write(PARAMETERS + 0x100, line)
        for place in (at["image_path"], at["command_line"]):
            self.counted(PARAMETERS + place, PARAMETERS + 0x100, len(line) - 2)
        shared = bytearray(0x1000)
        shared[0x26C:0x274] = MAJOR.to_bytes(4, "little") + MINOR.to_bytes(4, "little")
        shared[0x260:0x264] = BUILD.to_bytes(4, "little")
        engine.memory.write(SHARED, bytes(shared), force=True)
        engine.reg_write("GS_OFFSET" if word == 8 else "FS_OFFSET", TEB)
        # The C runtime's own cells: the argument count, the argument vector, the environment.
        places = self.strings(PARAMETERS + 0x800, arguments)
        self.words(PARAMETERS + 0x400, *places, 0)
        self.words(
            CELLS, len(arguments), PARAMETERS + 0x400, PARAMETERS + 0x400 + word * len(places)
        )
        # The entry is called like a function; when it returns, the process is over.
        sp = STACK_TOP - 0x2000
        self.words(sp, RETURNED)
        engine.reg_write(self.analysis.conventions.stack_pointer, sp)
        # The file's header says whether it is a library (its Characteristics field).
        head = binary.read_bytes()[:0x1000] if binary.is_file() else b""
        flags = int.from_bytes(head[0x3C:0x40], "little") + 22
        if int.from_bytes(head[flags : flags + 2], "little") & 0x2000:
            # A library's entry is called as the loader calls it: its base, that the
            # process is attaching (1), and nothing.
            self.enter(self.entry, [base, 1, 0], RETURNED)
            self.goes = None

    def thunk_name(self, address: int) -> str | None:
        """The library function `address` stands for: a gate, or a jump through an import's slot."""
        code = self.engine.read(address, 6)
        if code[:2] == b"\xff\x25" and self.word == 8:
            slot = address + 6 + int.from_bytes(code[2:], "little", signed=True)
            address = int.from_bytes(self.engine.read(slot, 8), "little")
        return self.import_names.get(address)

    def _fault(self, engine: Engine, fault: Fault) -> bool:
        """A load or store the map refuses is an access violation the program may catch."""
        if fault.access == EXECUTE:
            return False
        pc, sp = engine.cpu.pc, engine.reg_read("RSP") or 0
        wrote = 1 if fault.access == WRITE else 0
        goes = raise_exception(self, ACCESS_VIOLATION, pc, [wrote, fault.address], (pc, sp), True)
        if goes is not None:
            engine.cpu.pc = goes
        return goes is not None

    def _userop(self, engine: Engine, name: str, op: RawPcodeOp) -> Value:
        if name == "swi" and op.output is not None:
            self.vector = engine.cpu.value(op.inputs[1]) or 0
            return KERNEL
        return super()._userop(engine, name, op)

    def _interrupt(self, engine: Engine) -> int | None:
        if self.vector != 3 or self.word != 8:
            self.system_call()
            return None
        # A breakpoint instruction: an exception at it, and the context points at it too,
        # so a handler that wants to go on must step over it itself.
        after, sp = engine.after, engine.reg_read("RSP") or 0
        engine.calls.pop()
        return raise_exception(self, BREAKPOINT, after - 1, [0], (after - 1, sp), True)

    def variables(self) -> dict[str, int]:
        # The C runtime's variables: the command line, narrow and wide, and its switches.
        return {
            "_acmdln": PARAMETERS + 0x800,
            "_wcmdln": PARAMETERS + 0x100,
            "__argc": int.from_bytes(self.engine.read(CELLS, 4), "little"),
            "__argv": PARAMETERS + 0x400,
            "_adjust_fdiv": 0,
            # The old C++ library's two string constants: "not found", and an empty string.
            **{
                f"?npos@?$basic_string@{c}U?$char_traits@{c}@std@@V?$allocator@{c}@2@@std@@2IB": (
                    0xFFFFFFFF
                )
                for c in "DG"
            },
            "_fmode": 0,
            "_commode": 0,
        }

    def counted(self, at: int, buffer: int, size: int) -> None:
        """Write a counted string's header at `at`: its length, its room, where its text is."""
        self.engine.write(at, size.to_bytes(2, "little") + (size + 2).to_bytes(2, "little"))
        self.words(at + self.word, buffer)

    def link(self, name: str, base: int) -> None:
        """Add a module to the end of the loader's three lists."""
        engine, word, at = self.engine, self.word, self.at
        entry = ENTRIES + len(self.linked) * 0x100 if hasattr(self, "linked") else ENTRIES
        self.linked = [*getattr(self, "linked", []), entry]
        text = name.encode("utf-16-le") + b"\0\0"
        engine.write(entry + at["entry_size"], text)
        self.words(entry + at["base"], base, 0, 0x10_0000)
        self.counted(entry + at["full_name"], entry + at["entry_size"], len(text) - 2)
        self.counted(entry + at["base_name"], entry + at["entry_size"], len(text) - 2)
        for index, head in enumerate(self.lists):
            links = entry + 2 * word * index
            last = int.from_bytes(engine.read(head + word, word), "little")
            self.words(links, head, last)
            self.words(last, links)
            self.words(head + word, links)

    def module(self, name: str) -> int:
        """The base of the library called `name`, loading it (as a name and a base) if new."""
        key = name.lower().removesuffix(".dll")
        base = self.modules.get(key)
        if base is None:
            base = self.at["modules"] + len(self.modules) * IMAGE
            self.modules[key] = base
            self.link(name if "." in name else name + ".dll", base)
            self.image(key, base)
        return base

    def given(self) -> set[str]:
        return {f"{name}={value}" for name, value in hide.ENVIRONMENT.items()}

    def loaded(self, name: str) -> int | None:
        """The base of the library called `name` if the process holds it; asking loads nothing."""
        low = name.rsplit("\\", 1)[-1].lower()
        # The program itself is kept under its whole file name, a library without `.dll`.
        return self.modules.get(low.removesuffix(".dll")) or self.modules.get(low)

    def image(self, key: str, base: int) -> None:
        """Map a library as a program finds it in memory: headers and an export table.

        A program that looks a function up itself reads the headers at the library's base,
        follows them to the export table, compares names (or their hashes) and takes the
        address beside the one it wants. So the table names every function the real library
        exports, in the real order, and each address is a gate: a call of it is seen and
        answered like a call of an import. The layout is the PE format's.

        ponytail: no code, resources or forwarded exports in the image; ordinals start at
        one in name order, but for Winsock's, whose real numbers are kept.
        """
        names, wide = exports().get(key, []), self.word == 8
        if key == "ntdll":
            names = sorted({*names, *c_names()})
        count = len(names)
        # A Winsock function is often taken by its number, so those keep their real ones;
        # the rest fill the numbers left over, in name order.
        fixed = {name: number - 1 for number, name in WINSOCK_ORDINALS.items() if name in names}
        free = iter(sorted(set(range(count)) - set(fixed.values()))) if key == "ws2_32" else None
        slots = [index if free is None else fixed.get(name, -1) for index, name in enumerate(names)]
        slots = [next(free) if free is not None and slot < 0 else slot for slot in slots]
        gates = dict(zip(slots, range(count), strict=True))
        functions = EXPORTS + 40
        pointers = functions + 4 * count
        ordinals = pointers + 4 * count
        text = ordinals + 2 * count
        blob, places = bytearray(f"{key}.dll".encode() + b"\0"), []
        for name in names:
            places.append(text + len(blob))
            blob += name.encode() + b"\0"
        table = (
            struct.pack("<2I2H7I", 0, 0, 0, 0, text, 1, count, count, functions, pointers, ordinals)
            + struct.pack(f"<{count}I", *(GATES + 16 * gates[slot] for slot in range(count)))
            + struct.pack(f"<{count}I", *places)
            + struct.pack(f"<{count}H", *slots)
            + bytes(blob)
        )
        head, new, optional = bytearray(EXPORTS), 0x80, 0x98
        head[:2] = b"MZ"
        struct.pack_into("<I", head, 0x3C, new)
        machine, size = (0x8664, 0xF0) if wide else (0x14C, 0xE0)
        struct.pack_into("<4sHH12xHH", head, new, b"PE\0\0", machine, 1, size, 0x2022)
        struct.pack_into("<H", head, optional, 0x20B if wide else 0x10B)
        struct.pack_into("<Q" if wide else "<I", head, optional + (24 if wide else 28), base)
        struct.pack_into("<II", head, optional + 56, IMAGE, EXPORTS)
        struct.pack_into("<III", head, optional + (108 if wide else 92), 16, EXPORTS, len(table))
        data = bytes(head) + table
        self.engine.map(
            base, IMAGE, READ | EXECUTE, f"{key}.dll", lambda at, size: data[at - base :][:size]
        )
        for index, name in enumerate(names):
            gate = base + GATES + 16 * index
            self.import_names[gate] = name
            self.engine.gates[gate] = self._exported
            self.import_libraries.setdefault(name, f"{key}.dll")

    def alias(self, name: str) -> str:
        """A Winsock function imported by number is known by its name."""
        library_name, _, number = name.partition("_Ordinal_")
        if number and library_name.lower() in ("ws2_32.dll", "wsock32.dll"):
            return WINSOCK_ORDINALS.get(int(number), name)
        return name

    def _exported(self, engine: Engine) -> int | None:
        """A call of a function at the address a library's export table gives for it."""
        name = self.import_names.get(engine.at, "?")
        if name not in self.found:
            self.found.add(name)
            detail = f"{name}, found in a library's export table and called without an import"
            engine.emit("resolved", detail, "T1027.007")
        return self._imported(engine)

    def popped(self, name: str, count: int | None) -> int:
        # The C runtime's functions, and the two of Windows' own that take any number of
        # arguments, leave them for the caller to take off.
        # A C++ member function's name says it takes `this` in a register and its
        # arguments off the stack itself, whichever library it is in.
        if self.word == 4 and name.startswith("?") and any(mark in name for mark in THISCALL):
            return (count or 0) * 4
        if (
            self.word != 4
            or name in ("wsprintfA", "wsprintfW")
            or self.import_libraries.get(name, "").lower().startswith(C_RUNTIME)
            or name in c_names()
        ):
            return 0
        count = arity().get(name) if count is None else count
        if count is None:
            self.engine.stop(
                f"{name} takes its arguments off the stack and how many is not known here"
            )
            return 0
        return (count + WIDE.get(name, 0)) * 4

    def service_arguments(self, name: str) -> list[Value]:
        """A native service's arguments: four in registers, the rest above the shadow space."""
        engine = self.engine
        count = NATIVE.get(name, 4)
        taken = [engine.reg_read(register) for register in ("R10", "RDX", "R8", "R9")[:count]]
        sp = engine.reg_read("RSP")
        for index in range(4, count):
            slot = None if sp is None else sp + 0x28 + 8 * (index - 4)
            taken.append(None if slot is None else int.from_bytes(engine.read(slot, 8), "little"))
        return taken

    def text(self, value: Value, wide: bool = False) -> str | None:
        """The string at `value` exactly as a function would read it, an empty one included.

        Nothing when the address is unknown or unmapped, or no end is found.
        """
        if value is None or self.engine.memory.region_at(value) is None:
            return None
        unit = 2 if wide else 1
        data = self.engine.memory.read(value, 0x2000 * unit, READ, short=True)
        end = next((i for i in range(0, len(data), unit) if not any(data[i : i + unit])), None)
        if end is None:
            return None
        return data[:end].decode("utf-16-le" if wide else "cp1252", "replace")

    def put(self, at: Value, value: int, size: int = 4) -> None:
        """Store a number where a function was asked to leave one, if it was told where."""
        if at:
            self.engine.write(at, value.to_bytes(size, "little"))

    def handle(self) -> int:
        self.handles += 4
        return self.handles


# The numbers `ws2_32.dll` exports its oldest functions by; programs often import by them.
WINSOCK_ORDINALS = {
    1: "accept", 2: "bind", 3: "closesocket", 4: "connect", 5: "getpeername", 6: "getsockname",
    7: "getsockopt", 8: "htonl", 9: "htons", 10: "ioctlsocket", 11: "inet_addr", 12: "inet_ntoa",
    13: "listen", 14: "ntohl", 15: "ntohs", 16: "recv", 17: "recvfrom", 18: "select", 19: "send",
    20: "sendto", 21: "setsockopt", 22: "shutdown", 23: "socket", 52: "gethostbyname",
    57: "gethostname", 111: "WSAGetLastError", 112: "WSASetLastError", 115: "WSAStartup",
    116: "WSACleanup", 151: "__WSAFDIsSet",
}  # fmt: skip

# How many arguments each native service takes.
NATIVE = {
    "NtClose": 1, "NtQueryInformationProcess": 5, "NtAllocateVirtualMemory": 6,
    "NtProtectVirtualMemory": 5, "NtTerminateProcess": 2, "NtWriteFile": 9, "NtReadFile": 9,
    "NtCreateFile": 11, "NtOpenProcess": 4, "NtWriteVirtualMemory": 5,
    "NtSetInformationThread": 4, "NtQuerySystemInformation": 4, "NtSetInformationProcess": 4,
    "NtQueryObject": 5, "NtYieldExecution": 0, "NtSetDebugFilterState": 3,
    "NtGetContextThread": 2, "NtSetContextThread": 2, "NtContinue": 2, "NtDelayExecution": 2,
    "NtQueryPerformanceCounter": 2, "NtQuerySystemTime": 1,
}  # fmt: skip


# How many more 32-bit stack words a function's by-value arguments take than its count says.
WIDE: dict[str, int] = {}

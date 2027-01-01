"""Puts the functions of a program together as one file of C that a compiler takes.

A function's text says what the function does and takes everything around it for granted.
This writes what has to come before the functions: the headers of the library functions they
call, the operations C has no sign for, the structures, a declaration of each function named
before it is defined, and the global objects with what is in them when the program starts.
What is written depends on what the texts mention, and on nothing else.

An address in the contents of an object is written as the address of what it points at, so
the data holds together wherever the compiler puts it.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

from ouroboros.abi.libraries import BUILT_IN, GENERIC, Function, Variable, interfaces
from ouroboros.analysis.objects import Object, ended_at, object_at
from ouroboros.analysis.session import Analysis
from ouroboros.codegen import elements
from ouroboros.codegen.c_spelling import (
    REAL_TYPES,
    c_literal,
    real_number,
    thread_local,
)
from ouroboros.codegen.helpers import REALS, helpers, is_defined
from ouroboros.codegen.names import defined_name, functions, rename, tokens
from ouroboros.codegen.spelling import INDENT, decimal, quote
from ouroboros.core.languages import LANGUAGES, Target
from ouroboros.core.text import Length, in_comment
from ouroboros.db.program import LIBRARY
from ouroboros.passes.pcode.shared import ATOMIC, THREAD, Global, shared_globals
from ouroboros.passes.pcode.statements import SCALARS
from ouroboros.passes.pcode.types import Addresses, readable

WIDTH = 96

# The headers of what the listing calls of C++'s own library, by its name after `std::`.
STANDARD = {
    "min": "algorithm", "max": "algorithm", "clamp": "algorithm", "swap": "utility",
    "gcd": "numeric", "abs": "cstdlib", "strlen": "cstring", "popcount": "bit", "rotl": "bit",
    "rotr": "bit", "countl_zero": "bit", "countr_zero": "bit", "byteswap": "bit",
}  # fmt: skip

# Headers of the C library that show what others say, all or most of it.
SHOWS = {
    "arpa/inet.h": ["netinet/in.h"], "ifaddrs.h": ["sys/socket.h"], "mqueue.h": ["fcntl.h"],
    "net/if.h": ["sys/socket.h"], "netdb.h": ["netinet/in.h"], "netinet/in.h": ["sys/socket.h"],
    "pthread.h": ["sched.h", "time.h"], "signal.h": ["unistd.h"], "spawn.h": ["sched.h"],
    "string.h": ["strings.h"], "sys/file.h": ["fcntl.h"], "sys/mount.h": ["fcntl.h"],
    "sys/timerfd.h": ["time.h"], "sys/wait.h": ["signal.h"],
}  # fmt: skip

# What `main` takes from the system, and what the program's own is called where it is not one
# the language allows.
GIVEN = {"argc": "int", "argv": "char **", "envp": "char **"}
OWN_MAIN = "own_main"
# How many bits of an object of each floating-point type say its number.
NUMBERS = {name: bits for bits, name in REAL_TYPES.items()}

Piece = tuple[str, str]


@dataclass(slots=True)
class Unit:
    """One program's functions, and what is known of what they mention."""

    analysis: Analysis
    # Each function's text by its entry, without the structures it declares.
    texts: dict[int, str]
    # The language, C or C++, and its version.
    target: Target
    structures: list[str] = field(default_factory=list)
    # The functions the texts define, by name.
    own: dict[str, int] = field(default_factory=dict)
    # Every name the texts mention, and the functions among them in the order they come, each
    # with how many arguments the calls of it pass.
    mentioned: set[str] = field(default_factory=set)
    called: dict[str, set[int]] = field(default_factory=dict)
    # What they name of C++'s own library.
    standard: set[str] = field(default_factory=set)
    # The global objects, by the name they are printed under, and which of them each thread
    # has its own copy of.
    objects: dict[str, Object] = field(default_factory=dict)
    copies: set[str] = field(default_factory=set)
    # Those a library has, which are only named here, and what its headers say of them.
    borrowed: dict[str, Object] = field(default_factory=dict)
    declared: dict[str, Variable] = field(default_factory=dict)
    # The addresses each holds when the program starts, as C writes them, by how far into the
    # object they are.
    held: dict[str, dict[int, str]] = field(default_factory=dict)
    length: Length = field(init=False)

    def __post_init__(self) -> None:
        self.length = Length(self.analysis.program.binary_size)

    def write(self) -> tuple[list[str], dict[int, str]]:
        """What comes before the functions, part by part, and the functions' texts with the
        casts taken off that the declarations make needless."""
        self.lift_structures()
        pieces = {entry: tokens(text) for entry, text in self.texts.items()}
        for listed in pieces.values():
            self.mention(listed)
        shared = shared_globals(self.analysis.program)
        self.find_objects(shared)
        pieces = {entry: self.as_borrowed(listed) for entry, listed in pieces.items()}
        guards = self.guards(shared)
        kinds = self.kinds(pieces.values(), guards)
        data = self.definitions(kinds, guards)
        texts = {entry: elements.rewritten(listed, kinds) for entry, listed in pieces.items()}
        called = self.called.keys() - self.own.keys()
        parts = [*helpers(called, self.mentioned), *self.structures]
        parts += ["\n".join(self.declarations(pieces)), "\n".join(data)]
        return self.named(parts, texts)

    def named(self, parts: list[str], texts: dict[int, str]) -> tuple[list[str], dict[int, str]]:
        """Both with other names for the program's own functions and objects where a header or
        the language has a use for the name."""
        taken = self.taken_names() | self.declared_names() | self.plain_names()
        main = self.own.get("main")
        heading = "int main(void)" if main is None else _heading(texts[main])
        if not _is_allowed(heading):
            taken["main"] = OWN_MAIN
        # A header may be called what a function is, as that of `time` is.
        parts = [self.headers(), *(rename(part, taken) for part in parts)]
        texts = {entry: rename(text, taken) for entry, text in texts.items()}
        if main is not None and "main" in taken:
            texts[main] += f"\n{_caller(heading)}"
        return [f"{part.rstrip()}\n" for part in parts if part], texts

    def taken_names(self) -> dict[str, str]:
        """New names for the program's own functions and objects that are called what a
        header here calls something else."""
        # Many of the headers show this one, by way of `sys/types.h`.
        shown = {*self.included(), "sys/select.h"}
        while more := {other for name in shown for other in SHOWS.get(name, ())} - shown:
            shown |= more
        known = {**interfaces().variables, **interfaces().functions}
        return {
            name: f"own_{name}"
            for name in [*self.own, *self.objects]
            if name in known and shown.issuperset(known[name].headers)
        }

    def plain_names(self) -> dict[str, str]:
        """What a library's functions are written as that the linker knows by another name than
        a header does, as it knows `scanf` by `__isoc99_scanf`."""
        known = interfaces().functions
        named = self.called.keys() - self.own.keys() & known.keys()
        return {symbol: known[symbol].name for symbol in named if known[symbol].name != symbol}

    def declared_names(self) -> dict[str, str]:
        """What a library's variables are written as: by the name a header has for each, with
        `&` before a structure's, which is no address by itself as an array's is."""
        plain = {
            name
            for name, one in self.declared.items()
            if self.borrowed[name].size in SCALARS or "[" in one.type
        }
        return {n: one.name if n in plain else f"&{one.name}" for n, one in self.declared.items()}

    # What the texts mention

    def lift_structures(self) -> None:
        """Take the structures the texts declare out of them, each once."""
        for entry, text in self.texts.items():
            declared, rest = _structures(text)
            self.structures += [whole for whole in declared if whole not in self.structures]
            self.texts[entry] = rest
            names = map(defined_name, functions(rest))
            self.own |= {name: entry for name in names if name is not None}

    def spelled(self, name: str) -> str:
        """A name the program gives, as the unit's language can write it."""
        return LANGUAGES[self.target.language].fitting(name)

    def mention(self, pieces: list[Piece]) -> None:
        for at, (kind, piece) in enumerate(pieces):
            if kind != "IDENT" or piece in LANGUAGES[self.target.language].words:
                continue
            if at > 1 and pieces[at - 1][1] == pieces[at - 2][1] == ":":
                self.standard.add(piece)
                continue
            self.mentioned.add(piece)
            if at + 1 < len(pieces) and pieces[at + 1][1] == "(":
                self.called.setdefault(piece, set()).add(_arguments(pieces, at + 1))
            elif at and pieces[at - 1][1] == ")":
                # A cast is how the address of a function is written.
                self.called.setdefault(piece, set())

    def find_objects(self, shared: list[Global]) -> None:
        """The global objects the texts mention, and those that these point at."""
        program = self.analysis.program
        places = [
            int(name[4:], 16)
            for name in self.mentioned
            if name[:4] == "DAT_" and name[4:] and not name[4:].strip("0123456789abcdef")
        ]
        for symbol in program.symbols():
            if symbol.kind != "function" and self.spelled(symbol.name) in self.mentioned:
                places.append(symbol.address)
        copies = list(self.own_copies(shared))
        while copies or places:
            whole = copies.pop(0) if copies else object_at(self.analysis, places.pop())
            if whole is None or (name := self.spelled(whole.name)) in self.objects:
                continue
            if not self.is_borrowed(name, whole):
                self.objects[name] = whole
                self.held[name] = dict(self.addresses_in(whole, places))
        self.objects = dict(sorted(self.objects.items(), key=lambda item: item[1].address))

    def is_borrowed(self, name: str, whole: Object) -> bool:
        """Whether an object is a library's, which is noted with what a header says of it."""
        symbols = self.analysis.program.symbols_at(whole.address)
        if all(symbol.source != LIBRARY for symbol in symbols):
            return False
        self.borrowed[name] = whole
        known = interfaces().variables
        if shown := [known[one.name] for one in symbols if one.name in known]:
            # A library has some of them under several names, one for its own use.
            self.declared[name] = min(shown, key=lambda one: one.name.startswith("_"))
        return True

    def own_copies(self, shared: list[Global]) -> Iterator[Object]:
        """What the texts mention that each thread has its own copy of, placed where the
        program keeps its first value."""
        program = self.analysis.program
        start, held = program.meta("tls_start"), program.meta("tls_held", 0)
        for place in shared:
            if place.guard == THREAD and self.spelled(place.name) in self.mentioned:
                self.copies.add(self.spelled(place.name))
                # One that starts as zero is kept nowhere.
                kept = place.address + place.size <= held
                yield Object(start + place.address if kept else -1, place.size, place.name)

    def addresses_in(self, whole: Object, places: list[int]) -> Iterator[tuple[int, str]]:
        """The addresses in an object, each with how far into the object it is. The objects
        they are addresses in join `places`."""
        program, word = self.analysis.program, self.analysis.pointer_size
        # What is written as one number holds an address if it is as wide as one.
        if whole.address % word or (whole.size in SCALARS and whole.size != word):
            return
        # A program that can be put anywhere lists where it keeps addresses.
        # ponytail: in any other, a number that is an address by chance is taken for one.
        # Ask for a second sign where a program at low addresses comes up.
        moves = bool(program.meta("base")) and program.meta("format") == "elf"
        data = self.started(whole)
        for at in range(0, len(data) - word + 1, word):
            place = whole.address + at
            written = program.import_at(place)
            if written is not None:
                self.called.setdefault(written, set())
            elif not moves or program.is_patched(place):
                written = self.pointer_to(self.number(data[at : at + word]), places)
            if written is not None:
                yield at, self.length.of(f"(uint{8 * word}_t){written}")

    def pointer_to(self, target: int, places: list[int]) -> str | None:
        """What is at an address, as C writes it: a function, a text or a place in an object;
        None where the program has no memory."""
        whole = ended_at(self.analysis, target) or object_at(self.analysis, target)
        if whole is None:
            return None
        program = self.analysis.program
        function = program.function_at(program.call_target(target))
        if function is not None:
            name = self.spelled(function.name)
            self.called.setdefault(name, set())
            return name
        known = Addresses(program, lambda address: object_at(self.analysis, address))
        text = known.text(target, program.name_at(target) is not None)
        if text is not None:
            return quote(text)
        places.append(whole.address)
        start = f"{'&' if whole.size in SCALARS else ''}{self.spelled(whole.name)}"
        return start if target == whole.address else f"{start} + {target - whole.address}"

    # The global objects

    def as_borrowed(self, pieces: list[Piece]) -> list[Piece]:
        """A text with the numbers a library has used as its headers declare them."""
        numbers = {
            name: (one.type, size)
            for name, one in self.declared.items()
            if (size := self.borrowed[name].size) in SCALARS
        }
        return tokens(elements.borrowed(pieces, numbers)) if numbers else pieces

    def number(self, data: bytes) -> int:
        bigendian = self.analysis.language.default_space.bigendian
        return int.from_bytes(data, "big" if bigendian else "little")

    def kinds(
        self, texts: Iterable[list[Piece]], guards: dict[str, Global]
    ) -> dict[str, tuple[str, int]]:
        """The type of what each object holds, and how many of them there are: 0 for one
        that is no array."""
        sizes = {name: whole.size for name, whole in self.objects.items()}
        numbers = {name for name, size in sizes.items() if size in SCALARS} | self.copies
        settled = elements.settle(texts, sizes, numbers)
        kinds = {name: self.fitting(name, *kind) for name, kind in settled.items()}
        for name, guard in guards.items():
            if guard.guard == ATOMIC and name in numbers:
                kinds[name] = f"_Atomic uint{8 * sizes[name]}_t", 0
        return kinds

    def fitting(self, name: str, kind: str, count: int) -> tuple[str, int]:
        """The type of an object's elements and how many there are, once more: what it holds
        when the program starts has to be written as numbers of that type too."""
        whole, word = self.objects[name], self.analysis.pointer_size
        if self.held[name]:
            return f"uint{8 * word}_t", 0 if whole.size == word else -(-whole.size // word)
        if self.writable(kind, self.started(whole)):
            return kind, count
        numbers = {name} if whole.size in SCALARS else ()
        return elements.settle((), {name: whole.size}, numbers)[name]

    def writable(self, kind: str, data: bytes) -> bool:
        """Whether C has a constant for every number in `data`: it has none for an infinity,
        and what one of a library's own types looks like is not known."""
        if kind.removeprefix("_Atomic ") not in elements.WIDTH_OF:
            return not any(data)
        kind = kind.removeprefix("_Atomic ")
        bits = NUMBERS.get(kind, 0)
        parts = range(0, len(data) if bits else 0, elements.WIDTH_OF[kind])
        return all(decimal(self.number(data[at : at + bits // 8]), bits) for at in parts)

    def guards(self, shared: list[Global]) -> dict[str, Global]:
        """What more than one thread shares of the global objects, by their names."""
        found: dict[str, Global] = {}
        for place in shared:
            whole = object_at(self.analysis, place.address) if place.guard != THREAD else None
            if whole is not None:
                found.setdefault(self.spelled(whole.name), place)
        return found

    def definitions(
        self, kinds: dict[str, tuple[str, int]], guards: dict[str, Global]
    ) -> Iterator[str]:
        """The lines that make the global objects, with what is in them at the start."""
        declared = {}
        for name, (kind, count) in kinds.items():
            qualifier = guards[name].qualifier if name in guards else ""
            if name in self.copies:
                declared[name] = f"{thread_local(self.target)} {kind} {name}"
            elif kind[-1] == "*":
                # It is the pointer that is shared, not what it points at.
                declared[name] = f"{kind}{qualifier}{name}"
            else:
                declared[name] = f"{qualifier}{kind} {name}" + (f"[{count}]" if count else "")
        # What an object points at has to be known before it.
        made: set[str] = set()
        later: set[str] = set()
        for name in kinds:
            made.add(name)
            later |= self.pointed(name) - made
        for name in kinds:
            if name in later:
                yield f"extern {declared[name]};"
        for name, (kind, count) in kinds.items():
            values = self.contents(name, kind.removeprefix("_Atomic "), count)
            line = _wrapped(declared[name], values, bool(count))
            yield f"{line} /* {in_comment(guards[name].note)} */" if name in guards else line

    def started(self, whole: Object) -> bytes:
        """What an object holds when the program starts, without most of the zeros it may
        end in, as an array can be larger than there is memory for."""
        program = self.analysis.program
        # No number is wider than this, so none is cut.
        size = -(-program.filled(whole.address, whole.size) // 16) * 16
        return program.read(whole.address, min(whole.size, size))

    def pointed(self, name: str) -> set[str]:
        """The names in the addresses an object holds."""
        found = [piece for text in self.held[name].values() for piece in tokens(text)]
        return {piece for kind, piece in found if kind == "IDENT"}

    def contents(self, name: str, kind: str, count: int) -> list[str]:
        """What an object holds when the program starts, as C writes each number of it, or
        the text it is. Nothing for zeros."""
        whole, held = self.objects[name], self.held[name]
        data = self.started(whole)
        if not any(data) and not held:
            return []
        width = elements.WIDTH_OF[kind]
        text = data.rstrip(b"\0").decode("latin-1")
        if width == 1 and count and text.isascii() and readable(text):
            return [quote(text)]
        written = []
        for at in range(0, len(data), width):
            value = self.number(data[at : at + width].ljust(width, b"\0"))
            if at in held:
                written.append(held[at])
            elif kind in NUMBERS:
                bits = NUMBERS[kind]
                digits = decimal(value & (1 << bits) - 1, bits) or "0.0"
                written.append(real_number(digits, bits) if bits > 64 else digits)
            else:
                written.append(c_literal(value, 8 * width, signed=kind[0] not in "ub"))
        while len(written) > 1 and written[-1] in ("0", "0.0", "0.0L"):
            written.pop()
        return written

    # What else the texts take for granted

    def library(self) -> list[Function]:
        """The library functions the program calls or points at."""
        known = interfaces().functions
        return [known[name] for name in self.called if name in known and name not in self.own]

    def included(self) -> list[str]:
        """The headers that say what the library functions the program uses take and give:
        C's own by name, then each other library's in the order it needs them."""
        named = {"stdint.h", "stdbool.h"}
        named |= {STANDARD[name] for name in self.standard if name in STANDARD}
        named |= {
            header
            for name in self.called
            for start, header in GENERIC.items()
            if name.startswith(start)
        }
        named |= {header for variable in self.declared.values() for header in variable.headers}
        others: dict[str, None] = {}
        for described in self.library():
            if described.library == "libc":
                named |= set(described.headers)
            else:
                others |= dict.fromkeys(described.headers)
        return [*sorted(named - others.keys()), *others]

    def headers(self) -> str:
        lines = [f"#include <{name}>" for name in self.included()]
        needs = {one.needs for one in (*self.library(), *self.declared.values())}
        # A C++ compiler defines it by itself.
        if self.target.language == "c" and "gnu" in needs:
            lines.insert(0, "#define _GNU_SOURCE")
        return "\n".join(lines)

    def unknown_variables(self) -> Iterator[str]:
        """The variables of a library that no known header has, by how many bytes each is."""
        for name in sorted(self.borrowed.keys() - self.declared.keys()):
            size = self.borrowed[name].size
            yield f"uint{8 * size}_t {name}" if size in SCALARS else f"uint8_t {name}[{size}]"

    def declarations(self, pieces: dict[int, list[Piece]]) -> Iterator[str]:
        """A declaration of each function that no header shows, of each that nothing is known
        of but how it is called, and of each that is named before it is defined."""
        known = interfaces().functions
        outside = 'extern "C"' if self.target.language == "c++" else "extern"
        for described in self.library():
            if described.needs == "checked":
                yield f"{outside} {described.declaration};"
        yield from (f"{outside} {variable};" for variable in self.unknown_variables())
        # Of a name that is not called, only the program tells whether it is a function's.
        functions = {self.spelled(one.name) for one in self.analysis.program.functions()}
        for name in sorted(self.called.keys() - self.own.keys() - known.keys()):
            counts = self.called[name]
            if not counts and name not in functions:
                continue
            if is_defined(name) or name.startswith(BUILT_IN):
                continue
            # What is passed at some calls only is left open.
            taken = ["uint64_t"] * min(counts, default=0) + ["..."] * (len(counts) > 1)
            yield f"{outside} uint64_t {name}({', '.join(taken) or 'void'});"
        for entry in sorted(self.early(pieces)):
            yield f"{_heading(self.texts[entry])};"

    def early(self, pieces: dict[int, list[Piece]]) -> set[int]:
        """The functions that are named before they are defined."""
        found = {
            self.own[piece]
            for entry, listed in pieces.items()
            for kind, piece in listed
            if kind == "IDENT" and self.own.get(piece, -1) > entry
        }
        # The objects stand before all functions.
        found |= {
            self.own[n] for name in self.objects for n in self.pointed(name) & self.own.keys()
        }
        # What was taken out of a function stands before it, and may call it.
        for entry, text in self.texts.items():
            *before, whole = functions(text)
            if any(("IDENT", defined_name(whole)) in tokens(one) for one in before):
                found.add(entry)
        return found


def _structures(text: str) -> tuple[list[str], str]:
    """The structures a function's text declares before the function, and the rest of it."""
    found = []
    while text.startswith("struct "):
        block, _, text = text.partition("};\n\n")
        found.append(f"{block}}};\n")
    return found, text


def _arguments(pieces: list[Piece], at: int) -> int:
    """How many arguments are between the bracket at `at` and the one that closes it."""
    depth, commas = 0, 0
    filled = False
    for kind, piece in pieces[at:]:
        depth += (piece in ("(", "{", "[")) - (piece in (")", "}", "]"))
        if not depth:
            break
        commas += piece == "," and depth == 1
        filled |= depth > 1 or (kind != "SPACE" and piece != "(")
    return commas + filled


def _heading(text: str) -> str:
    """The line that says what the function a text is of takes and gives: all before its
    body."""
    out = []
    for kind, piece in tokens(functions(text)[-1]):
        if piece == "{":
            break
        out.append("" if kind == "COMMENT" else piece)
    return "".join(out).strip()


def _taken(heading: str) -> list[str]:
    """The types of what a function takes, by its first line."""
    listed = heading.partition("(")[2].removesuffix(")").split(",")
    named = [(one.strip(), one.split()[-1].lstrip("*")) for one in listed]
    return [kind for one, name in named if (kind := one.removesuffix(name).strip())]


def _is_allowed(heading: str) -> bool:
    """Whether the first line of `main` is one the language has."""
    kinds = _taken(heading)
    return heading.startswith("int ") and kinds == [*GIVEN.values()][: len(kinds)]


def _caller(heading: str) -> str:
    """The `main` the language asks for. It hands what the system gives it to the program's
    own, whose first line is `heading`."""
    given, passed = [*GIVEN], []
    for kind in _taken(heading):
        # The system puts none of the three where a floating-point number is looked for.
        passed.append("0" if kind in REALS or not given else f"({kind}){given.pop(0)}")
    used = [
        f"{kind} {name}".replace("* ", "*") for name, kind in GIVEN.items() if name not in given
    ]
    call = f"{OWN_MAIN}({', '.join(passed)});"
    body = f"{call}\n{INDENT}return 0;" if heading.startswith("void ") else f"return {call}"
    return f"int main({', '.join(used) or 'void'})\n{{\n{INDENT}{body}\n}}\n"


def _wrapped(declared: str, values: list[str], listed: bool) -> str:
    """The definition of an object, over several lines where one would be too long."""
    if not values:
        return f"{declared};"
    if not listed or values[0][0] == '"':
        return f"{declared} = {values[0]};"
    whole = f"{declared} = {{{', '.join(values)}}};"
    if len(whole) <= WIDTH:
        return whole
    lines = [INDENT]
    for value in values:
        if len(lines[-1]) + len(value) + 1 > WIDTH:
            lines.append(INDENT)
        lines[-1] += f"{value}, "
    inner = "\n".join(line.rstrip() for line in lines)
    return f"{declared} = {{\n{inner.removesuffix(',')}\n}};"

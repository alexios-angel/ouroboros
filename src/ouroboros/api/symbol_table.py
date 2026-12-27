"""Ghidra's symbol table over `ouro`'s: which names a place and a function have, which of them is
the primary one, the names Ghidra makes for places that keep none, and the names it refuses.
"""

from __future__ import annotations

import unicodedata
import weakref
from collections.abc import Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ouroboros.api.ghidra.errors import (
    AddressFormatException,
    DuplicateNameException,
    InvalidInputException,
)
from ouroboros.api.ghidra.offsets import parse_offset
from ouroboros.api.java import IllegalArgumentException, UnsupportedOperationException
from ouroboros.db.program import LIBRARY, Function, ProgramDB, Xref
from ouroboros.sleigh.language import Space

if TYPE_CHECKING:
    from ouroboros.api.flat import FlatProgramAPI

# The kinds of character Ghidra refuses in a name, by their Unicode categories: blanks,
# marks, controls, and what is no character.
UNNAMEABLE = frozenset({"Zs", "Mc", "Cc", "Me", "Cf", "Zl", "Mn", "Zp", "Co", "Cs", "Cn"})
LONGEST_NAME = 2000


def validate_name(name: str | None) -> str:
    """Refuses a name as Ghidra's `SymbolUtilities.validateName` does, in its words, and
    gives back one it takes. Java measures a name in UTF-16 units."""
    if name is None:
        raise InvalidInputException("Symbol name can't be null")
    if not name:
        raise InvalidInputException("Symbol name can't be empty string")
    length = len(name.encode("utf-16-le", "surrogatepass")) // 2
    if length > LONGEST_NAME:
        raise InvalidInputException(
            f"Symbol name exceeds maximum length of {LONGEST_NAME}, length={length}"
        )
    if any(unicodedata.category(one) in UNNAMEABLE for one in name):
        raise InvalidInputException(f"Symbol name contains invalid characters: {name}")
    return name


def java_blank(text: str) -> bool:
    """Whether Java's `StringUtils.isBlank` calls `text` blank: empty, or white space only,
    as `Character.isWhitespace` has it."""
    return all(
        one in "\t\n\x0b\x0c\r\x1c\x1d\x1e\x1f"
        or (unicodedata.category(one) in ("Zs", "Zl", "Zp") and one not in "\xa0\u2007\u202f")
        for one in text
    )


def dynamic_place(name: str, space: Space) -> int | None:
    """The place a name of the form Ghidra makes for one stands for, as Ghidra's
    `parseDynamicName` reads it: the part after its last `_`, of four characters or more,
    read as an address of `space`; None for a name that starts with `_`, has no `_`, or
    gives no address."""
    # Java's `split` leaves out the empty parts at the end.
    pieces = name.rstrip("_").split("_")
    if name.startswith("_") or len(pieces) < 2 or len(pieces[-1]) < 4:
        return None
    # ponytail: a middle part naming another of Ghidra's spaces (`LAB_register_0010`) is read
    # in `space`, the only one `ouro` names places in.
    try:
        return parse_offset(pieces[-1], space)
    except AddressFormatException:
        return None


def reserved(name: str, space: Space) -> bool:
    """Whether Ghidra keeps `name` for the names it makes for places
    (`SymbolUtilities.isReservedDynamicLabelName`): one of their prefixes, then a place
    (`dynamic_place`). Ghidra keeps the label prefixes of its data types (`DWORD_`) too,
    which `ouro` has not."""
    return name.startswith(PREFIXES) and dynamic_place(name, space) is not None


def in_global(namespace: object) -> None:
    """Refuse a namespace other than the global one, the only one `ouro` keeps symbols in;
    Ghidra keeps a function's parameters, locals and labels in the function's own."""
    is_global = getattr(namespace, "isGlobal", None)
    if namespace is not None and not (callable(is_global) and is_global()):
        raise UnsupportedOperationException(
            f"ouro keeps every symbol in the global namespace, so none in {namespace}"
        )


def comes_back(program: ProgramDB, xref: Xref) -> bool:
    """Whether a reference is a call's to where the call comes back."""
    call = program.instruction_at(xref.source) if xref.kind == "data" else None
    if call is None or "c" not in call.flow.lower():
        return False
    return call.address + call.length == xref.target


def ghidras(program: ProgramDB, xrefs: Iterator[Xref]) -> list[Xref]:
    """The references of `xrefs` that Ghidra has. `ouro`'s disassembler notes a reference
    of a call to where the call comes back, from the address the call saves; Ghidra has
    none, so a script is not shown it."""
    return [xref for xref in xrefs if not comes_back(program, xref)]


# Where a name came from, as the `source` columns keep it, by Ghidra's name for it: a name
# from the file is `loader`, a script's `user`, and any other by Ghidra's name.
KEPT_AS = {"IMPORTED": "loader", "USER_DEFINED": "user"}
# Ghidra's names of the sources `ouro` keeps under its own: what the loader reads, from a
# file's symbols or its debugging records, and what a script gave.
SOURCES = {"loader": "IMPORTED", "dwarf": "IMPORTED", LIBRARY: "IMPORTED", "user": "USER_DEFINED"}
# How strongly each kind of reference names the place it goes to, by the levels Ghidra gives
# the types of reference (a tail call is a jump), and what a name Ghidra makes for a place
# starts with at each level.
LEVELS = {"data": 1, "slot": 1, "jump": 2, "tailcall": 2, "call": 3}
PREFIXES = ("UNK_", "DAT_", "LAB_", "SUB_", "UNK_", "EXT_", "FUN_")
# The level of the reference Ghidra keeps from outside to an entry point.
EXTERNAL = 5
# Where a walk over every place starts, going forward and going back.
LOWEST, HIGHEST = -(1 << 63), (1 << 63) - 1


@dataclass(slots=True, frozen=True)
class Symbol:
    """A symbol as Ghidra's symbol table holds it, as it stood when it was asked for: a label,
    kept as a row of `symbols` (`row`); a function's own symbol (`function`), numbered
    `serial`; or neither, the symbol Ghidra makes for a place something refers to that keeps
    none. `source` is Ghidra's name for where its name came from, and `order` places it
    among the symbols of its place, as Ghidra's IDs do."""

    address: int
    name: str
    source: str
    primary: bool
    function: bool = False
    row: int | None = None
    order: float = 0
    # Functions made with no label made between them fall in place by this, their order.
    serial: int = 0

    @property
    def dynamic(self) -> bool:
        return self.row is None and not self.function

    @property
    def key(self) -> tuple[bool, int] | None:
        """What makes a kept symbol the one it is, as Ghidra's ID does, which is never given
        twice: a function's number, or a label's row; None for a made one."""
        if self.function:
            return True, self.serial
        return None if self.row is None else (False, self.row)


@dataclass(slots=True, eq=False, weakref_slot=True)
class Held:
    """A symbol as a script holds it, one cell for every object of it, as Ghidra's cache
    gives each holder the one object of a symbol: a kept one (`key`), or the symbol made for
    `address`, which is deleted when a label or a function comes to its place
    (`SymbolTable.gone`) and becomes the label it is named to. One that is deleted answers
    as it last stood (`last`)."""

    address: int
    key: tuple[bool, int] | None = None
    deleted: bool = False
    last: Symbol | None = None


class SymbolTable:
    """Labels and functions as Ghidra's `SymbolTable` holds them, each a `Symbol`.

    `ouro` keeps a place's names as rows of `symbols` and a function's in `functions`; Ghidra
    keeps both in one table, and numbers each symbol once (`Symbol.key`). A function's own
    symbol is its place's primary one, falls among the labels there by when the function was
    made (`functions.made_after`), and is named as Ghidra names it (`function_name`). The
    label the analysis made a function from stays a row of its name, and is the function's
    symbol, as Ghidra makes that label into the function's; one a script makes a function
    from goes (`FlatProgramAPI._make_function`). Elsewhere the primary symbol is the label a
    script made so (`symbols.is_primary`), else the first made. A place something refers to
    that keeps no symbol has one made for it, as Ghidra's dynamic symbols are. Every object
    of a symbol a script holds shares one cell (`Held`), as each holder of Ghidra's has the
    one object its cache gives. What changes them follows the Ghidra code each docstring
    names."""

    def __init__(self, api: FlatProgramAPI) -> None:
        self.api = api
        self.program = api.program
        # The cells of the made symbols a script holds, by place, and of the kept ones.
        self.held: dict[int, Held] = {}
        self.cells: weakref.WeakValueDictionary[tuple[bool, int], Held] = (
            weakref.WeakValueDictionary()
        )

    def function_source(self, function: Function) -> str:
        """Where a function's name came from, by Ghidra's name for it. Where that is not kept
        (a file made before it was, or a name the analysis gave since), the name says it:
        `DEFAULT` for the name Ghidra makes, else where a label of the name there came from,
        else the analysis."""
        if function.source is not None:
            return SOURCES.get(function.source, function.source)
        if function.name == f"FUN_{function.entry:08x}":
            return "DEFAULT"
        row = self.program.execute(
            "SELECT source FROM symbols WHERE address = ? AND name = ? ORDER BY id",
            (function.entry, function.name),
        ).fetchone()
        return "ANALYSIS" if row is None else SOURCES.get(row[0], row[0])

    def thunked(self, entry: int) -> Function | None:
        """The function the one at `entry` passes control straight on to: by its code, as
        Ghidra finds where a thunk goes, else by the name `ouro`'s analysis kept for an
        import stub or a trampoline."""
        target = self.api.passes_to(entry)
        found = None if target is None else self.program.function_at(target)
        function = self.program.function_at(entry)
        if found is None and function is not None and function.thunk is not None:
            found = self.program.function_named(function.thunk)
        return None if found is None or found.entry == entry else found

    def function_name(self, function: Function) -> str:
        """A function's name as its symbol has it in Ghidra (`FunctionSymbol.doGetName`): a
        thunk with no name of its own goes by the name of the function at the end of its
        chain, with `thunk_` before it where that has none either."""
        found, seen = function, {function.entry}
        while self.function_source(found) == "DEFAULT":
            after = self.thunked(found.entry)
            if after is None or after.entry in seen:
                break
            found = after
            seen.add(after.entry)
        # The chain ends at a function that is no thunk, or where it would close a ring,
        # which Ghidra does not let be made.
        if found is not function and self.function_source(found) == "DEFAULT":
            return f"thunk_{found.name}"
        return found.name

    def kept(self, address: int) -> list[Symbol]:
        """The symbols kept at `address`, in the order they were made. A name kept twice
        there, as the loader keeps one two tables of a file give, is one symbol, as a place
        has one symbol of a name in Ghidra; what changes it changes each of its rows."""
        function = self.program.function_at(address)
        unique: dict[str, tuple[int, str, str, int]] = {}
        for row in self.program.execute(
            "SELECT id, name, source, is_primary FROM symbols WHERE address = ? ORDER BY id",
            (address,),
        ):
            unique.setdefault(row[1], row)
        rows = list(unique.values())
        found: list[Symbol] = []
        first = None
        if function is not None:
            source = self.function_source(function)
            if source != "DEFAULT":
                # The label the analysis made the function from is the function's symbol.
                rows = [row for row in rows if row[1] != function.name]
            name, order = self.function_name(function), function.made_after + 0.5
            found.append(Symbol(address, name, source, True, True, None, order, function.symbol))
        elif rows:
            first = max(rows, key=lambda row: (row[3], -row[0]))[0]
        found += (
            Symbol(address, name, SOURCES.get(kept, kept), row == first, False, row, row)
            for row, name, kept, _ in rows
        )
        return sorted(found, key=lambda symbol: (symbol.order, symbol.serial))

    def made(self, address: int, held: bool = False) -> Symbol | None:
        """The symbol Ghidra makes for `address`, a place that keeps none, where something
        refers to it (`SymbolUtilities.getDynamicName`): named by the strongest reference to
        it, an entry point's from outside being the strongest of all, and by the instruction
        there, if any. One a script holds (`held`) is named so where nothing refers to its
        place now too, and by `FUN_` at a function's entry."""
        found = ghidras(self.program, self.program.xrefs_to(address))
        levels = [LEVELS.get(xref.kind, 0) for xref in found]
        if self.is_entry(address):
            levels.append(EXTERNAL)
        level = max(levels, default=None)
        if level is None and not held:
            return None
        level = level or 0
        instruction = self.program.instruction_containing(address)
        if instruction is None:
            name = f"{PREFIXES[level]}{address:08x}"
        elif instruction.address == address:
            if self.program.function_at(address) is not None:
                prefix = "FUN_"
            else:
                prefix = {3: "SUB_", EXTERNAL: "EXT_"}.get(level, "LAB_")
            name = f"{prefix}{address:08x}"
        else:
            start, apart = instruction.address, address - instruction.address
            named = self.primary(start)
            base = f"LAB_{start:08x}" if named is None or named.dynamic else named.name
            name = f"{base}+{apart if apart < 10 else hex(apart)}"
        return Symbol(address, name, "DEFAULT", True)

    def at(self, address: int) -> list[Symbol]:
        """The symbols at `address` as Ghidra's `getSymbols(address)` gives them: those kept,
        with the primary one swapped into the first place; else the one made for it."""
        found = self.kept(address)
        if not found:
            made = self.made(address)
            return [] if made is None else [made]
        first = next(index for index, symbol in enumerate(found) if symbol.primary)
        found[0], found[first] = found[first], found[0]
        return found

    def primary(self, address: int) -> Symbol | None:
        return next(iter(self.at(address)), None)

    def is_entry(self, address: int) -> bool:
        """Whether `address` is an entry point of the program."""
        found = self.program.execute("SELECT 1 FROM entries WHERE address = ?", (address,))
        return found.fetchone() is not None

    def has(self, address: int) -> bool:
        """Whether a symbol is kept at `address`, or something refers to it, as from outside
        to an entry point."""
        return bool(
            self.kept(address)
            or self.is_entry(address)
            or ghidras(self.program, self.program.xrefs_to(address))
        )

    def count(self) -> int:
        """How many symbols are kept: the labels, but for rows the analysis made functions
        from, and the functions."""
        (count,) = self.program.execute(
            "SELECT (SELECT count(*) FROM (SELECT DISTINCT address, name FROM symbols"
            " WHERE NOT EXISTS (SELECT 1 FROM functions"
            " WHERE entry = symbols.address AND name = symbols.name AND coalesce(source,"
            " CASE WHEN name = printf('FUN_%08x', entry) THEN 'DEFAULT' END, '') != 'DEFAULT')))"
            " + (SELECT count(*) FROM functions)"
        ).fetchone()
        return count

    def _named(self, name: str) -> list[Symbol]:
        """The symbols kept with `name`, in the order they were made. A function with no name
        of its own has none, as in Ghidra, and goes by a name Ghidra makes, by which it is
        found as a made symbol is."""
        places = self.program.execute(
            "SELECT address FROM symbols WHERE name = ?"
            " UNION SELECT entry FROM functions WHERE name = ?",
            (name, name),
        ).fetchall()
        found = [
            one
            for (address,) in places
            for one in self.kept(address)
            if one.name == name and one.source != "DEFAULT"
        ]
        return sorted(found, key=lambda symbol: (symbol.order, symbol.serial))

    def by_made_name(self, name: str) -> Symbol | None:
        """The symbol a name Ghidra makes stands for (`getSymbolForDynamicName`): the primary
        one of the place the name gives (`dynamic_place`), where its name is Ghidra's, and is
        this."""
        address = dynamic_place(name, self.api.analysis.language.default_space)
        primary = None if address is None or address > HIGHEST else self.primary(address)
        if primary is None or primary.source != "DEFAULT" or primary.name != name:
            return None
        return primary

    def named(self, name: str) -> list[Symbol]:
        """The symbols with `name`, as Ghidra's `getSymbols(name)` gives them: those kept,
        in the order they were made; else the one made with the name."""
        found = self._named(name)
        made = None if found else self.by_made_name(name)
        return found if made is None else [made]

    def named_in(self, name: str) -> list[Symbol]:
        """The symbols with `name` in the one namespace `ouro` has, as Ghidra's
        `getSymbols(name, namespace)` gives them: those kept, in the order of their places,
        and the one made with the name."""
        found = sorted(self._named(name), key=lambda symbol: (symbol.address, symbol.order))
        made = self.by_made_name(name)
        return found if made is None else [*found, made]

    def in_namespace(self, ident: int) -> list[Symbol]:
        """The symbols of the namespace with the ID `ident`, as Ghidra's `getSymbols(long)`
        gives them: of the global one, `0`, every symbol kept, in the order they were made,
        but for thunks with no name of their own; of any other, none."""
        if ident != 0:
            return []
        places = self.program.execute(
            "SELECT address FROM symbols UNION SELECT entry FROM functions"
        ).fetchall()
        found = [
            one
            for (address,) in places
            for one in self.kept(address)
            if not (one.function and one.source == "DEFAULT" and self.thunked(address))
        ]
        return sorted(found, key=lambda symbol: (symbol.order, symbol.serial))

    def symbol(self, name: str, address: int) -> Symbol | None:
        """The symbol named `name` at `address`, as Ghidra's `getSymbol` finds it: one kept
        with that name, which a function with no name of its own is not, else the one made
        with it."""
        found = next(
            (one for one in self.kept(address) if one.name == name and one.source != "DEFAULT"),
            None,
        )
        if found is None:
            made = self.by_made_name(name)
            found = made if made is not None and made.address == address else None
        return found

    def walk(self, start: int | None = None, forward: bool = True) -> Iterator[Symbol]:
        """The symbols kept, by place and then in the order they were made, from `start` on,
        or back from it going back, each found when it is asked for (`kept_past`)."""
        address = (LOWEST if forward else HIGHEST) if start is None else start
        last: float | None = None
        while (one := self.kept_past(address, last, forward)) is not None:
            yield one
            address, last = one.address, one.order

    def kept_past(self, address: int, last: float | None, forward: bool) -> Symbol | None:
        """The first symbol kept past the one at `address` ordered `last`, or from `address`
        on where that is None, going forward or back, as Ghidra's walk of its address index
        finds it when it is asked: one made ahead of the walk is met, and one taken away
        ahead of it is not."""
        place: int | None = address
        while place is not None:
            found = self.kept(place)
            if not forward:
                found.reverse()
            ahead = [
                one
                for one in found
                if last is None or (one.order > last if forward else one.order < last)
            ]
            if ahead:
                return ahead[0]
            place, last = self._place_past(place, forward), None
        return None

    def _place_past(self, address: int, forward: bool) -> int | None:
        """The nearest place past `address`, or before it going back, that keeps a symbol."""
        pick, sign = ("min", ">") if forward else ("max", "<")
        (found,) = self.program.execute(
            f"SELECT {pick}(at) FROM (SELECT {pick}(address) AS at FROM symbols"
            f" WHERE address {sign} ?"
            f" UNION ALL SELECT {pick}(entry) FROM functions WHERE entry {sign} ?)",
            (address, address),
        ).fetchone()
        return found

    def walk_all(self) -> Iterator[Symbol]:
        """Every symbol, those made for places too, as Ghidra's `getAllSymbols(true)` gives
        them: the next symbol kept and the next made, each asked for again while there is
        none, and of the two the one at the lower place, a made one first."""
        real: Symbol | None = None
        dynamic: Symbol | None = None
        kept_at: tuple[int, float | None] = (LOWEST, None)
        made_at: int | None = None
        while True:
            if real is None:
                real = self.kept_past(*kept_at, True)
            if dynamic is None:
                dynamic = self._made_past(made_at)
            if dynamic is not None and (real is None or dynamic.address <= real.address):
                one, dynamic, made_at = dynamic, None, dynamic.address
            elif real is not None:
                one, real, kept_at = real, None, (real.address, real.order)
            else:
                return
            yield one

    def _made_past(self, address: int | None) -> Symbol | None:
        """The first made symbol of a place something refers to, an entry point too, past
        `address`, or from the lowest where that is None, each place found when it is asked
        for."""
        sign, at = (">=", LOWEST) if address is None else (">", address)
        while True:
            (place,) = self.program.execute(
                f"SELECT min(at) FROM (SELECT min(target) AS at FROM xrefs WHERE target {sign} ?"
                f" UNION ALL SELECT min(address) FROM entries WHERE address {sign} ?)",
                (at, at),
            ).fetchone()
            if place is None:
                return None
            primary = self.primary(place)
            if primary is not None and primary.dynamic:
                return primary
            sign, at = ">", place

    # A symbol a script holds

    def hold(self, symbol: Symbol) -> Held:
        """The cell a script holds `symbol` in, as Ghidra's cache gives its object back: a
        kept one's while any object of it is held; a made one's while it is neither deleted
        nor named."""
        if symbol.key is not None:
            cell = self.cells.get(symbol.key)
            if cell is None:
                cell = Held(symbol.address, symbol.key, last=symbol)
                self.cells[symbol.key] = cell
            return cell
        cell = self.held.get(symbol.address)
        if cell is None or cell.deleted or cell.key is not None:
            cell = Held(symbol.address)
            self.held[symbol.address] = cell
        return cell

    def look(self, cell: Held) -> Symbol | None:
        """The symbol a script holds in `cell` as it is now; None once it is deleted, after
        which it answers as it last stood."""
        if cell.key is None:
            return None if self.gone(cell) else self.made(cell.address, held=True)
        if not cell.deleted:
            now = next((one for one in self.kept(cell.address) if one.key == cell.key), None)
            if now is None:
                cell.deleted = True
            else:
                cell.last = now
        return None if cell.deleted else cell.last

    def keep(self, cell: Held, symbol: Symbol) -> None:
        """A made symbol a script holds in `cell`, named: the cell is the label's now."""
        cell.key, cell.last = symbol.key, symbol
        if symbol.key is not None:
            self.cells[symbol.key] = cell

    def forget(self, address: int, name: str | None = None) -> None:
        """Note how the label named `name` at `address` stands as it goes, or the function's
        symbol there where `name` is None: an object of it a script holds answers so once
        it is deleted."""
        for one in self.kept(address):
            meant = one.function if name is None else not one.function and one.name == name
            cell = self.cells.get(one.key) if meant and one.key is not None else None
            if cell is not None:
                cell.last, cell.deleted = one, True

    def unmake(self, address: int) -> None:
        """Delete the made symbol a script holds for `address` where it is the place's primary
        symbol, as Ghidra does when a label or a function comes there
        (`deleteDynamicSymbol`)."""
        cell = self.held.get(address)
        if cell is not None and not self.kept(address) and self.made(address) is not None:
            cell.deleted = True

    def gone(self, cell: Held) -> bool:
        """Whether a made symbol a script holds is deleted. A label or a function kept at its
        place now came there since, which deleted it, as in Ghidra, whatever made it."""
        if not cell.deleted and self.kept(cell.address):
            cell.deleted = True
        return cell.deleted

    # Changes

    def add(self, address: int, name: str, source: str) -> int:
        """A new label's row, numbered after every symbol made so far, a function's too."""
        row = self.program.execute(
            "INSERT INTO symbols (address, name, kind, source) VALUES (?, ?, 'label', ?)",
            (address, name, KEPT_AS.get(source, source)),
        ).lastrowid
        assert row is not None
        return row

    def mark(self, address: int, row: int | None) -> None:
        """Make the label kept as `row` its place's primary one."""
        if row is not None:
            self.program.execute(
                "UPDATE symbols SET is_primary = (id = ?) WHERE address = ?", (row, address)
            )

    @staticmethod
    def settled(entry: int, name: str | None, source: str) -> tuple[str, str]:
        """A function's new name and where it came from, as Ghidra's function symbol settles
        them: no name, or the name Ghidra makes, is that name from `DEFAULT`; `DEFAULT` gives
        any other name the analysis's."""
        made = f"FUN_{entry:08x}"
        if not name or name == made:
            return made, "DEFAULT"
        return name, "ANALYSIS" if source == "DEFAULT" else source

    def rename_function(self, entry: int, name: str | None, source: str) -> None:
        """Rename the function at `entry` (`settled`), as Ghidra renames a function's symbol:
        the label the analysis made it from goes with its old name."""
        function = self.program.function_at(entry)
        if function is None:
            return
        name, source = self.settled(entry, name, source)
        if self.function_source(function) != "DEFAULT":
            self.program.execute(
                "DELETE FROM symbols WHERE address = ? AND name = ?", (entry, function.name)
            )
        self.program.rename_function(entry, name, KEPT_AS.get(source, source))

    def own(self, address: int) -> Symbol | None:
        """The symbol of the function at `address`."""
        return next((one for one in self.kept(address) if one.function), None)

    def rename_label(self, symbol: Symbol, name: str | None, source: str) -> Symbol:
        """A label given a name, as Ghidra's `setName` of one does: `DEFAULT` is the
        analysis's; a name Ghidra refuses, or one a symbol there already has, is refused in its
        words; a made symbol named becomes a label kept at its place."""
        name = validate_name(name)
        if name == symbol.name:
            return symbol
        if self.symbol(name, symbol.address) is not None:
            raise DuplicateNameException(f"A symbol named {name} already exists at this address!")
        kept = KEPT_AS.get(source, source) if source != "DEFAULT" else "ANALYSIS"
        if symbol.row is None:
            row = self.add(symbol.address, name, kept)
        else:
            row = symbol.row
            self.program.execute(
                "UPDATE symbols SET name = ?, source = ? WHERE address = ? AND name = ?",
                (name, kept, symbol.address, symbol.name),
            )
        return next(one for one in self.kept(symbol.address) if one.row == row)

    def create_label(self, address: int, name: str | None, source: str) -> Symbol:
        """A label made as Ghidra's `createLabel` makes one: the symbol of that name already
        there; else the function there renamed, where it has no name of its own, which keeps
        a name it goes by already; else a new label, the primary one where its place has
        none. A source or a name Ghidra refuses is refused in its words."""
        if source == "DEFAULT":
            raise IllegalArgumentException(
                f"Can't set source to DEFAULT for symbol '{name}' since it is a Label symbol type."
            )
        name = validate_name(name)
        found = self.symbol(name, address)
        if found is not None:
            return found
        function = self.program.function_at(address)
        if function is not None and self.function_source(function) == "DEFAULT":
            if self.function_name(function) != name:
                self.rename_function(address, name, source)
            renamed = self.own(address)
            assert renamed is not None
            return renamed
        self.unmake(address)
        row = self.add(address, name, source)
        return next(one for one in self.kept(address) if one.row == row)

    def make_primary(self, address: int, name: str) -> Symbol | None:
        """The symbol named `name` at `address` made its place's primary one, as Ghidra's
        `SetLabelPrimaryCmd` does. Where a function's symbol is the primary one, the label
        goes and the function takes its name instead, and keeps its old one as a label where
        neither is Ghidra's. None where the command fails, as where that old name is one
        Ghidra refuses as a label, after the function has taken the new one, as in Ghidra."""
        old, symbol = self.primary(address), self.symbol(name, address)
        if old is None or symbol is None:
            return None
        if not old.function:
            return self.symbol(name, address) if self.set_primary(symbol) else None
        if symbol.function:
            return symbol
        self.drop(symbol)
        self.rename_function(address, name, symbol.source)
        renamed = self.own(address)
        assert renamed is not None
        if old.source != "DEFAULT" and renamed.source != "DEFAULT":
            try:
                self.create_label(address, old.name, old.source)
            except InvalidInputException:
                # Ghidra's command gives up here, and what it changed before stays.
                return None
        return renamed

    def set_primary(self, symbol: Symbol) -> bool:
        """Make a label its place's primary symbol, as Ghidra's `setPrimary` does: not where
        it is already, nor where a function's symbol is."""
        if symbol.row is None or symbol.primary:
            return False
        if self.program.function_at(symbol.address) is not None:
            return False
        self.mark(symbol.address, symbol.row)
        return True

    def delete(self, symbol: Symbol) -> bool:
        """Delete a label, as Ghidra's `delete` of one does: where it was its place's primary
        one, the last made of those left there is."""
        if symbol.row is None or not self.drop(symbol):
            return False
        left = self.kept(symbol.address)
        if symbol.primary and left:
            self.mark(symbol.address, left[-1].row)
        return True

    def remove(self, symbol: Symbol) -> bool:
        """Take a symbol away, as Ghidra's `removeSymbolSpecial` does: a label is deleted; a
        function's symbol takes the name of the first label made at its place, which goes,
        or else the name Ghidra makes, where it has another."""
        if not symbol.function:
            return self.delete(symbol)
        taken = next((one for one in self.kept(symbol.address) if not one.primary), None)
        if taken is None:
            if symbol.source == "DEFAULT":
                return False
            self.rename_function(symbol.address, None, "DEFAULT")
            return True
        self.drop(taken)
        self.rename_function(symbol.address, taken.name, taken.source)
        return True

    def drop(self, symbol: Symbol) -> bool:
        """Take a label's rows away; False where there were none. An object of it a script
        holds answers as the label last stood."""
        self.forget(symbol.address, symbol.name)
        gone = self.program.execute(
            "DELETE FROM symbols WHERE address = ? AND name = ?", (symbol.address, symbol.name)
        )
        return gone.rowcount > 0

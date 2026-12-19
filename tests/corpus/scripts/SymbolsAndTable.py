# Symbols and the symbol table, as a Python script for Ghidra sees them.
# @runtime PyGhidra
#
# Run unchanged by Ghidra's PyGhidra (tools/golden/dump_objects.py) and by `ouro headless`
# (tests/unit/test_objects.py), on tests.support.equate_sample loaded raw at 0x10000, for each
# language of tests.support.OBJECT_LANGUAGES; what it prints is its golden under
# tests/corpus/golden/objects/. Ghidra gives it the names ruff does not know.
# ruff: noqa: F821
from ghidra.program.model.symbol import SourceType, SymbolType
from ghidra.util.exception import DuplicateNameException, InvalidInputException
from java.lang import IllegalArgumentException, IllegalStateException


def show(*parts):
    print(" | ".join(str(part) for part in parts))


def told(symbol):
    """A symbol in words: its name, where it is, what it is, and how it came to be."""
    if symbol is None:
        return None
    parts = (
        symbol.getName(),
        symbol.getAddress(),
        symbol.getSymbolType(),
        symbol.getSource(),
        "primary" if symbol.isPrimary() else "not primary",
        "made" if symbol.isDynamic() else "kept",
    )
    return " ".join(str(part) for part in parts)


def names(symbols):
    return [str(symbol) for symbol in symbols]


def places(symbols):
    return [f"{symbol}@{symbol.getAddress()}" for symbol in symbols]


# At 0, a call of 0x20, a branch to 0x10 and a return; at 0x10, 0x20 and 0x30, code that
# returns a number; bytes that are no code between. Written for x86-64; x86-32 reads the
# same bytes the same way.
CODE = bytes.fromhex(
    "e81b000000"
    "7409"
    "c3"
    "cccccccccccccccc"
    "b801000000"
    "c3"
    "cccccccccccccccccccc"
    "b802000000"
    "c3"
    "cccccccccccccccccccc"
    "b803000000"
    "c3"
    "cccccccccc"
)
start = toAddr(0x30000)
createMemoryBlock("code", start, CODE, False)
disassemble(start)
disassemble(start.add(0x30))
table = currentProgram.getSymbolTable()
USER = SourceType.USER_DEFINED
# Where something refers to a place, Ghidra names it though it keeps no symbol there.
show("made", told(getSymbolAt(start.add(0x10))), told(getSymbolAt(start.add(0x20))))
show("none", getSymbolAt(start.add(0x05)), getSymbolAt(start.add(0x08)))
show("kept", table.getNumSymbols(), table.hasSymbol(start.add(0x10)), table.hasSymbol(start))
show("all", places(table.getAllSymbols(False)), places(table.getAllSymbols(True)))
# The first label at a place is its primary one, and a label asked for again is the one there.
loop = createLabel(start.add(0x10), "loop", False)
again = createLabel(start.add(0x10), "again", False)
show("labels", told(loop), told(again))
show("same", createLabel(start.add(0x10), "again", False) == again, again == loop)
show("at", names(table.getSymbols(start.add(0x10))), told(getSymbolAt(start.add(0x10))))
third = createLabel(start.add(0x10), "third", True)
show("made primary", names(table.getSymbols(start.add(0x10))), told(loop), told(third))
show("taken", removeSymbol(start.add(0x10), "third"), removeSymbol(start.add(0x10), "third"))
show("after", names(table.getSymbols(start.add(0x10))), told(again), told(loop))
# Labels at two places may have one name.
createLabel(start.add(0x08), "loop", False)
show("by name", places(table.getSymbols("loop")), places(getSymbols("loop", None)))
show("global", places(table.getGlobalSymbols("again")), places(table.getGlobalSymbols("none")))
show("one", told(table.getSymbol("again", start.add(0x10), None)))
show("not here", table.getSymbol("again", start, None))
# A function takes a label's name, and a default function a new label's.
createLabel(start.add(0x30), "first", False)
createLabel(start.add(0x30), "second", False)
three = createFunction(start.add(0x30), None)
show("promoted", three, names(table.getSymbols(start.add(0x30))))
show("its symbol", told(getSymbolAt(start.add(0x30))))
helper = createFunction(start.add(0x20), None)
show("function", told(getSymbolAt(start.add(0x20))), helper)
named = createLabel(start.add(0x20), "helper", False)
show("renamed", told(named), helper, names(table.getSymbols(start.add(0x20))))
assist = createLabel(start.add(0x20), "assist", False)
show("beside", names(table.getSymbols(start.add(0x20))), told(assist))
show("not primary", assist.setPrimary(), told(assist))
swapped = createLabel(start.add(0x20), "assist", True)
show("swapped", names(table.getSymbols(start.add(0x20))), told(swapped), helper)
show("old name", told(table.getSymbol("helper", start.add(0x20), None)))
# A function given a name takes the label of that name only.
given = createFunction(start.add(0x10), "loop")
show("given", given, names(table.getSymbols(start.add(0x10))), told(again))
# A symbol's own answers.
show(
    "words",
    again.getName(True),
    list(again.getPath()),
    again.getParentNamespace(),
    again.isGlobal(),
    again.isExternal(),
    again,
)
show("types", again.getSymbolType() == SymbolType.LABEL, SymbolType.FUNCTION, SymbolType.LABEL)
show("function type", getSymbolAt(start.add(0x20)).getSymbolType() == SymbolType.FUNCTION)
# Names given, refused and taken away.
again.setName("over", USER)
show("set", told(again), names(table.getSymbols(start.add(0x10))))
for name in ("loop", "bad name", ""):
    try:
        again.setName(name, USER)
        show("named", repr(name), told(again))
    except DuplicateNameException as error:
        show("not named", repr(name), "duplicate", error.getMessage())
    except InvalidInputException as error:
        show("not named", repr(name), "invalid", error.getMessage())
show("set primary", again.setPrimary(), told(again))
elsewhere = getSymbolAt(start.add(0x08))
show("deleted", elsewhere.delete(), getSymbolAt(start.add(0x08)), elsewhere.isDeleted())
show("made again", getSymbolAt(start.add(0x05)), told(getSymbolAt(start.add(0x10))))
# A function whose name is taken away takes the next label's, then the name Ghidra makes.
show("taken from", removeSymbol(start.add(0x30), "first"), three)
show("next", names(table.getSymbols(start.add(0x30))), told(getSymbolAt(start.add(0x30))))
show("taken again", removeSymbol(start.add(0x30), "second"), three)
show("made name", told(getSymbolAt(start.add(0x30))))
show("not taken", removeSymbol(start.add(0x30), "FUN_00030030"), removeSymbol(start, "x"))
# Walks over the table.
show("count", table.getNumSymbols())
show("forward", places(table.getSymbolIterator(True)))
show("backward", places(table.getSymbolIterator(False)))
show("from", places(table.getSymbolIterator(start.add(0x10), True)))
show("primaries", places(table.getPrimarySymbolIterator(True)))
show("everything", places(table.getAllSymbols(True)))
show("next", told(getSymbolAfter(start)), told(getSymbolAfter(start.add(0x10))))
show("previous", told(getSymbolBefore(start.add(0x20))), told(getSymbolBefore(start.add(0x10))))
show("label or function", places(table.getLabelOrFunctionSymbols("assist", None)))
# A symbol made for a place becomes a label when it is named; a deleted one is made again.
MORE = bytes.fromhex(
    "e80b000000"
    "7419"
    "c3"
    "cccccccccccccccc"
    "b804000000"
    "c3"
    "cccccccccccccccccccc"
    "b805000000"
    "c3"
    "cccccccccccccccccccc"
)
more = toAddr(0x31000)
createMemoryBlock("more", more, MORE, False)
disassemble(more)
made = getSymbolAt(more.add(0x10))
show("made named", told(made), made.setPrimary(), made.isDeleted())
made.setName("callee", USER)
show("made kept", told(made), told(getSymbolAt(more.add(0x10))), table.getNumSymbols())
jumped = getSymbolAt(more.add(0x20))
show("made deleted", jumped.delete(), jumped.isDeleted(), told(getSymbolAt(more.add(0x20))))
try:
    jumped.setName("x", SourceType.DEFAULT)
except IllegalArgumentException as error:
    show("default refused", error.getMessage())
# A function taken away leaves its name as the primary label, or, with the name Ghidra made,
# the last label made there as the primary one.
callee = createFunction(more.add(0x10), None)
createLabel(more.add(0x10), "side", False)
show("own symbol", told(callee.getSymbol()), names(table.getSymbols(more.add(0x10))))
removeFunction(callee)
show("restored", names(table.getSymbols(more.add(0x10))), told(getSymbolAt(more.add(0x10))))
for name in ("a1", "b1", "c1"):
    createLabel(more.add(0x20), name, False)
unnamed = createFunction(more.add(0x20), None)
unnamed.setName(None, USER)
show("unnamed", unnamed, names(table.getSymbols(more.add(0x20))))
removeFunction(unnamed)
show("last made", names(table.getSymbols(more.add(0x20))), told(getSymbolAt(more.add(0x20))))
# Two symbols of one name, labels from another source, and names a function may not have.
createLabel(more.add(0x08), "twice", False)
createLabel(more.add(0x09), "twice", False)
try:
    getSymbol("twice", None)
except IllegalStateException as error:
    show("twice", error.getMessage())
show("at named", told(getSymbolAt(more.add(0x08), "twice")), getSymbolAt(more.add(0x08), "x"))
show("analysed", told(table.createLabel(more.add(0x0A), "seen", SourceType.ANALYSIS)))
try:
    table.createLabel(more.add(0x0B), "nope", SourceType.DEFAULT)
except IllegalArgumentException as error:
    show("no default", error.getMessage())
show("bad function", createFunction(more.add(0x16), "bad name"))
# Taking away the only symbol of an entry point takes the entry point away.
first = createLabel(more, "begin", False)
addEntryPoint(more)
show("entry", first.isExternalEntryPoint(), table.isExternalEntryPoint(more))
show("entry gone", removeSymbol(more, "begin"), table.isExternalEntryPoint(more))
show("count again", table.getNumSymbols())

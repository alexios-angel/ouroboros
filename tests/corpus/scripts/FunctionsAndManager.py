# Functions and the function manager, as a Python script for Ghidra sees them.
# @runtime PyGhidra
#
# Run unchanged by Ghidra's PyGhidra (tools/golden/dump_objects.py) and by `ouro headless`
# (tests/unit/test_objects.py), on tests.support.equate_sample loaded raw at 0x10000, for each
# language of tests.support.OBJECT_LANGUAGES; what it prints is its golden under
# tests/corpus/golden/objects/. Ghidra gives it the names ruff does not know.
# ruff: noqa: F821
from ghidra.program.model.symbol import SourceType
from ghidra.util.exception import DuplicateNameException, InvalidInputException


def show(*parts):
    print(" | ".join(str(part) for part in parts))


# A `main` that calls `helper` on one way of a branch, `helper`, and jumps: to `helper`, to
# code no function holds yet, to the first jump, into `main`, to a byte only x86-32 takes for
# an instruction, and to `helper` after an instruction that does nothing; and a chain of two
# jumps to code no function holds. Written for x86-64; x86-32 reads the same bytes its own way.
CODE = bytes.fromhex(
    "55"
    "4889e5"
    "897dfc"
    "837dfc00"
    "7e07"
    "e80e000000"
    "eb05"
    "b800000000"
    "5d"
    "c3"
    "cccccccccc"
    "b82a000000"
    "c3"
    "cccc"
    "e9f3ffffff"
    "cccccc"
    "e903000000"
    "cccccc"
    "b807000000"
    "c3"
    "cccc"
    "e9e3ffffff"
    "cccccc"
    "e9c7ffffff"
    "cccccc"
    "e90f000000"
    "cccccc"
    "f30f1efa"
    "e9bfffffff"
    "cccccc"
    "06"
    "c3"
    "cccc"
    "e903000000"
    "cccccc"
    "e903000000"
    "cccccc"
    "b809000000"
    "c3"
)
start = toAddr(0x30000)
createMemoryBlock("code", start, CODE, False)
disassemble(start)
disassemble(start.add(0x28))
main = createFunction(start, "main")
helper = createFunction(start.add(0x20), "helper")
thunk = createFunction(start.add(0x28), None)
show("before", getFunctionAt(start.add(0x38)))
disassemble(start.add(0x30))
chained = createFunction(start.add(0x30), None)
for offset in (0x40, 0x48, 0x50, 0x58):
    disassemble(start.add(offset))
second, inside, outside, guarded = (
    createFunction(start.add(n), None) for n in (0x40, 0x48, 0x50, 0x58)
)
stub = createFunction(start.add(0x3E), None)
manager = currentProgram.getFunctionManager()
MADE = (main, helper, thunk, chained, getFunctionAt(start.add(0x38)), stub, second, inside, outside)
for function in (*MADE, guarded):
    show("function", function, function.getName(), function.getEntryPoint())
    show("body", function.getBody(), function.isThunk(), function.hasNoReturn())
show("count", manager.getFunctionCount())
show("forward", *manager.getFunctions(True))
show("backward", *manager.getFunctions(False))
show("from", *manager.getFunctions(start.add(0x21), True))
show("back from", *manager.getFunctions(start.add(0x21), False))
show("at", manager.getFunctionAt(start), manager.getFunctionAt(start.add(1)))
show("containing", manager.getFunctionContaining(start.add(0x14)))
show("not containing", manager.getFunctionContaining(start.add(0x1C)))
show("in a function", manager.isInFunction(start.add(0x1A)), manager.isInFunction(start.add(0x1B)))
show("called", *sorted(str(one) for one in main.getCalledFunctions(monitor)))
show("calling", *sorted(str(one) for one in helper.getCallingFunctions(monitor)))
show("thunked", thunk.getThunkedFunction(False), thunk.getThunkedFunction(True))
show("chained", chained.getThunkedFunction(False), chained.getThunkedFunction(True))
show(
    "second",
    second.getThunkedFunction(False).getEntryPoint(),
    second.getThunkedFunction(True).getEntryPoint(),
)
show("no stubs", *manager.getFunctionsNoStubs(True))
called = main.getCalledFunctions(monitor)
show("set", called.size(), called.isEmpty(), called.contains(helper), called.contains(main))
show("convention", main.getCallingConventionName(), helper.getCallingConventionName())
show("called set", main.getCalledFunctions(monitor), main.getCalledFunctions(None))
show("source", SourceType.USER_DEFINED, SourceType.DEFAULT.getDisplayString())
show("equal", main == getFunctionAt(start), main == helper)
show("hashed", hash(main) == hash(getFunctionAt(start)))
show("comment", main.getComment())
main.setComment("the first")
show("comment", main.getComment(), getPlateComment(start))
main.setComment(None)
show("comment", main.getComment(), getPlateComment(start))
main.setName("begin", SourceType.USER_DEFINED)
show("renamed", main, getFunction("begin"), getFunction("main"))
show(
    "flat", getFirstFunction(), getLastFunction(), getFunctionAfter(main), getFunctionBefore(helper)
)
createLabel(start, "alias", False)
USER, DEFAULT = SourceType.USER_DEFINED, SourceType.DEFAULT
NAMES = ["bad name", "", "work", "tab\tname", "alias", "custom", "custom"]
for name, source in [(name, USER) for name in NAMES] + [("anything", DEFAULT)]:
    try:
        main.setName(name, source)
        show("named", repr(name), source, main)
    # PyGhidra gives a Java class its whole name, so the kind is said in a word.
    except DuplicateNameException as error:
        show("not named", repr(name), "duplicate", error.getMessage())
    except InvalidInputException as error:
        show("not named", repr(name), "invalid", error.getMessage())
# A name is measured in UTF-16 units, as Java measures it.
for name in (None, "", "x" * 2001, "\U0001f600" * 1001, "\U0001f600" * 1000):
    try:
        createLabel(start.add(0x14), name, False)
        show("label", len(name))
    except InvalidInputException as error:
        show("no label", error.getMessage())
# A thunk given the name it goes by keeps following the function it passes to.
thunk.setName("helper", USER)
helper.setName("assist", USER)
show("follows", thunk, second, guarded)
# A thunk with a name of its own goes by it, and so does a thunk of it.
thunk.setName("trampoline", USER)
show("own name", thunk, second, thunk.isThunk())
removeFunction(guarded)
removeFunction(helper)
show("removed", getFunctionAt(start.add(0x20)), manager.getFunctionCount())
# A label with the name Ghidra makes for a function does not keep the function from it.
createLabel(start, "FUN_00030000", False)
main.setName(None, USER)
show("made again", main)
# Taking one kind of comment away leaves the others.
setEOLComment(start, "at the end")
main.setComment("on top")
main.setComment(None)
show("comments", main.getComment(), getEOLComment(start))
# From a function's entry, either way, the functions begin with that one.
show("from an entry", *manager.getFunctions(start.add(0x38), True))
show("back from an entry", *manager.getFunctions(start.add(0x38), False))
# A jump to a function is no call of it.
show("jumps call", chained.getCalledFunctions(monitor))
# A function at the first of a chain of jumps makes one at each, to its end.
disassemble(start.add(0x68))
show(
    "made along",
    createFunction(start.add(0x68), None),
    getFunctionAt(start.add(0x70)),
    getFunctionAt(start.add(0x78)),
)

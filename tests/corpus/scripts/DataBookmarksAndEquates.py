# Data, bookmarks and equates, as a Python script for Ghidra sees them.
# @runtime PyGhidra
#
# Run unchanged by Ghidra's PyGhidra (tools/golden/dump_objects.py) and by `ouro headless`
# (tests/unit/test_objects.py), on tests.support.equate_sample loaded raw at 0x10000, for each
# language of tests.support.OBJECT_LANGUAGES; what it prints is its golden under
# tests/corpus/golden/objects/. Ghidra gives it the names ruff does not know.
# ruff: noqa: F821
from ghidra.program.model.listing import Bookmark, Data
from ghidra.program.model.scalar import Scalar
from ghidra.program.model.symbol import Equate


def show(*parts):
    print(" | ".join(str(part) for part in parts))


BYTES = bytes.fromhex(
    "ff"  # 00: byte
    "80"  # 01: nothing
    "3412"  # 02: word
    "78563412"  # 04: dword
    "efcdab8967452301"  # 08: qword
    "0000c03f"  # 10: float 1.5
    "000000000000f83f"  # 14: double 1.5
    "41"  # 1c: char
    "000000"  # 1d
    "48656c6c6f00"  # 20: "Hello"
    "0000"  # 26
    "480069000000"  # 28: u"Hi"
    "0000"  # 2e
    "b805000000"  # 30: mov eax, 5
    "c3"  # 35: ret
    "0000"  # 36
    "cdcc8c3f"  # 38: float 1.1, which Java writes in fewer digits than its double
    "0080e03779c34143"  # 3c: double 1e16, which Java writes as 1.0E16
)
start = toAddr(0x30000)
createMemoryBlock("data", start, BYTES, False)
made = [
    createByte(start),
    createWord(start.add(2)),
    createDWord(start.add(4)),
    createQWord(start.add(8)),
    createFloat(start.add(0x10)),
    createDouble(start.add(0x14)),
    createChar(start.add(0x1C)),
    createAsciiString(start.add(0x20)),
    createUnicodeString(start.add(0x28)),
    createFloat(start.add(0x38)),
    createDouble(start.add(0x3C)),
]
listing = currentProgram.getListing()
undefined = listing.getDataAt(start.add(1))
for data in [*made, undefined]:
    kind = data.getDataType()
    value = data.getValue()
    show(
        data.getAddress(),
        data,
        data.getLength(),
        data.getMinAddress(),
        data.getMaxAddress(),
        isinstance(value, Scalar),
        value,
        kind.getName(),
        kind.getLength(),
        kind.getDisplayName(),
        kind.getPathName(),
        data.isDefined(),
        data.hasStringValue(),
        data.getDefaultValueRepresentation(),
        data.getMnemonicString(),
        list(data.getBytes()),
        data.isPointer(),
        data.isStructure(),
        data.isArray(),
        data.getNumComponents(),
        isinstance(data, Data),
    )

# The listing's data: at, defined at, containing and after an address, and every defined one.
show(
    "listing",
    listing.getDataAt(start.add(2)) == made[1],
    listing.getDefinedDataAt(start.add(1)),
    listing.getDefinedDataAt(start.add(4)),
    listing.getDataContaining(start.add(5)),
    listing.getDataAfter(start.add(4)),
    listing.getDataBefore(start.add(4)),
    [str(one.getAddress()) for one in listing.getDefinedData(start, True)],
    [str(one.getAddress()) for one in listing.getDefinedData(True)][:3],
    getDataAt(start.add(0x20)).getValue(),
)

# A bookmark: where it is, its kind, its category and its note.
mark = createBookmark(start, "a category", "a note")
show(
    "bookmark",
    mark.getAddress(),
    mark.getTypeString(),
    mark.getCategory(),
    mark.getComment(),
    isinstance(mark, Bookmark),
    [one.getComment() for one in getBookmarks(start)],
)
removeBookmark(mark)
show("removed", len(getBookmarks(start)))

# Equates on an instruction's operand and on data.
disassemble(start.add(0x30))
mov = getInstructionAt(start.add(0x30))
five = createEquate(mov, 1, "FIVE")
word = createEquate(made[1], "WORD")
for equate in (five, word):
    show(
        "equate",
        equate,
        equate.getName(),
        equate.getDisplayName(),
        equate.getValue(),
        equate.getDisplayValue(),
        equate.getReferenceCount(),
        [(str(one.getAddress()), one.getOpIndex()) for one in equate.getReferences()],
        isinstance(equate, Equate),
    )
show(
    "found",
    getEquate(mov, 1, 5) == five,
    getEquate(made[1]),
    [str(one) for one in getEquates(mov, 1)],
)
removeEquate(mov, 1, 5)
show("gone", getEquate(mov, 1, 5), [str(one) for one in getEquates(mov, 1)])
removeData(made[0])
show("data gone", getDataAt(start), listing.getDataAt(start), listing.getDataAt(start).isDefined())

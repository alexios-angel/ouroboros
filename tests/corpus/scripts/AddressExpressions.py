# The text `toAddr` reads, as a Python script for Ghidra gives it: numbers, addresses, names
# of labels, functions and blocks, and C's operators over them.
# @runtime PyGhidra
#
# Run unchanged by Ghidra's PyGhidra (tools/golden/dump_objects.py) and by `ouro headless`
# (tests/unit/test_objects.py), on tests.support.equate_sample loaded raw at 0x10000, for each
# language of tests.support.OBJECT_LANGUAGES; what it prints is its golden under
# tests/corpus/golden/objects/. Ghidra gives it the names ruff does not know.
# ruff: noqa: F821
from ghidra.program.model.address import AddressOutOfBoundsException
from java.lang import ArithmeticException


def show(*parts):
    print(" | ".join(str(part) for part in parts))


start = toAddr(0x10000)
createLabel(start.add(4), "here", True)
createLabel(start.add(8), "twice", True)
createLabel(start.add(12), "twice", True)
createFunction(start.add(0x10), "work")
createFunction(start.add(0x20), None)
createLabel(start.add(0x30), "both", True)
createFunction(start.add(0x30), "both")
createMemoryBlock("made", toAddr(0x20000), b"\x00\x00\x00\x00", False)

TEXTS = [
    # Numbers, which are hexadecimal, and the endings C gives a number's type.
    "10000",
    "0x10000",
    "0X10010",
    "10000L",
    "10010ull",
    "1001fu",
    "dead",
    "add",
    "0x",
    "0x0x10",
    "u",
    "10000\t",
    "10llu",
    "10lu",
    "10ul",
    "10ll",
    "10U",
    "1ulu",
    # Addresses, names and blocks.
    "ram:10004",
    "ram:0x10008",
    "ram:zz",
    "here",
    "HERE",
    "twice",
    "work",
    "FUN_00010020",
    "both",
    "made",
    "ram",
    "nowhere",
    "zz",
    # Blanks, brackets and text that is no expression.
    " 10000 ",
    "(10000)",
    "((10000))",
    "(1<<4)+1",
    "1\t+\t2",
    "(10000",
    "10000)",
    "",
    " ",
    "()",
    "10000 10",
    "1+",
    "*1",
    "1 < < 2",
    "1 = 1",
    # Numbers and their operators.
    "10000+10*2",
    "(10000+10)*2",
    "10000-4-4",
    "1<<4",
    "100000>>4",
    "+10000",
    "--10000",
    "1++2",
    "!0",
    "!10000",
    "~0",
    "-1",
    "1+-2",
    "7/2",
    "-7/2",
    "7/-2",
    "-7/-2",
    "10000/0",
    "1==1",
    "1!=1",
    "1!=2",
    "2>1",
    "2<1",
    "2>=2",
    "1<=0",
    "1&&0",
    "1||0",
    "6&3",
    "6|3",
    "6^3",
    "1<<-1",
    "1<<100",
    "1<<100000000",
    "100>>100000004",
    "0<<200000",
    # Which operator binds first, and from which side.
    "1||0&&0",
    "0&&0|1",
    "4|4^4",
    "6^3&1",
    "2&2==2",
    "1<2==1",
    "1<<2<5",
    "1<<1+1",
    "100/4/2",
    "1<<2<<3",
    "3>2>1",
    "2==2==1",
    "1+0x10",
    "10000/0+nowhere",
    "100000000",
    "ffffffff",
    "ffffffffffffffff",
    "10000000000000000",
    # An address and a number.
    "here+4",
    "here-4",
    "work+1",
    "made+2",
    "ram:10004+4",
    "here*2",
    "here/2",
    "here/0",
    "here&ff",
    "here|1",
    "here^1",
    "here^4",
    "here<<1",
    "here>>1",
    "here<<-1",
    "here==10004",
    "here>10004",
    "here<10005",
    "here>=10005",
    "here<=10004",
    "here!=1",
    "here&&1",
    "here||1",
    "here-10005",
    "here-8000000000000000",
    "here+ffffffffffffffff",
    "here<<100000000000",
    "here>>100000000000",
    "here<<-80000000",
    "here+7fffffffffffffff",
    "here+8000000000000000",
    "here*100000000000000",
    # A number and an address, two addresses, and an address alone.
    "1+here",
    "here-ram:10000",
    "ram:10000-here",
    "here+here",
    "here&here",
    "here|ram:1",
    "here^here",
    "here*here",
    "here==ram:10004",
    "here<work",
    "-here",
    "~here",
    "+here",
    "!here",
    "-ram:8000000000000000",
    "~ram:ffffffffffffffff",
    "ram:8000000000000000+ram:8000000000000000",
]

for text in TEXTS:
    try:
        show(repr(text), toAddr(text))
    except AddressOutOfBoundsException as error:
        show(repr(text), "out of bounds", error.getMessage())
    except ArithmeticException as error:
        show(repr(text), "arithmetic", error.getMessage())

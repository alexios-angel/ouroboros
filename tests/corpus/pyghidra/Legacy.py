"""A program written for PyGhidra's legacy functions, run unchanged by PyGhidra's command line
(tools/golden/dump_pyghidra.py) and by `ouro pyghidra` (tests/unit/test_pyghidra.py):

    pyghidra Legacy.py <out> <sample> <place>

It starts PyGhidra and gives its launcher what Java would take, decorates two functions for a
debugger, and asks which script PyGhidra gives as the current one (PyGhidra's command line
runs this program as a script). Then it opens tests.support.equate_sample with
`open_program`, raw as x86-64 code at 0, changes it, opens it again, runs LegacyScript.py on
it and on no program with `run_script`, and asks for what does not exist. What it finds it
writes to <out>, which is its golden under tests/corpus/golden/pyghidra/.
"""

import argparse
from pathlib import Path

import pyghidra

words = argparse.ArgumentParser()
words.add_argument("out")
words.add_argument("sample")
words.add_argument("place")
args = words.parse_args()


def show(*parts):
    with open(args.out, "a") as out:
        print(" | ".join(str(part) for part in parts), file=out)


launcher = pyghidra.start()
show("started", pyghidra.started(), type(launcher).__name__)
launcher.add_classpaths("one.jar", "two.jar")
launcher.add_vmargs("-Dthree=3")
launcher.add_class_files("four.class")
kept = (launcher.class_path[-2:], launcher.vm_args[-1:], launcher.class_files[-1:])
show("launcher", *kept)


@pyghidra.debug_callback
def twice(number):
    return 2 * number


@pyghidra.debug_callback(suspend=False)
def thrice(number):
    return 3 * number


show("debug_callback", twice(2), twice.__name__, thrice(2), thrice.__name__)
# This program is the first script of its process: PyGhidra's command line runs it as one.
interpreter = pyghidra.get_current_interpreter()
show("interpreter", interpreter is this, interpreter.getCurrentProgram())  # noqa: F821
legacy = {"project_location": args.place, "project_name": "legacy", "analyze": False}
raw = {"language": "x86:LE:64:default", "loader": "ghidra.app.util.opinion.BinaryLoader"}
with pyghidra.open_program(args.sample, **legacy, **raw) as flat_api:
    program = flat_api.getCurrentProgram()
    show("program", program.getName(), program.getLanguageID())
    show("compiler", program.getCompilerSpec().getCompilerSpecID())
    for block in program.getMemory().getBlocks():
        show("block", block.getName(), block.getStart(), block.getEnd())
    start = flat_api.toAddr(0)
    show("bytes", list(flat_api.getBytes(start, 6)))
    show("label", flat_api.createLabel(start.add(0x20), "here", True))
    flat_api.disassemble(start)
    show("function", flat_api.createFunction(start, "begin"))
with pyghidra.open_program(args.sample, **legacy) as flat_api:
    start = flat_api.toAddr(0)
    show("kept", flat_api.getSymbolAt(start.add(0x20)), flat_api.getFunctionAt(start))
with pyghidra.open_program(args.sample, args.place, "gcc", False, compiler="gcc", **raw) as api:
    show("compiler given", api.getCurrentProgram().getCompilerSpec().getCompilerSpecID())
script = str(Path(__file__).with_name("LegacyScript.py"))
pyghidra.run_script(args.sample, script, script_args=[args.out, "one", "two"], **legacy)
pyghidra.run_script(None, script, script_args=[args.out, "none"])
# A program imported for the script, and not analysed.
fresh = {"project_location": args.place, "project_name": "fresh", "analyze": False}
fresh |= {"lang": raw["language"], "loader": raw["loader"]}
pyghidra.run_script(args.sample, script, script_args=[args.out, "fresh"], **fresh)
refused = (
    ("language", {"language": "nope:LE:64:default"}),
    ("compiler", {"language": "x86:LE:64:default", "compiler": "nope"}),
    ("loader", {"loader": "ghidra.app.util.opinion.NoSuchLoader"}),
)
for name, given in refused:
    try:
        with pyghidra.open_program(args.sample, args.place, name, False, **given):
            show("opened", name)
    except Exception as error:
        show("refused", name, type(error).__name__)

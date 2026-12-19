# A script that Legacy.py runs with PyGhidra's run_script, on the program and on none.
# @runtime PyGhidra
# ruff: noqa: F821
import pyghidra

given = getScriptArgs()
with open(str(given[0]), "a") as out:
    words = " ".join(str(one) for one in given[1:])
    print(f"script | {words} | {currentProgram is None} | {pyghidra.started()}", file=out)
    # The first script of the process, which here is Legacy.py, with no program.
    interpreter = pyghidra.get_current_interpreter()
    seen = (interpreter is this, interpreter.getCurrentProgram())
    print("script interpreter | " + " | ".join(str(one) for one in seen), file=out)
    if currentProgram is not None:
        start = toAddr(0)
        found = (currentProgram.getName(), getSymbolAt(start.add(0x20)), getFunctionAt(start))
        print("script program | " + " | ".join(str(one) for one in found), file=out)

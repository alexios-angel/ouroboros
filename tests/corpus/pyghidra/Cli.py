# A script that PyGhidra's command line runs on a binary, and `ouro pyghidra` too:
#     pyghidra --skip-analysis --project-path <place> --project-name cli <binary> Cli.py <out> ...
# @runtime PyGhidra
# ruff: noqa: F821
import pyghidra

given = getScriptArgs()
with open(str(given[0]), "a") as out:
    print("cli | " + " ".join(str(one) for one in given[1:]), file=out)
    program = currentProgram
    found = (
        program.getName(),
        program.getLanguageID(),
        program.getCompilerSpec().getCompilerSpecID(),
    )
    print("cli program | " + " | ".join(str(one) for one in found), file=out)
    print(f"cli format | {program.getExecutableFormat()}", file=out)
    # The first script of the process: this one, on its program.
    interpreter = pyghidra.get_current_interpreter()
    seen = (interpreter is this, interpreter.getCurrentProgram().getName())
    print("cli interpreter | " + " | ".join(str(one) for one in seen), file=out)

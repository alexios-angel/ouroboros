"""Prints the program's functions, one a line: the address and the name.

ouro headless <location> <name> -process -postScript ListFunctions.py
"""

from ouroboros.api.script import running

script = running()
for function in script.api.currentProgram.getFunctionManager().getFunctions(True):
    script.println(f"{function.entry:#x} {function.name}")

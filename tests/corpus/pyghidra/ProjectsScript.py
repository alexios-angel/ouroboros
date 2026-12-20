# A script that Projects.py runs with PyGhidra's ghidra_script, on a program and on none.
# @runtime PyGhidra
# ruff: noqa: F821
println("args " + " ".join(str(one) for one in getScriptArgs()))
println("program " + str(None if currentProgram is None else currentProgram.getName()))
println("project " + str(getState().getProject().getName()))
print("printed")
printerr("to the error stream")

"""The decompiler: passes that turn the code of a function into statements, a step at a time.

`frontends.py` makes the first IR of each kind of code, `roads.py` says which passes follow for
which output, and `pipeline.py` runs them. The folders sort the passes by the IR they work on.
"""

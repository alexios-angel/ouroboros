"""The dialects of the IR, and one change to how xDSL's objects are hashed.

xDSL gives an operation, a block, a value and a use a hash written in Python that
returns `id(self)`. Every set and dictionary of them calls it, and the call costs
several times what the hash does. The built-in hash is by identity as well, so it
answers the same questions and is put in its place. Nothing may tell the two apart
but the order in which a set of these objects is walked, and no pass lets what it
prints depend on that order: it follows where the objects lie in memory.
"""

from xdsl.ir import core
from xdsl.irdl import IRDLOperation


def _by_id(self: object) -> int:
    return id(self)


def hash_by_identity(cls: type) -> bool:
    """Give `cls` the built-in hash when its own is `id(self)` and nothing more."""
    code = getattr(vars(cls).get("__hash__"), "__code__", None)
    plain = _by_id.__code__
    if code is None or (code.co_code, code.co_names) != (plain.co_code, plain.co_names):
        return False
    cls.__hash__ = object.__hash__  # type: ignore[method-assign]
    return True


for _class in (core.Use, core.SSAValue, core._IRNode, IRDLOperation):
    hash_by_identity(_class)

"""An op of MLIR's `arith` dialect that xDSL's lacks.

Copied from ctcompile (compile-time-browser, ctcompile/python/ctcompile/dialects/upstream.py).
"""

from xdsl.irdl import IRDLOperation, irdl_op_definition, operand_def, result_def, traits_def
from xdsl.traits import Pure


@irdl_op_definition
class IndexCastUIOp(IRDLOperation):
    """`arith.index_castui`: an unsigned integer as an index."""

    name = "arith.index_castui"

    input = operand_def()
    result = result_def()

    traits = traits_def(Pure())

    assembly_format = "$input attr-dict `:` type($input) `to` type($result)"

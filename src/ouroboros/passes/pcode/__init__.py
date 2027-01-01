"""Passes over machine code as p-code, from the first lift to the statements of C.

Its modules by what they are for, in the order a function meets them:

- a function's instructions as p-code in SSA form: `lift`, then `heritage`, which asks
  `prototype` what is known of the functions called;
- its arithmetic, put back as it was written: `simplify` by the `rules`, `known_bits`,
  `mba`, `double_prec`, `idioms`, `characters`;
- its ways, put back as they went: `unflatten`, `unthread`, `answered`, `straighten`,
  `entries`, `loop_tests`;
- what a value is, and who else sees it: `types`, `structures`, `stored`, `results`,
  `unread`, `late_reads`, `shared`, `atomics`, `system`;
- which registers a calling convention names: `registers`, and for the compiled twin `told`;
- out of p-code: `expressions` and `to_clike` for the syntax tree; `structuring`,
  `statements` and `merge` for the short road, which prints without one;
- to a compiled twin and back: `flat`, `rebuild`.
"""

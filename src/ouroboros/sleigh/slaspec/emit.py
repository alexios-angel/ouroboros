"""Writes a compiled specification as the element stream a `.sla` file holds.

The reader in `compile_sla.py` takes this stream exactly as it takes one read
from a file, so nothing after it knows which of the two a language came from.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from ouroboros.sleigh.packed import Event
from ouroboros.sleigh.slaspec.decision import Node, build
from ouroboros.sleigh.slaspec.model import (
    FIELD_KINDS,
    Constructor,
    Expression,
    Operand,
    Specification,
    Symbol,
)
from ouroboros.sleigh.slaspec.patterns import Block

FORMAT_VERSION = 4


def element(name: str, attrs: dict[str, Any] | None = None, inner: Any = ()) -> Iterator[Event]:
    yield ("start", name, None)
    for key, value in (attrs or {}).items():
        yield ("attr", key, value)
    yield from inner
    yield ("end", name, None)


def _field(symbol: Symbol) -> Iterator[Event]:
    if symbol.on_context:
        attrs = {
            "signbit": symbol.signed, "startbit": symbol.low, "endbit": symbol.high,
            "startbyte": symbol.low // 8, "endbyte": symbol.high // 8,
            "shift": 7 - symbol.high % 8,
        }  # fmt: skip
        return element("contextfield", attrs)
    bits = symbol.token_size * 8
    if symbol.big:
        first, last = (bits - symbol.high - 1) // 8, (bits - symbol.low - 1) // 8
    else:
        first, last = symbol.low // 8, symbol.high // 8
    attrs = {
        "bigendian": symbol.big, "signbit": symbol.signed, "startbit": symbol.low,
        "endbit": symbol.high, "startbyte": first, "endbyte": last, "shift": symbol.low % 8,
    }  # fmt: skip
    return element("tokenfield", attrs)


def _expression(expression: Expression, made: Constructor) -> Iterator[Event]:
    kind = expression[0]
    if kind == "int":
        return element("intb", {"val": expression[1]})
    if kind == "field":
        return _field(expression[1])
    if kind == "operand":
        return _operand_value(expression[1], made)
    if kind in ("start", "end", "next2"):
        return element(kind + "_exp")
    return element(kind, inner=(e for part in expression[1:] for e in _expression(part, made)))


def _operand_value(operand: Operand, made: Constructor) -> Iterator[Event]:
    attrs = {"index": operand.index, "table": made.table.ident, "ct": made.index}
    return element("operand_exp", attrs)


def _block(block: Block) -> Iterator[Event]:
    offset, count, mask, value = block.trimmed()
    words = []
    padded = -count % 4
    mask, value = mask << (8 * padded), value << (8 * padded)
    for index in range((count + padded) // 4):
        down = 32 * ((count + padded) // 4 - 1 - index)
        words.append(
            element(
                "mask_word",
                {"mask": (mask >> down) & 0xFFFFFFFF, "val": (value >> down) & 0xFFFFFFFF},
            )
        )
    return element("pat_block", {"off": offset, "nonzero": count}, (e for w in words for e in w))


def _decision(node: Node) -> Iterator[Event]:
    attrs = {
        "number": node.count, "context": node.on_context, "startbit": node.start, "size": node.size,
    }  # fmt: skip
    if node.children is not None:
        return element("decision", attrs, (e for child in node.children for e in _decision(child)))
    pairs = []
    for index, case in node.pairs or []:
        instruction = element("instruct_pat", inner=_block(case.instruction))
        context = element("context_pat", inner=_block(case.context))
        if case.kind == "i" or (case.kind == "b" and not case.context.mask):
            pattern = instruction
        elif case.kind == "c" or not case.instruction.mask:
            pattern = context
        else:
            pattern = element("combine_pat", inner=(*context, *instruction))
        pairs.append(element("pair", {"id": index}, pattern))
    return element("decision", attrs, (e for pair in pairs for e in pair))


def _const(const: tuple[Any, ...]) -> Iterator[Event]:
    kind = const[0]
    if kind == "real":
        return element("const_real", {"val": const[1]})
    if kind == "handle":
        attrs = {"val": const[1], "s": const[2]}
        if len(const) > 3:
            attrs["plus"] = const[3]
        return element("const_handle", attrs)
    if kind == "spaceid":
        return element("const_spaceid", {"space": const[1]})
    if kind == "relative":
        return element("const_relative", {"val": const[1]})
    return element("const_" + kind)


def _varnode(varnode: tuple[Any, ...] | None) -> Iterator[Event]:
    if varnode is None:
        return element("null")
    return element("varnode_tpl", inner=(e for const in varnode for e in _const(const)))


def _template(template: Any) -> Iterator[Event]:
    if template is None:
        return element("construct_tpl", inner=element("null"))
    inner: list[Event] = []
    if template.result is None:
        inner += element("null")
    else:
        handle = template.result
        inner += element("handle_tpl", inner=(e for const in handle for e in _const(const)))
    for op in template.ops:
        parts = [*_varnode(None if op.out is None else op.out.as_tuple())]
        for varnode in op.ins:
            parts += _varnode(varnode.as_tuple())
        inner += element("op_tpl", {"code": op.code}, parts)
    labels = template.labels
    return element("construct_tpl", {"labels": labels} if labels else None, inner)


def _change(made: Constructor, symbol: Symbol, expression: Expression) -> Iterator[Event]:
    """A change of the context field `symbol`, or the handing of it to code elsewhere."""
    width = symbol.high - symbol.low + 1
    shift = 31 - symbol.high % 32
    word, mask = symbol.low // 32, ((1 << width) - 1) << shift
    if expression[0] == "commit":
        target = expression[1].ident
        attrs = {"id": target, "number": word, "mask": mask, "flow": symbol.flow}
        return element("commit", attrs)
    attrs = {"i": word, "shift": shift, "mask": mask}
    return element("context_op", attrs, _expression(expression, made))


def _constructor(made: Constructor) -> Iterator[Event]:
    attrs = {
        "parent": made.table.ident, "first": made.first_space, "length": made.pattern.length,
        "source": made.source, "line": made.line,
    }  # fmt: skip
    inner: list[Event] = []
    for operand in made.operands:
        inner += element("oper", {"id": operand.ident})
    for piece in made.pieces:
        if isinstance(piece, str):
            inner += element("print", {"piece": piece})
        else:
            inner += element("opprint", {"id": piece.index})
    for symbol, expression in made.changes:
        inner += _change(made, symbol, expression)
    if made.body is not None or made.template is not None:
        inner += _template(made.template)
    return element("constructor", attrs, inner)


def _head_kind(symbol: Symbol) -> str:
    return symbol.kind.removeprefix("context") or "context"


def events(spec: Specification) -> Iterator[Event]:
    """The whole compiled specification, in the order a `.sla` file has it."""
    emitted = [s for s in spec.symbols.values() if s.kind != "epsilon"]
    operands: list[tuple[Operand, Constructor]] = [
        (operand, made)
        for table in spec.tables()
        for made in table.constructors
        for operand in made.operands
    ]
    # Symbols and operands are numbered together, in the order they were created,
    # and written in that order.
    everything: list[Symbol | Operand] = [*emitted, *(operand for operand, _ in operands)]
    everything.sort(key=lambda thing: thing.born)
    for ident, thing in enumerate(everything):
        thing.ident = ident
    # A constructor with operands has a scope of its own for them, numbered in the
    # order the constructors were made; scope 0 holds everything else.
    made_by = {id(operand): made for operand, made in operands}
    scopes: dict[int, int] = {}
    for thing in everything:
        if isinstance(thing, Operand):
            scopes.setdefault(id(made_by[id(thing)]), len(scopes) + 1)

    yield ("start", "sleigh", None)
    for key, value in (
        ("version", FORMAT_VERSION),
        ("bigendian", spec.big_endian),
        ("align", spec.alignment),
        ("uniqbase", spec.unique_base),
    ):
        yield ("attr", key, value)
    yield from element(
        "sourcefiles",
        inner=(
            e
            for index, name in enumerate(spec.source_files)
            for e in element("sourcefile", {"name": name, "index": index})
        ),
    )
    yield ("start", "spaces", None)
    yield ("attr", "defaultspace", spec.default_space)
    for index, (name, kind, size, word) in enumerate(spec.spaces):
        if kind == "const":
            continue
        tag = {"other": "space_other", "unique": "space_unique"}.get(kind, "space")
        attrs = {
            "name": name, "index": index, "bigendian": spec.big_endian,
            "delay": 1 if kind == "ram" else 0, "size": size, "physical": kind != "other",
        }  # fmt: skip
        if word != 1:
            attrs["wordsize"] = word
        yield from element(tag, attrs)
    yield ("end", "spaces", None)

    yield ("start", "symbol_table", None)
    yield ("attr", "scopesize", len(scopes) + 1)
    yield ("attr", "symbolsize", len(everything))
    for scope in range(len(scopes) + 1):
        yield from element("scope", {"id": scope, "parent": 0})
    for thing in everything:
        if isinstance(thing, Operand):
            scope = scopes[id(made_by[id(thing)])]
            yield from element(
                "operand_sym_head", {"name": thing.name, "id": thing.ident, "scope": scope}
            )
        else:
            kind = _head_kind(thing)
            tag = "userop_head" if kind == "userop" else f"{kind}_sym_head"
            yield from element(tag, {"name": thing.name, "id": thing.ident, "scope": 0})
    for thing in everything:
        if isinstance(thing, Operand):
            yield from _operand(thing, made_by[id(thing)])
        else:
            yield from _symbol(thing)
    yield ("end", "symbol_table", None)
    yield ("end", "sleigh", None)


def _operand(operand: Operand, made: Constructor) -> Iterator[Event]:
    attrs: dict[str, Any] = {"id": operand.ident}
    defined = operand.defined_by
    symbol = operand.symbol
    if symbol is not None:
        if symbol.kind in ("value", "context"):
            defined = ("field", symbol)
        else:
            attrs["subsym"] = symbol.ident
    attrs |= {"off": operand.offset, "base": operand.base, "minlen": operand.min_length}
    if operand.is_code:
        attrs["code"] = True
    attrs["index"] = operand.index
    inner = [*_operand_value(operand, made)]
    if defined is not None:
        inner += _expression(defined, made)
    yield from element("operand_sym", attrs, inner)


def _symbol(symbol: Symbol) -> Iterator[Event]:
    kind = _head_kind(symbol)
    attrs: dict[str, Any] = {"id": symbol.ident}
    if kind == "varnode":
        attrs |= {"space": symbol.space, "off": symbol.offset, "size": symbol.size}
        return element("varnode_sym", attrs)
    if kind == "userop":
        return element("userop", attrs | {"index": symbol.index})
    if kind in ("start", "end", "next2"):
        return element(f"{kind}_sym", attrs)
    if kind == "subtable":
        attrs["numct"] = len(symbol.constructors)
        inner: list[Event] = []
        pairs = []
        for made in symbol.constructors:
            inner += _constructor(made)
            pairs += [(made.index, case) for case in made.pattern.cases]
        inner += _decision(build(pairs))
        return element("subtable_sym", attrs, inner)
    assert kind in FIELD_KINDS, kind
    inner = [*_field(symbol)]
    if kind == "context":
        assert symbol.register is not None
        attrs |= {
            "varnode": symbol.register.ident, "low": symbol.declared[0], "high": symbol.declared[1],
            "flow": symbol.flow,
        }  # fmt: skip
    for entry in symbol.attached:
        if kind == "valuemap":
            inner += element("valuetab", {"val": entry})
        elif kind == "name":
            inner += element("nametab", {"name": entry} if entry is not None else None)
        elif entry is None:
            inner += element("null")
        else:
            inner += element("var", {"id": entry.ident})
    return element(f"{kind}_sym", attrs, inner)

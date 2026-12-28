"""Builds symbols and constructors from a parsed SLEIGH specification.

This is the middle of the compiler: it knows what every name means, which
display words are operands, what bits each constructor demands and where each
operand starts. Semantics and the decision trees are built from its result.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from importlib.resources.abc import Traversable
from itertools import product
from typing import Any

from lark import Token, Tree

from ouroboros.core.bits import as_signed, mask
from ouroboros.sleigh.slaspec.errors import SleighError
from ouroboros.sleigh.slaspec.lexer import Line
from ouroboros.sleigh.slaspec.model import (
    ATTACHED,
    FIELD_KINDS,
    FIXED_KINDS,
    Constructor,
    Expression,
    Operand,
    Specification,
    Symbol,
    number,
)
from ouroboros.sleigh.slaspec.parser import parse
from ouroboros.sleigh.slaspec.patterns import Case, Pattern, context_block, token_block
from ouroboros.sleigh.slaspec.semantics import Semantics, mark_truncations, optimize

_COMPARE = {
    "=": lambda a, b: a == b,
    "!=": lambda a, b: a != b,
    "<": lambda a, b: a < b,
    "<=": lambda a, b: a <= b,
    ">": lambda a, b: a > b,
    ">=": lambda a, b: a >= b,
}
_BINARY = {
    "plus_exp": lambda a, b: a + b,
    "sub_exp": lambda a, b: a - b,
    "mult_exp": lambda a, b: a * b,
    "div_exp": lambda a, b: a // b,
    "lshift_exp": lambda a, b: a << b,
    "rshift_exp": lambda a, b: a >> b,
    "and_exp": lambda a, b: a & b,
    "or_exp": lambda a, b: a | b,
    "xor_exp": lambda a, b: a ^ b,
}
_UNARY = {"minus_exp": lambda a: -a, "not_exp": lambda a: ~a}


@dataclass(slots=True)
class Equation:
    """A node of a constructor's pattern, with the pattern it comes to."""

    kind: str
    pattern: Pattern = field(default_factory=Pattern)
    parts: tuple[Equation, ...] = ()
    operand: Operand | None = None


@dataclass(slots=True)
class _Placing:
    """Where the next operand starts, as the pattern is walked left to right."""

    base: int = -1
    offset: int = 0
    rightmost: int = -1
    size: int = 0


# The items that lay out the processor, before anything uses the layout.
_LAYOUT = ("endian", "alignment", "space", "varnodes", "token", "context", "bitranges")


class Compiler:
    def __init__(self, source: list[Line], enforce_local: bool = False) -> None:
        self.source = source
        self.enforce_local = enforce_local
        self.spec = Specification()
        spec = self.spec
        spec.spaces = [
            ("const", "const", 8, 1),
            ("OTHER", "other", 8, 1),
            ("unique", "unique", 4, 1),
        ]
        for kind, name in (
            ("subtable", "instruction"),
            ("start", "inst_start"),
            ("end", "inst_next"),
            ("next2", "inst_next2"),
            ("epsilon", "epsilon"),
        ):
            spec.symbols[name] = Symbol(kind, name)
        # Enclosing `with` blocks: table name, pattern tree and context changes.
        self.within: list[tuple[str | None, Any, Any]] = []
        self.building: list[Symbol] = []
        self.semantics: Semantics | None = None
        self.context_fields: list[tuple[Symbol, Token]] = []
        self.recursive = False

    def where(self, token: Token | Tree[Token]) -> str:
        if isinstance(token, Tree):
            token = next(t for t in token.scan_values(lambda v: isinstance(v, Token)))
        file, _, line = self.source[(token.line or 1) - 1]
        return f"{file}:{line}"

    def define(self, symbol: Symbol, at: Token | Tree[Token]) -> Symbol:
        if symbol.name in self.spec.symbols:
            raise SleighError(f"{self.where(at)}: {symbol.name} is defined twice")
        self.spec.symbols[symbol.name] = symbol
        self.spec.born += 1
        symbol.born = self.spec.born
        symbol.where = self.where(at)
        return symbol

    def lookup(self, name: Token, *kinds: str) -> Symbol:
        symbol = self.spec.symbols.get(str(name))
        if symbol is None or (kinds and symbol.kind not in kinds):
            raise SleighError(f"{self.where(name)}: {name} is not a {' or '.join(kinds) or 'name'}")
        return symbol

    # Definitions.

    def run(self, tree: Tree[Token], case_sensitive: bool = False) -> Specification:
        self.items(tree.children)
        if not case_sensitive:
            self.check_register_case()
        # A table no constructor uses is dropped, as the reference compiler does.
        used = {
            operand.symbol.name
            for table in self.spec.tables()
            for made in table.constructors
            for operand in made.operands
            if operand.symbol is not None
        }
        for table in self.spec.tables():
            if table.name not in used and table.name != "instruction":
                del self.spec.symbols[table.name]
        exports: dict[str, int] = {}
        for table in self.spec.tables():
            self.table_pattern(table)
            for made in table.constructors:
                if made.template is not None:
                    optimize(made, exports)
                    mark_truncations(self.spec, made, exports)
        self.spec.unique_base = self.meaning().unique
        return self.spec

    def check_register_case(self) -> None:
        """Two registers whose names differ only in case are an error, every one reported."""
        first: dict[str, Symbol] = {}
        found = []
        for symbol in sorted(self.spec.symbols.values(), key=lambda symbol: symbol.name):
            kind = self.spec.spaces[symbol.space][1]
            if symbol.kind != "varnode" or kind in ("const", "unique"):
                continue
            other = first.setdefault(symbol.name.upper(), symbol)
            if other is not symbol:
                found.append(
                    f"{symbol.where}: Name collision: {symbol.name} --- Duplicate symbol "
                    f"{other.name} defined at {other.where}"
                )
        if found:
            raise SleighError("\n".join(found))

    def items(self, items: list[Any]) -> None:
        for item in items:
            if item.data not in _LAYOUT and self.context_fields:
                self.lay_out_context()
            getattr(self, "do_" + item.data)(item)

    def do_endian(self, item: Any) -> None:
        self.spec.big_endian = str(item.children[3]) == "big"

    def do_alignment(self, item: Any) -> None:
        self.spec.alignment = number(item.children[3])

    def do_space(self, item: Any) -> None:
        name = str(item.children[2])
        kind, size, word = "ram", 0, 1
        for option in item.find_data("space_option"):
            key, *rest = option.children
            if key == "type":
                kind = {"ram_space": "ram", "register_space": "register", "rom_space": "ram"}[
                    str(rest[1])
                ]
            elif key == "size":
                size = number(rest[1])
            elif key == "wordsize":
                word = number(rest[1])
            else:
                self.spec.default_space = name
        self.spec.spaces.append((name, kind, size, word))

    @staticmethod
    def names(tree: Any) -> list[str]:
        return [str(name.children[0]) for name in tree.find_data("name")]

    def do_varnodes(self, item: Any) -> None:
        space = self.spec.space_index(str(item.children[1]))
        offset, size = number(item.children[4]), number(item.children[7])
        for place, name in enumerate(item.children[8].find_data("name")):
            token = name.children[0]
            if token != "_":
                symbol = Symbol(
                    "varnode", str(token), space=space, offset=offset + place * size, size=size
                )
                self.define(symbol, token)

    def do_bitranges(self, item: Any) -> None:
        for entry in item.find_data("bitrange"):
            name, _, register, _, low, _, count, _ = entry.children
            assert isinstance(register, Token)
            whole = self.lookup(register, "varnode")
            first, bits = number(low), number(count)
            if first % 8 or bits % 8:
                self.spec.bit_ranges[str(name)] = (whole, first, bits)
                continue
            # Whole bytes of a register are a register of their own.
            skip = whole.size - (first + bits) // 8 if self.spec.big_endian else first // 8
            part = Symbol(
                "varnode", str(name), space=whole.space, offset=whole.offset + skip, size=bits // 8
            )
            self.define(part, entry)

    def fields(self, item: Any) -> list[tuple[Token, int, int, set[str]]]:
        found = []
        for entry in item.find_data("field"):
            name, _, _, low, _, high, _, *flags = entry.children
            assert isinstance(name, Token)
            found.append((name, number(low), number(high), {str(f.children[0]) for f in flags}))
        return found

    def do_token(self, item: Any) -> None:
        size = number(item.children[4]) // 8
        big = self.spec.big_endian
        for place, child in enumerate(item.children):
            if isinstance(child, Token) and child.type == "ENDIAN":
                big = str(item.children[place + 2]) == "big"
        for name, low, high, flags in self.fields(item):
            self.define(
                Symbol("value", str(name), low=low, high=high, signed="signed" in flags,
                       big=big, token_size=size, token=str(item.children[2])),
                name,
            )  # fmt: skip

    def do_context(self, item: Any) -> None:
        register = self.lookup(item.children[2], "varnode")
        for name, low, high, flags in self.fields(item):
            symbol = Symbol("context", str(name), low=low, high=high, signed="signed" in flags,
                            flow="noflow" not in flags, register=register)  # fmt: skip
            self.context_fields.append((symbol, name))

    def lay_out_context(self) -> None:
        """Name the context fields, packed: bits no field uses take no room.

        The reference does this once the layout is complete, in order of each
        field's lowest bit. Fields that overlap keep their overlap.
        """
        fields = sorted(
            self.context_fields,
            key=lambda f: (f[0].register.name if f[0].register else "", f[0].low),
        )
        self.context_fields = []
        groups: list[list[tuple[Symbol, Token]]] = []
        register, top = None, -1
        for symbol, at in fields:
            if symbol.register is not register or symbol.low > top:
                groups.append([])
                register, top = symbol.register, -1
            groups[-1].append((symbol, at))
            top = max(top, symbol.high)
        end = 0
        for group in groups:
            end = self.lay_out_group(group, end)

    def lay_out_group(self, group: list[tuple[Symbol, Token]], end: int) -> int:
        """Name context fields that overlap, after the `end` bits in use. Gives the new end."""
        low = group[0][0].low
        width = max(symbol.high for symbol, _ in group) - low + 1
        last_word = (end + width - 1) // 32
        if end // 32 != last_word:
            # They would lie over the border of a word, so they start at the word they end in.
            end = 32 * last_word
        for symbol, at in group:
            symbol.declared = (symbol.low, symbol.high)
            symbol.low, symbol.high = symbol.low - low + end, symbol.high - low + end
            self.define(symbol, at)
        return end + width

    def do_pcodeop(self, item: Any) -> None:
        for name in self.names(item):
            self.define(Symbol("userop", name, index=self.spec.userops), item)
            self.spec.userops += 1

    def attach(self, item: Any, kind: str, values: list[Any]) -> None:
        for name in item.children[2].find_data("name"):
            symbol = self.lookup(name.children[0], *FIELD_KINDS)
            symbol.kind = "context" + kind if symbol.on_context else kind
            symbol.attached = values

    def do_attach_variables(self, item: Any) -> None:
        values = [
            None if name.children[0] == "_" else self.lookup(name.children[0], "varnode")
            for name in item.children[3].find_data("name")
        ]
        self.attach(item, "varlist", values)

    def do_attach_names(self, item: Any) -> None:
        values = [None if name == "_" else name.strip('"') for name in self.names(item.children[3])]
        self.attach(item, "name", values)

    def do_attach_values(self, item: Any) -> None:
        values = []
        for entry in item.children[3].find_data("integer"):
            text = "".join(str(part) for part in entry.children)
            values.append(None if text == "_" else int(text, 0))
        self.attach(item, "valuemap", values)

    def meaning(self) -> Semantics:
        # Made at the first semantic block, when the address spaces are known.
        if self.semantics is None:
            self.semantics = Semantics(self.spec, self.where, self.enforce_local)
        return self.semantics

    def do_macro(self, item: Any) -> None:
        self.meaning().macro(item)

    def do_with_block(self, item: Any) -> None:
        _, table, _, pattern, changes, _, *inner, _ = item.children
        self.within.append((None if table is None else str(table), pattern, changes))
        self.items(inner)
        self.within.pop()

    # Constructors.

    def table(self, name: str, at: Token | Tree[Token]) -> Symbol:
        symbol = self.spec.symbols.get(name)
        if symbol is None:
            symbol = self.define(Symbol("subtable", name), at)
        if symbol.kind != "subtable":
            raise SleighError(f"{self.where(at)}: {name} is not a table")
        return symbol

    def do_constructor(self, item: Any) -> None:
        name, colon, display, _, pattern, changes, body = item.children
        assert isinstance(colon, Token)
        if name is None:
            name = next((entry[0] for entry in reversed(self.within) if entry[0]), "instruction")
        table = self.table(str(name), colon)
        file, _, line = self.source[(colon.line or 1) - 1]
        if file not in self.spec.source_files:
            self.spec.source_files.append(file)
        made = Constructor(table, len(table.constructors), self.spec.source_files.index(file), line)
        table.constructors.append(made)
        made.body = None if body.data == "unimplemented" else body

        patterns = [entry[1] for entry in self.within if entry[1] is not None] + [pattern]
        blocks = [entry[2] for entry in self.within if entry[2] is not None]
        if changes is not None:
            blocks.append(changes)
        # A display word is an operand when the pattern or a context change gives it meaning.
        words = [str(t) for t in display.children if t.type == "IDENT"]
        assigned = {
            str(change.children[0])
            for block in blocks
            for change in block.find_data("set_context")
            if str(change.children[0]) in words
        }
        operands: dict[str, Operand] = {}
        equation: Equation | None = None
        for tree in patterns:
            part = self.equation(tree, operands, assigned)
            equation = part if equation is None else self.join("p_and", equation, part)
        assert equation is not None
        made.equation = equation
        for word in words:
            if word in assigned and word not in operands:
                operands[word] = Operand(word)
        for block in blocks:
            for change in block.children[1:-1]:
                self.change(made, change, operands)

        # Operands come in the order the pattern meets them, then the ones only defined.
        ordered: list[Operand] = []
        self.order(equation, ordered)
        ordered += [operand for operand in operands.values() if operand not in ordered]
        for index, operand in enumerate(ordered):
            operand.index = index
        made.operands = ordered

        # Text runs together until a space or an operand breaks it, and a run
        # of blanks is one space.
        pieces = made.pieces
        made.first_space = -1
        for place, token in enumerate(display.children):
            text = str(token)
            if token.type == "CARET":
                continue
            if token.type == "IDENT" and text in operands:
                pieces.append(operands[text])
                continue
            if token.type == "DSPACE":
                # Blanks straight after the colon are not part of the display.
                if place == 0:
                    continue
                if made.first_space == -1:
                    made.first_space = len(pieces)
                if not pieces or pieces[-1] != " ":
                    pieces.append(" ")
                continue
            if token.type == "STRING":
                text = text[1:-1]
            if not text:
                continue
            if pieces and isinstance(pieces[-1], str) and pieces[-1] != " ":
                pieces[-1] += text
            else:
                pieces.append(text)
        if pieces and pieces[-1] == " ":
            pieces.pop()
        # Semantics are compiled in file order: temporaries are numbered as they are met.
        # The reference creates the operands the display names first, then the rest.
        shown = [piece for piece in pieces if isinstance(piece, Operand)]
        for operand in shown + [o for o in made.operands if o not in shown]:
            self.spec.born += 1
            operand.born = self.spec.born
        self.meaning().constructor(made)

    def operand_pattern(self, operand: Operand) -> Pattern:
        symbol = operand.symbol
        assert symbol is not None
        if symbol.kind == "subtable":
            if symbol in self.building:
                # A constructor may end in its own table, as a prefix does. What
                # follows cannot be known while the table is still being worked out.
                self.recursive = True
                return Pattern()
            return self.table_pattern(symbol)
        if symbol.kind in FIELD_KINDS and not symbol.on_context:
            return Pattern(tokens=((symbol.token, symbol.token_size),))
        return Pattern()

    def table_pattern(self, table: Symbol) -> Pattern:
        """What every constructor of `table` demands."""
        if table.pattern is None:
            if not table.constructors:
                raise SleighError(f"table {table.name} has no constructors")
            self.building.append(table)
            merged: Pattern | None = None
            for made in table.constructors:
                self.recursive = False
                self.solve(made.equation)
                # The reference simplifies a constructor's pattern once it is complete.
                made.pattern = made.equation.pattern.simplified()
                if self.recursive:
                    p = made.pattern
                    made.pattern = Pattern(p.cases, p.tokens, p.left, True)
                self.place(made.equation, _Placing(), made.operands)
                merged = made.pattern if merged is None else merged.common(made.pattern)
            self.building.pop()
            assert merged is not None
            table.pattern = merged.common(merged)
        return table.pattern

    def solve(self, equation: Equation) -> None:
        """Work out the pattern of every node, now that every table has been read."""
        for part in equation.parts:
            self.solve(part)
        kind = equation.kind
        if kind == "operand":
            assert equation.operand is not None
            equation.pattern = self.operand_pattern(equation.operand)
        elif kind in ("p_and", "p_or", "p_then"):
            a, b = equation.parts[0].pattern, equation.parts[1].pattern
            equation.pattern = (
                a.and_(b) if kind == "p_and" else a.or_(b) if kind == "p_or" else a.then(b)
            )
        elif kind == "p_left":
            p = equation.parts[0].pattern
            equation.pattern = Pattern(p.cases, p.tokens, True, p.right)
        elif kind == "p_right":
            p = equation.parts[0].pattern
            equation.pattern = Pattern(p.cases, p.tokens, p.left, True)

    def equation(self, tree: Any, operands: dict[str, Operand], assigned: set[str]) -> Equation:
        kind = tree.data
        if kind == "patom":
            return self.equation(tree.children[1], operands, assigned)
        if kind in ("p_and", "p_or", "p_then"):
            left = self.equation(tree.children[0], operands, assigned)
            right = self.equation(tree.children[2], operands, assigned)
            return self.join(kind, left, right)
        if kind == "p_left":
            return Equation(kind, parts=(self.equation(tree.children[1], operands, assigned),))
        if kind == "p_right":
            return Equation(kind, parts=(self.equation(tree.children[0], operands, assigned),))
        if kind == "p_symbol":
            name = tree.children[0]
            if name == "epsilon":
                return Equation("constraint", Pattern())
            operand = operands.get(str(name))
            if operand is None:
                operand = Operand(str(name))
                operands[str(name)] = operand
            if operand.symbol is None:
                symbol = self.lookup(name, "subtable", *FIELD_KINDS, *FIXED_KINDS, *ATTACHED)
                operand.symbol = symbol
                operand.placed = True
            return Equation("operand", operand=operand)
        if kind == "p_constraint":
            return Equation("constraint", self.constraint(tree, operands))
        raise SleighError(f"{self.where(tree)}: unknown pattern form {kind}")

    @staticmethod
    def join(kind: str, left: Equation, right: Equation) -> Equation:
        return Equation(kind, parts=(left, right))

    def field_pattern(self, symbol: Symbol, value: int) -> Pattern:
        if symbol.on_context:
            return Pattern((Case(context=context_block(symbol.low, symbol.high, value), kind="c"),))
        block = token_block(symbol.token_size, symbol.big, symbol.low, symbol.high, value)
        return Pattern((Case(instruction=block),), ((symbol.token, symbol.token_size),))

    @staticmethod
    def field_values(symbol: Symbol) -> range:
        width = symbol.high - symbol.low + 1
        return range(-(1 << (width - 1)), 1 << (width - 1)) if symbol.signed else range(1 << width)

    def constraint(self, tree: Any, operands: dict[str, Operand]) -> Pattern:
        name, compare, right = tree.children
        symbol = self.lookup(name, *FIELD_KINDS, "contextvarlist", "contextvaluemap", "contextname")
        holds = _COMPARE[str(compare.children[0])]
        expression = self.expression(right, {})
        free = sorted(_fields(expression), key=lambda s: s.name)
        if not free and holds is _COMPARE["="]:
            return self.field_pattern(symbol, self.evaluate(expression, {}))
        result: Pattern | None = None
        # Every value of the fields on the right that leaves the comparison true.
        for chosen in product(*(self.field_values(s) for s in free)):
            fixed = dict(zip(free, chosen, strict=True))
            wanted = self.evaluate(expression, fixed)
            for value in self.field_values(symbol):
                if symbol in fixed and fixed[symbol] != value:
                    continue
                if not holds(value, wanted):
                    continue
                made = self.field_pattern(symbol, value)
                for other, other_value in fixed.items():
                    made = made.and_(self.field_pattern(other, other_value))
                result = made if result is None else result.or_(made)
        return result if result is not None else Pattern(())

    def evaluate(self, expression: Expression, fixed: dict[Symbol, int]) -> int:
        kind = expression[0]
        if kind == "int":
            return expression[1]
        if kind == "field":
            return fixed[expression[1]]
        if kind in _BINARY:
            return _BINARY[kind](
                self.evaluate(expression[1], fixed), self.evaluate(expression[2], fixed)
            )
        if kind in _UNARY:
            return _UNARY[kind](self.evaluate(expression[1], fixed))
        raise SleighError(f"a constraint cannot use {kind}")

    def expression(self, tree: Any, operands: dict[str, Operand]) -> Expression:
        kind = tree.data
        if kind == "punary":
            return self.expression(tree.children[1], operands)
        if kind == "p_int":
            # Pattern arithmetic is done in signed 64-bit numbers.
            return ("int", as_signed(number(tree.children[0]) & mask(64), 64))
        if kind == "p_name":
            name = tree.children[0]
            if str(name) in operands:
                return ("operand", operands[str(name)])
            symbol = self.lookup(name)
            if symbol.kind in ("start", "end", "next2"):
                return (symbol.kind,)
            if symbol.kind in FIELD_KINDS or symbol.kind.startswith("context"):
                return ("field", symbol)
            raise SleighError(f"{self.where(name)}: {name} has no value here")
        if kind in _BINARY:
            return (
                kind,
                self.expression(tree.children[0], operands),
                self.expression(tree.children[2], operands),
            )
        if kind in _UNARY:
            return (kind, self.expression(tree.children[1], operands))
        raise SleighError(f"{self.where(tree)}: unknown expression form {kind}")

    def change(self, made: Constructor, change: Any, operands: dict[str, Operand]) -> None:
        if change.data == "globalset":
            _, _, at, _, name, *_ = change.children
            target = operands.get(str(at)) or self.lookup(at, *FIXED_KINDS, *FIELD_KINDS, *ATTACHED)
            made.changes.append((self.context_field(name), ("commit", target)))
            return
        name = change.children[0]
        expression = self.expression(change.children[2], operands)
        operand = operands.get(str(name))
        if operand is not None and operand.symbol is None:
            operand.defined_by = expression
            return
        made.changes.append((self.context_field(name), expression))

    def context_field(self, name: Token) -> Symbol:
        symbol = self.lookup(name)
        if not symbol.on_context:
            raise SleighError(f"{self.where(name)}: {name} is not a context field")
        return symbol

    def order(self, equation: Equation, found: list[Operand]) -> None:
        if equation.operand is not None and equation.operand not in found:
            found.append(equation.operand)
        for part in equation.parts:
            self.order(part, found)

    def place(self, equation: Equation, state: _Placing, operands: list[Operand]) -> bool:
        """Give every operand under `equation` its base and offset."""
        kind = equation.kind
        if kind == "operand":
            operand = equation.operand
            assert operand is not None
            operand.min_length = equation.pattern.length
            if not operand.placed:
                operand.base, operand.offset = -1, 0
                return True
            if state.base == -2:
                return False
            operand.base, operand.offset = state.base, state.offset
            state.rightmost = operand.index
            state.size = 0
            return True
        if kind == "constraint":
            state.rightmost = -1
            pattern = equation.pattern
            state.size = -1 if pattern.left or pattern.right else pattern.length
            return True
        if kind == "p_and":
            left, right = equation.parts
            if not self.place(right, state, operands):
                return False
            rightmost, size = -1, -1
            if state.rightmost != -1 and state.size != -1:
                rightmost, size = state.rightmost, state.size
            if not self.place(left, state, operands):
                return False
            if state.rightmost == -1 or state.size == -1:
                state.rightmost, state.size = rightmost, size
            return True
        if kind == "p_or":
            left, right = equation.parts
            if not self.place(left, state, operands):
                return False
            rightmost, size = state.rightmost, state.size
            if not self.place(right, state, operands):
                return False
            if (rightmost, size) != (state.rightmost, state.size):
                state.rightmost, state.size = -1, -1
            return True
        if kind == "p_then":
            left, right = equation.parts
            if not self.place(left, state, operands):
                return False
            base, offset = state.base, state.offset
            if not left.pattern.left and not left.pattern.right:
                state.offset += left.pattern.length
            elif state.rightmost != -1:
                state.base, state.offset = state.rightmost, state.size
            elif state.size != -1:
                state.offset += state.size
            else:
                state.base = -2
            rightmost, size = state.rightmost, state.size
            if not self.place(right, state, operands):
                return False
            state.base, state.offset = base, offset
            if state.rightmost == -1 and state.size != -1 and rightmost != -1 and size != -1:
                state.rightmost = rightmost
                state.size += size
            return True
        if kind == "p_left":
            base = state.base
            state.base = -2
            if not self.place(equation.parts[0], state, operands):
                return False
            state.base = base
            return True
        if not self.place(equation.parts[0], state, operands):
            return False
        state.size = -1
        return True


def _fields(expression: Expression) -> set[Symbol]:
    if expression[0] == "field":
        return {expression[1]}
    found: set[Symbol] = set()
    for part in expression[1:]:
        if isinstance(part, tuple):
            found |= _fields(part)
    return found


def compile_specification(
    folder: Traversable,
    name: str,
    defines: dict[str, str] | None = None,
    case_sensitive: bool = False,
    enforce_local: bool = False,
) -> Specification:
    tree, source = parse(folder, name, defines)
    return Compiler(source, enforce_local).run(tree, case_sensitive)

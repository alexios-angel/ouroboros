"""Numbers for how hard a printed C function is to read.

The text is parsed only as far as its statements: where the conditions,
loops, labels and jumps are and how they nest. An expression is a run of
tokens with its brackets matched, which is all the counts below need.

    for score in functions(text):
        print(score.name, score.cognitive)

Five numbers are worked out per function:

- `lines`: lines with code on them.
- `cyclomatic`: one, plus one for each `if`, loop, `case`, `&&`, `||` and `?`.
- `nesting`: how deep the deepest condition, loop or `switch` sits. An
  `else if` is as deep as the `if` it follows.
- `volume`: Halstead's, `N * log2(n)` for `N` operators and operands of which
  `n` are different. Names, numbers and literals are operands; keywords,
  punctuation and each pair of brackets are operators.
- `cognitive`: cognitive complexity, with what a `goto` costs counted.

Cognitive complexity adds one for each `if`, `else if`, `else`, loop,
`switch`, `?`, `goto`, each run of one logical operator within one pair of
brackets, and for a function that calls itself. An `if` (not an `else if`),
a loop, a `switch` and a `?` add one more for each condition, loop or
`switch` they are inside.

That rule alone can score a loop written with `goto` no worse than the loop,
so one thing is added, after Enders' dissertation: a `goto` also deepens the
nesting of everything between itself and its label by one. Where such
stretches overlap they add up. The label costs nothing.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cache
from itertools import pairwise

from lark import Lark, Token, Tree

from ouroboros.core.grammar import compiled

_GRAMMAR = r"""
start: (definition | declaration)*
definition: head? block
declaration: head? (EQUAL soup)? ";"
block: "{" _statement* "}"
_statement: block | if_ | while_ | do_ | for_ | switch_ | case_ | default_
    | label | goto_ | jump | simple
if_: "if" paren _statement ("else" _statement)?
while_: "while" paren _statement
do_: "do" _statement "while" paren ";"
for_: "for" paren _statement
switch_: "switch" paren _statement
case_: "case" plain ":"
default_: "default" ":"
label: LABEL ":"
goto_: "goto" soup ";"
jump: ("break" | "continue" | "return") soup? ";"
simple: soup? ";"
paren: "(" (soup | ";")* ")"
index: "[" soup? "]"
braces: "{" soup "}"
soup: _part (_part | LABEL)*
_part: _atom | EQUAL | braces | ":"
plain: _atom+
head: _atom+
_atom: paren | index | NAME | NUMBER | STRING | CHAR | OP | QUESTION

LABEL.2: /(?!(?:default|case)\b)[A-Za-z_]\w*(?=\s*:(?!:))/
// A line for the preprocessor, with the lines it goes on to.
DIRECTIVE.3: /#(?:\\\n|[^\n])*/
QUESTION: "?"
EQUAL: "="
OP: "->" | "++" | "--" | "<<=" | ">>=" | "<<" | ">>" | "<=" | ">=" | "==" | "!=" | "&&" | "||"
    | "-=" | "+=" | "*=" | "/=" | "%=" | "&=" | "|=" | "^="
    | "-" | "+" | "*" | "/" | "%" | "&" | "|" | "^" | "~" | "!" | "<" | ">" | "." | ","
%import ouro.NAME
%import ouro.C_NUMBER -> NUMBER
%import ouro.DOUBLE_QUOTED -> STRING
%import ouro.SINGLE_QUOTED -> CHAR
%import ouro.ANY_COMMENT -> COMMENT
%import common.WS
%ignore WS
%ignore DIRECTIVE
%ignore COMMENT
"""

_OPERANDS = frozenset({"NAME", "NUMBER", "STRING", "CHAR", "LABEL"})
_CLOSERS = frozenset({")", "]", "}"})
_DECISIONS = frozenset({"if", "while", "for", "case", "&&", "||", "?"})
_LOOPS = frozenset({"while_", "do_", "for_", "switch_"})


@cache
def _parser() -> Lark:
    return compiled(_GRAMMAR, keep_all_tokens=True, propagate_positions=True)


@dataclass(frozen=True, slots=True)
class Score:
    """What one function scores."""

    name: str
    lines: int
    cyclomatic: int
    nesting: int
    volume: float
    cognitive: int
    gotos: int


def _tokens(tree: Tree) -> list[Token]:
    return [token for token in tree.scan_values(lambda value: isinstance(value, Token))]


def _trees(tree: Tree) -> list[Tree]:
    return [child for child in tree.children if isinstance(child, Tree)]


class _Reader:
    """Walks one function's statements and adds up what they cost."""

    def __init__(self, body: Tree) -> None:
        self.cognitive = 0
        self.deepest = 0
        labels = {str(node.children[0]): node.meta.start_pos for node in body.find_data("label")}
        # The stretch of text each goto jumps over, from where to where.
        self.jumps: list[tuple[int, int]] = []
        self.gotos = 0
        for node in body.find_data("goto_"):
            self.gotos += 1
            target = labels.get("".join(_tokens(node)[1:-1]))
            if target is not None:
                self.jumps.append(
                    (min(node.meta.start_pos, target), max(node.meta.start_pos, target))
                )
        self.statement(body, 0)

    def nested(self, at: int, nesting: int) -> None:
        """Count a construct at `at` that costs more the deeper it sits."""
        self.cognitive += 1 + nesting + sum(1 for low, high in self.jumps if low < at < high)

    def statement(self, node: Tree, nesting: int, chained: bool = False) -> None:
        kind = node.data
        parts = _trees(node)
        if kind == "block":
            for part in parts:
                self.statement(part, nesting)
        elif kind == "if_":
            self.deepest = max(self.deepest, nesting + 1)
            if chained:
                self.cognitive += 1
            else:
                self.nested(node.meta.start_pos, nesting)
            self.expression(parts[0], nesting)
            self.statement(parts[1], nesting + 1)
            if len(parts) > 2:
                if parts[2].data == "if_":
                    self.statement(parts[2], nesting, chained=True)
                else:
                    self.cognitive += 1
                    self.statement(parts[2], nesting + 1)
        elif kind in _LOOPS:
            self.deepest = max(self.deepest, nesting + 1)
            self.nested(node.meta.start_pos, nesting)
            for part in parts:
                if part.data == "paren":
                    self.expression(part, nesting)
                else:
                    self.statement(part, nesting + 1)
        else:
            if kind == "goto_":
                self.cognitive += 1
            for part in parts:
                self.expression(part, nesting)

    def expression(self, node: Tree, nesting: int) -> None:
        """Count the `?`s of an expression, and its runs of one logical operator."""
        last = None
        for child in node.children:
            if isinstance(child, Tree):
                self.expression(child, nesting)
            elif child.type == "QUESTION":
                self.nested(child.start_pos or 0, nesting)
            elif child in ("&&", "||"):
                self.cognitive += child != last
                last = str(child)


def _score(definition: Tree) -> Score | None:
    head, body = definition.children[0], definition.children[-1]
    # A definition with no brackets before its body is a structure, not a function.
    if not isinstance(head, Tree) or head is body or not any(head.find_data("paren")):
        return None
    # The name before the last brackets: a macro written before the function has some too.
    named = [str(one) for one, after in pairwise(head.children) if isinstance(after, Tree)]
    name = named[-1] if named else ""
    tokens = _tokens(definition)
    words = [str(token) for token in tokens]
    reader = _Reader(body)
    inside = _tokens(body)
    calls_itself = any(
        token.type == "NAME" and token == name and following == "("
        for token, following in pairwise(inside)
    )
    operators = Counter(
        str(token) for token in tokens if token.type not in _OPERANDS and token not in _CLOSERS
    )
    operands = Counter(str(token) for token in tokens if token.type in _OPERANDS)
    different = len(operators) + len(operands)
    volume = (operators.total() + operands.total()) * math.log2(different) if different else 0.0
    return Score(
        name,
        len({token.line for token in tokens}),
        1 + sum(1 for word in words if word in _DECISIONS),
        reader.deepest,
        volume,
        reader.cognitive + calls_itself,
        reader.gotos,
    )


def functions(text: str) -> Iterator[Score]:
    """The score of every function defined in a piece of C, in order."""
    for top in _trees(_parser().parse(text)):
        found = _score(top) if top.data == "definition" else None
        if found is not None:
            yield found


def code_lines(text: str) -> int:
    """Lines of a piece of C with code on them: not blank, and not only comment."""
    return len({token.line for token in _parser().lex(text)})


def summary(text: str) -> str:
    """One line for a body of C: totals and the worst function of each number."""
    scores = list(functions(text))
    if not scores:
        return "structure of 0 functions"
    count = len(scores)
    return (
        f"structure of {count} functions:"
        f" cognitive {sum(s.cognitive for s in scores) / count:.1f} mean,"
        f" {max(s.cognitive for s in scores)} worst;"
        f" cyclomatic {sum(s.cyclomatic for s in scores) / count:.1f} mean,"
        f" {max(s.cyclomatic for s in scores)} worst;"
        f" nesting {max(s.nesting for s in scores)} deepest;"
        f" Halstead volume {sum(s.volume for s in scores) / count:.0f} mean"
    )

"""What the printers of stack-machine code share: values written where they are used.

Once the operand stack has been followed (`passes/bytecode/stack_values.py`) an
instruction names the values it takes. A printer holds each value as text
until its use is written, and gives it a name of its own only when a
statement in between could change what that text means. The Java and Python
printers are this plus their own spelling.
"""

from __future__ import annotations

from dataclasses import dataclass

from xdsl.ir import SSAValue

INDENT = "    "


@dataclass(slots=True)
class Held:
    """A value not yet written anywhere: its text, and what could make that text stale."""

    text: str
    # Whether it can stand as an operand without parentheses.
    atom: bool
    # How many of its uses are still to come.
    left: int
    # The variable it reads, when it is only that; None for anything computed.
    local: int | str | None = None
    # Whether it is the same wherever it is written: a constant, `this`, a named value.
    fixed: bool = False
    # Set for a value that has no text of its own: an object made by Java's
    # `new` whose constructor has not run, the nothing Python puts before a call.
    fresh: str = ""


class Values:
    """The values of one function being printed, and the lines written so far."""

    def __init__(self) -> None:
        self.lines: list[str] = []
        self.depth = 1
        self.held: dict[SSAValue, Held] = {}
        self.named = 0
        self.notes: list[str] = []

    def line(self, text: str) -> None:
        self.lines.append(INDENT * self.depth + text)

    def declared(self, value: SSAValue, held: Held, name: str) -> str:
        """The statement that gives `held` the name `name`, in the printer's language."""
        raise NotImplementedError

    def take(self, value: SSAValue, tight: bool = False) -> str:
        """The text of `value` for the use being written now."""
        held = self.held[value]
        held.left -= 1
        if held.left <= 0:
            del self.held[value]
        return f"({held.text})" if tight and not held.atom else held.text

    def settle(self, writes: int | str | None = None, calls: bool = True) -> None:
        """Before a statement: write out what it could change the meaning of.

        Something computed is given a name before any statement that does not
        use it up, so it is still worked out first; a plain read of a variable
        only before a statement that writes that variable.
        """
        for value, held in list(self.held.items()):
            if held.fixed or held.fresh:
                continue
            if (held.local is None and calls) or (held.local is not None and held.local == writes):
                self.name_it(value, held)

    def name_it(self, value: SSAValue, held: Held) -> str:
        """Give a held value a name of its own, and work it out here."""
        name = f"value_{self.named}"
        self.named += 1
        self.line(self.declared(value, held, name))
        self.held[value] = Held(name, True, held.left, fixed=True)
        return name

    def hold(
        self,
        value: SSAValue,
        text: str,
        atom: bool = False,
        local: int | str | None = None,
        fixed: bool = False,
        fresh: str = "",
    ) -> None:
        uses = sum(1 for _ in value.uses)
        held = Held(text, atom, uses, local, fixed, fresh)
        self.held[value] = held
        # Something computed and used more than once is worked out once, here.
        if uses != 1 and local is None and not fixed and not fresh:
            self.settle()
            if not self.held[value].fixed:
                self.name_it(value, held)

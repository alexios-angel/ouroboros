"""The part of the flat interface for operands and equates: what an instruction's operand shows,
and the names a program gives the numbers there.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ouroboros.analysis.session import WINDOW
from ouroboros.api.flat_data import Data
from ouroboros.api.flat_memory import FlatMemory
from ouroboros.api.ghidra.errors import DuplicateNameException, InvalidInputException
from ouroboros.api.ghidra.offsets import MASK64, java_long
from ouroboros.db.program import InstructionRow
from ouroboros.sleigh.decoder import decode
from ouroboros.sleigh.operands import Scalar, operand_objects

if TYPE_CHECKING:
    from ouroboros.api.flat import FlatProgramAPI


# What Java's `String.trim` takes off the ends of a name.
JAVA_BLANKS = "".join(map(chr, range(0x21)))


@dataclass(slots=True, frozen=True)
class Equate:
    """A name the program gives a number, where an operand or data shows it (Ghidra's
    `Equate`): the name, the number (unsigned, in 64 bits), and where it is shown, each an
    address and an operand, in the order it was put there."""

    name: str
    value: int
    references: tuple[tuple[int, int], ...] = ()


class FlatEquates(FlatMemory):
    """Reads operands and names their numbers, for `FlatProgramAPI`."""

    def _operands(self, instruction: InstructionRow) -> list[list[Scalar | int | str]]:
        analysis = self.analysis
        address = instruction.address
        data = self.program.read(address, WINDOW)
        return operand_objects(
            decode(analysis.language, data, address, analysis.contexts.get(address))
        )

    def getNumOperands(self, instruction: InstructionRow) -> int:
        return len(self._operands(instruction))

    def getOpObjects(self, instruction: InstructionRow, index: int) -> list[Scalar | int | str]:
        """What operand `index` of `instruction` shows, as Ghidra's `Instruction.getOpObjects`
        gives it: registers by name, addresses as numbers, and numbers as `Scalar`s; nothing for
        an operand the instruction does not have."""
        operands = self._operands(instruction)
        return operands[index] if 0 <= index < len(operands) else []

    def _equate(self, name: str) -> Equate | None:
        row = self.program.execute("SELECT value FROM equates WHERE name = ?", (name,)).fetchone()
        if row is None:
            return None
        shown = self.program.execute(
            "SELECT address, operand FROM equate_references WHERE name = ? ORDER BY rowid",
            (name,),
        )
        return Equate(
            name, row[0] & MASK64, tuple((address, operand) for address, operand in shown)
        )

    def _shown(self, address: int, operand: int) -> list[str]:
        """The names of the equates at an operand, in the order they were put there."""
        rows = self.program.execute(
            "SELECT name FROM equate_references WHERE address = ? AND operand = ? ORDER BY rowid",
            (address, operand),
        )
        return [name for (name,) in rows]

    def createEquate(
        self, place: InstructionRow | Data, operand: int | str, name: str | None = None
    ) -> Equate:
        """Name the number that operand `operand` of an instruction shows, or, as
        `createEquate(data, name)`, the number data holds, as Ghidra's `createEquate` does: the
        number unsigned in the bits it is shown in, and the equate in place of any other at that
        operand, which keeps its name though it is then shown nowhere."""
        if isinstance(place, Data):
            name, operand = str(operand), 0
            if not isinstance(place.value, int):
                raise InvalidInputException(
                    f"Unable to create equate on non-scalar value at {self._text(place.address)}"
                )
            value = place.value & ((1 << (8 * place.length)) - 1)
        else:
            assert isinstance(operand, int) and name is not None
            scalars = (thing for thing in self.getOpObjects(place, operand))
            scalar = next((thing for thing in scalars if isinstance(thing, Scalar)), None)
            if scalar is None:
                raise InvalidInputException(
                    "Unable to create equate on non-scalar instruction operand at "
                    + self._text(place.address)
                )
            value = scalar.unsigned
        if self._equate(name) is not None:
            raise DuplicateNameException(f"{name} already exists for an equate.")
        if not name.strip(JAVA_BLANKS):
            raise InvalidInputException("Name is empty string.")
        execute = self.program.execute
        execute("INSERT INTO equates (name, value) VALUES (?, ?)", (name, java_long(value)))
        at = (place.address, operand)
        execute("DELETE FROM equate_references WHERE address = ? AND operand = ?", at)
        execute(
            "INSERT INTO equate_references (address, operand, name) VALUES (?, ?, ?)", (*at, name)
        )
        self.program.commit()
        made = self._equate(name)
        assert made is not None
        return made

    def getEquate(
        self, place: InstructionRow | Data, operand: int = 0, value: int | None = None
    ) -> Equate | None:
        """The equate at operand `operand` of an instruction whose number is `value`, or, as
        `getEquate(data)`, the one at data whose number is the data's value as Ghidra reads it,
        which is signed for a byte nothing defines."""
        if isinstance(place, Data):
            if not isinstance(place.value, int):
                return None
            operand, value = 0, place.value
        assert value is not None
        for name in self._shown(place.address, operand):
            equate = self._equate(name)
            if equate is not None and equate.value == value & MASK64:
                return equate
        return None

    def getEquates(self, instruction: InstructionRow, operand: int) -> list[Equate]:
        found = (self._equate(name) for name in self._shown(instruction.address, operand))
        return [equate for equate in found if equate is not None]

    def removeEquate(
        self, place: InstructionRow | Data, operand: int = 0, value: int | None = None
    ) -> None:
        """Take the equate whose number is `value` off operand `operand` of an instruction, or,
        as `removeEquate(data)`, every equate off data. An equate then shown nowhere is removed.
        Where there is no such equate Ghidra fails, and this does nothing."""
        if isinstance(place, Data):
            self._unshow(self._shown(place.address, 0), place.address, 0)
            return
        equate = self.getEquate(place, operand, value)
        if equate is not None:
            self._unshow([equate.name], place.address, operand)

    def removeEquates(self, instruction: InstructionRow, operand: int) -> None:
        address = instruction.address
        self._unshow(self._shown(address, operand), address, operand)

    def _unshow(self, names: list[str], address: int, operand: int) -> None:
        execute = self.program.execute
        for name in names:
            execute(
                "DELETE FROM equate_references WHERE rowid = (SELECT min(rowid) FROM"
                " equate_references WHERE name = ? AND address = ? AND operand = ?)",
                (name, address, operand),
            )
        self._forget(names)
        self.program.commit()

    def _forget(self, names: list[str]) -> None:
        """Remove each of these equates that is shown nowhere now."""
        for name in names:
            self.program.execute(
                "DELETE FROM equates WHERE name = ? AND NOT EXISTS"
                " (SELECT 1 FROM equate_references WHERE name = ?)",
                (name, name),
            )


class EquateTable:
    """Equates as Ghidra's `EquateTable` hands them out, in the order they were made."""

    def __init__(self, api: FlatProgramAPI) -> None:
        self.api = api

    def getEquate(self, name: str) -> Equate | None:
        return self.api._equate(name)

    def getEquates(self) -> Iterator[Equate]:
        names = self.api.program.execute("SELECT name FROM equates ORDER BY rowid").fetchall()
        for (name,) in names:
            equate = self.api._equate(name)
            if equate is not None:
                yield equate

"""What Ghidra says of what cannot be done, as the Java exceptions a script catches by name."""

from __future__ import annotations

from ouroboros.api.java import JavaException, RuntimeException


class UsrException(JavaException, java="ghidra.util.exception.UsrException"):
    """Ghidra's error for what a user asked that cannot be done."""


class MemoryAccessException(UsrException, java="ghidra.program.model.mem.MemoryAccessException"):
    """No memory holds what was asked for, as Ghidra says it."""


class CodeUnitInsertionException(
    UsrException, java="ghidra.program.model.util.CodeUnitInsertionException"
):
    """What was to be defined would overlap what is defined already, as Ghidra says it."""


class DuplicateNameException(UsrException, java="ghidra.util.exception.DuplicateNameException"):
    """A name is taken already, as Ghidra says it."""


class InvalidInputException(UsrException, java="ghidra.util.exception.InvalidInputException"):
    """What was given cannot be used, as Ghidra says it."""


class MemoryConflictException(
    UsrException, java="ghidra.program.model.mem.MemoryConflictException"
):
    """A block would lie over memory there is, as Ghidra says it."""


class AddressOverflowException(
    UsrException, java="ghidra.program.model.address.AddressOverflowException"
):
    """An address would go past the end of its space, as Ghidra says it."""

    unsaid = "Displacement would result in an illegal address value."


class AddressOutOfBoundsException(
    RuntimeException, java="ghidra.program.model.address.AddressOutOfBoundsException"
):
    """An address that its space does not hold, as Ghidra says it."""

    unsaid = "Address not contained in memory."


class AddressFormatException(
    UsrException, java="ghidra.program.model.address.AddressFormatException"
):
    """Text that is no address, as Ghidra says it."""

    unsaid = "Cannot parse string into address."

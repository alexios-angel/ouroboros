"""Whole numbers as a machine's words hold them."""


def mask(bits: int) -> int:
    """The highest number of `bits` bits."""
    return (1 << bits) - 1


def as_signed(value: int, bits: int) -> int:
    """`value`, a number of `bits` bits, read as a signed one."""
    return value - (1 << bits) if value >> (bits - 1) else value

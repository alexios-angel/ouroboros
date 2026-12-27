"""The text `toAddr` reads, as Ghidra's `AddressEvaluator` reads it: numbers, names and
addresses, joined by C's operators.
"""

from __future__ import annotations

import decimal
from collections.abc import Iterator
from typing import TYPE_CHECKING

from lark import Token, Tree
from lark.exceptions import LarkError

from ouroboros.api.ghidra.addresses import Address, AddressFactory, AddressSpace
from ouroboros.api.ghidra.errors import AddressOutOfBoundsException
from ouroboros.api.ghidra.offsets import java_long
from ouroboros.api.java import ArithmeticException
from ouroboros.core.grammar import Grammar

if TYPE_CHECKING:
    from ouroboros.api.ghidra.program import Program


class _NoValue(Exception):
    """An expression Ghidra works out to nothing: `toAddr` gives None for it."""


# The text `toAddr` reads, as Ghidra's `AddressEvaluator` reads it: words joined by C's
# operators, by C's precedence, each from the left. A word is what lies between blanks and
# the characters of the operators, as Ghidra cuts the text; only a blank is a blank.
_EXPRESSION = Grammar(
    r"""
    ?start: or_
    ?or_: and_ | or_ OR and_ -> binary
    ?and_: bits_or | and_ AND bits_or -> binary
    ?bits_or: bits_xor | bits_or BITS_OR bits_xor -> binary
    ?bits_xor: bits_and | bits_xor BITS_XOR bits_and -> binary
    ?bits_and: equality | bits_and BITS_AND equality -> binary
    ?equality: order | equality (EQUAL | UNEQUAL) order -> binary
    ?order: shift | order (BELOW | ABOVE | TO | FROM) shift -> binary
    ?shift: sum | shift (LEFT | RIGHT) sum -> binary
    ?sum: product | sum (PLUS | MINUS) product -> binary
    ?product: unary | product (TIMES | OVER) unary -> binary
    ?unary: WORD | "(" or_ ")" | (PLUS | MINUS | INVERT | NOT) unary -> unary
    OR: "||"
    AND: "&&"
    BITS_OR: "|"
    BITS_XOR: "^"
    BITS_AND: "&"
    EQUAL: "=="
    UNEQUAL: "!="
    BELOW: "<"
    ABOVE: ">"
    TO: "<="
    FROM: ">="
    LEFT: "<<"
    RIGHT: ">>"
    PLUS: "+"
    MINUS: "-"
    TIMES: "*"
    OVER: "/"
    INVERT: "~"
    NOT: "!"
    WORD: /[^ +\-*\/()<>|^&~=!]+/
    %ignore " "
    """
)


# C's endings of a number's type, which Ghidra drops: the first that fits.
_SUFFIXES = ("ull", "llu", "ul", "lu", "ll", "l", "u")
INT = 1 << 32
# ponytail: Java shifts a number up to 2**31 bits wide; this stops at 2**20, which no
# address comes near, so that a shift cannot take the machine's memory.
WIDEST = 1 << 20


def evaluate(program: Program, text: str) -> Address | None:
    """What Ghidra's `toAddr(text)` gives: the address `text` works out to, or None where it
    is no expression or a word in it names nothing. A value no address can be, and a sum
    Java cannot do, stop the script as they stop Ghidra's."""
    try:
        tree = _EXPRESSION.parse(text)
    except LarkError:
        return None
    # Every word is read before anything is worked out, as Ghidra does.
    values: dict[str, int | Address] = {}
    for word in _words(tree):
        value = _word(program, word)
        if value is None:
            return None
        values[str(word)] = value
    try:
        value = _value(tree, values)
    except _NoValue:
        return None
    return value if isinstance(value, Address) else _offset(program._space, value)


def _words(tree: Tree | Token) -> Iterator[Token]:
    if isinstance(tree, Token):
        if tree.type == "WORD":
            yield tree
        return
    for child in tree.children:
        yield from _words(child)


def _word(program: Program, word: str) -> int | Address | None:
    """A word's value: a number in hexadecimal, else an address as the factory reads one,
    else the one label or function of that name, else the start of the block of that name."""
    digits = word.lower()
    for suffix in _SUFFIXES:
        if digits.endswith(suffix):
            digits = digits[: -len(suffix)]
            break
    digits = digits.removeprefix("0x")
    if digits and not digits.strip("0123456789abcdef"):
        return int(digits, 16)
    space = program._space
    address = AddressFactory(space).getAddress(word)
    if address is not None:
        return address
    places = {symbol.address for symbol in program._inner.api.symbols.named(word)}
    if len(places) == 1:
        return Address(places.pop(), space)
    block = program._inner.api.getMemoryBlock(word)
    return None if block is None else Address(block.start, space)


def _value(tree: Tree | Token, values: dict[str, int | Address]) -> int | Address:
    if isinstance(tree, Token):
        return values[str(tree)]
    if tree.data == "unary":
        operator, operand = tree.children
        assert isinstance(operator, Token)
        return _unary(operator.type, _value(operand, values))
    left, operator, right = tree.children
    assert isinstance(operator, Token)
    return _binary(operator.type, _value(left, values), _value(right, values))


def _unary(operator: str, value: int | Address) -> int | Address:
    if operator == "PLUS":
        return value
    if isinstance(value, Address):
        if operator == "NOT":
            raise _NoValue
        # Java works it out on the offset as a `long`, which `getNewAddress` takes back
        # from sign extension.
        return value.getNewAddress(~value if operator == "INVERT" else -value)
    if operator == "NOT":
        return int(value == 0)
    return ~value if operator == "INVERT" else -value


def _binary(operator: str, left: int | Address, right: int | Address) -> int | Address:
    if isinstance(left, Address):
        if isinstance(right, Address):
            return _addresses(operator, left, right)
        return _moved(operator, left, right)
    if isinstance(right, Address):
        raise _NoValue
    return _numbers(operator, left, right)


def _numbers(operator: str, left: int, right: int) -> int:
    """Two numbers, as Java's `BigInteger` works them out."""
    match operator:
        case "PLUS":
            return left + right
        case "MINUS":
            return left - right
        case "TIMES":
            return left * right
        case "OVER":
            return _quotient(left, right)
        case "LEFT":
            return _shifted(left, _int(right))
        case "RIGHT":
            return _shifted(left, -_int(right))
        case "BITS_AND":
            return left & right
        case "BITS_OR":
            return left | right
        case "BITS_XOR":
            return left ^ right
        case "AND":
            return int(left != 0 and right != 0)
        case "OR":
            return int(left != 0 or right != 0)
        # Ghidra's `!=` gives what its `==` gives.
        case "EQUAL" | "UNEQUAL":
            return int(left == right)
    return _compared(operator, (left > right) - (left < right))


def _moved(operator: str, address: Address, number: int) -> int | Address:
    """An address and a number: an address, or 1 or 0 for a comparison."""
    match operator:
        case "PLUS":
            return address.add(_exact(number, 64, "long"))
        case "MINUS":
            return address.subtract(_exact(number, 64, "long"))
        case "TIMES":
            return _offset(address.space, address * number)
        case "OVER":
            return _offset(address.space, _quotient(int(address), number))
        case "LEFT":
            return _offset(address.space, _shifted(int(address), _exact(number, 32, "int")))
        case "RIGHT":
            return _offset(address.space, _shifted(int(address), -_exact(number, 32, "int")))
        case "BITS_AND":
            return _offset(address.space, address & number)
        case "BITS_OR":
            return _offset(address.space, address | number)
        case "BITS_XOR":
            return _offset(address.space, address ^ number)
        case "EQUAL" | "BELOW" | "ABOVE" | "TO" | "FROM":
            return _compared(operator, (address > number) - (address < number))
    raise _NoValue


def _addresses(operator: str, left: Address, right: Address) -> int:
    """Two addresses: a number."""
    match operator:
        case "PLUS":
            return java_long(left + right)
        case "MINUS":
            return left.subtract(right)
        case "BITS_AND":
            return left & right
        case "BITS_OR":
            return left | right
        case "BITS_XOR":
            return left ^ right
        case "EQUAL" | "BELOW" | "ABOVE" | "TO" | "FROM":
            return _compared(operator, left.compareTo(right))
    raise _NoValue


def _compared(operator: str, order: int) -> int:
    """1 where `order` (below 0, 0 or above it) is what `operator` asks, else 0."""
    wanted = {"EQUAL": (0,), "BELOW": (-1,), "ABOVE": (1,), "TO": (-1, 0), "FROM": (0, 1)}
    return int(order in wanted[operator])


def _quotient(left: int, right: int) -> int:
    """`left / right` as Java divides: toward 0."""
    if right == 0:
        raise ArithmeticException("BigInteger divide by zero")
    quotient = abs(left) // abs(right)
    return quotient if (left < 0) == (right < 0) else -quotient


def _shifted(value: int, count: int) -> int:
    """`value` shifted left by `count` bits, or right where `count` is below 0."""
    if count <= 0:
        return value >> -count
    if value and value.bit_length() + count > WIDEST:
        raise ArithmeticException("BigInteger would overflow supported range")
    return value << count


def _int(value: int) -> int:
    """`value` in 32 bits, as Java's `intValue` gives it."""
    return (value + INT // 2) % INT - INT // 2


def _exact(value: int, bits: int, kind: str) -> int:
    """`value`, which must fit in a Java number of `bits` bits."""
    if not -(1 << (bits - 1)) <= value < 1 << (bits - 1):
        raise ArithmeticException(f"BigInteger out of {kind} range")
    return value


def _offset(space: AddressSpace, value: int) -> Address:
    """The address at the number an expression worked out to."""
    # Java writes every digit, where Python's `str` stops at 4,300 of them.
    said = decimal.Decimal(value)
    if value < 0:
        raise AddressOutOfBoundsException(
            f"Address out of bounds. Expression evaluated to a negative value: {said}"
        )
    if value > space.space.mask:
        raise AddressOutOfBoundsException(
            "Address out of bounds. Expression evaluated to a value larger than max address:"
            f" {said}"
        )
    return Address(value, space)

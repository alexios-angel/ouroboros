"""A processor language laid out flat, for the compiled decoder.

The compiled decoder (`crates/ouro-sleigh`) reads a language from one
run of 64-bit words, which this module writes from the `.psla` database. Each
record is described where the Rust reads it, in `src/image.rs` and the files
beside it; a function here that writes one names it. `FORMAT` is the same
number in both and goes up in both together.

The compiled decoder repeats the Python one only where the two can be shown
equal. Whatever a language has beyond that makes `build` raise `Unsupported`,
and the language is then decoded by the Python alone.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import sys
import zlib
from array import array
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ouroboros.core.bits import as_signed
from ouroboros.sleigh.compile_sla import unpack
from ouroboros.sleigh.language import unpack_text

if TYPE_CHECKING:
    from ouroboros.sleigh.language import Language

FORMAT = 2
_MAGIC = 0x4F55_524F_494D_4731  # "OUROIMG1"
_HEADER_WORDS = 16
_M64 = (1 << 64) - 1
# The widest context register the compiled decoder has room for, in bits.
_WIDEST_CONTEXT = 128

_SYMBOL_KINDS = {
    "varnode": 0, "varlist": 1, "valuemap": 2, "start": 3, "end": 4, "next2": 5, "epsilon": 6,
    "value": 7, "context": 7, "name": 8,
}  # fmt: skip
_LEAF_EXPRESSIONS = {"start": 4, "end": 5, "next2": 6}
_UNARY_EXPRESSIONS = {"neg": 8, "not": 9}
_BINARY_EXPRESSIONS = {
    op: 10 + at for at, op in enumerate(("+", "-", "*", "<<", ">>", "&", "|", "^", "/"))
}
# Template constants: real, handle, start, next, next2, current space and its
# size, a named space, a label, and the four that need a flow override.
_REAL, _HANDLE, _SPACEID, _RELATIVE = 0, 1, 7, 8
_BARE_CONSTANTS = {2, 3, 4, 5, 6, 9, 10, 11, 12}
_BUILD, _DELAY_SLOT, _LABEL, _CROSSBUILD = 60, 61, 65, 66
# The value the specification's compiler stores where a value map has no entry.
_MISSING_VALUE = 0xBADBEEF


class Unsupported(Exception):
    """The language has something the compiled decoder does not repeat."""


def _need(condition: object, what: str) -> None:
    if not condition:
        raise Unsupported(what)


def _signed(value: Any, what: str) -> int:
    """`value` as a signed word."""
    _need(isinstance(value, int) and -(1 << 63) <= value < 1 << 63, f"{what} does not fit a word")
    return int(value)


def _count(value: Any, what: str, limit: int = 1 << 31) -> int:
    """`value` as a count or an offset: a small number that is not negative."""
    _need(isinstance(value, int) and 0 <= value < limit, f"{what} is out of range")
    return int(value)


def _bits(value: Any, what: str) -> int:
    """`value` as 64 bits with no sign, stored in a signed word."""
    _need(isinstance(value, int) and 0 <= value <= _M64, f"{what} does not fit 64 bits")
    return as_signed(int(value), 64)


def _halves(value: int) -> tuple[int, int]:
    """Bits of the context register as two words, the low half first."""
    return as_signed(value & _M64, 64), as_signed(value >> 64, 64)


class _Writer:
    """Lays one language out. Every `_x` method that returns a number returns a reference."""

    def __init__(self, language: Language) -> None:
        self.language = language
        self.words = array("q", bytes(8 * _HEADER_WORDS))
        self.text = bytearray()
        self._texts: dict[str, int] = {}
        self._symbols: dict[int, int] = {}
        self._trees: dict[int, int] = {}
        self._db = sqlite3.connect(f"file:{language.path.as_posix()}?mode=ro", uri=True)
        meta = dict(self._db.execute("SELECT key, value FROM meta"))
        self._dictionary: bytes = meta["zdict"]
        self._subtables = {ident for (ident,) in self._db.execute("SELECT id FROM subtables")}
        # Every constructor gets its place first, so that a tree, or an
        # expression in another constructor, can point at one not yet written.
        self._constructors: dict[int, int] = {}
        for (key,) in self._db.execute("SELECT key FROM constructors ORDER BY key"):
            self._constructors[key] = len(self.words)
            self.words.extend([0] * 10)

    def close(self) -> None:
        self._db.close()

    def put(self, *words: int) -> int:
        """Append words and give the reference to the first."""
        at = len(self.words)
        self.words.extend(words)
        return at

    def string(self, text: str) -> int:
        """A text reference: where the text starts and how long it is, in bytes."""
        found = self._texts.get(text)
        if found is None:
            data = text.encode()
            _need(len(self.text) < 1 << 31 and len(data) < 1 << 31, "the text is too long")
            found = len(self.text) << 32 | len(data)
            self._texts[text] = found
            self.text += data
        return found

    # The whole image

    def image(self) -> bytes:
        language = self.language
        _need(
            language.context_bits <= _WIDEST_CONTEXT,
            f"a context register wider than {_WIDEST_CONTEXT} bits",
        )
        _need(all(space.size <= 8 for space in language.spaces), "an address wider than 8 bytes")
        _need(0 <= language.unique_base <= _M64 - 0x100, "temporaries outside 64 bits")
        masks = self.put(*(_bits(space.mask, "a space's mask") for space in language.spaces))
        root = self.tree(language.root.id)
        for key, at in self._constructors.items():
            self.constructor(key, at)
        self.words[:_HEADER_WORDS] = array("q", [
            _MAGIC, FORMAT, len(self.words), len(self.text), language.context_bits,
            language.default_space.index, language.default_space.size, language.unique_space.index,
            language.unique_base, _bits(language.unique_mask & _M64, "the mask of temporaries"),
            len(language.spaces), masks, root, 0, 0, 0,
        ])  # fmt: skip
        words = self.words
        if sys.byteorder == "big":
            words = array("q", words)
            words.byteswap()
        return words.tobytes() + bytes(self.text)

    # Decision trees (image/tree.rs)

    def tree(self, subtable: int) -> int:
        found = self._trees.get(subtable)
        if found is None:
            (packed,) = self._db.execute(
                "SELECT tree FROM subtables WHERE id = ?", (subtable,)
            ).fetchone()
            _need(packed is not None, "a table of constructors with no decision tree")
            found = self._tree_node(subtable, unpack(packed))
            self._trees[subtable] = found
        return found

    def _tree_node(self, subtable: int, node: list[Any]) -> int:
        on_context, start_bit, bit_count, below = node
        if bit_count == 0:
            candidates = [
                words for pair in below if (words := self._candidate(subtable, pair)) is not None
            ]
            return self.put(2, len(candidates), *(word for words in candidates for word in words))
        _need(
            0 < bit_count <= 16 and len(below) == 1 << bit_count,
            "a decision that is not a full fan",
        )
        children = [self._tree_node(subtable, child) for child in below]
        mask = (1 << bit_count) - 1
        if on_context:
            down = self.language.context_bits - start_bit - bit_count
            _need(down >= 0 and start_bit >= 0, "a decision on bits outside the context")
            return self.put(1, 0, 0, down, mask, *children)
        _need(start_bit >= 0, "a decision on bits before the instruction")
        byte, bit = divmod(start_bit, 8)
        byte_count = (bit + bit_count - 1) // 8 + 1
        _need(byte_count <= 8, "a decision on more than 8 bytes")
        return self.put(0, byte, byte_count, byte_count * 8 - bit - bit_count, mask, *children)

    def _candidate(self, subtable: int, pair: list[Any]) -> tuple[int, ...] | None:
        """One constructor a leaf offers, or None when its patterns can never match."""
        index, instruction, context = pair
        constructor = self._constructors.get(subtable << 20 | index)
        _need(constructor is not None, "a decision tree names a constructor that is not there")
        assert constructor is not None
        on_context = self._context_block(context)
        if on_context is None:
            return None
        pattern = self._instruction_block(instruction)
        if pattern is None:
            return None
        return constructor, pattern, *on_context

    def _instruction_block(self, block: list[Any] | None) -> int | None:
        """A reference to a pattern over the bytes, 0 for "always", None for "never"."""
        if block is None or block[1] == 0:
            return 0
        offset, nonzero, word_count, mask, value = block
        if nonzero < 0:
            return None
        _need(offset >= 0 and word_count > 0 and mask >= 0 and value >= 0, "a strange byte pattern")
        mask &= (1 << 32 * word_count) - 1
        if value & ~mask:
            return None
        pairs: list[int] = []
        for at in range(word_count):
            down = 32 * (word_count - 1 - at)
            pairs += ((mask >> down) & 0xFFFFFFFF, (value >> down) & 0xFFFFFFFF)
        return self.put(_count(offset, "a pattern's offset"), word_count, *pairs)

    def _context_block(self, block: list[Any] | None) -> tuple[int, int, int, int] | None:
        """The mask and value the context must have, or None when it never can."""
        if block is None or block[1] == 0:
            return 0, 0, 0, 0
        offset, nonzero, word_count, mask, value = block
        if nonzero < 0:
            return None
        _need(mask >= 0 and value >= 0, "a strange context pattern")
        if value & ~mask:
            return None
        # The decoder compares `(context >> down) & mask` with `value`, or the
        # context moved left when `down` is negative. Moved onto the context
        # itself, that is one mask and one value.
        down = self.language.context_bits - 8 * (offset + 4 * word_count)
        if down >= 0:
            mask, value = mask << down, value << down
        else:
            if value & ((1 << -down) - 1):
                return None
            mask, value = mask >> -down, value >> -down
        # Above the register's top there is nothing but zeros.
        whole = (1 << self.language.context_bits) - 1
        if value & ~whole:
            return None
        return *_halves(mask & whole), *_halves(value)

    # Expressions (image/expression.rs)

    def expression(self, data: list[Any]) -> int:
        kind = data[0]
        if kind == "tok":
            _, big, signed, first_bit, last_bit, first_byte, last_byte, shift = data
            size, top = last_byte - first_byte + 1, last_bit - first_bit
            _need(
                1 <= size <= 8 and 0 <= top < 64 and 0 <= shift < 64, "a field of a strange shape"
            )
            mask = _bits((1 << (top + 1)) - 1, "a field's mask")
            return self.put(
                1,
                bool(big),
                bool(signed),
                _count(first_byte, "a field's offset"),
                size,
                shift,
                mask,
                top,
            )
        if kind == "ctx":
            _, signed, first_bit, last_bit, first_byte, last_byte, shift = data
            size, top = last_byte - first_byte + 1, last_bit - first_bit
            down = self.language.context_bits - 8 * (last_byte + 1)
            _need(
                size >= 1 and 0 <= top < 64 and shift >= 0 and down >= 0,
                "a context field of a strange shape",
            )
            _need(down + shift < self.language.context_bits, "a context field outside the context")
            mask = (1 << (top + 1)) - 1
            # The Python cuts the field out of its bytes first. That must not
            # cut any of the field's own bits away.
            _need(
                (((1 << 8 * size) - 1) >> shift) & mask == mask,
                "a context field wider than its bytes",
            )
            return self.put(2, bool(signed), down + shift, _bits(mask, "a field's mask"), top)
        if kind == "int":
            return self.put(3, _signed(data[1], "a constant"))
        if kind in _LEAF_EXPRESSIONS:
            return self.put(_LEAF_EXPRESSIONS[kind])
        if kind == "opnd":
            _, index, table, constructor = data
            owner = self._constructors.get(table << 20 | constructor)
            _need(owner is not None, "an expression names a constructor that is not there")
            assert owner is not None
            return self.put(7, owner, _count(index, "an operand's index"))
        if kind in _UNARY_EXPRESSIONS:
            return self.put(_UNARY_EXPRESSIONS[kind], self.expression(data[1]))
        _need(kind in _BINARY_EXPRESSIONS, f"an expression of kind {kind!r}")
        left = self.expression(data[1])
        return self.put(_BINARY_EXPRESSIONS[kind], left, self.expression(data[2]))

    # Symbols (image/symbol.rs)

    def symbol(self, ident: int) -> int:
        found = self._symbols.get(ident)
        if found is None:
            found = self._symbol(ident)
            self._symbols[ident] = found
        return found

    def _symbol(self, ident: int) -> int:
        row = self._db.execute(
            "SELECT kind, name, data FROM symbols WHERE id = ?", (ident,)
        ).fetchone()
        _need(row is not None, "an operand names a symbol that is not there")
        kind, name, text = row
        _need(kind in _SYMBOL_KINDS, f"a symbol of kind {kind!r}")
        data = unpack_text(text)
        expression, filled, a, b, c = 0, True, 0, 0, 0
        if kind == "varnode":
            a = _count(data[0], "a register's space", len(self.language.spaces))
            b = _count(data[1], "a register's offset", 1 << 63)
            c = _count(data[2], "a register's size")
        elif kind in _LEAF_EXPRESSIONS:
            expression = self.put(_LEAF_EXPRESSIONS[kind])
        elif kind != "epsilon":
            expression = self.expression(data[0])
        if kind == "valuemap":
            filled = _MISSING_VALUE not in data[1]
            a, b = len(data[1]), self.put(*(_signed(value, "a mapped value") for value in data[1]))
        elif kind == "name":
            filled = None not in data[1]
            a, b = (
                len(data[1]),
                self.put(*(-1 if entry is None else self.string(entry) for entry in data[1])),
            )
        elif kind == "varlist":
            filled = None not in data[1]
            a, b = (
                len(data[1]),
                self.put(*(0 if member is None else self._register(member) for member in data[1])),
            )
        return self.put(_SYMBOL_KINDS[kind], filled, expression, self.string(name), a, b, c)

    def _register(self, ident: int) -> int:
        """A symbol that a list of registers holds, which must be a register."""
        row = self._db.execute("SELECT kind FROM symbols WHERE id = ?", (ident,)).fetchone()
        _need(row is not None and row[0] == "varnode", "a register list that holds something else")
        return self.symbol(ident)

    # Constructors (image/constructor.rs)

    def constructor(self, key: int, at: int) -> None:
        (packed,) = self._db.execute(
            "SELECT data FROM constructors WHERE key = ?", (key,)
        ).fetchone()
        data = unpack(packed, self._dictionary)
        operands = data["ops"]
        operand_words: list[int] = []
        for position, entry in enumerate(operands):
            operand_words += self._operand(position, entry)
        changes = [word for change in data["ctx"] for word in self._change(change, len(operands))]
        pieces: list[int] = []
        for piece in data["print"]:
            if isinstance(piece, str):
                pieces += (0, self.string(piece))
            else:
                pieces += (1, _count(piece, "a printed operand", len(operands)))
        # A constructor that prints as one operand alone is printed as that
        # operand's own constructor, when it has one.
        only = data["print"][0] if len(data["print"]) == 1 else None
        alone = isinstance(only, int) and operands[only]["sym"] in self._subtables
        flow_through = only if alone else -1
        template = 0 if data["tpl"] is None else self._template(data["tpl"])
        self.words[at : at + 10] = array("q", [
            _count(data["len"], "a constructor's length"),
            max(-1, _signed(data["first"], "a separator")),
            flow_through, len(operands), self.put(*operand_words) if operand_words else 0,
            len(data["ctx"]), self.put(*changes) if changes else 0,
            len(pieces) // 2, self.put(*pieces) if pieces else 0, template,
        ])  # fmt: skip

    def _change(self, change: list[Any], operand_count: int) -> tuple[int, int, int, int, int]:
        """A change of the context: of the instruction's own, or of code elsewhere."""
        kind, *_, mask = change[:4]
        word = change[1] if kind == "op" else change[2]
        down = self.language.context_bits - 32 * (word + 1)
        _need(
            word >= 0 and down >= 0 and 0 <= mask < 1 << 32, "a context change outside the context"
        )
        low, high = _halves(mask << down)
        if kind == "op":
            _, _, shift, _, expression = change
            _need(0 <= shift < 32, "a context change outside the context")
            return 0, low, high, down + shift, self.expression(expression)
        if kind == "commit_operand":
            return 1, low, high, 0, _count(change[1], "an operand's index", operand_count)
        _need(change[1] not in self._subtables, "a context change at a table of constructors")
        return 2, low, high, 0, self.symbol(change[1])

    def _operand(self, position: int, entry: dict[str, Any]) -> tuple[int, int, int, int, int, int]:
        # The Python finds an operand's place in the tree by `index` in some
        # steps and by its position in others. The two must be the same.
        _need(entry["index"] == position, "an operand out of its place")
        _need(entry["base"] < position, "an operand that starts after a later one")
        symbol = entry["sym"]
        subtable = self.tree(symbol) if symbol in self._subtables else 0
        return (
            _count(entry["off"], "an operand's offset"),
            max(-1, entry["base"]),
            _count(entry["minlen"], "an operand's length"),
            subtable,
            0 if symbol is None or subtable else self.symbol(symbol),
            0 if entry["exp"] is None else self.expression(entry["exp"]),
        )

    # Templates (image/template.rs)

    def _template(self, template: list[Any]) -> int:
        _, label_count, result, ops = template
        result_at = 0
        if result is not None:
            _need(len(result) == 7, "a result of a strange shape")
            result_at = self.put(
                *(word for constant in result for word in self._constant(constant))
            )
        words: list[int] = []
        for code, output, inputs in ops:
            if code in (_BUILD, _LABEL):
                # The operand to build, or the label's number, is the value of
                # the first input's offset, which must be a plain number.
                _need(
                    inputs and inputs[0] is not None and inputs[0][1][0] == _REAL,
                    "a strange directive",
                )
                words += (code, 0, 0, _count(inputs[0][1][1], "a directive's number", 1 << 63))
            elif code in (_DELAY_SLOT, _CROSSBUILD):
                words += (code, 0, 0, 0)
            else:
                _need(
                    all(varnode is not None for varnode in inputs),
                    "an operation with an empty input",
                )
                words += (_count(code, "an operation's number"), output is not None, len(inputs), 0)
                for varnode in ([] if output is None else [output]) + inputs:
                    _need(len(varnode) == 3, "a varnode of a strange shape")
                    for constant in varnode:
                        words += self._constant(constant)
        return self.put(_count(label_count, "a count of labels"), result_at, len(ops), *words)

    def _constant(self, constant: list[Any]) -> tuple[int, int]:
        """The tag and the value of a template constant."""
        kind = constant[0]
        if kind in (_REAL, _RELATIVE):
            return kind, _bits(constant[1], "a template's number")
        if kind == _HANDLE:
            _, operand, field, plus = constant
            _need(field in (0, 1, 2, 3), "a handle constant that selects nothing known")
            tag = _HANDLE | field << 8 | _count(operand, "a handle's operand") << 16
            return tag, _count(plus, "a handle's plus", 1 << 62)
        if kind == _SPACEID:
            return kind, _count(constant[1], "a named space", len(self.language.spaces))
        _need(kind in _BARE_CONSTANTS, f"a template constant of kind {kind!r}")
        return kind, 0


def build(language: Language) -> bytes:
    """The image of `language`, laid out from its database."""
    writer = _Writer(language)
    try:
        return writer.image()
    except (KeyError, IndexError, TypeError, ValueError, OverflowError) as error:
        # The database holds something of a shape this module does not know.
        raise Unsupported(f"{type(error).__name__}: {error}") from error
    finally:
        writer.close()


@cache
def _builder() -> str:
    """A few digits that change whenever this file does."""
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:12]


def flat(language: Language) -> bytes | None:
    """The image of `language`, or None when the compiled decoder cannot take the language.

    It is read from beside the language's database, or built and kept there.
    """
    # A `.psla` file is named by the digest of what it was compiled from, and
    # the image beside it also by the digest of this file, so an image is as
    # fresh as both. What is kept for a language that is not taken is empty.
    path = language.path.with_suffix(f".{_builder()}.image")
    try:
        kept = path.read_bytes()
    except OSError:
        kept = b""
    # The last four bytes are a checksum, so a damaged file is built again.
    if len(kept) >= 4 and zlib.crc32(kept[:-4]) == int.from_bytes(kept[-4:], "little"):
        return kept[:-4] or None
    try:
        image = build(language)
    except Unsupported:
        image = b""
    scratch = path.with_suffix(f".{os.getpid()}.tmp")
    try:
        for old in path.parent.glob(f"{language.path.stem}.*.image"):
            old.unlink(missing_ok=True)
        scratch.write_bytes(image + zlib.crc32(image).to_bytes(4, "little"))
        scratch.replace(path)
    except OSError:
        # A cache that cannot be written is only slower.
        pass
    finally:
        scratch.unlink(missing_ok=True)
    return image or None


__all__ = ["FORMAT", "Unsupported", "build", "flat"]

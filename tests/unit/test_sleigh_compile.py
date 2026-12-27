import io
import sqlite3
import zlib
from pathlib import Path

import pytest

from ouroboros.sleigh import specs
from ouroboros.sleigh.compile_sla import constructor_key, unpack
from ouroboros.sleigh.packed import SlaFormatError, events, write

VENDOR = Path(__file__).resolve().parents[2] / "src" / "ouroboros" / "_specs"


def sla(body: bytes) -> io.BytesIO:
    return io.BytesIO(b"sla\x04" + zlib.compress(body))


def test_packed_stream_decodes_every_attribute_type() -> None:
    body = bytes([
        0x40 | 0x20, 0x80 | 33,  # <sleigh>: numbers above 31 take a second byte
        0xC0 | 2, 0x21, 0x85,   # val = 5, a positive signed integer of one byte
        0xC0 | 6, 0x32, 0x81, 0x80,  # off = -128, a negative integer of two bytes
        0xC0 | 12, 0x71, 0x82, ord("h"), ord("i"),  # name = "hi"
        0xC0 | 0x20 | 0, 0x80 | 35, 0x11,  # bigendian = true, by a two byte id
        0x80 | 0x20, 0x80 | 33,  # </sleigh>
    ])  # fmt: skip
    assert list(events(sla(body))) == [
        ("start", "sleigh", None),
        ("attr", "val", 5),
        ("attr", "off", -128),
        ("attr", "name", "hi"),
        ("attr", "bigendian", True),
        ("end", "sleigh", None),
    ]


def test_packed_stream_rejects_other_files() -> None:
    with pytest.raises(SlaFormatError):
        list(events(io.BytesIO(b"<sleigh version=...")))


@pytest.mark.parametrize("path", sorted(VENDOR.rglob("*.sla")), ids=lambda path: path.stem)
def test_writing_a_files_elements_gives_its_stream(path: Path) -> None:
    """Every attribute is written with the type Ghidra's compiler gave it, so writing
    what a `.sla` file holds gives back its stream, byte for byte."""
    written = io.BytesIO()
    with path.open("rb") as stream:
        write(written, events(stream))
    assert zlib.decompress(written.getvalue()[4:]) == zlib.decompress(path.read_bytes()[4:])


@pytest.fixture(scope="module")
def x86_64(tmp_path_factory: pytest.TempPathFactory) -> sqlite3.Connection:
    cache = tmp_path_factory.mktemp("cache")
    patch = pytest.MonkeyPatch()
    patch.setenv("OURO_CACHE_DIR", str(cache))
    try:
        path = specs.psla_path("x86:LE:64:default")
        assert specs.psla_path("x86:LE:64:default") == path, "the second call reuses the file"
    finally:
        patch.undo()
    assert path.parent == Path(cache) and path.stat().st_size < 1_500_000
    return sqlite3.connect(path)


def test_psla_holds_spaces_registers_and_specs(x86_64: sqlite3.Connection) -> None:
    spaces = dict(x86_64.execute("SELECT name, kind FROM spaces"))
    assert spaces == {"OTHER": "other", "unique": "unique", "ram": "ram", "register": "ram"}
    register = dict(x86_64.execute("SELECT name, idx FROM spaces"))["register"]
    rows = x86_64.execute("SELECT space, offset, size FROM registers WHERE name = 'RAX'")
    assert rows.fetchone() == (register, 0, 8)
    kinds = sorted(x86_64.execute("SELECT kind, id FROM specs"))
    assert ("cspec", "gcc") in kinds and ("cspec", "windows") in kinds
    assert ("pspec", "x86-64.pspec") in kinds
    (tree,) = x86_64.execute(
        "SELECT data FROM specs WHERE kind = 'cspec' AND id = 'gcc'"
    ).fetchone()
    assert unpack(tree)[0] == "compiler_spec"


def test_psla_constructors_unpack_with_their_operands(x86_64: sqlite3.Connection) -> None:
    (dictionary,) = x86_64.execute("SELECT value FROM meta WHERE key = 'zdict'").fetchone()
    table, count, tree = x86_64.execute(
        "SELECT id, numct, tree FROM subtables WHERE name = 'instruction'"
    ).fetchone()
    assert count > 1000 and unpack(tree)[2] > 0, "the root of the tree decides on bits"
    seen = x86_64.execute("SELECT count(*) FROM constructors").fetchone()[0]
    assert seen == x86_64.execute("SELECT sum(numct) FROM subtables").fetchone()[0]
    for index in (0, count - 1):
        (blob,) = x86_64.execute(
            "SELECT data FROM constructors WHERE key = ?", (constructor_key(table, index),)
        ).fetchone()
        constructor = unpack(blob, dictionary)
        assert all(isinstance(operand, dict) for operand in constructor["ops"])
        assert constructor["tpl"] is None or isinstance(constructor["tpl"][3], list)


def test_unknown_language() -> None:
    with pytest.raises(specs.UnknownLanguageError):
        specs.find_language("z80:LE:16:none")
    assert any(entry["id"] == "AARCH64:LE:64:v8A" for entry in specs.all_languages())

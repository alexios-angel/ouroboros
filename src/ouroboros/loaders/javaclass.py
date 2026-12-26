"""Loads Java class files, and jar archives of them.

A class file is a constant pool (every name, number and reference the class
uses), then fields and methods; a method's bytecode is in its `Code`
attribute. An instruction's operand is usually an index into the pool, and is
printed as what the index names. The format is the one the Java Virtual
Machine Specification, chapter 4, gives; the instruction set is chapter 6's.
"""

from __future__ import annotations

import json
import struct
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from ouroboros.core.io import BinaryBuffer
from ouroboros.core.registry import register_loader
from ouroboros.db.program import ProgramDB
from ouroboros.loaders.bytecode import READERS, Instruction, Unit, load_units
from ouroboros.loaders.common import LoaderError, made_by

MAGIC = 0xCAFEBABE
# The first class-file version. A Mach-O file of several architectures starts
# with the same four bytes, followed by a small count where this version is.
OLDEST = 45
# The largest class read out of an archive.
LARGEST = 16 << 20


def _names() -> list[str]:
    """The mnemonic of each opcode, in opcode order."""
    kinds, wide = "ilfda", "ilfdabcs"
    out = ["nop", "aconst_null", "iconst_m1", *(f"iconst_{n}" for n in range(6))]
    out += ["lconst_0", "lconst_1", "fconst_0", "fconst_1", "fconst_2", "dconst_0", "dconst_1"]
    out += ["bipush", "sipush", "ldc", "ldc_w", "ldc2_w"]
    out += [f"{k}load" for k in kinds] + [f"{k}load_{n}" for k in kinds for n in range(4)]
    out += [f"{k}aload" for k in wide]
    out += [f"{k}store" for k in kinds] + [f"{k}store_{n}" for k in kinds for n in range(4)]
    out += [f"{k}astore" for k in wide]
    out += ["pop", "pop2", "dup", "dup_x1", "dup_x2", "dup2", "dup2_x1", "dup2_x2", "swap"]
    out += [f"{k}{op}" for op in ("add", "sub", "mul", "div", "rem", "neg") for k in "ilfd"]
    out += [f"{k}{op}" for op in ("shl", "shr", "ushr", "and", "or", "xor") for k in "il"]
    out += ["iinc", "i2l", "i2f", "i2d", "l2i", "l2f", "l2d", "f2i", "f2l", "f2d", "d2i", "d2l"]
    out += ["d2f", "i2b", "i2c", "i2s", "lcmp", "fcmpl", "fcmpg", "dcmpl", "dcmpg"]
    out += [f"if{test}" for test in ("eq", "ne", "lt", "ge", "gt", "le")]
    out += [f"if_icmp{test}" for test in ("eq", "ne", "lt", "ge", "gt", "le")]
    out += ["if_acmpeq", "if_acmpne", "goto", "jsr", "ret", "tableswitch", "lookupswitch"]
    out += ["ireturn", "lreturn", "freturn", "dreturn", "areturn", "return"]
    out += ["getstatic", "putstatic", "getfield", "putfield", "invokevirtual", "invokespecial"]
    out += ["invokestatic", "invokeinterface", "invokedynamic", "new", "newarray", "anewarray"]
    out += ["arraylength", "athrow", "checkcast", "instanceof", "monitorenter", "monitorexit"]
    out += ["wide", "multianewarray", "ifnull", "ifnonnull", "goto_w", "jsr_w"]
    return out


NAMES = _names()
OPCODE = {name: number for number, name in enumerate(NAMES)}
assert len(NAMES) == 202 and OPCODE["goto"] == 167 and OPCODE["invokevirtual"] == 182

# Operands that are a local variable's number, a constant-pool index, or a jump offset.
LOCALS = {"iload", "lload", "fload", "dload", "aload", "istore", "lstore", "fstore", "dstore",
          "astore", "ret"}  # fmt: skip
POOLED = {"ldc_w", "ldc2_w", "getstatic", "putstatic", "getfield", "putfield",
          "invokevirtual", "invokespecial", "invokestatic", "new", "anewarray", "checkcast",
          "instanceof"}  # fmt: skip
# The Java machine's own way of sharing: every object has a monitor, threads
# are objects that are started, and another program is started through the
# runtime. What each tells a reader, in a few plain words.
MONITORS = {
    "monitorenter": "takes an object's monitor (start of a synchronized block)",
    "monitorexit": "gives an object's monitor back (end of a synchronized block)",
}
SYNCHRONIZED = "synchronized method: holds its object's monitor while it runs"
STARTS = {
    "java/lang/Thread.start": "starts a thread",
    "java/lang/Thread.startVirtualThread": "starts a virtual thread",
    "java/util/concurrent/ExecutorService.submit": "hands work to a thread pool",
    "java/util/concurrent/Executor.execute": "hands work to a thread pool",
    "java/util/concurrent/CompletableFuture.supplyAsync": "hands work to a thread pool",
    "java/util/concurrent/CompletableFuture.runAsync": "hands work to a thread pool",
    "java/lang/Object.wait": "waits on an object's monitor",
    "java/lang/Object.notify": "wakes a thread waiting on an object's monitor",
    "java/lang/Object.notifyAll": "wakes the threads waiting on an object's monitor",
    "java/lang/Runtime.exec": "starts another program",
    "java/lang/ProcessBuilder.start": "starts another program",
}
BRANCHES = {name for name in NAMES if name.startswith("if")} | {"goto", "jsr"}
INVOKES = {"invokevirtual", "invokespecial", "invokestatic", "invokeinterface"}
ARRAYS = {4: "boolean", 5: "char", 6: "float", 7: "double", 8: "byte", 9: "short", 10: "int",
          11: "long"}  # fmt: skip


@dataclass(slots=True)
class Pool:
    """A class's constant pool. Entry 0 is unused, as the format has it."""

    entries: list[tuple[int, Any]] = field(default_factory=list)

    def text(self, index: int) -> str:
        """What a pool entry names, as a person would write it."""
        if not 0 < index < len(self.entries):
            return f"#{index}"
        tag, value = self.entries[index]
        if tag == 1:
            return str(value)
        if tag in (3, 4, 5, 6):
            return repr(value)
        if tag in (7, 16, 19, 20):
            return self.text(int(value))
        if tag == 8:
            # The escapes of JSON are Java's too.
            return json.dumps(self.text(int(value)), ensure_ascii=False)
        if tag == 12:
            name, kind = value
            return f"{self.text(name)}:{self.text(kind)}"
        if tag in (9, 10, 11):
            owner, member = value
            return f"{self.text(owner)}.{self.text(member)}"
        if tag in (17, 18):
            _, member = value
            return f"dynamic {self.text(member)}"
        if tag == 15:
            _, target = value
            return f"handle {self.text(target)}"
        return f"#{index}"

    def string(self, index: int) -> str | None:
        """The text of a string constant, or None for any other entry."""
        if 0 < index < len(self.entries) and self.entries[index][0] == 8:
            return self.text(int(self.entries[index][1]))
        return None


class Reader:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.at = 0

    def take(self, layout: str) -> tuple[int, ...]:
        size = struct.calcsize(layout)
        if self.at + size > len(self.data):
            raise LoaderError("the class file ends early")
        self.at += size
        return struct.unpack_from(layout, self.data, self.at - size)

    def raw(self, size: int) -> bytes:
        if size < 0 or self.at + size > len(self.data):
            raise LoaderError("the class file ends early")
        self.at += size
        return self.data[self.at - size : self.at]


def pool_of(reader: Reader) -> Pool:
    (count,) = reader.take(">H")
    pool = Pool([(0, None)])
    while len(pool.entries) < count:
        (tag,) = reader.take(">B")
        value: object
        if tag == 1:
            value = reader.raw(reader.take(">H")[0]).decode("utf-8", "replace")
        elif tag in (3, 4):
            (value,) = struct.unpack(">i" if tag == 3 else ">f", reader.raw(4))
        elif tag in (5, 6):
            (value,) = struct.unpack(">q" if tag == 5 else ">d", reader.raw(8))
        elif tag in (7, 8, 16, 19, 20):
            (value,) = reader.take(">H")
        elif tag in (9, 10, 11, 12, 17, 18):
            value = reader.take(">HH")
        elif tag == 15:
            value = reader.take(">BH")
        else:
            raise LoaderError(f"unknown constant-pool tag {tag}")
        pool.entries.append((tag, value))
        if tag in (5, 6):
            # A long or a double takes two places.
            pool.entries.append((0, None))
    return pool


def decoded(code: bytes, pool: Pool, owner: str) -> Iterator[Instruction]:
    """The instructions of one method. `owner` is its class, for calls within the file."""
    at = 0

    def signed(layout: str, where: int) -> int:
        if where + struct.calcsize(layout) > len(code):
            raise LoaderError("an instruction runs past the end of its method")
        return int(struct.unpack_from(layout, code, where)[0])

    while at < len(code):
        start = at
        number = code[at]
        if number >= len(NAMES):
            raise LoaderError(f"unknown opcode {number:#x}")
        name = NAMES[number]
        at += 1
        argument, flow, falls = "", "", True
        targets: tuple[int, ...] = ()
        calls = None
        string = None
        if name == "wide":
            name = NAMES[signed(">B", at)]
            argument = str(signed(">H", at + 1))
            at += 3
            if name == "iinc":
                argument += f" {signed('>h', at)}"
                at += 2
            name = f"wide {name}"
        elif name in LOCALS or name == "bipush":
            argument = str(signed(">b" if name == "bipush" else ">B", at))
            at += 1
        elif name == "sipush":
            argument = str(signed(">h", at))
            at += 2
        elif name == "ldc" or name in POOLED:
            index = signed(">B" if name == "ldc" else ">H", at)
            at += 1 if name == "ldc" else 2
            argument, string = pool.text(index), pool.string(index)
        elif name in ("invokeinterface", "invokedynamic"):
            argument = pool.text(signed(">H", at))
            at += 4
        elif name == "iinc":
            argument = f"{signed('>B', at)} {signed('>b', at + 1)}"
            at += 2
        elif name == "newarray":
            kind = signed(">B", at)
            argument = ARRAYS.get(kind, str(kind))
            at += 1
        elif name == "multianewarray":
            argument = f"{pool.text(signed('>H', at))} {signed('>B', at + 2)}"
            at += 3
        elif name in BRANCHES or name in ("ifnull", "ifnonnull"):
            targets = (start + signed(">h", at),)
            at += 2
        elif name in ("goto_w", "jsr_w"):
            targets = (start + signed(">i", at),)
            at += 4
        elif name in ("tableswitch", "lookupswitch"):
            at += -at % 4
            default = start + signed(">i", at)
            # A table is a low and a high bound and one offset a value; a lookup
            # is a count and then a key and an offset a case.
            table = name == "tableswitch"
            count = (
                signed(">i", at + 8) - signed(">i", at + 4) + 1 if table else signed(">i", at + 4)
            )
            if not 0 <= count <= len(code):
                raise LoaderError("a switch has more cases than its method has bytes")
            step = 4 if table else 8
            jumps = [start + signed(">i", at + 12 + step * n) for n in range(count)]
            targets = (*dict.fromkeys(jumps), default)
            argument = f"{count} cases"
            at += 12 + 4 * count if table else 8 + 8 * count
        if name in INVOKES or name == "invokedynamic":
            flow, calls = "c", argument if name != "invokedynamic" else None
        elif targets:
            always = name in ("goto", "goto_w", "tableswitch", "lookupswitch")
            flow, falls = ("j", False) if always else ("b", True)
            if not name.endswith("switch"):
                argument = str(targets[0])
        elif name.endswith("return") or name in ("athrow", "ret"):
            flow, falls = "r", False
        if at > len(code):
            raise LoaderError("an instruction runs past the end of its method")
        if any(not 0 <= target < len(code) for target in targets):
            raise LoaderError(f"{owner}: a jump leaves its method")
        text = f"{name} {argument}".strip()
        told = MONITORS.get(name) or (calls and STARTS.get(calls.split(":")[0]))
        yield Instruction(
            start, at - start, text, flow, falls, targets, calls, string, told or None
        )


def switch_cases(code: bytes, start: int) -> tuple[list[tuple[int, int]], int]:
    """Each value and where it goes, then where every other value goes, for the switch at `start`.

    Places are offsets in the method. `decoded` has checked that the switch fits.
    """

    def word(where: int) -> int:
        return int(struct.unpack_from(">i", code, where)[0])

    at = start + 1
    at += -at % 4
    if NAMES[code[start]] == "tableswitch":
        low, high = word(at + 4), word(at + 8)
        cases = [(low + n, start + word(at + 12 + 4 * n)) for n in range(high - low + 1)]
    else:
        cases = [(word(at + 8 + 8 * n), start + word(at + 12 + 8 * n)) for n in range(word(at + 4))]
    return cases, start + word(at)


def class_units(data: bytes) -> Iterator[Unit]:
    """The methods of one class file that have code."""
    reader = Reader(data)
    magic, _, major = reader.take(">IHH")
    if magic != MAGIC or major < OLDEST:
        raise LoaderError("not a Java class file")
    pool = pool_of(reader)
    _, this, _, interfaces = reader.take(">HHHH")
    reader.raw(2 * interfaces)
    owner = pool.text(this)
    for members in ("fields", "methods"):
        for _ in range(reader.take(">H")[0]):
            access, name, kind, attributes = reader.take(">HHHH")
            for _ in range(attributes):
                attribute, size = reader.take(">HI")
                body = reader.raw(size)
                if members == "methods" and pool.text(attribute) == "Code":
                    (length,) = struct.unpack_from(">I", body, 4)
                    code = body[8 : 8 + length]
                    if len(code) != length:
                        raise LoaderError("a method's code is longer than its attribute")
                    key = f"{owner}.{pool.text(name)}:{pool.text(kind)}"
                    shown = f"{owner.rsplit('/', 1)[-1]}.{pool.text(name)}"
                    held = (SYNCHRONIZED,) if access & 0x20 else ()
                    static = "static " if access & 0x8 else ""
                    takes = f"{static}{owner}:{pool.text(kind)}"
                    yield Unit(key, shown, code, tuple(decoded(code, pool, owner)), held, takes)


def units(buf: BinaryBuffer) -> Iterator[Unit]:
    """Every method with code, of the class or of each class in the archive, in name order."""
    try:
        if not zipfile.is_zipfile(buf.path):
            yield from class_units(buf.read(0, len(buf)))
            return
        with zipfile.ZipFile(buf.path) as archive:
            for entry in sorted(archive.infolist(), key=lambda e: e.filename):
                if entry.filename.endswith(".class") and entry.file_size <= LARGEST:
                    yield from class_units(archive.read(entry))
    except (struct.error, zipfile.BadZipFile) as problem:
        raise LoaderError(f"not a readable class file: {problem}") from None


def compiled_for(buf: BinaryBuffer) -> str:
    """The Java version the newest class in the file was compiled for."""
    if not zipfile.is_zipfile(buf.path):
        heads = [buf.read(0, 8)]
    else:
        with zipfile.ZipFile(buf.path) as archive:
            heads = [
                archive.open(entry).read(8)
                for entry in archive.infolist()
                if entry.filename.endswith(".class")
            ]
    majors = [struct.unpack(">H", head[6:8])[0] for head in heads if len(head) == 8]
    if not majors:
        return ""
    # Class file version 45 was Java 1.1; each release since has added one.
    return f"Java {max(majors) - 44} (class file version {max(majors)})"


READERS["jvm"] = units


@register_loader
class ClassLoader:
    name = "class"

    def sniff(self, buf: BinaryBuffer) -> int:
        if len(buf) < 10:
            return 0
        magic, _, major = buf.unpack_from(">IHH", 0)
        return 100 if magic == MAGIC and major >= OLDEST else 0

    def load(self, buf: BinaryBuffer, program: ProgramDB) -> None:
        load_units(program, "jvm", "class", buf)
        made_by(program, compiled_for(buf))


@register_loader
class JarLoader:
    name = "jar"

    def sniff(self, buf: BinaryBuffer) -> int:
        if len(buf) < 4 or buf.read(0, 2) != b"PK" or not zipfile.is_zipfile(buf.path):
            return 0
        with zipfile.ZipFile(buf.path) as archive:
            return 90 if any(name.endswith(".class") for name in archive.namelist()) else 0

    def load(self, buf: BinaryBuffer, program: ProgramDB) -> None:
        load_units(program, "jvm", "jar", buf)
        made_by(program, compiled_for(buf))

"""COM: start-up, a few classes a defender cares about, and their interfaces as gates.

An object the program is given is a pointer to a table of function pointers,
as COM has it. Each entry is a gate named `Interface::Method`, so a call
through the table is answered and recorded like any library call, with the
object as its first argument. A method with no model of its own answers
"not implemented"; a class this file does not list is "not registered", and
the class asked for is in the record either way.

The made-up machine has no WMI data: a query is recorded and gives no
objects, and nothing is created, changed or deleted. Method order, argument
counts and error codes were checked against Wine's include/unknwn.idl,
include/wbemcli.idl and dlls/combase/combase.c.
"""

from __future__ import annotations

import uuid

from ouroboros.emulation.os.process import LIBRARY, library
from ouroboros.emulation.os.windows.kernel32 import windows
from ouroboros.emulation.os.windows.model import Windows, quiet
from ouroboros.emulation.vm import Value

NOT_REGISTERED, BAD_POINTER, NOT_IMPLEMENTED = 0x80040154, 0x80004003, 0x80004001
WBEM_NOT_FOUND, WBEM_FALSE, BAD_MONIKER = 0x80041002, 1, 0x800401E4

UNKNOWN = ("QueryInterface:3", "AddRef:1", "Release:1")
# Each interface's methods after IUnknown's three, in the order of its table, each with
# how many arguments it takes, the object included.
INTERFACES: dict[str, tuple[str, ...]] = {
    "IUnknown": (),
    "IWbemLocator": ("ConnectServer:9",),
    "IWbemServices": (
        "OpenNamespace:6", "CancelAsyncCall:2", "QueryObjectSink:3", "GetObject:6",
        "GetObjectAsync:5", "PutClass:5", "PutClassAsync:5", "DeleteClass:5",
        "DeleteClassAsync:5", "CreateClassEnum:5", "CreateClassEnumAsync:5", "PutInstance:5",
        "PutInstanceAsync:5", "DeleteInstance:5", "DeleteInstanceAsync:5",
        "CreateInstanceEnum:5", "CreateInstanceEnumAsync:5", "ExecQuery:6", "ExecQueryAsync:6",
        "ExecNotificationQuery:6", "ExecNotificationQueryAsync:6", "ExecMethod:8",
        "ExecMethodAsync:7",
    ),
    "IEnumWbemClassObject": ("Reset:1", "Next:5", "NextAsync:3", "Clone:2", "Skip:3"),
}  # fmt: skip
# The classes that can be made: what each is called and the interface it is given as.
CLASSES: dict[str, tuple[str, str]] = {
    "4590F811-1D3A-11D0-891F-00AA004B2E24": ("WbemLocator", "IWbemLocator"),
    "CB8555CC-9128-11D1-AD9B-00C04FD8FDFF": ("WbemAdministrativeLocator", "IWbemLocator"),
}

quiet({"CoInitializeSecurity": 9, "CoSetProxyBlanket": 8, "CoTaskMemFree": 1, "OleInitialize": 1})
quiet({"SysFreeString": 1, "VariantClear": 1})


def _methods(interface: str) -> list[tuple[str, int]]:
    listed = (entry.split(":") for entry in UNKNOWN + INTERFACES[interface])
    return [(f"{interface}::{name}", int(count)) for name, count in listed]


def made(os: Windows, interface: str) -> int:
    """A new object of `interface`: a word that points at the interface's table of gates."""
    table = os.store.vtables.get(interface)
    if table is None:
        methods = _methods(interface)
        table = os.store.vtables[interface] = os.allocate(len(methods) * os.word)
        os.words(table, *(os.gate_for(name) for name, _count in methods))
    thing = os.allocate(2 * os.word)
    os.words(thing, table)
    return thing


def method(name: str):  # a decorator, as `windows` is
    """Answer the interface method `name` ("Interface::Method"), replacing its default."""
    interface, _, short = name.partition("::")
    counts = dict(_methods(interface))
    return windows(name, counts[name if short else interface])


# Every listed method answers "not implemented" until a model below says more, and the
# three every interface has answer as an object nobody else holds would.
for _interface in INTERFACES:
    for _name, _count in _methods(_interface):
        library(_name, _count)(lambda _os, _args: NOT_IMPLEMENTED)
    library(f"{_interface}::AddRef", 1)(lambda _os, _args: 2)
    library(f"{_interface}::Release", 1)(lambda _os, _args: 1)

    @windows(f"{_interface}::QueryInterface", 3)
    def _query(os: Windows, args: list[Value]) -> Value:
        # ponytail: whatever interface is asked for, the same object is given; an object
        # here has one table. Tell them apart when a class with two interfaces is added.
        if not args[2]:
            return None if args[2] is None else BAD_POINTER
        os.put(args[2], args[0] or 0, os.word)
        return 0


def _class_name(os: Windows, at: int) -> str:
    return str(uuid.UUID(bytes_le=os.engine.read(at, 16))).upper()


@windows("CoCreateInstance", 5)
def _create(os: Windows, args: list[Value]) -> Value:
    if not args[0] or not args[4]:
        return None if None in (args[0], args[4]) else BAD_POINTER
    name = _class_name(os, args[0])
    known = CLASSES.get(name)
    if known is None:
        os.engine.emit("object asked for", f"COM class {{{name}}}: told it is not there")
        os.put(args[4], 0, os.word)
        return NOT_REGISTERED
    os.engine.emit("object asked for", f"COM class {{{name}}} ({known[0]}): made", "T1559.001")
    os.put(args[4], made(os, known[1]), os.word)
    return 0


@windows("CoGetObject", 4)
def _get_object(os: Windows, args: list[Value]) -> Value:
    """An object by a name; `Elevation:Administrator!new:{class}` asks for one with more rights."""
    name = os.text(args[0], True) if args[0] else None
    if name is None:
        return None
    technique = "T1548.002" if name.lower().startswith("elevation:") else ""
    os.engine.emit("object asked for", f"COM object named {name}: told it is not there", technique)
    os.put(args[3], 0, os.word)
    return BAD_MONIKER


# Strings as COM passes them: the text's length in bytes sits just before it.


@windows("SysAllocString", 1)
def _alloc_string(os: Windows, args: list[Value]) -> Value:
    text = os.text(args[0], True) if args[0] else None
    if text is None:
        return None if args[0] is None else 0
    raw = text.encode("utf-16-le")
    at = os.allocate(len(raw) + 6)
    os.engine.write(at, len(raw).to_bytes(4, "little") + raw + b"\0\0")
    return at + 4


@windows("SysStringLen", 1)
def _string_length(os: Windows, args: list[Value]) -> Value:
    if not args[0]:
        return args[0]
    return int.from_bytes(os.engine.read(args[0] - 4, 4), "little") // 2


@windows("VariantInit", 1)
def _variant_init(os: Windows, args: list[Value]) -> Value:
    if args[0]:
        os.engine.write(args[0], bytes(8 + 2 * os.word))
    return 0


# WMI: what is asked is the record; the answers are those of a machine with nothing in it.


def _wide(os: Windows, at: Value) -> str:
    return (os.text(at, True) if at else None) or "?"


@method("IWbemLocator::ConnectServer")
def _connect(os: Windows, args: list[Value]) -> Value:
    if not args[8]:
        return None if args[8] is None else BAD_POINTER
    os.engine.emit("wmi", f"namespace {_wide(os, args[1])} opened", "T1047")
    os.put(args[8], made(os, "IWbemServices"), os.word)
    return 0


@method("IWbemServices::ExecQuery")
@method("IWbemServices::ExecNotificationQuery")
@method("IWbemServices::CreateInstanceEnum")
def _query_wmi(os: Windows, args: list[Value]) -> Value:
    out = args[-1]
    if not out:
        return None if out is None else BAD_POINTER
    asked = _wide(os, args[2] if len(args) == 6 else args[1])
    os.engine.emit("wmi", f"query: {asked}: told there is nothing", "T1047")
    os.put(out, made(os, "IEnumWbemClassObject"), os.word)
    return 0


@method("IWbemServices::GetObject")
@method("IWbemServices::DeleteInstance")
@method("IWbemServices::ExecMethod")
def _act(os: Windows, args: list[Value]) -> Value:
    what = os.import_names.get(os.engine.at, "").partition("::")[2]
    path = _wide(os, args[1])
    detail = f"{what} {path}" + (f" {_wide(os, args[2])}" if what == "ExecMethod" else "")
    # Deleting shadow copies is how a program keeps files from being brought back.
    technique = "T1490" if "shadowcopy" in path.lower() and what != "GetObject" else "T1047"
    os.engine.emit("wmi", f"{detail}: nothing done, told it is not there", technique)
    return WBEM_NOT_FOUND


@method("IEnumWbemClassObject::Next")
def _next(os: Windows, args: list[Value]) -> Value:
    os.put(args[4], 0)
    return WBEM_FALSE


assert all(name in LIBRARY for name, _count in _methods("IWbemServices"))

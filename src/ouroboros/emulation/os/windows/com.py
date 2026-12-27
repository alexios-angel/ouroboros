"""COM: start-up, the classes a defender cares about, and their interfaces as gates.

An object the program is given is a pointer to a table of function pointers,
as COM has it. Each entry is a gate named `Interface::Method`, so a call
through the table is answered and recorded like any library call, with the
object as its first argument. A class this file does not list is "not
registered", an interface an object does not have is "no such interface",
and what was asked for is in the record either way.

The made-up machine holds nothing: a WMI query gives no rows, no task, rule
or shortcut exists, and nothing is created, changed, started or deleted. A
program that sets something up is told it worked, and what it set is the
record: the properties it put, then one line when it commits them (a task
registered, a rule added, a shortcut saved, a WMI method run).

Method order, argument counts, identifiers and error codes were checked
against Wine's include/unknwn.idl, oaidl.idl, objidl.idl, shobjidl.idl,
wbemcli.idl, taskschd.idl, netfw.idl and dlls/combase/combase.c.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from itertools import pairwise
from typing import NamedTuple

import ouroboros.emulation.os.windows.hide as hide
from ouroboros.emulation.os.process import library
from ouroboros.emulation.os.windows.declare import Model, quiet, windows
from ouroboros.emulation.os.windows.model import WIDE, Windows
from ouroboros.emulation.vm import Value

NOT_REGISTERED, BAD_POINTER, NOT_IMPLEMENTED = 0x80040154, 0x80004003, 0x80004001
NO_INTERFACE, UNKNOWN_NAME, NO_FILE = 0x80004002, 0x80020006, 0x80070002
WBEM_NOT_FOUND, WBEM_FALSE, BAD_MONIKER = 0x80041002, 1, 0x800401E4


class Slot(NamedTuple):
    """One entry of an interface's table.

    `count` is how many arguments the method takes, the object included. `gives` names
    the interface of a new object its last argument receives. `extra` is how many more
    32-bit stack words its by-value arguments take (a VARIANT is four words, not one).
    """

    name: str
    count: int
    gives: str = ""
    extra: int = 0


def m(name: str, count: int, gives: str = "", extra: int = 0) -> tuple[Slot, ...]:
    return (Slot(name, count, gives, extra),)


def ro(*names: str, gives: str = "", count: int = 2) -> tuple[Slot, ...]:
    """Properties that can only be read."""
    return tuple(Slot("get_" + name, count, gives) for name in names)


def rw(*names: str, gives: str = "", count: int = 2, extra: int = 0) -> tuple[Slot, ...]:
    """Properties read and written: each is a `get_` then a `put_` in the table."""
    pairs = ((Slot("get_" + n, count, gives), Slot("put_" + n, count, "", extra)) for n in names)
    return tuple(slot for pair in pairs for slot in pair)


# Each interface: the one it extends, its identifier, and its own methods in table order.
INTERFACES: dict[str, tuple[str, str, tuple[Slot, ...]]] = {
    "IUnknown": ("", "00000000-0000-0000-C000-000000000046",
        m("QueryInterface", 3) + m("AddRef", 1) + m("Release", 1)),
    "IDispatch": ("IUnknown", "00020400-0000-0000-C000-000000000046",
        m("GetTypeInfoCount", 2) + m("GetTypeInfo", 4) + m("GetIDsOfNames", 6) + m("Invoke", 9)),
    # WMI.
    "IWbemLocator": ("IUnknown", "DC12A687-737F-11CF-884D-00AA004B2E24", m("ConnectServer", 9)),
    "IWbemContext": ("IUnknown", "44ACA674-E8FC-11D0-A07C-00C04FB68820",
        m("Clone", 2) + m("GetNames", 3) + m("BeginEnumeration", 2) + m("Next", 4)
        + m("EndEnumeration", 1) + m("SetValue", 4) + m("GetValue", 4) + m("DeleteValue", 3)
        + m("DeleteAll", 1)),
    "IWbemServices": ("IUnknown", "9556DC99-828C-11CF-A37E-00AA003240C7",
        m("OpenNamespace", 6) + m("CancelAsyncCall", 2) + m("QueryObjectSink", 3)
        + m("GetObject", 6) + m("GetObjectAsync", 5) + m("PutClass", 5) + m("PutClassAsync", 5)
        + m("DeleteClass", 5) + m("DeleteClassAsync", 5) + m("CreateClassEnum", 5)
        + m("CreateClassEnumAsync", 5) + m("PutInstance", 5) + m("PutInstanceAsync", 5)
        + m("DeleteInstance", 5) + m("DeleteInstanceAsync", 5) + m("CreateInstanceEnum", 5)
        + m("CreateInstanceEnumAsync", 5) + m("ExecQuery", 6) + m("ExecQueryAsync", 6)
        + m("ExecNotificationQuery", 6) + m("ExecNotificationQueryAsync", 6)
        + m("ExecMethod", 8) + m("ExecMethodAsync", 7)),
    "IEnumWbemClassObject": ("IUnknown", "027947E1-D731-11CE-A357-000000000001",
        m("Reset", 1) + m("Next", 5) + m("NextAsync", 3) + m("Clone", 2) + m("Skip", 3)),
    "IWbemClassObject": ("IUnknown", "DC12A681-737F-11CF-884D-00AA004B2E24",
        m("GetQualifierSet", 2) + m("Get", 6) + m("Put", 5) + m("Delete", 2) + m("GetNames", 5)
        + m("BeginEnumeration", 2) + m("Next", 6) + m("EndEnumeration", 1)
        + m("GetPropertyQualifierSet", 3) + m("Clone", 2, "IWbemClassObject")
        + m("GetObjectText", 3) + m("SpawnDerivedClass", 3, "IWbemClassObject")
        + m("SpawnInstance", 3, "IWbemClassObject") + m("CompareTo", 3)
        + m("GetPropertyOrigin", 3) + m("InheritsFrom", 2) + m("GetMethod", 5)
        + m("PutMethod", 5) + m("DeleteMethod", 2) + m("BeginMethodEnumeration", 2)
        + m("NextMethod", 5) + m("EndMethodEnumeration", 1) + m("GetMethodQualifierSet", 3)
        + m("GetMethodOrigin", 3)),
    # Shortcuts.
    "IShellLinkW": ("IUnknown", "000214F9-0000-0000-C000-000000000046",
        m("GetPath", 5) + m("GetIDList", 2) + m("SetIDList", 2) + m("GetDescription", 3)
        + m("SetDescription", 2) + m("GetWorkingDirectory", 3) + m("SetWorkingDirectory", 2)
        + m("GetArguments", 3) + m("SetArguments", 2) + m("GetHotkey", 2) + m("SetHotkey", 2)
        + m("GetShowCmd", 2) + m("SetShowCmd", 2) + m("GetIconLocation", 4)
        + m("SetIconLocation", 3) + m("SetRelativePath", 3) + m("Resolve", 3) + m("SetPath", 2)),
    "IPersist": ("IUnknown", "0000010C-0000-0000-C000-000000000046", m("GetClassID", 2)),
    "IPersistFile": ("IPersist", "0000010B-0000-0000-C000-000000000046",
        m("IsDirty", 1) + m("Load", 3) + m("Save", 3) + m("SaveCompleted", 2)
        + m("GetCurFile", 2)),
    # The task scheduler.
    "ITaskService": ("IDispatch", "2FABA4C7-4DA9-4013-9697-20CC3FD40F85",
        m("GetFolder", 3, "ITaskFolder") + m("GetRunningTasks", 3)
        + m("NewTask", 3, "ITaskDefinition") + m("Connect", 5, extra=12)
        + ro("Connected", "TargetServer", "ConnectedUser", "ConnectedDomain", "HighestVersion")),
    "ITaskFolder": ("IDispatch", "8CFAC062-A080-4C15-9A88-AA7C2AF80DFC",
        ro("Name", "Path") + m("GetFolder", 3, "ITaskFolder") + m("GetFolders", 3)
        + m("CreateFolder", 4, "ITaskFolder", 3) + m("DeleteFolder", 3) + m("GetTask", 3)
        + m("GetTasks", 3) + m("DeleteTask", 3) + m("RegisterTask", 9, "IRegisteredTask", 9)
        + m("RegisterTaskDefinition", 9, "IRegisteredTask", 9)
        + m("GetSecurityDescriptor", 3) + m("SetSecurityDescriptor", 3)),
    "ITaskDefinition": ("IDispatch", "F5BC8FC5-536D-4F77-B852-FBC1356FDEB6",
        rw("RegistrationInfo", gives="IRegistrationInfo")
        + rw("Triggers", gives="ITriggerCollection") + rw("Settings", gives="ITaskSettings")
        + rw("Data") + rw("Principal", gives="IPrincipal")
        + rw("Actions", gives="IActionCollection") + rw("XmlText")),
    "IRegistrationInfo": ("IDispatch", "416D8B73-CB41-4EA1-805C-9BE9A5AC4A74",
        rw("Description", "Author", "Version", "Date", "Documentation", "XmlText", "URI")
        + rw("SecurityDescriptor", extra=3) + rw("Source")),
    "IPrincipal": ("IDispatch", "D98D51E5-C9B4-496A-A9C1-18980261CF0F",
        rw("Id", "DisplayName", "UserId", "LogonType", "GroupId", "RunLevel")),
    "ITaskSettings": ("IDispatch", "8FD4711D-2D02-4C8C-87E3-EFF699DE127E",
        rw("AllowDemandStart", "RestartInterval", "RestartCount", "MultipleInstances",
           "StopIfGoingOnBatteries", "DisallowStartIfOnBatteries", "AllowHardTerminate",
           "StartWhenAvailable", "XmlText", "RunOnlyIfNetworkAvailable", "ExecutionTimeLimit",
           "Enabled", "DeleteExpiredTaskAfter", "Priority", "Compatibility", "Hidden",
           "IdleSettings", "RunOnlyIfIdle", "WakeToRun", "NetworkSettings")),
    "ITriggerCollection": ("IDispatch", "85DF5081-1B24-4F32-878A-D9D14DF4CB77",
        ro("Count") + ro("Item", count=3) + ro("_NewEnum") + m("Create", 3)
        + m("Remove", 2, extra=3) + m("Clear", 1)),
    "ITrigger": ("IDispatch", "09941815-EA89-4B5B-89E0-2A773801FAC3",
        ro("Type") + rw("Id") + rw("Repetition", gives="IRepetitionPattern")
        + rw("ExecutionTimeLimit", "StartBoundary", "EndBoundary", "Enabled")),
    "ITimeTrigger": ("ITrigger", "B45747E0-EBA7-4276-9F29-85C5BB300006", rw("RandomDelay")),
    "IDailyTrigger": ("ITrigger", "126C5CD8-B288-41D5-8DBF-E491446ADC5C",
        rw("DaysInterval", "RandomDelay")),
    "ILogonTrigger": ("ITrigger", "72DADE38-FAE4-4B3E-BAF4-5D009AF02B1C",
        rw("Delay", "UserId")),
    "IBootTrigger": ("ITrigger", "2A9C35DA-D357-41F4-BBC1-207AC1B1F3CB", rw("Delay")),
    "IRegistrationTrigger": ("ITrigger", "4C8FEC3A-C218-4E0C-B23D-629024DB91A2", rw("Delay")),
    "IRepetitionPattern": ("IDispatch", "7FB9ACF1-26BE-400E-85B5-294B9C75DFD6",
        rw("Interval", "Duration", "StopAtDurationEnd")),
    "IActionCollection": ("IDispatch", "02820E19-7B98-4ED2-B2E8-FDCCCEFF619B",
        ro("Count") + ro("Item", count=3) + ro("_NewEnum") + rw("XmlText") + m("Create", 3)
        + m("Remove", 2, extra=3) + m("Clear", 1) + rw("Context")),
    "IAction": ("IDispatch", "BAE54997-48B1-4CBE-9965-D6BE263EBEA4", rw("Id") + ro("Type")),
    "IExecAction": ("IAction", "4C3D624D-FD6B-49A3-B9B7-09CB3CD3F047",
        rw("Path", "Arguments", "WorkingDirectory")),
    "IRegisteredTask": ("IDispatch", "9C86F320-DEE3-4DD1-B972-A303F26B061E",
        ro("Name", "Path", "State") + rw("Enabled") + m("Run", 3, "IRunningTask", 3)
        + m("RunEx", 6, "IRunningTask", 3) + m("GetInstances", 3)
        + ro("LastRunTime", "LastTaskResult", "NumberOfMissedRuns", "NextRunTime")
        + ro("Definition", gives="ITaskDefinition") + ro("Xml")
        + m("GetSecurityDescriptor", 3) + m("SetSecurityDescriptor", 3) + m("Stop", 2)
        + m("GetRunTimes", 5)),
    "IRunningTask": ("IDispatch", "653758FB-7B9A-4F1E-A471-BEEB8E9B834E",
        ro("Name", "InstanceGuid", "Path", "State", "CurrentAction") + m("Stop", 1)
        + m("Refresh", 1) + ro("EnginePID")),
    # The firewall.
    "INetFwPolicy2": ("IDispatch", "98325047-C671-4174-8D81-DEFCD3F03186",
        ro("CurrentProfileTypes") + rw("FirewallEnabled", count=3)
        + rw("ExcludedInterfaces", count=3, extra=3)
        + rw("BlockAllInboundTraffic", "NotificationsDisabled",
             "UnicastResponsesToMulticastBroadcastDisabled", count=3)
        + ro("Rules", gives="INetFwRules") + ro("ServiceRestriction")
        + m("EnableRuleGroup", 4) + m("IsRuleGroupEnabled", 4)
        + m("RestoreLocalFirewallDefaults", 1)
        + rw("DefaultInboundAction", "DefaultOutboundAction", count=3)
        + ro("IsRuleGroupCurrentlyEnabled", count=3) + ro("LocalPolicyModifyState")),
    "INetFwRules": ("IDispatch", "9C4C6277-5027-441E-AFAE-CA1F542DA009",
        ro("Count") + m("Add", 2) + m("Remove", 2) + m("Item", 3) + ro("_NewEnum")),
    "INetFwRule": ("IDispatch", "AF230D27-BABA-4E42-ACED-F524F22CFCE2",
        rw("Name", "Description", "ApplicationName", "ServiceName", "Protocol", "LocalPorts",
           "RemotePorts", "LocalAddresses", "RemoteAddresses", "IcmpTypesAndCodes", "Direction")
        + rw("Interfaces", extra=3)
        + rw("InterfaceTypes", "Enabled", "Grouping", "Profiles", "EdgeTraversal", "Action")),
    "INetFwMgr": ("IDispatch", "F7898AF5-CAC4-4632-A2EC-DA06E5111AF2",
        ro("LocalPolicy", gives="INetFwPolicy") + ro("CurrentProfileType")
        + m("RestoreDefaults", 1) + m("IsPortAllowed", 8)
        + m("IsIcmpTypeAllowed", 6)),
    "INetFwPolicy": ("IDispatch", "D46D2478-9AC9-4008-9DC7-5563CE5536CC",
        ro("CurrentProfile", gives="INetFwProfile")
        + m("GetProfileByType", 3, "INetFwProfile")),
    "INetFwProfile": ("IDispatch", "174A0DDA-E9F9-449D-993B-21AB667CA456",
        ro("Type") + rw("FirewallEnabled", "ExceptionsNotAllowed", "NotificationsDisabled",
                        "UnicastResponsesToMulticastBroadcastDisabled")
        + ro("RemoteAdminSettings", "IcmpSettings", "GloballyOpenPorts", "Services",
             "AuthorizedApplications")),
}  # fmt: skip
IIDS = {identifier: name for name, (_parent, identifier, _own) in INTERFACES.items()}
# The classes that can be made: what each is called and the interface it is first given as.
CLASSES: dict[str, tuple[str, str]] = {
    "4590F811-1D3A-11D0-891F-00AA004B2E24": ("WbemLocator", "IWbemLocator"),
    "CB8555CC-9128-11D1-AD9B-00C04FD8FDFF": ("WbemAdministrativeLocator", "IWbemLocator"),
    "674B6698-EE92-11D0-AD71-00C04FD8FDFF": ("WbemContext", "IWbemContext"),
    "00021401-0000-0000-C000-000000000046": ("ShellLink", "IShellLinkW"),
    "0F87369F-A4E5-4CFC-BD3E-73E6154572DD": ("TaskScheduler", "ITaskService"),
    "E2B3C97F-6AE1-41AC-817A-F6F92166D7DD": ("NetFwPolicy2", "INetFwPolicy2"),
    "304CE942-6E39-40D8-943A-B913C40C9CD4": ("NetFwMgr", "INetFwMgr"),
    "2C5BC43E-3369-4C33-AB0C-BE9469677AF4": ("NetFwRule", "INetFwRule"),
}
# Further interfaces one object of a class answers to, beside the line of its first.
ALSO = {"IShellLinkW": ("IPersistFile",)}
# What a task's trigger or action is made as, by the type number asked for.
TRIGGERS = {1: "ITimeTrigger", 2: "IDailyTrigger", 7: "IRegistrationTrigger",
            8: "IBootTrigger", 9: "ILogonTrigger"}  # fmt: skip
ACTIONS = {0: "IExecAction"}

quiet({"CoInitializeSecurity": 9, "CoSetProxyBlanket": 8, "CoTaskMemFree": 1, "OleInitialize": 1})
quiet({"SysFreeString": 1, "VariantClear": 1})


def _line(interface: str) -> list[str]:
    """An interface and the ones it extends, the first of all first."""
    parent = INTERFACES[interface][0]
    return [*(_line(parent) if parent else []), interface]


def _slots(interface: str) -> list[Slot]:
    return [slot for name in _line(interface) for slot in INTERFACES[name][2]]


def made(os: Windows, interface: str, root: int = 0, parent: int = 0) -> int:
    """A new object of `interface`: a word that points at the interface's table of gates.

    `root` makes it another face of an object there already; `parent` says which object
    it was got from, so what was set on it is found when the parent is committed.
    """
    store = os.store
    table = store.vtables.get(interface)
    if table is None:
        slots = _slots(interface)
        table = os.allocate(len(slots) * os.word)
        store.vtables[interface] = table
        os.words(table, *(os.gate_for(f"{interface}::{slot.name}") for slot in slots))
    thing = os.allocate(2 * os.word)
    os.words(thing, table)
    store.objects[thing] = (root or thing, interface)
    if parent:
        store.parents[thing] = parent
    return thing


def _root(os: Windows, thing: Value) -> int:
    return os.store.objects.get(thing or 0, (thing or 0, ""))[0]


def _set(os: Windows, thing: Value) -> dict[str, str]:
    """What the program put on the object `thing` is a face of."""
    return os.store.properties.setdefault(_root(os, thing), {})


def _under(os: Windows, thing: Value) -> str:
    """Everything put on an object and on the objects got from it, as one line."""
    top, parents = _root(os, thing), os.store.parents
    found = []
    for root, properties in os.store.properties.items():
        at = root
        while at != top and at in parents:
            at = parents[at]
        if at == top:
            found += [f"{name}={value}" for name, value in properties.items()]
    return ", ".join(found) or "nothing set"


def method(name: str) -> Callable[[Model], Model]:
    """Answer the interface method `name` ("Interface::Method"), replacing its default."""
    interface, _, short = name.partition("::")
    counts = {slot.name: slot.count for slot in _slots(interface)}
    return windows(name, counts[short])


def _last(os: Windows, slot: Slot, args: list[Value]) -> Value:
    """A method's last argument, which on 32 bits sits past its by-value ones."""
    if os.word == 4 and slot.extra:
        return os.argument(slot.count - 1 + slot.extra)
    return args[-1]


def _gives(slot: Slot) -> Model:
    def give(os: Windows, args: list[Value]) -> Value:
        out = _last(os, slot, args)
        if not out or not args[0]:
            return None if None in (out, args[0]) else BAD_POINTER
        root, kept = _root(os, args[0]), os.store.kept
        # A property read twice is the same object; a method makes a new one each time.
        thing = kept.get((root, slot.name), 0) if slot.name.startswith("get_") else 0
        thing = thing or made(os, slot.gives, parent=root)
        if slot.name.startswith("get_"):
            kept[root, slot.name] = thing
        os.put(out, thing, os.word)
        return 0

    return give


def _sets(slot: Slot) -> Model:
    def put(os: Windows, args: list[Value]) -> Value:
        _set(os, args[0])[slot.name.removeprefix("put_").removeprefix("Set")] = os.show(
            args[slot.count - 1]
        )
        return 0

    return put


def _query(os: Windows, args: list[Value]) -> Value:
    this, asked, out = args
    if not this or not asked or not out:
        return None if None in args else BAD_POINTER
    name = IIDS.get(_guid(os, asked), "")
    root, face = os.store.objects.get(this, (this, "IUnknown"))
    first = os.store.objects.get(root, (root, face))[1]
    other = next((a for a in ALSO.get(first, ()) if name in _line(a)), "")
    if name in _line(face) and name != "IUnknown":
        found = this
    elif name in _line(first):
        found = root
    elif other:
        found = os.store.kept.get((root, other), 0) or made(os, other, root=root)
        os.store.kept[root, other] = found
    else:
        known = name or "not known here"
        detail = f"interface {{{_guid(os, asked)}}} ({known}) of a {first}: told it has none"
        os.engine.emit("object asked for", detail)
        os.put(out, 0, os.word)
        return NO_INTERFACE
    os.put(out, found, os.word)
    return 0


# Until a model below says more: a method that gives an object gives one, one that sets
# something is told it worked and what it set is kept, and any other is "not implemented".
# ponytail: a plain `get_` is "not implemented" too, since the table does not say how wide
# the answer is; give `Slot` a width when a program is seen to read back what it put.
for _interface in INTERFACES:
    for _slot in _slots(_interface):
        _name = f"{_interface}::{_slot.name}"
        if _slot.extra:
            WIDE[_name] = _slot.extra
        if _slot.gives:
            windows(_name, _slot.count)(_gives(_slot))
        elif _slot.name.startswith(("put_", "Set")) and _slot.count > 1:
            windows(_name, _slot.count)(_sets(_slot))
        else:
            library(_name, _slot.count)(lambda _os, _args: NOT_IMPLEMENTED)
    # The three every interface has answer as an object nobody else holds would.
    library(f"{_interface}::AddRef", 1)(lambda _os, _args: 2)
    library(f"{_interface}::Release", 1)(lambda _os, _args: 1)
    windows(f"{_interface}::QueryInterface", 3)(_query)
    if "IDispatch" in _line(_interface):
        # ponytail: no type information and no calls by name (`Invoke`); a program that
        # binds late is told the name is unknown. Add dispatch ids when one is met.
        library(f"{_interface}::GetIDsOfNames", 6)(lambda _os, _args: UNKNOWN_NAME)

        @windows(f"{_interface}::GetTypeInfoCount", 2)
        def _no_type_information(os: Windows, args: list[Value]) -> Value:
            os.put(args[1], 0)
            return 0


def _guid(os: Windows, at: int) -> str:
    return str(uuid.UUID(bytes_le=os.engine.read(at, 16))).upper()


@windows("CoCreateInstance", 5)
def _create(os: Windows, args: list[Value]) -> Value:
    if not args[0] or not args[3] or not args[4]:
        return None if None in (args[0], args[3], args[4]) else BAD_POINTER
    name = _guid(os, args[0])
    known = CLASSES.get(name)
    if known is None:
        os.engine.emit("object asked for", f"COM class {{{name}}}: told it is not there")
        os.put(args[4], 0, os.word)
        return NOT_REGISTERED
    os.engine.emit("object asked for", f"COM class {{{name}}} ({known[0]}): made", "T1559.001")
    return _query(os, [made(os, known[1]), args[3], args[4]])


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


def _variant(os: Windows, at: Value) -> str:
    """A VARIANT as the record shows it: its type is its first two bytes, its value at 8."""
    if not at:
        return "?"
    kind = int.from_bytes(os.engine.read(at, 2), "little")
    value = int.from_bytes(os.engine.read(at + 8, os.word), "little")
    if kind == 8:  # a string
        return os.show(value)
    if kind == 11:  # true or false
        return "true" if value & 0xFFFF else "false"
    # ponytail: whole numbers of four bytes or fewer; other types are named by number.
    return str(value & 0xFFFF_FFFF) if kind in (2, 3, 16, 17, 18, 19) else f"<type {kind}>"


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
    # ponytail: the class after FROM decides the rows; a WHERE clause and the list of
    # properties asked for are not read, so every instance comes back whole.
    words = asked.replace(",", " ").split()
    after = [w for prior, w in pairwise(words) if prior.lower() == "from"]
    name = (after[0] if after else asked).lower()
    found = len(instances(os, name))
    told = f"given {found} of the made-up machine's" if found else "told there is nothing"
    os.engine.emit("wmi", f"query: {asked}: {told}", _shadow(asked))
    rows = made(os, "IEnumWbemClassObject")
    os.store.properties[rows] = {"__class": name, "__next": "0"}
    os.put(out, rows, os.word)
    return 0


@method("IWbemContext::SetValue")
def _context_value(os: Windows, args: list[Value]) -> Value:
    """A value a program puts on its WMI requests, such as which provider architecture to
    ask; the name, and the value when it is a whole number, are the record."""
    # ponytail: the value is recorded and not kept, so GetValue has no model.
    value = args[3] or 0
    kind = int.from_bytes(os.engine.read(value, 2), "little") if value else 0
    held = int.from_bytes(os.engine.read(value + 8, 4), "little") if kind in (2, 3, 19) else "?"
    os.engine.emit("wmi", f"context value {_wide(os, args[1])} = {held}", "T1047")
    return 0


@method("IWbemContext::DeleteAll")
def _context_clear(_os: Windows, _args: list[Value]) -> Value:
    return 0


def _shadow(path: str) -> str:
    # Deleting shadow copies is how a program keeps files from being brought back.
    return "T1490" if "shadowcopy" in path.lower() else "T1047"


@method("IWbemServices::DeleteInstance")
def _delete(os: Windows, args: list[Value]) -> Value:
    path = _wide(os, args[1])
    detail = f"DeleteInstance {path}: nothing done, told it is not there"
    os.engine.emit("wmi", detail, _shadow(path))
    return WBEM_NOT_FOUND


@method("IWbemServices::GetObject")
def _wmi_object(os: Windows, args: list[Value]) -> Value:
    """A class or an instance by its path: an object with nothing in it, to call methods on."""
    path = _wide(os, args[1])
    os.engine.emit("wmi", f"GetObject {path}: given an empty object", "T1047")
    if args[4]:
        thing = made(os, "IWbemClassObject")
        os.store.properties[thing] = {"__PATH": path}
        os.put(args[4], thing, os.word)
    os.put(args[5], 0, os.word)
    return 0


@method("IWbemClassObject::GetMethod")
def _wmi_method(os: Windows, args: list[Value]) -> Value:
    """A method's arguments are an object of their own, filled with `Put` and handed back."""
    if args[3]:
        os.put(args[3], made(os, "IWbemClassObject"), os.word)
    os.put(args[4], 0, os.word)
    return 0


@method("IWbemClassObject::Put")
def _wmi_put(os: Windows, args: list[Value]) -> Value:
    _set(os, args[0])[_wide(os, args[1])] = _variant(os, args[3])
    return 0


@method("IWbemClassObject::Get")
def _wmi_get(os: Windows, args: list[Value]) -> Value:
    # ponytail: a method's result is "it worked"; every other property is text (a BSTR),
    # whatever type the real class gives it.
    name, held = _wide(os, args[1]), _set(os, args[0])
    if name != "ReturnValue" and name in held and not name.startswith("__"):
        raw = held[name].encode("utf-16-le")
        at = os.allocate(len(raw) + 6)
        os.engine.write(at, len(raw).to_bytes(4, "little") + raw + b"\0\0")
        if args[3]:
            os.engine.write(args[3], (8).to_bytes(8, "little") + bytes(os.word))
            os.put(args[3] + 8, at + 4, os.word)
        os.put(args[4], 8)
        return 0
    if name != "ReturnValue" or "ReturnValue" not in held:
        return WBEM_NOT_FOUND
    if args[3]:
        os.engine.write(args[3], (3).to_bytes(8, "little") + bytes(8))
    os.put(args[4], 19)
    return 0


@method("IWbemServices::ExecMethod")
def _wmi_run(os: Windows, args: list[Value]) -> Value:
    """A method of a class run, `Win32_Process.Create` above all, recorded with its arguments."""
    path, name = _wide(os, args[1]), _wide(os, args[2])
    given = _under(os, args[5]) if args[5] else "no arguments"
    detail = f"ExecMethod {path} {name} ({given}): nothing done, told it worked"
    os.engine.emit("wmi", detail, _shadow(path))
    if args[6]:
        result = made(os, "IWbemClassObject")
        os.store.properties[result] = {"ReturnValue": "0"}
        os.put(args[6], result, os.word)
    os.put(args[7], 0, os.word)
    return 0


def instances(os: Windows, name: str) -> list[dict[str, str]]:
    """What WMI holds of a class: the made-up machine's, less shadow copies once deleted."""
    gone = name == "win32_shadowcopy" and "shadow copies" in os.store.made
    return [] if gone else list(hide.WMI.get(name, ()))


@method("IEnumWbemClassObject::Next")
def _next(os: Windows, args: list[Value]) -> Value:
    """The next instance a query found, one a call, then "no more" (1)."""
    state = _set(os, args[0])
    rows = instances(os, state.get("__class", ""))
    index = int(state.get("__next", "0"))
    if index >= len(rows) or not args[2] or not args[3]:
        os.put(args[4], 0)
        return WBEM_FALSE
    state["__next"] = str(index + 1)
    thing = made(os, "IWbemClassObject")
    os.store.properties[thing] = dict(rows[index])
    os.put(args[3], thing, os.word)
    os.put(args[4], 1)
    return 0 if args[2] == 1 else WBEM_FALSE


# Shortcuts: what is set on the link is kept, and saving it is the line in the record.


@method("IPersistFile::Save")
def _save_link(os: Windows, args: list[Value]) -> Value:
    detail = f"shortcut saved as {_wide(os, args[1])} ({_under(os, args[0])}): nothing written"
    # A shortcut in a start-up folder runs its target at every logon.
    os.engine.emit("shortcut", detail, "T1547.009")
    return 0


library("IPersistFile::Load", 3)(lambda _os, _args: NO_FILE)
library("IShellLinkW::Resolve", 3)(lambda _os, _args: NO_FILE)


# The task scheduler: a task is built from objects, and registering it is the line.

library("ITaskService::Connect", 5)(lambda _os, _args: 0)


@method("ITaskFolder::GetTask")
@method("ITaskFolder::DeleteTask")
@method("ITaskFolder::DeleteFolder")
def _no_task(os: Windows, args: list[Value]) -> Value:
    what = os.import_names.get(os.engine.at, "").partition("::")[2]
    detail = f"{what} {_wide(os, args[1])}: nothing done, told it is not there"
    os.engine.emit("scheduled task", detail, "T1053.005")
    return NO_FILE


def _makes(kinds: dict[int, str], plain: str) -> Model:
    def create(os: Windows, args: list[Value]) -> Value:
        if not args[2] or args[1] is None:
            return None if None in args else BAD_POINTER
        thing = made(os, kinds.get(args[1], plain), parent=_root(os, args[0]))
        os.store.properties[thing] = {"Type": str(args[1])}
        os.put(args[2], thing, os.word)
        return 0

    return create


method("ITriggerCollection::Create")(_makes(TRIGGERS, "ITrigger"))
method("IActionCollection::Create")(_makes(ACTIONS, "IAction"))


def _registered(os: Windows, args: list[Value], given: str) -> Value:
    slot = next(s for s in INTERFACES["ITaskFolder"][2] if s.name == "RegisterTask")
    detail = f"task {_wide(os, args[1])} registered ({given}): nothing done, told it worked"
    os.engine.emit("scheduled task", detail, "T1053.005")
    return _gives(slot)(os, args)


@method("ITaskFolder::RegisterTaskDefinition")
def _register(os: Windows, args: list[Value]) -> Value:
    return _registered(os, args, _under(os, args[2]))


@method("ITaskFolder::RegisterTask")
def _register_text(os: Windows, args: list[Value]) -> Value:
    return _registered(os, args, f"XmlText={os.show(args[2])}")


# The firewall: a rule is an object filled in and added; switching a profile off is a line.


@method("INetFwRules::Add")
def _add_rule(os: Windows, args: list[Value]) -> Value:
    detail = f"rule added ({_under(os, args[1])}): nothing done, told it worked"
    os.engine.emit("firewall", detail, "T1562.004")
    return 0


@method("INetFwRules::Remove")
def _remove_rule(os: Windows, args: list[Value]) -> Value:
    detail = f"rule {_wide(os, args[1])} removed: nothing done, told it worked"
    os.engine.emit("firewall", detail, "T1562.004")
    return 0


@method("INetFwPolicy2::put_FirewallEnabled")
@method("INetFwProfile::put_FirewallEnabled")
def _switch(os: Windows, args: list[Value]) -> Value:
    on = args[-1]
    if on is not None:
        how, technique = ("on", "") if on & 0xFFFF else ("off", "T1562.004")
        os.engine.emit("firewall", f"switched {how}: nothing done, told it worked", technique)
    _set(os, args[0])["FirewallEnabled"] = os.show(on)
    return 0

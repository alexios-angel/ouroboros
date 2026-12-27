"""Windows network functions. Nothing is ever sent: each call is recorded and answered.

A program is told a server is there (or, as the other answer, that nobody is),
that it replied 200, and that the reply has no body. What it asked for (the
host, the port, the path) is in the record, which is what a defender wants.
Arguments and error codes follow Wine's dlls/winhttp/session.c, request.c and url.c.
"""

from __future__ import annotations

import ouroboros.emulation.os.windows.hide as hide
from ouroboros.emulation.os.machine import LOCAL
from ouroboros.emulation.os.windows.declare import (
    INSUFFICIENT_BUFFER,
    INVALID_PARAMETER,
    both,
    encoded,
    fail,
    number,
    quiet,
    windows,
)
from ouroboros.emulation.os.windows.model import Windows
from ouroboros.emulation.vm import Value

CANNOT_CONNECT, HEADER_NOT_FOUND = 12029, 12150
# What a program asks `WinHttpQueryHeaders` for when it wants the status as a number.
STATUS_CODE, AS_NUMBER = 19, 0x2000_0000


def _handle(os: Windows, _args: list[Value]) -> Value:
    return os.handle()


for _name, _count in (("WinHttpOpen", 5), ("WinHttpConnect", 4), ("WinHttpOpenRequest", 7)):
    windows(_name, _count)(_handle)

quiet(
    {
        "WinHttpCloseHandle": 1, "WinHttpSetOption": 4, "WinHttpSetTimeouts": 5,
        "WinHttpAddRequestHeaders": 4, "WinHttpReceiveResponse": 2, "WinHttpSetCredentials": 6,
    },
    1,
)  # fmt: skip


@windows("WinHttpSendRequest", 7)
def _send(os: Windows, _args: list[Value]) -> Value:
    sent = os.choose("does anyone answer (WinHttpSendRequest)", 1, 0)
    return sent or fail(os, CANNOT_CONNECT)


# WinINet's request calls get the same answers (Wine's dlls/wininet/http.c and internet.c).


def _inet_send(os: Windows, _args: list[Value], _wide: bool) -> Value:
    sent = os.choose("does anyone answer (HttpSendRequest)", 1, 0)
    return sent or fail(os, CANNOT_CONNECT)


both("HttpSendRequest", 5)(_inet_send)
both("HttpSendRequestEx", 5)(_inet_send)


@both("HttpQueryInfo", 5)
def _inet_headers(os: Windows, args: list[Value], wide: bool) -> Value:
    """The status, as a number or as text; no other header came with the made-up reply."""
    asked, at, room = args[1] or 0, args[2], args[3]
    if asked & 0xFFFF != STATUS_CODE or not room:
        return fail(os, HEADER_NOT_FOUND)
    answer = (200).to_bytes(4, "little") if asked & AS_NUMBER else encoded("200", wide)
    # The size told is the text's without its end, as for every text WinINet hands back.
    told = len(answer) if asked & AS_NUMBER else len(answer) - (2 if wide else 1)
    if not at or number(os, room, 4) < len(answer):
        os.put(room, len(answer))
        return fail(os, INSUFFICIENT_BUFFER)
    os.engine.write(at, answer)
    os.put(room, told)
    return 1


@windows("InternetReadFile", 4)
def _inet_read(os: Windows, args: list[Value]) -> Value:
    os.put(args[3], 0)  # the end of the reply: it has no body
    return 1


quiet({"HttpEndRequestA": 4, "HttpEndRequestW": 4, "InternetSetOptionA": 4, "InternetSetOptionW": 4,
       "HttpAddRequestHeadersA": 4, "HttpAddRequestHeadersW": 4}, 1)  # fmt: skip

AGENT = (
    "Mozilla/4.0 (compatible; MSIE 7.0; Windows NT 10.0; WOW64; Trident/7.0; .NET4.0C; .NET4.0E)"
)
INVALID_ARGUMENT, OUT_OF_MEMORY = 0x80070057, 0x8007000E


@windows("ObtainUserAgentString", 3)
def _agent(os: Windows, args: list[Value]) -> Value:
    """The browser's name for itself, as Wine's dlls/urlmon/session.c hands it out: the
    size with its end is always told, and the text only when there is room for it."""
    _, at, room = args
    if not at or not room:
        return INVALID_ARGUMENT
    fits = number(os, room, 4) >= len(AGENT) + 1
    if fits:
        os.engine.write(at, encoded(AGENT, False))
    os.put(room, len(AGENT) + 1)
    return 0 if fits else OUT_OF_MEMORY


@windows("WinHttpQueryHeaders", 6)
def _headers(os: Windows, args: list[Value]) -> Value:
    asked = args[1] or 0
    if asked & 0xFFFF != STATUS_CODE or not asked & AS_NUMBER:
        return fail(os, HEADER_NOT_FOUND)
    os.put(args[3], 200)
    os.put(args[4], 4)
    return 1


@windows("WinHttpQueryDataAvailable", 2)
def _available(os: Windows, args: list[Value]) -> Value:
    os.put(args[1], 0)
    return 1


@windows("WinHttpReadData", 4)
def _read(os: Windows, args: list[Value]) -> Value:
    os.put(args[3], 0)  # the end of the reply: it has no body
    return 1


BAD_URL, BAD_SCHEME = 12005, 12006
# The fields of URL_COMPONENTSW in order, each with its size in bytes (0 for a pointer).
_FIELDS = (
    ("size", 4), ("scheme", 0), ("scheme_length", 4), ("number", 4), ("host", 0),
    ("host_length", 4), ("port", 2), ("user", 0), ("user_length", 4), ("password", 0),
    ("password_length", 4), ("path", 0), ("path_length", 4), ("extra", 0), ("extra_length", 4),
)  # fmt: skip


def _layout(word: int) -> tuple[dict[str, tuple[int, int]], int]:
    """Where each field sits, as C lays the structure out, and the structure's size."""
    at, places = 0, {}
    for name, size in _FIELDS:
        size = size or word
        at = -(-at // size) * size
        places[name] = (at, size)
        at += size
    return places, -(-at // word) * word


@windows("WinHttpCrackUrl", 4)
def _crack(os: Windows, args: list[Value]) -> Value:
    """Split a URL into the parts the caller asked for; the URL itself is in the record.

    A part is asked for by a length that is not zero: with no buffer the
    caller is pointed into its own URL, with one the part is copied there.
    """
    url, parts = args[0], args[3]
    whole = os.text(url, wide=True) if url else None
    if not url or not parts or whole is None:
        return fail(os, INVALID_PARAMETER) if not (url and parts) else None
    places, size = _layout(os.word)

    def get(name: str) -> int:
        at, width = places[name]
        return int.from_bytes(os.engine.read(parts + at, width), "little")

    def put(name: str, value: int) -> None:
        os.put(parts + places[name][0], value, places[name][1])

    if get("size") != size:
        return fail(os, INVALID_PARAMETER)
    # ponytail: the escape and decode flags are ignored; add when a program's URL needs them.
    text = whole[: args[1]] if args[1] else whole
    scheme, colon, rest = text.partition(":")
    if not colon or scheme.lower() not in ("http", "https"):
        return fail(os, BAD_SCHEME)
    secure = scheme.lower() == "https"
    if not rest.startswith("//") or len(rest) == 2:
        return fail(os, BAD_URL)
    start = len(scheme) + 3
    rest = rest[2:]
    # Each part as where it starts in the URL and how long it is; None is a part that is absent.
    found: dict[str, tuple[int, int] | None] = {"scheme": (0, len(scheme)), "user": None}
    found["password"] = None
    login, at, _ = rest.partition("@")
    if at and "/" not in login:
        user, split, password = login.partition(":")
        found["user"] = (start, len(user))
        found["password"] = (start + len(user) + 1, len(password)) if split else None
        start += len(login) + 1
        rest = rest[len(login) + 1 :]
    address, slash, tail = rest.partition("/")
    host, split, digits = address.partition(":")
    number = 0
    for digit in digits:
        if not "0" <= digit <= "9":
            break
        number = number * 10 + int(digit)
    if number > 0xFFFF:
        return fail(os, BAD_URL)
    found["host"] = (start, len(host))
    after = start + len(address)
    query = (slash + tail).find("?")
    if query >= 0 and get("extra_length"):
        found["path"], found["extra"] = (
            (after, query),
            (after + query, len(rest) - len(address) - query),
        )
    else:
        found["path"], found["extra"] = (after, len(text) - after), (len(text), 0)

    overflow = False
    for name, place in found.items():
        buffer, room = get(name), get(name + "_length")
        if buffer and not room:
            return fail(os, INVALID_PARAMETER)
        if not room:
            continue
        begin, length = place or (0, 0)
        if not buffer:
            put(name, url + 2 * begin if place else 0)
            put(name + "_length", length)
        elif length >= room:
            put(name + "_length", length + 1)
            overflow = True
        else:
            piece = text[begin : begin + length] + "\0"
            os.engine.write(buffer, piece.encode("utf-16-le"))
            put(name + "_length", length)
    put("port", number if split and digits else (443 if secure else 80))
    put("number", 2 if secure else 1)
    if overflow:
        return fail(os, INSUFFICIENT_BUFFER)
    os.last_error = 0
    return 1


# Accounts (netapi32). No account exists or is made: what was asked is recorded and the
# program is told it worked. Arguments follow Wine's dlls/netapi32/netapi32.c.


@windows("NetUserAdd", 4)
def _user_add(os: Windows, args: list[Value]) -> Value:
    """A local account asked for: its name and password are the indicators."""
    if not args[2]:
        return None
    # USER_INFO_1 and its kin begin with the name and the password, each a wide string.
    name, password = (
        os.text(int.from_bytes(os.engine.read(args[2] + place, os.word), "little"), wide=True)
        for place in (0, os.word)
    )
    os.engine.emit("account asked for", f"user {name!r} with password {password!r}", "T1136.001")
    return 0


@windows("NetLocalGroupAddMembers", 5)
def _group_add(os: Windows, args: list[Value]) -> Value:
    """Members asked into a local group (level 3 names each as text)."""
    _, group, level, members, count = args
    if not members:
        return None
    # Level 3 names each member as text; level 0 gives each as a security identifier.
    places = [
        int.from_bytes(os.engine.read(members + index * os.word, os.word), "little")
        for index in range(min(count or 0, 16) if level in (0, 3) else 0)
    ]
    names = [os.text(at, True) if level == 3 else sid_text(os, at) for at in places]
    os.engine.emit(
        "account asked for", f"{names or 'members'} into group {os.text(group, True)!r}", "T1098"
    )
    return 0


quiet({"NetApiBufferFree": 1, "NetUserDel": 2})


# Security identifiers: built and named as text, so a record shows which group was meant.

KNOWN = {
    "S-1-1-0": ("Everyone", ""),
    "S-1-5-18": ("SYSTEM", "NT AUTHORITY"),
    "S-1-5-32-544": ("Administrators", "BUILTIN"),
    "S-1-5-32-545": ("Users", "BUILTIN"),
    "S-1-5-32-555": ("Remote Desktop Users", "BUILTIN"),
}
NONE_MAPPED = 1332


def sid_text(os: Windows, at: int) -> str:
    """A security identifier in memory as `S-1-5-32-544`."""
    head = os.engine.read(at, 8)
    parts = [int.from_bytes(head[2:8], "big")]
    parts += [int.from_bytes(os.engine.read(at + 8 + 4 * i, 4), "little") for i in range(head[1])]
    return "-".join(["S", str(head[0]), *map(str, parts)])


@windows("AllocateAndInitializeSid", 11)
def _make_sid(os: Windows, args: list[Value]) -> Value:
    authority, count, *parts, out = args
    if not authority or count is None:
        return None
    # The count is a byte and each part 32 bits: the rest of a register is not theirs.
    count &= 0xFF
    if count > 8 or None in parts[:count]:
        return None
    at = os.allocate(8 + 4 * count)
    os.engine.write(at, bytes([1, count]) + os.engine.read(authority, 6))
    for index, part in enumerate(parts[:count]):
        os.put(at + 8 + 4 * index, (part or 0) & 0xFFFFFFFF)
    os.put(out, at, os.word)
    return 1


@both("LookupAccountSid", 7)
def _name_of(os: Windows, args: list[Value], wide: bool) -> Value:
    """The name and domain of a well-known identifier; any other is told to map to none."""
    _, sid, name_at, name_room, domain_at, domain_room, use = args
    if not sid or not name_room or not domain_room:
        return None
    known = KNOWN.get(sid_text(os, sid))
    if known is None:
        return fail(os, NONE_MAPPED)
    fits = True
    for text, at, room in ((known[0], name_at, name_room), (known[1], domain_at, domain_room)):
        fits &= bool(at) and number(os, room, 4) > len(text)
        os.put(room, len(text) + (0 if fits else 1))
    if not fits:
        return fail(os, INSUFFICIENT_BUFFER)
    os.engine.write(name_at or 0, encoded(known[0], wide))
    os.engine.write(domain_at or 0, encoded(known[1], wide))
    os.put(use, 4)  # an alias, as the built-in groups are
    return 1


@windows("CheckTokenMembership", 3)
def _member(os: Windows, args: list[Value]) -> Value:
    """Whether the user is in a group: an ordinary, unelevated user is not, by default."""
    group = sid_text(os, args[1]) if args[1] else "nobody knows"
    os.put(args[2], os.choose(f"is the user in {KNOWN.get(group, (group,))[0]}", 0, 1) or 0)
    return 1


quiet({"FreeSid": 1})


# The access token of the made-up user: an ordinary, unelevated account. Checked against
# Wine's dlls/advapi32/tests/security.c; what a token holds is made up here.
USER_SID = (5, 21, 1004336348, 1177238915, 682003330, 1001)
KNOWN["S-1-" + "-".join(map(str, USER_SID))] = (hide.USER, hide.COMPUTER)
PRIVILEGES = {
    name.lower(): number
    for number, name in {
        3: "SeAssignPrimaryTokenPrivilege", 5: "SeIncreaseQuotaPrivilege", 7: "SeTcbPrivilege",
        8: "SeSecurityPrivilege", 9: "SeTakeOwnershipPrivilege", 10: "SeLoadDriverPrivilege",
        17: "SeBackupPrivilege", 18: "SeRestorePrivilege", 19: "SeShutdownPrivilege",
        20: "SeDebugPrivilege", 23: "SeChangeNotifyPrivilege", 29: "SeImpersonatePrivilege",
    }.items()
}  # fmt: skip
NO_SUCH_PRIVILEGE, NOT_ALL_ASSIGNED = 1313, 1300


@both("ConvertSidToStringSid", 2)
def _sid_as_text(os: Windows, args: list[Value], wide: bool) -> Value:
    """An identifier as `S-1-5-...` in memory the caller frees (Wine: advapi32/security.c)."""
    if None in args:
        return None
    if not args[0] or not args[1]:
        return fail(os, INVALID_PARAMETER)
    data = encoded(sid_text(os, args[0]), wide)
    at = os.allocate(len(data))
    os.engine.write(at, data)
    os.put(args[1], at, os.word)
    return 1


# Who may use a thing. Nothing has rules of its own here: a thing's list is empty, a new
# list is made empty too, and what the program asked to grant is on the record.
# Checked against Wine's dlls/advapi32/security.c and its tests.
def _empty_list(os: Windows) -> int:
    at = os.allocate(8)
    os.engine.write(at, bytes([2, 0, 8, 0, 0, 0, 0, 0]))  # revision 2, eight bytes, no entries
    return at


@windows("GetSecurityInfo", 8)
def _security(os: Windows, args: list[Value]) -> Value:
    _, _, _, owner, group, list_at, audit, descriptor = args
    if None in args:
        return None
    user = os.allocate(32)
    os.engine.write(user, bytes([1, len(USER_SID) - 1, 0, 0, 0, 0, 0, USER_SID[0]]))
    os.engine.write(user + 8, b"".join(part.to_bytes(4, "little") for part in USER_SID[1:]))
    os.put(owner, user, os.word)
    os.put(group, user, os.word)
    os.put(list_at, _empty_list(os), os.word)
    os.put(audit, 0, os.word)
    os.put(descriptor, os.allocate(40), os.word)
    return 0


@both("SetEntriesInAcl", 4)
def _entries(os: Windows, args: list[Value], wide: bool) -> Value:
    count, entries, _, new = args
    if count is None or None in (entries, new) or count > 64:
        return None
    if not new:
        return INVALID_PARAMETER
    # An entry: rights, how (grant is 1), inheritance, then who, whose kind and name end it.
    size, form, name = (32, 20, 28) if os.word == 4 else (48, 28, 40)
    for index in range(count):
        at = (entries or 0) + index * size
        who = number(os, at + name, os.word)
        if number(os, at + form, 4) == 0:  # named by identifier
            text = sid_text(os, who)
            shown = KNOWN.get(text, (text,))[0]
        else:
            shown = os.text(who, wide) or "nobody knows"
        mode = {1: "grant", 2: "set", 3: "deny", 4: "revoke"}.get(number(os, at + 4, 4), "change")
        os.engine.emit(
            "access rule asked for", f"{mode} {number(os, at, 4):#x} to {shown}", "T1222"
        )
    os.put(new, _empty_list(os), os.word)
    return 0


@windows("SetSecurityInfo", 7)
def _set_security(os: Windows, args: list[Value]) -> Value:
    os.engine.emit("access rules set", f"on handle {args[0] or 0:#x}; recorded, nothing changed")
    return 0


@windows("OpenProcessToken", 3)
def _open_token(os: Windows, args: list[Value]) -> Value:
    if not args[0] or not args[2]:
        return None if None in (args[0], args[2]) else fail(os, 6)
    os.put(args[2], os.handle(), os.word)
    return 1


@windows("GetTokenInformation", 5)
def _token_information(os: Windows, args: list[Value]) -> Value:
    """The user's identifier, and whether the process is elevated; other classes nobody knows."""
    _, what, to, room, needed = args
    if what == 1:  # TokenUser: a pointer to the identifier and its attributes, then it
        sid = bytes([1, len(USER_SID) - 1, 0, 0, 0, 0, 0, USER_SID[0]])
        sid += b"".join(part.to_bytes(4, "little") for part in USER_SID[1:])
        data = ((to or 0) + 2 * os.word).to_bytes(os.word, "little") + bytes(os.word) + sid
    elif what == 20:  # TokenElevation
        data = (os.choose("is the process elevated", 0, 1) or 0).to_bytes(4, "little")
    elif what == 18:  # TokenElevationType: the default, as with account control off
        data = (1).to_bytes(4, "little")
    else:
        return None
    os.put(needed, len(data))
    if not to or (room or 0) < len(data):
        return fail(os, INSUFFICIENT_BUFFER)
    os.engine.write(to, data)
    return 1


@both("LookupPrivilegeValue", 3)
def _privilege(os: Windows, args: list[Value], wide: bool) -> Value:
    name = os.text(args[1], wide)
    if name is None or not args[2]:
        return None
    number_of = PRIVILEGES.get(name.lower())
    if number_of is None:
        return fail(os, NO_SUCH_PRIVILEGE)
    os.put(args[2], number_of, 8)
    return 1


@windows("AdjustTokenPrivileges", 6)
def _adjust(os: Windows, args: list[Value]) -> Value:
    """Asked and recorded; an unelevated user is told not all were given, as Windows says it."""
    count = number(os, args[2], 4) if args[2] else 0
    asked = [number(os, (args[2] or 0) + 4 + 12 * index, 4) for index in range(min(count, 16))]
    names = {number_of: name for name, number_of in PRIVILEGES.items()}
    shown = ", ".join(names.get(one, str(one)) for one in asked) or "none"
    os.engine.emit("privileges asked for", shown, "T1134")
    os.put(args[5], 0)
    os.last_error = NOT_ALL_ASSIGNED if asked else 0
    return 1


# The service control manager. Nothing is installed, started or stopped: each request is
# recorded and answered as Windows answers it (Wine's dlls/sechost/service.c). A service
# the program did not make exists only when the question is answered the other way, and
# is then taken to be running.

NO_SERVICE, RUNNING_ALREADY, NOT_ACTIVE, NOT_A_SERVICE = 1060, 1056, 1062, 1063
STOPPED, RUNNING = 1, 4
STARTS = {0: "at boot", 1: "by the system", 2: "automatically", 3: "on demand", 4: "never"}


def _service_opened(os: Windows, name: str) -> int:
    handle = os.handle()
    os.store.services[handle] = name
    return handle


def _service(os: Windows, handle: Value) -> str:
    """The service a handle stands for; nothing, with the error set, when it is none."""
    name = os.store.services.get(handle or 0, "")
    if not name:
        fail(os, 6)
    return name


def _service_status(os: Windows, name: str, at: Value, more: bool = False) -> None:
    # SERVICE_STATUS: its own process, its state, that it can be stopped, then zeros;
    # the longer form adds the process's number and flags.
    state = os.store.service_states.get(name, STOPPED)
    words = [0x10, state, int(state == RUNNING), 0, 0, 0, 0]
    words += [1240 if state == RUNNING else 0, 0] if more else []
    if at:
        os.engine.write(at, b"".join(word.to_bytes(4, "little") for word in words))


@both("OpenSCManager", 3)
def _manager_open(os: Windows, args: list[Value], wide: bool) -> Value:
    """This machine's active database is the only one there is to open."""
    machine, database = (os.text(at, wide) if at else "" for at in args[:2])
    if machine is None or database is None:
        return None
    if database.lower() == "servicesfailed":
        return fail(os, 1065)  # ERROR_DATABASE_DOES_NOT_EXIST
    if database and database.lower() != "servicesactive":
        return fail(os, 123)  # ERROR_INVALID_NAME
    if machine.lstrip("\\").lower() not in ("", hide.COMPUTER.lower()):
        return fail(os, 1722)  # RPC_S_SERVER_UNAVAILABLE
    os.last_error = 0
    return _service_opened(os, "")


@both("OpenService", 3)
def _service_open(os: Windows, args: list[Value], wide: bool) -> Value:
    if args[0] not in os.store.services:
        return fail(os, 6)
    name = os.text(args[1], wide) if args[1] else None
    if name is None:
        return fail(os, 487)  # ERROR_INVALID_ADDRESS
    name = name.lower()
    if name not in os.store.service_states:
        if not os.choose(f"is there a service named {name}", 0, 1):
            return fail(os, NO_SERVICE)
        os.store.service_states[name] = RUNNING
    return _service_opened(os, name)


@both("CreateService", 13)
def _service_create(os: Windows, args: list[Value], wide: bool) -> Value:
    """A service asked for: its name, what it runs and when are the indicators."""
    name, path = (os.text(args[index], wide) if args[index] else None for index in (1, 7))
    if args[0] not in os.store.services or name is None:
        return fail(os, 6)
    start = STARTS.get((args[5] or 0) & 0xFFFFFFFF, "in an unknown way")
    os.engine.emit("service asked for", f"{name!r} running {path!r}, started {start}", "T1543.003")
    os.store.service_states[name.lower()] = STOPPED
    return _service_opened(os, name.lower())


@both("StartService", 3)
def _service_start(os: Windows, args: list[Value], _wide: bool) -> Value:
    name = _service(os, args[0])
    if not name:
        return 0
    if os.store.service_states.get(name) == RUNNING:
        return fail(os, RUNNING_ALREADY)
    os.store.service_states[name] = RUNNING
    os.engine.emit("service start asked for", name, "T1569.002")
    return 1


@windows("ControlService", 3)
def _service_control(os: Windows, args: list[Value]) -> Value:
    name = _service(os, args[0])
    if not name:
        return 0
    if args[1] == 1:  # stop
        if os.store.service_states.get(name) != RUNNING:
            return fail(os, NOT_ACTIVE)
        os.store.service_states[name] = STOPPED
        os.engine.emit("service stop asked for", name, "T1489")
    _service_status(os, name, args[2])
    return 1


@windows("DeleteService", 1)
def _service_delete(os: Windows, args: list[Value]) -> Value:
    name = _service(os, args[0])
    if not name:
        return 0
    os.store.service_states.pop(name, None)
    os.engine.emit("service deletion asked for", name, "T1489")
    return 1


@windows("CloseServiceHandle", 1)
def _service_close(os: Windows, args: list[Value]) -> Value:
    return 1 if os.store.services.pop(args[0] or 0, None) is not None else fail(os, 6)


@windows("QueryServiceStatus", 2)
def _service_query(os: Windows, args: list[Value]) -> Value:
    name = _service(os, args[0])
    if name:
        _service_status(os, name, args[1])
    return int(bool(name))


@windows("QueryServiceStatusEx", 5)
def _service_query_more(os: Windows, args: list[Value]) -> Value:
    handle, _, at, room, needed = args
    name = _service(os, handle)
    if not name:
        return 0
    if needed:
        os.put(needed, 36)
    if (room or 0) < 36:
        return fail(os, 122)
    _service_status(os, name, at, more=True)
    return 1


def _service_list(os: Windows, needed: Value, returned: Value) -> Value:
    # ponytail: the made-up machine lists no services; give it an ordinary desktop's,
    # as the process list has, when a sample walks the list to choose what to stop.
    for at in (needed, returned):
        if at:
            os.put(at, 0)
    return 1


both("EnumServicesStatus", 8)(lambda os, args, _wide: _service_list(os, args[5], args[6]))
both("EnumServicesStatusEx", 10)(lambda os, args, _wide: _service_list(os, args[6], args[7]))


@both("ChangeServiceConfig", 11)
def _service_change(os: Windows, args: list[Value], wide: bool) -> Value:
    name = _service(os, args[0])
    if not name:
        return 0
    path = os.text(args[4], wide) if args[4] else None
    os.engine.emit("service change asked for", f"{name!r} to run {path!r}", "T1543.003")
    return 1


both("ChangeServiceConfig2", 3)(lambda os, args, _wide: int(bool(_service(os, args[0]))))
# A program started by hand, not by the manager, is told it is no service.
both("StartServiceCtrlDispatcher", 1)(lambda os, _args, _wide: fail(os, NOT_A_SERVICE))


# The Restart Manager (rstrtmgr.dll): who holds a file open. A program asks before it
# writes over files other programs use. Nobody holds any file of the made-up machine, as
# Wine's `dlls/rstrtmgr/main.c` answers.


@windows("RmStartSession", 3)
def _rm_start(os: Windows, args: list[Value]) -> Value:
    os.put(args[0], os.handle())
    return 0


@windows("RmRegisterResources", 7)
def _rm_register(os: Windows, args: list[Value]) -> Value:
    """The files asked about are the indicators."""
    _session, count, names = args[:3]
    for index in range(min(count or 0, 64) if names else 0):
        assert names is not None
        at = number(os, names + index * os.word, os.word)
        os.engine.emit("who holds a file asked", os.text(at, True) or "", "T1489")
    return 0


@windows("RmGetList", 5)
def _rm_list(os: Windows, args: list[Value]) -> Value:
    for at in (args[1], args[2], args[4]):
        os.put(at, 0)
    return 0


quiet({"RmEndSession": 1, "RmShutdown": 3, "RmRestart": 3})


@windows("NetShareEnum", 7)
def _shares(os: Windows, args: list[Value]) -> Value:
    """The machine asked about shares nothing: no entries, and success."""
    # ponytail: a real machine lists its hidden shares (ADMIN$, C$, IPC$); none here, so a
    # program that spreads over shares finds no place to go.
    server = os.text(args[0], True) if args[0] else "this machine"
    os.engine.emit("shares asked for", f"of {server}", "T1135")
    os.put(args[2], 0, os.word)
    os.put(args[4], 0)
    os.put(args[5], 0)
    return 0


@windows("WNetOpenEnum", 5)
def _net_enum(os: Windows, _args: list[Value]) -> Value:
    """There is no network to list: error 1222."""
    os.engine.emit("network resources asked for", "", "T1135")
    return 1222


@windows("GetIpNetTable", 3)
def _arp(os: Windows, args: list[Value]) -> Value:
    """The neighbours the machine has talked to: none, which is error 232, and no size is
    error 87 (Wine's `dlls/iphlpapi/iphlpapi_main.c`)."""
    if not args[1]:
        return 87
    os.engine.emit("neighbours asked for", "the ARP table", "T1016")
    return 232


# The made-up machine's one network card: a locally administered address, so it names no maker.
CARD = bytes.fromhex("02005e107f4d")
CARD_NAME = "{6F1C2A54-9B3E-4D07-A2C8-51E0B7D94F3A}"


@windows("GetAdaptersInfo", 2)
def _adapters(os: Windows, args: list[Value]) -> Value:
    """The machine's one Ethernet card as an IP_ADAPTER_INFO (iptypes.h): no size is error
    87, too little room is 111 with the room needed left behind (Wine's
    `dlls/iphlpapi/iphlpapi_main.c`).

    ponytail: one card, a fixed address, no DHCP or WINS servers; on a 32-bit program the
    two lease times are taken as eight bytes each.
    """
    to, size = args
    if not size:
        return INVALID_PARAMETER
    wide = os.word == 8
    needed = 704 if wide else 648
    if not to or number(os, size, 4) < needed:
        os.put(size, needed)
        return 111
    os.engine.emit("network cards asked for", "the adapter list", "T1016")
    os.engine.write(to, bytes(needed))
    at = to + os.word
    os.put(at, 1)  # ComboIndex
    os.engine.write(at + 4, encoded(CARD_NAME, False))
    os.engine.write(at + 264, encoded("Intel(R) Ethernet Connection I219-LM", False))
    os.put(at + 396, len(CARD))
    os.engine.write(at + 400, CARD)
    os.put(at + 408, 7)  # Index
    os.put(at + 412, 6)  # MIB_IF_TYPE_ETHERNET
    lists = to + (440 if wide else 428)
    step = 48 if wide else 40
    address = ".".join(map(str, LOCAL))
    gateway = ".".join(map(str, (*LOCAL[:3], 1)))
    for place, (ip, mask) in enumerate(((address, "255.255.255.0"), (gateway, "255.255.255.255"))):
        os.engine.write(lists + place * step + os.word, encoded(ip, False))
        os.engine.write(lists + place * step + os.word + 16, encoded(mask, False))
    return 0

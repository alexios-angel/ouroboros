"""Windows network functions. Nothing is ever sent: each call is recorded and answered.

A program is told a server is there (or, as the other answer, that nobody is),
that it replied 200, and that the reply has no body. What it asked for (the
host, the port, the path) is in the record, which is what a defender wants.
Arguments and error codes follow Wine's dlls/winhttp/session.c, request.c and url.c.
"""

from __future__ import annotations

from ouroboros.emulation.os.windows.kernel32 import (
    INSUFFICIENT_BUFFER,
    INVALID_PARAMETER,
    both,
    encoded,
    fail,
    number,
    windows,
)
from ouroboros.emulation.os.windows.model import Windows, quiet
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

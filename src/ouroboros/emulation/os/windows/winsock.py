"""Winsock. Nothing is ever sent: each call is recorded and answered.

A connection is a question with two answers (somebody is there, or the
connection is refused), what is sent is taken, and nothing ever arrives.
Return values and error codes follow Wine's dlls/ws2_32/socket.c.
"""

from __future__ import annotations

from uuid import UUID

import ouroboros.emulation.os.windows.hide as hide
from ouroboros.emulation.os.machine import LOCAL
from ouroboros.emulation.os.windows.kernel32 import fail, windows
from ouroboros.emulation.os.windows.model import Windows, quiet
from ouroboros.emulation.os.windows.threading import complete
from ouroboros.emulation.vm import Value

SOCKET_ERROR, NO_ADDRESS, REFUSED = 0xFFFFFFFF, 0xFFFFFFFF, 10061
# SIO_GET_EXTENSION_FUNCTION_POINTER, and the functions it hands out by identifier
# (the identifiers are those of Wine's include/mswsock.h).
EXTENSION = 0xC8000006
EXTENSIONS = {
    UUID("25a207b9-ddf3-4660-8ee9-76e58c74063e"): "ConnectEx",
    UUID("b5367df1-cbac-11cf-95ca-00805f48a192"): "AcceptEx",
    UUID("b5367df2-cbac-11cf-95ca-00805f48a192"): "GetAcceptExSockaddrs",
    UUID("7fda2e11-8630-436f-a031-f536a6eec157"): "DisconnectEx",
    UUID("b5367df0-cbac-11cf-95ca-00805f48a192"): "TransmitFile",
}

quiet({"bind": 3, "listen": 2, "setsockopt": 5, "ioctlsocket": 3, "shutdown": 2, "select": 5})
quiet({"recv": 4, "recvfrom": 6})  # the other side has closed: nothing is there to read


@windows("connect", 3)
def _connect(os: Windows, _args: list[Value]) -> Value:
    """Nothing is on the other end, so what the program is told is a choice: yes, or refused."""
    return os.choose("does anyone answer (connect)", 0, 1) and fail(os, REFUSED, SOCKET_ERROR)


@windows("send", 4)
@windows("sendto", 6)
def _send(_os: Windows, args: list[Value]) -> Value:
    return args[2]


@windows("htons", 1)
@windows("ntohs", 1)
def _swap16(_os: Windows, args: list[Value]) -> Value:
    return (
        None if args[0] is None else int.from_bytes((args[0] & 0xFFFF).to_bytes(2, "big"), "little")
    )


@windows("htonl", 1)
@windows("ntohl", 1)
def _swap32(_os: Windows, args: list[Value]) -> Value:
    if args[0] is None:
        return None
    return int.from_bytes((args[0] & 0xFFFFFFFF).to_bytes(4, "big"), "little")


@windows("inet_addr", 1)
def _inet_addr(os: Windows, args: list[Value]) -> Value:
    """Dotted text as the four bytes of an address, in the order they go on the wire."""
    text = os.text(args[0]) if args[0] else None
    if args[0] and text is None:
        return None
    parts = (text or "").split(".")
    # ponytail: the four-part decimal form only; the shorter and hex forms are "no address".
    if len(parts) != 4 or not all(part.isdecimal() and int(part) < 256 for part in parts):
        return NO_ADDRESS
    return int.from_bytes(bytes(map(int, parts)), "little")


@windows("inet_ntoa", 1)
def _inet_ntoa(os: Windows, args: list[Value]) -> Value:
    if args[0] is None:
        return None
    at = os.allocate(16)
    os.engine.write(at, ".".join(map(str, args[0].to_bytes(4, "little"))).encode() + b"\0")
    return at


@windows("getsockname", 3)
def _getsockname(os: Windows, args: list[Value]) -> Value:
    """The made-up machine's own address, as a program asks to learn which one it has."""
    if args[1] is None:
        return None
    os.engine.write(args[1], b"\x02\x00" + (49152).to_bytes(2, "big") + bytes(LOCAL) + bytes(8))
    os.put(args[2], 16)
    return 0


@windows("WSAGetLastError", 0)
def _last(os: Windows, _args: list[Value]) -> Value:
    return os.last_error


@windows("WSASetLastError", 1)
def _set_last(os: Windows, args: list[Value]) -> Value:
    os.last_error = args[0] or 0
    return 0


# The newer way to make a socket: answered like `socket`, its three extra settings unread.
for _name in ("WSASocketA", "WSASocketW"):
    windows(_name, 6)(lambda os, _args: os.handle())


@windows("WSAIoctl", 9)
def _control(os: Windows, args: list[Value]) -> Value:
    """A control asked of a socket: recorded with its code, and told the socket has no such.

    The one carried out hands a Winsock extension function out as a gate, so a call of
    it is seen. ponytail: every other control is refused; each joins by its code when a
    run is seen to need it.
    """
    _, code, given, _, out, _, returned, _, _ = args
    if code == EXTENSION and given and out:
        name = EXTENSIONS.get(UUID(bytes_le=os.engine.read(given, 16)))
        if name:
            os.engine.emit("socket control", f"the address of {name}, asked for by identifier")
            os.put(out, os.gate_for(name, "mswsock.dll"), os.word)
            os.put(returned, os.word)
            return 0
    os.engine.emit("socket control", "code nobody knows" if code is None else f"code {code:#x}")
    return fail(os, 10045, SOCKET_ERROR)


@windows("ConnectEx", 7)
def _connect_ex(os: Windows, args: list[Value]) -> Value:
    """`connect` that finishes later: the same question, its answer queued on the socket's port."""
    refused = os.choose("does anyone answer (connect)", 0, 1)
    return complete(os, args[0], args[6], 1225 if refused else 0)


@windows("DisconnectEx", 4)
def _disconnect_ex(os: Windows, args: list[Value]) -> Value:
    return complete(os, args[0], args[1], 0)


@windows("TransmitFile", 7)
def _transmit(os: Windows, args: list[Value]) -> Value:
    """Taken and never sent, like `send`."""
    return complete(os, args[0], args[4], 0, args[2] or 0)


@windows("AcceptEx", 8)
def _accept_ex(os: Windows, _args: list[Value]) -> Value:
    """Nobody ever connects: the call stays pending and no completion is queued."""
    return fail(os, 997)


quiet({"GetAcceptExSockaddrs": 8})


@windows("gethostname", 2)
def _host_name(os: Windows, args: list[Value]) -> Value:
    """The machine's name; no room for it, or nowhere to put it, is WSAEFAULT (Wine's
    `dlls/ws2_32/protocol.c`)."""
    name = hide.COMPUTER.encode() + b"\0"
    if not args[0] or args[1] is None or args[1] < len(name):
        return fail(os, 10014, SOCKET_ERROR)
    os.engine.write(args[0], name)
    return 0


@windows("gethostbyname", 1)
def _host_by_name(os: Windows, args: list[Value]) -> Value:
    """The machine's own name, `localhost` and nothing give its own address as a hostent;
    any other name is looked up nowhere and not found (11001). The name is the indicator."""
    name = (os.text(args[0], False) or "") if args[0] else ""
    if name.lower() not in ("", "localhost", hide.COMPUTER.lower()):
        os.engine.emit("name looked up", name, "T1071.004")
        return fail(os, 11001)
    word = os.word
    at = os.allocate(6 * word + 4 + len(hide.COMPUTER) + 1)
    address, text = at + 6 * word, at + 6 * word + 4
    os.engine.write(address, bytes(LOCAL))
    os.engine.write(text, hide.COMPUTER.encode() + b"\0")
    # Four words: h_name, h_aliases, h_addrtype with h_length, h_addr_list. Then the list
    # of one address and its end, which is the empty list of other names too.
    os.words(at, text, at + 5 * word, 2 | 4 << 16, at + 4 * word, address, 0)
    return at

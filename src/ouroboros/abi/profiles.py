"""Calling conventions and system interfaces, one profile per target platform.

A profile says nothing about the machine the analysis runs on. The calling
conventions themselves come from the processor's `.cspec` files; a profile
picks the file and adds what the platform defines on top: how a program asks
the kernel for a service, and which services there are.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ouroboros.abi import syscalls
from ouroboros.core.registry import register_abi, registry
from ouroboros.sleigh.language import Language


@dataclass(slots=True, frozen=True)
class Prototype:
    """One calling convention, as a `.cspec` file describes it."""

    name: str
    # Registers that carry integer and pointer arguments, in order.
    integer_arguments: tuple[str, ...]
    float_arguments: tuple[str, ...]
    # Where on the stack the first stack argument is, counted from the stack
    # pointer at entry, or None when no argument is passed on the stack.
    stack_arguments: int | None
    integer_result: str | None
    float_result: str | None
    # Registers a call leaves as they were.
    unaffected: frozenset[str]
    # Registers a call overwrites.
    killed_by_call: frozenset[str]
    # How far the stack pointer has moved once the call returns.
    extra_pop: int | None


def _is_float(entry: list[Any]) -> bool:
    # Older files say `metatype`, newer ones `storage`.
    return "float" in (entry[1].get("metatype"), entry[1].get("storage"))


def _entries(node: list[Any] | None) -> list[list[Any]]:
    """The `pentry` elements under an `input` or `output`, with groups flattened."""
    found: list[list[Any]] = []
    for child in node[3] if node else []:
        if child[0] == "pentry":
            found.append(child)
        elif child[0] == "group":
            found.extend(_entries(child))
    return found


def _registers(node: list[Any] | None) -> frozenset[str]:
    return frozenset(c[1]["name"] for c in (node[3] if node else []) if c[0] == "register")


def _child(node: list[Any], tag: str) -> list[Any] | None:
    return next((child for child in node[3] if child[0] == tag), None)


def _prototype(node: list[Any]) -> Prototype:
    integers: list[str] = []
    floats: list[str] = []
    stack: int | None = None
    for entry in _entries(_child(node, "input")):
        place = entry[3][0]
        if entry[1].get("storage") == "hiddenret":
            # Where a caller says a large result should go; not an argument of its own.
            continue
        if place[0] == "register":
            (floats if _is_float(entry) else integers).append(place[1]["name"])
        elif place[0] == "addr" and place[1].get("space") == "stack" and stack is None:
            stack = int(place[1]["offset"], 0)
    results = {
        _is_float(entry): entry[3][0][1]["name"]
        for entry in reversed(_entries(_child(node, "output")))
        if entry[3][0][0] == "register"
    }
    pop = node[1].get("extrapop", "unknown")
    return Prototype(
        name=node[1]["name"],
        integer_arguments=tuple(integers),
        float_arguments=tuple(floats),
        stack_arguments=stack,
        integer_result=results.get(False),
        float_result=results.get(True),
        unaffected=_registers(_child(node, "unaffected")),
        killed_by_call=_registers(_child(node, "killedbycall")),
        extra_pop=None if pop == "unknown" else int(pop, 0),
    )


@dataclass(slots=True)
class Conventions:
    """Everything one `.cspec` file says that analysis uses."""

    default: Prototype
    prototypes: dict[str, Prototype]
    stack_pointer: str
    # The names of functions a call fixup applies to, by fixup name.
    call_fixups: dict[str, tuple[str, ...]] = field(default_factory=dict)


def conventions(language: Language, compiler: str) -> Conventions:
    """Read the calling conventions `compiler` uses with `language`."""
    ids = language.spec_ids("cspec")
    tree = language.spec("cspec", compiler if compiler in ids else "default")
    if tree is None:
        tree = language.spec("cspec", ids[0])
    default: Prototype | None = None
    prototypes: dict[str, Prototype] = {}
    fixups: dict[str, tuple[str, ...]] = {}
    stack_pointer = ""
    for node in tree[3]:
        if node[0] == "default_proto":
            default = _prototype(node[3][0])
            prototypes[default.name] = default
        elif node[0] == "prototype":
            prototypes[node[1]["name"]] = _prototype(node)
        elif node[0] == "stackpointer":
            stack_pointer = node[1]["register"]
        elif node[0] == "callfixup":
            fixups[node[1]["name"]] = tuple(c[1]["name"] for c in node[3] if c[0] == "target")
    if default is None:
        raise ValueError(f"no default calling convention for {compiler}")
    return Conventions(default, prototypes, stack_pointer, fixups)


class Profile:
    """Base of the built-in profiles. A plugin needs only the `TargetABI` members."""

    name = ""
    processor = ""
    systems: tuple[str, ...] = ()
    # The `.cspec` to use, by the compiler id the `.ldefs` file gives it.
    compiler = "default"
    # The instruction that enters the kernel, the register that selects the
    # service, and the registers that carry its arguments.
    syscall_mnemonics: tuple[str, ...] = ()
    syscall_number = ""
    syscall_arguments: tuple[str, ...] = ()
    syscall_names: dict[int, str] = {}  # noqa: RUF012 - a constant table

    def matches(self, processor: str, os_name: str) -> bool:
        return processor == self.processor and os_name in self.systems

    def syscall_name(self, number: int) -> str | None:
        return self.syscall_names.get(number)


@register_abi
class SystemVAmd64(Profile):
    name = "sysv-amd64"
    processor = "x86:LE:64"
    systems = ("linux",)
    compiler = "gcc"
    syscall_mnemonics = ("SYSCALL",)
    syscall_number = "RAX"
    syscall_arguments = ("RDI", "RSI", "RDX", "R10", "R8", "R9")
    syscall_names = syscalls.LINUX_X86_64


@register_abi
class MacAmd64(SystemVAmd64):
    name = "macos-amd64"
    systems = ("macos",)
    syscall_names = syscalls.XNU_X86_64


@register_abi
class Windows64(Profile):
    name = "windows-x64"
    processor = "x86:LE:64"
    systems = ("windows",)
    compiler = "windows"
    syscall_mnemonics = ("SYSCALL",)
    syscall_number = "EAX"
    syscall_arguments = ("R10", "RDX", "R8", "R9")
    # Thread and process blocks, reached through the GS segment.
    teb_register = "GS_OFFSET"
    teb_fields = {0x30: "TEB.Self", 0x60: "TEB.ProcessEnvironmentBlock"}  # noqa: RUF012
    peb_fields = {0x10: "PEB.ImageBaseAddress", 0x18: "PEB.Ldr"}  # noqa: RUF012
    syscall_names = syscalls.WINDOWS_NT


@register_abi
class LinuxAarch64(Profile):
    name = "aapcs64-linux"
    processor = "AARCH64:LE:64"
    systems = ("linux",)
    syscall_mnemonics = ("svc",)
    syscall_number = "x8"
    syscall_arguments = ("x0", "x1", "x2", "x3", "x4", "x5")
    syscall_names = syscalls.LINUX_AARCH64


@register_abi
class MacAarch64(LinuxAarch64):
    name = "aapcs64-macos"
    systems = ("macos",)
    syscall_number = "x16"
    syscall_names = syscalls.XNU_ARM64


def profile_for(language_id: str, os_name: str) -> Profile | None:
    """The profile for a program, or None when no registered one fits."""
    processor = ":".join(language_id.split(":")[:3])
    for candidate in registry.all("abis"):
        if candidate.matches(processor, os_name):
            return candidate
    return None

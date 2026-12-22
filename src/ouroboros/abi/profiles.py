"""Calling conventions and system interfaces, one profile per target platform.

A profile says nothing about the machine the analysis runs on. The calling
conventions themselves come from the processor's `.cspec` files; a profile
picks the file and adds what the platform defines on top: how a program asks
the kernel for a service, and which services there are.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ouroboros.abi import environment, syscalls
from ouroboros.abi.environment import Indicator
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
    # The register the upper half of a result is in that the first is too narrow for.
    second_result: str | None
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
    outputs = _entries(_child(node, "output"))
    results = {
        _is_float(entry): entry[3][0][1]["name"]
        for entry in reversed(outputs)
        if entry[3][0][0] == "register"
    }
    # A register for whole numbers after the first, or the first piece of two that are joined.
    seconds = [
        entry[3][0][1].get("name") or entry[3][0][1].get("piece1")
        for entry in outputs
        if not _is_float(entry)
    ][1:]
    pop = node[1].get("extrapop", "unknown")
    return Prototype(
        name=node[1]["name"],
        integer_arguments=tuple(integers),
        float_arguments=tuple(floats),
        stack_arguments=stack,
        integer_result=results.get(False),
        float_result=results.get(True),
        second_result=seconds[0] if seconds else None,
        unaffected=_registers(_child(node, "unaffected")),
        killed_by_call=_registers(_child(node, "killedbycall")),
        extra_pop=None if pop == "unknown" else int(pop, 0),
    )


@dataclass(slots=True)
class Conventions:
    """Everything one `.cspec` file says that `ouro` uses."""

    default: Prototype
    prototypes: dict[str, Prototype]
    stack_pointer: str
    # The names of functions a call fixup applies to, by fixup name.
    call_fixups: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # The bytes a `wchar_t` takes; 2, as in Ghidra, where the compiler does not say.
    wide_char_size: int = 2
    # What the processor's own file says is in a register when any function starts.
    entered: dict[str, int] = field(default_factory=dict)
    # The register that points at the running thread's block, where the system has one.
    thread_register: str = ""

    @property
    def kept(self) -> frozenset[str]:
        """The registers that hold after a call what they held before it. The compiler's file
        does not count the thread's among them, as no compiler ever moves it."""
        return self.default.unaffected | {self.thread_register}


def compiler_id(language: Language, compiler: str) -> str:
    """The compiler `language` is read with when a program names `compiler`: that one when
    the language has it, else the first its `.ldefs` entry lists, as Ghidra gives a program
    loaded with no compiler named."""
    ids = language.compilers()
    return compiler if compiler in ids or not ids else ids[0]


def conventions(language: Language, compiler: str) -> Conventions:
    """Read the calling conventions `compiler` uses with `language`."""
    tree = language.spec("cspec", compiler_id(language, compiler))
    default: Prototype | None = None
    prototypes: dict[str, Prototype] = {}
    fixups: dict[str, tuple[str, ...]] = {}
    stack_pointer = ""
    wide_char_size = 2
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
        elif node[0] == "data_organization":
            for part in node[3]:
                if part[0] == "wchar_size":
                    wide_char_size = int(part[1]["value"])
    if default is None:
        raise ValueError(f"no default calling convention for {compiler}")
    entered = _entered(language)
    return Conventions(default, prototypes, stack_pointer, fixups, wide_char_size, entered)


def _entered(language: Language) -> dict[str, int]:
    """The registers a `.pspec` file says hold a number wherever a function starts, as the
    direction flag of x86 is 0."""
    processor = language.spec("pspec", language.spec_ids("pspec")[0])
    groups = [group for node in processor[3] if node[0] == "context_data" for group in node[3]]
    kept = [node[1] for group in groups if group[0] == "tracked_set" for node in group[3]]
    return {one["name"]: int(one["val"], 0) for one in kept}


@dataclass(slots=True, frozen=True)
class Field:
    """One field of a structure the operating system keeps."""

    name: str
    size: int
    # Whether the system's maker documents it.
    documented: bool = True
    # What reading the field is written as, when C has a name for just that.
    alias: str = ""
    # The structure the field points at.
    target: str = ""
    # What the rest of the system takes from the field: said in a finding
    # when a program writes it. Empty for a field nothing else goes by.
    written: str = ""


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
    # The p-code operations that enter the kernel, and the register the answer comes back in.
    syscall_userops: tuple[str, ...] = ()
    syscall_result = ""
    # The register that points at the running thread's block, the C text for
    # its value, and the structure found there.
    thread_register = ""
    thread_block = ""
    thread_structure = ""
    # Calls that start something running: the argument that carries the
    # function, and what starts there.
    creators: dict[str, tuple[int, str]] = {  # noqa: RUF012
        "pthread_create": (2, "thread"),
        "thrd_create": (1, "thread"),
        "clone": (0, "thread"),
        "CreateThread": (2, "thread"),
        "_beginthreadex": (2, "thread"),
        "_beginthread": (0, "thread"),
        "QueueUserWorkItem": (0, "thread"),
        "dispatch_async_f": (2, "thread"),
        "signal": (1, "signal handler"),
        "atexit": (0, "exit handler"),
    }
    # Calls that take a lock, each with the call that gives it back.
    locks: dict[str, str] = {  # noqa: RUF012
        "pthread_mutex_lock": "pthread_mutex_unlock",
        "pthread_spin_lock": "pthread_spin_unlock",
        "pthread_rwlock_wrlock": "pthread_rwlock_unlock",
        "mtx_lock": "mtx_unlock",
        "EnterCriticalSection": "LeaveCriticalSection",
        "AcquireSRWLockExclusive": "ReleaseSRWLockExclusive",
        "os_unfair_lock_lock": "os_unfair_lock_unlock",
    }
    # Calls that split the process in two, and calls that start another program.
    forks: tuple[str, ...] = ("fork", "vfork")
    starters: tuple[str, ...] = (
        "execl", "execlp", "execle", "execv", "execvp", "execve", "posix_spawn",
        "posix_spawnp", "system", "popen", "CreateProcessA", "CreateProcessW", "WinExec",
    )  # fmt: skip
    # Calls that open something two processes can meet at by name, and the
    # argument that carries the name.
    ipc: dict[str, int] = {  # noqa: RUF012
        "shm_open": 0, "sem_open": 0, "mq_open": 0, "mkfifo": 0,
        "CreateNamedPipeA": 0, "CreateMutexA": 2, "CreateEventA": 3,
        "CreateFileMappingA": 5, "OpenFileMappingA": 2,
    }  # fmt: skip
    # How thread-local variables are laid out around the thread pointer: 1 when
    # they follow a header of `tls_head` bytes, 2 when they end where it points.
    tls_variant = 0
    tls_head = 0
    # Structure layouts, by structure name and then by offset.
    structures: dict[str, dict[int, Field]] = {}  # noqa: RUF012
    # Memory the kernel maps at the same address in every process: its first
    # address, the C text of a pointer to it, and the structure found there.
    fixed: dict[int, tuple[str, str]] = {}  # noqa: RUF012
    # Functions the kernel maps at fixed addresses.
    fixed_functions: dict[int, str] = {}  # noqa: RUF012
    # What asking about the surroundings looks like: the calls and instructions that do it.
    environment_calls: dict[str, Indicator] = environment.CALLS
    environment_instructions: dict[str, Indicator] = environment.INSTRUCTIONS
    environment_fields: dict[str, Indicator] = environment.FIELDS
    environment_strings: dict[str, Indicator] = environment.STRINGS
    # Library functions that give back a pointer to a system structure.
    structure_functions: dict[str, str] = {}  # noqa: RUF012

    def matches(self, processor: str, os_name: str) -> bool:
        return processor == self.processor and os_name in self.systems

    def syscall_name(self, number: int, build: str = "") -> str | None:
        """The name of a kernel service. `build` is the system's build, where numbers move."""
        return self.syscall_names.get(number)

    def syscall_note(self, number: int) -> str:
        """What else the number says, as words."""
        return ""

    def syscall_arity(self, name: str) -> int:
        return syscalls.ARITY.get(name, 0)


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
    syscall_userops = ("syscall",)
    syscall_result = "RAX"
    thread_register = "FS_OFFSET"
    thread_block = "((tcbhead_t *)__builtin_thread_pointer())"
    thread_structure = "tcbhead_t"
    tls_variant = 2
    structures = {  # noqa: RUF012
        "tcbhead_t": {
            0x00: Field("tcb", 8, alias="__builtin_thread_pointer()", target="tcbhead_t"),
            0x10: Field("self", 8),
            0x28: Field("stack_guard", 8),
            0x30: Field("pointer_guard", 8),
        }
    }
    # ponytail: the old vsyscall page only; the vDSO moves and is found by symbol.
    fixed_functions = {  # noqa: RUF012
        0xFFFFFFFFFF600000: "vsyscall_gettimeofday",
        0xFFFFFFFFFF600400: "vsyscall_time",
        0xFFFFFFFFFF600800: "vsyscall_getcpu",
    }


@register_abi
class LinuxI386(Profile):
    name = "sysv-i386"
    processor = "x86:LE:32"
    systems = ("linux",)
    compiler = "gcc"
    # The interrupt's p-code gives a place to call; for this vector that place
    # is the kernel, so the pair is one system call.
    syscall_mnemonics = ("INT 0x80",)
    syscall_number = "EAX"
    syscall_arguments = ("EBX", "ECX", "EDX", "ESI", "EDI", "EBP")
    syscall_names = syscalls.LINUX_I386
    syscall_userops = ("swi",)
    syscall_result = "EAX"


@register_abi
class MacAmd64(SystemVAmd64):
    name = "macos-amd64"
    systems = ("macos",)
    syscall_names = syscalls.XNU_X86_64
    thread_register = ""
    tls_variant = 0
    fixed_functions = {}  # noqa: RUF012
    fixed = {0x7FFFFFE00000: ("((commpage_t *)_COMM_PAGE_START_ADDRESS)", "commpage_t")}  # noqa: RUF012
    structures = {  # noqa: RUF012
        "commpage_t": {
            0x1E: Field("version", 2, documented=False),
            0x20: Field("cpu_capabilities", 4, documented=False),
            0x22: Field("ncpus", 1, documented=False),
        }
    }

    def syscall_note(self, number: int) -> str:
        return syscalls.xnu_class(number)


# What a write to a field of the Windows process block changes for everything
# that reads the field afterwards.
DEBUGGED = "what the system and the program itself go by to tell a debugger is attached"
IMAGE = "where the program is taken to be loaded"
MODULES = "the list of loaded modules, as the loader and other tools walk it"
SHOWN = "the program path and command line other tools show for this process"


@register_abi
class Windows64(Profile):
    name = "windows-x64"
    processor = "x86:LE:64"
    systems = ("windows",)
    compiler = "windows"
    syscall_mnemonics = ("SYSCALL",)
    syscall_number = "EAX"
    syscall_arguments = ("R10", "RDX", "R8", "R9")
    syscall_userops = ("syscall",)
    syscall_result = "RAX"
    # Thread and process blocks, reached through the GS segment.
    thread_register = "GS_OFFSET"
    thread_block = "NtCurrentTeb()"
    thread_structure = "TEB"
    structures = {  # noqa: RUF012
        "TEB": {
            0x08: Field("NtTib.StackBase", 8),
            0x10: Field("NtTib.StackLimit", 8),
            0x30: Field("NtTib.Self", 8, alias="NtCurrentTeb()", target="TEB"),
            0x40: Field("ClientId.UniqueProcess", 8, documented=False),
            0x48: Field("ClientId.UniqueThread", 8, documented=False),
            0x58: Field("ThreadLocalStoragePointer", 8),
            0x60: Field("ProcessEnvironmentBlock", 8, alias="NtCurrentPeb()", target="PEB"),
            0x68: Field("LastErrorValue", 4, documented=False),
        },
        "PEB": {
            0x02: Field("BeingDebugged", 1, written=DEBUGGED),
            0x10: Field("ImageBaseAddress", 8, documented=False, written=IMAGE),
            0x18: Field("Ldr", 8, target="PEB_LDR_DATA", written=MODULES),
            0x20: Field(
                "ProcessParameters", 8, target="RTL_USER_PROCESS_PARAMETERS", written=SHOWN
            ),
            0x30: Field("ProcessHeap", 8, documented=False),
            0xBC: Field("NtGlobalFlag", 4, documented=False, written=DEBUGGED),
            0x2C0: Field("SessionId", 4),
            0x118: Field("OSMajorVersion", 4, documented=False),
            0x120: Field("OSBuildNumber", 2, documented=False),
        },
        "PEB_LDR_DATA": {
            0x10: Field(
                "InLoadOrderModuleList.Flink",
                8,
                documented=False,
                target="LDR_DATA_TABLE_ENTRY",
                written=MODULES,
            ),
            0x18: Field("InLoadOrderModuleList.Blink", 8, documented=False, written=MODULES),
            0x20: Field("InMemoryOrderModuleList.Flink", 8, written=MODULES),
            0x28: Field("InMemoryOrderModuleList.Blink", 8, written=MODULES),
            0x30: Field(
                "InInitializationOrderModuleList.Flink", 8, documented=False, written=MODULES
            ),
        },
        # An entry as the load-order list reaches it: the list's links come first.
        "LDR_DATA_TABLE_ENTRY": {
            0x00: Field(
                "InLoadOrderLinks.Flink",
                8,
                documented=False,
                target="LDR_DATA_TABLE_ENTRY",
                written=MODULES,
            ),
            0x08: Field("InLoadOrderLinks.Blink", 8, documented=False, written=MODULES),
            0x30: Field("DllBase", 8, written=MODULES),
            0x50: Field("FullDllName.Buffer", 8, written=MODULES),
            0x60: Field("BaseDllName.Buffer", 8, documented=False, written=MODULES),
        },
        "RTL_USER_PROCESS_PARAMETERS": {
            0x60: Field("ImagePathName.Length", 2, written=SHOWN),
            0x68: Field("ImagePathName.Buffer", 8, written=SHOWN),
            0x70: Field("CommandLine.Length", 2, written=SHOWN),
            0x78: Field("CommandLine.Buffer", 8, written=SHOWN),
        },
        "KUSER_SHARED_DATA": {
            0x08: Field("InterruptTime", 8, documented=False),
            0x14: Field("SystemTime", 8, documented=False),
            0x260: Field("NtBuildNumber", 4, documented=False),
            0x26C: Field("NtMajorVersion", 4, documented=False),
            0x270: Field("NtMinorVersion", 4, documented=False),
            0x2D4: Field("KdDebuggerEnabled", 1, documented=False),
            0x320: Field("TickCountQuad", 8, documented=False),
        },
    }
    fixed = {0x7FFE0000: ("SharedUserData", "KUSER_SHARED_DATA")}  # noqa: RUF012
    structure_functions = {"RtlGetCurrentPeb": "PEB", "NtCurrentTeb": "TEB"}  # noqa: RUF012

    def syscall_name(self, number: int, build: str = "") -> str | None:
        return syscalls.WINDOWS_NT.get(build, {}).get(number)


@register_abi
class LinuxAarch64(Profile):
    name = "aapcs64-linux"
    processor = "AARCH64:LE:64"
    systems = ("linux",)
    syscall_mnemonics = ("svc",)
    syscall_number = "x8"
    syscall_arguments = ("x0", "x1", "x2", "x3", "x4", "x5")
    syscall_names = syscalls.LINUX_AARCH64
    syscall_userops = ("CallSupervisor",)
    syscall_result = "x0"
    thread_register = "tpidr_el0"
    thread_block = "__builtin_thread_pointer()"
    tls_variant = 1
    tls_head = 16


@register_abi
class MacAarch64(LinuxAarch64):
    name = "aapcs64-macos"
    systems = ("macos",)
    syscall_number = "x16"
    syscall_names = syscalls.XNU_ARM64
    fixed = {0xFFFFFC000: ("((commpage_t *)_COMM_PAGE_START_ADDRESS)", "commpage_t")}  # noqa: RUF012
    structures = MacAmd64.structures
    thread_register = ""

    def syscall_note(self, number: int) -> str:
        return syscalls.xnu_class(number, 64)


def profile_for(language_id: str, os_name: str) -> Profile | None:
    """The profile for a program, or None when no registered one fits."""
    processor = ":".join(language_id.split(":")[:3])
    for candidate in registry.all("abis"):
        if candidate.matches(processor, os_name):
            return candidate
    return None

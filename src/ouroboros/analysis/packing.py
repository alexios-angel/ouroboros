"""Signs that a file's code is stored packed or encrypted (CLAUDE.md section 16).

Four cheap measurements are taken: how random each section's bytes are, odd
section properties, the names packers leave, and what the import table holds.
No one of them decides: a compressed picture is as random as packed code. Two
or more together give the file a label, and every sign that was seen is
printed with its numbers.

The label describes the file's shape. It never says a program is malicious:
installers and games are packed too.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from math import log2

from ouroboros.analysis.session import Analysis
from ouroboros.core.registry import register_analyzer
from ouroboros.db.program import ProgramDB, Segment

PACKING = "packing"
INDICATOR = "packing indicator"

# Bits a byte above which a section is called high, the figure of Disina et al.
HIGH = 7.0
# A short section cannot be judged: n bytes hold at most log2(n) bits each.
SMALLEST = 2048
_CHUNK = 1 << 16

# Section names well-known packers leave behind.
PACKER_SECTIONS = {
    "UPX0": "UPX", "UPX1": "UPX", "UPX2": "UPX", ".aspack": "ASPack", ".adata": "ASPack",
    ".petite": "Petite", ".MPRESS1": "MPRESS", ".MPRESS2": "MPRESS", ".nsp0": "NsPack",
    ".nsp1": "NsPack", ".vmp0": "VMProtect", ".vmp1": "VMProtect", ".themida": "Themida",
    ".enigma1": "Enigma", ".perplex": "Perplex", "pec1": "PECompact", ".packed": "a packer",
}  # fmt: skip
# Imports that only fetch other imports by name while the program runs.
LOADER_CALLS = frozenset(
    [
        "LoadLibraryA",
        "LoadLibraryW",
        "LoadLibraryExA",
        "LoadLibraryExW",
        "GetProcAddress",
        "LdrLoadDll",
        "LdrGetProcedureAddress",
        "dlopen",
        "dlsym",
        "VirtualAlloc",
        "VirtualProtect",
        "VirtualFree",
        "ExitProcess",
        "mmap",
        "mprotect",
    ]
)
# Imports that write into, or steer, another process.
OTHER_PROCESS_CALLS = frozenset(
    [
        "WriteProcessMemory",
        "VirtualAllocEx",
        "CreateRemoteThread",
        "CreateRemoteThreadEx",
        "NtUnmapViewOfSection",
        "ZwUnmapViewOfSection",
        "SetThreadContext",
        "QueueUserAPC",
        "NtWriteVirtualMemory",
        "process_vm_writev",
    ]
)

FORMATLESS = frozenset({"raw", "ihex", "srec"})

PLAIN = "plain"
PACKED = "packed or compressed"
PACKED_WITH_IMPORTS = "packed or encrypted, with imports that deserve a look"


def entropy(counts: Counter[int]) -> float:
    """Shannon entropy, in bits a byte, of bytes counted by value."""
    total = sum(counts.values())
    return -sum(n / total * log2(n / total) for n in counts.values()) if total else 0.0


def section_entropy(program: ProgramDB, segment: Segment) -> float:
    """The entropy of a section's bytes in the file, read a piece at a time."""
    counts: Counter[int] = Counter()
    for offset in range(0, segment.file_size, _CHUNK):
        size = min(_CHUNK, segment.file_size - offset)
        counts.update(program.buffer.read(segment.file_offset + offset, size))
    return entropy(counts)


def section_signs(program: ProgramDB, segment: Segment, rights: bool = True) -> list[str]:
    signs = []
    name = segment.name
    if segment.file_size >= SMALLEST and (bits := section_entropy(program, segment)) >= HIGH:
        signs.append(
            f"section {name} holds {bits:.2f} bits a byte, as packed or encrypted data does"
        )
    if rights and segment.writable and segment.executable:
        signs.append(f"section {name} is both writable and executable")
    if rights and segment.executable and segment.size and not segment.file_size:
        signs.append(f"section {name} is code with nothing in the file: it is filled at run time")
    if name in PACKER_SECTIONS:
        signs.append(f"section {name} has a name {PACKER_SECTIONS[name]} leaves")
    return signs


def import_signs(names: Iterable[str]) -> tuple[list[str], bool]:
    """What the imports say, and whether some reach into another process."""
    names = sorted(set(names))
    signs = []
    if names and set(names) <= LOADER_CALLS:
        signs.append(f"the only imports fetch others at run time: {', '.join(names)}")
    reaching = [name for name in names if name in OTHER_PROCESS_CALLS]
    if reaching:
        signs.append(f"imports that write to another process: {', '.join(reaching)}")
    return signs, bool(reaching)


def label_of(section: int, imports: int, reaching: bool) -> str:
    """The label for a file with this many section signs and import signs."""
    # One sign is not enough: entropy alone flags every compressed resource.
    if section + imports < 2 or not section:
        return PLAIN
    return PACKED_WITH_IMPORTS if reaching else PACKED


@register_analyzer
class Packing:
    """Reports each sign of packing, and the label they add up to."""

    name = "packing"
    priority = 5

    def seed(self, analysis: Analysis) -> None:
        analysis.schedule(self.name, 0)

    def run(self, analysis: Analysis, address: int) -> None:
        program = analysis.program
        # A file with no format says nothing of what may be written or run: its
        # loader marks everything as both.
        rights = program.meta("format") not in FORMATLESS
        count = 0
        for segment in program.segments():
            for sign in section_signs(program, segment, rights):
                program.add_finding(segment.start, INDICATOR, sign)
                count += 1
        entry = program.meta("entry")
        home = None if entry is None else program.segment_at(int(entry))
        if rights and home is not None and home.writable:
            program.add_finding(int(entry), INDICATOR, f"the entry is in writable {home.name}")
            count += 1
        signs, reaching = import_signs(name for _, name, _ in program.imports())
        for sign in signs:
            program.add_finding(int(program.meta("base", 0)), INDICATOR, sign)
        label = label_of(count, len(signs), reaching)
        program.set_meta("packing", label)
        if label != PLAIN:
            detail = (
                f"{label}: {count + len(signs)} signs; the code in the file may not be what runs"
            )
            program.add_finding(int(program.meta("base", 0)), PACKING, detail)

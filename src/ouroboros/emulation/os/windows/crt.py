"""The C runtime's start-up, and what Microsoft's runtime has besides the C library."""

from __future__ import annotations

from ouroboros.core import floating
from ouroboros.emulation.os.process import Process, library
from ouroboros.emulation.os.windows.declare import number, quiet, windows
from ouroboros.emulation.os.windows.model import CELLS, PARAMETERS, SEED, Windows
from ouroboros.emulation.vm import Value

# A library's own table of functions to run when it is unloaded: accepted.
# ponytail: the functions registered are never run, as the process's end is the run's end.
quiet({"_initialize_onexit_table": 1, "_register_onexit_function": 2, "_execute_onexit_table": 1})


@library("srand", 1)
def _srand(os: Process, args: list[Value]) -> Value:
    assert isinstance(os, Windows)
    if args[0] is None:
        return None
    os.put(SEED, args[0] & 0xFFFFFFFF)
    return 0


@library("rand", 0)
def _rand(os: Process, _args: list[Value]) -> Value:
    """Microsoft's runtime's generator: the seed times 214013 plus 2531011, bits 16 to 30."""
    assert isinstance(os, Windows)
    seed = (int.from_bytes(os.engine.read(SEED, 4), "little") * 214013 + 2531011) & 0xFFFFFFFF
    os.put(SEED, seed)
    return seed >> 16 & 0x7FFF


def cell(name: str, index: int) -> None:
    library(name, 0)(lambda os, _args: CELLS + index * os.word)


for _index, _name in enumerate(
    ("__p___argc", "__p___argv", "__p__environ", "__p__commode", "__p__fmode")
):
    cell(_name, _index)


quiet({
    "_crt_atexit": 1, "setvbuf": 4, "_configure_narrow_argv": 1, "_set_app_type": 1,
    "_initialize_narrow_environment": 0, "_set_new_mode": 1, "_configthreadlocale": 1,
    "__setusermatherr": 1, "_set_invalid_parameter_handler": 1, "signal": 2, "_cexit": 0,
    "fflush": 1, "__set_app_type": 1, "_controlfp": 2, "_onexit": 1,
    "__dllonexit": 3, "_lock": 1, "_unlock": 1,
})  # fmt: skip


@library("__acrt_iob_func", 1)
def _stream(_os: Process, args: list[Value]) -> Value:
    return None if args[0] is None else CELLS + 0x80 + 8 * args[0]


@library("_ftol", 0)
@library("_ftol2", 0)
def _ftol(os: Process, args: list[Value]) -> Value:
    """The top of the x87 stack as a whole number in EDX:EAX, cut toward zero, and popped.

    Wine: msvcrt/math.c `_ftol`. The argument is in ST0, not on the stack.
    """
    top = os.engine.reg_read("ST0")
    for index in range(7):
        os.engine.reg_write(f"ST{index}", os.engine.reg_read(f"ST{index + 1}"))
    whole = None if top is None else floating.operate("TRUNC", [top], [10], 8)
    os.engine.reg_write("EDX", None if whole is None else whole >> 32)
    return None if whole is None else whole & 0xFFFFFFFF


@library("_local_unwind2", 2)
def _local_unwind(os: Process, args: list[Value]) -> Value:
    """Leave the `try` blocks of a 32-bit frame down to a level (Wine: msvcrt/except_i386.c).

    ponytail: the level is set and the `__finally` blocks on the way are not run; run
    them (each with the frame's own base pointer) when 32-bit exception frames are modelled.
    """
    frame, level = args
    if frame is None or level is None:
        return None
    os.engine.write(frame + 12, (level & 0xFFFFFFFF).to_bytes(4, "little"))
    os.engine.emit(
        "note", f"_local_unwind2: left try blocks to level {level:#x}; finally blocks not run"
    )
    return 0


@library("_initterm", 2)
@library("_initterm_e", 2)
def _initterm(os: Process, args: list[Value]) -> Value:
    """Call each function of a table of start-up functions, as the C runtime does."""
    first, last = args
    if first is None or last is None or not first <= last < first + 0x4000:
        return None
    table = os.engine.read(first, last - first)
    entries = [
        int.from_bytes(table[i : i + os.word], "little") for i in range(0, len(table), os.word)
    ]
    os.call_each([entry for entry in entries if entry])
    return 0


@windows("__getmainargs", 5)
def _main_arguments(os: Windows, args: list[Value]) -> Value:
    """The older C runtime's way to the arguments (Wine: `dlls/msvcrt/data.c`): the count,
    the list and the environment's list are left where the three pointers say."""
    count, values, environment = args[:3]
    os.put(count, number(os, CELLS, 4))
    for at, value in ((values, PARAMETERS + 0x400), (environment, number(os, CELLS + 2 * os.word))):
        if at:
            os.words(at, value)
    return 0

"""A terminal viewer for a project: functions, disassembly and decompiled C side by side.

It draws with ANSI escape codes and reads single keys, using nothing outside
the standard library, and it asks the project file for one screenful at a
time, so a large program costs no more memory than a small one.

    j / k or arrows   next / previous function
    d / u             scroll the listing and the C down / up
    g                 go to a function by name
    q                 quit
"""

from __future__ import annotations

import os
import shutil
import sys
from collections.abc import Callable
from dataclasses import dataclass

from ouroboros.core.text import one_line
from ouroboros.db.program import ProgramDB

CLEAR = "\x1b[2J\x1b[H"
REVERSE, DIM, RESET = "\x1b[7m", "\x1b[2m", "\x1b[0m"
HIDE_CURSOR, SHOW_CURSOR = "\x1b[?25l", "\x1b[?25h"
SYMBOLS_WIDTH = 26


def enable_ansi() -> None:
    """Ask a Windows console to honour escape codes. Other terminals already do."""
    if os.name != "nt":
        return
    import ctypes

    kernel = ctypes.windll.kernel32
    handle = kernel.GetStdHandle(-11)
    mode = ctypes.c_uint32()
    if kernel.GetConsoleMode(handle, ctypes.byref(mode)):
        # ENABLE_VIRTUAL_TERMINAL_PROCESSING
        kernel.SetConsoleMode(handle, mode.value | 0x0004)


def read_key() -> str:
    """One key press, with the arrow keys given as `up` and `down`."""
    if os.name == "nt":
        import msvcrt

        key = msvcrt.getwch()
        if key in ("\x00", "\xe0"):
            return {"H": "up", "P": "down"}.get(msvcrt.getwch(), "")
        return key
    import termios
    import tty

    descriptor = sys.stdin.fileno()
    saved = termios.tcgetattr(descriptor)
    try:
        tty.setraw(descriptor)
        key = sys.stdin.read(1)
        if key == "\x1b":
            return {"[A": "up", "[B": "down"}.get(sys.stdin.read(2), "")
        return key
    finally:
        termios.tcsetattr(descriptor, termios.TCSADRAIN, saved)


@dataclass(slots=True)
class View:
    """Where the viewer is looking."""

    # The position of the chosen function among all functions, by address.
    chosen: int = 0
    # How far the listing and the C are scrolled.
    scroll: int = 0
    message: str = ""


def _cut(text: str, width: int) -> str:
    return one_line(text)[:width].ljust(width)


def render(program: ProgramDB, view: View, width: int, height: int) -> str:
    """One screen: the function list, the chosen function's listing and its C."""
    rows = max(3, height - 2)
    (count,) = program.execute("SELECT count(*) FROM functions").fetchone()
    view.chosen = max(0, min(view.chosen, count - 1))
    first = max(0, view.chosen - rows // 2)
    names = program.execute(
        "SELECT entry, name FROM functions ORDER BY entry LIMIT ? OFFSET ?", (rows, first)
    ).fetchall()
    chosen = program.execute(
        "SELECT entry, name FROM functions ORDER BY entry LIMIT 1 OFFSET ?", (view.chosen,)
    ).fetchone()
    listing: list[tuple[int, str]] = []
    code: list[str] = []
    if chosen is not None:
        listing = program.execute(
            "SELECT i.address, i.text FROM instructions i JOIN blocks b"
            " ON i.address >= b.start AND i.address < b.stop"
            " WHERE b.function = ? ORDER BY i.address LIMIT ? OFFSET ?",
            (chosen[0], rows, view.scroll),
        ).fetchall()
        text = program.output(chosen[0], "c") or "/* not decompiled yet: ouro decompile */"
        code = text.splitlines()[view.scroll : view.scroll + rows]
    middle = max(20, (width - SYMBOLS_WIDTH - 2) * 2 // 5)
    right = max(10, width - SYMBOLS_WIDTH - middle - 2)
    title = f" ouro  {chosen[1] if chosen else ''}  ({view.chosen + 1}/{count})"
    lines = [REVERSE + _cut(title, width) + RESET]
    for row in range(rows):
        cell = ""
        if row < len(names):
            cell = _cut(names[row][1], SYMBOLS_WIDTH)
            if first + row == view.chosen:
                cell = REVERSE + cell + RESET
        else:
            cell = " " * SYMBOLS_WIDTH
        disassembly = ""
        if row < len(listing):
            disassembly = f"{listing[row][0]:08x}  {listing[row][1]}"
        source = code[row] if row < len(code) else ""
        lines.append(f"{cell} {_cut(disassembly, middle)} {_cut(source, right)}")
    status = view.message or "j/k function  d/u scroll  g go to  q quit"
    lines.append(DIM + _cut(status, width) + RESET)
    return "\n".join(lines)


def handle(program: ProgramDB, view: View, key: str, ask: Callable[[str], str]) -> bool:
    """Act on a key. False when the viewer should close."""
    view.message = ""
    if key in ("q", "\x03"):
        return False
    if key in ("j", "down"):
        view.chosen, view.scroll = view.chosen + 1, 0
    elif key in ("k", "up"):
        view.chosen, view.scroll = max(0, view.chosen - 1), 0
    elif key == "d":
        view.scroll += 10
    elif key == "u":
        view.scroll = max(0, view.scroll - 10)
    elif key == "g":
        name = ask("function: ").strip()
        row = program.execute(
            "SELECT count(*) FROM functions WHERE entry < (SELECT entry FROM functions"
            " WHERE name = ?)",
            (name,),
        ).fetchone()
        if program.function_named(name) is None:
            view.message = f"no function named {name}"
        else:
            view.chosen, view.scroll = row[0], 0
    return True


def run(program: ProgramDB) -> int:
    """Show the viewer until the user quits."""
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print("ouro tui needs a terminal", file=sys.stderr)
        return 1
    enable_ansi()
    view = View()
    sys.stdout.write(HIDE_CURSOR)
    try:
        while True:
            size = shutil.get_terminal_size()
            sys.stdout.write(CLEAR + render(program, view, size.columns, size.lines))
            sys.stdout.flush()

            def ask(prompt: str) -> str:
                sys.stdout.write(f"\r\x1b[K{SHOW_CURSOR}{prompt}")
                sys.stdout.flush()
                answer = input()
                sys.stdout.write(HIDE_CURSOR)
                return answer

            if not handle(program, view, read_key(), ask):
                return 0
    finally:
        sys.stdout.write(SHOW_CURSOR + RESET + "\n")

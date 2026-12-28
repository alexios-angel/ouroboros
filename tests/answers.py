"""Answers that compiled code is held to: a question, and what came of it.

A file of `tests/recorded/` has a line for each question: the start of a digest of what
was asked and that of what was answered. The first answers are those of the Python whose
place the compiled code took; each test says which commit has it last.

Where the answers are meant to change, the tests that use a file are run with
`OURO_RECORD=1` and in one process. The file is then written anew, of the questions that
were asked, and the goldens show what the change does to a decompiled program.
"""

from __future__ import annotations

import atexit
import os
from functools import cache
from hashlib import sha256
from pathlib import Path

FOLDER = Path(__file__).parent / "recorded"


def digest(shown: object) -> str:
    return sha256(repr(shown).encode()).hexdigest()[:12]


class Recorded:
    """The answers of one file, by question.

    `recorded` gives the one there is for a file. A test module that another one imports
    is loaded twice by pytest, and of two that wrote the file the last would win.
    """

    def __init__(self, name: str) -> None:
        self.path = FOLDER / f"{name}.txt"
        self.writes = bool(os.environ.get("OURO_RECORD"))
        self.answers: dict[str, str] = {}
        if self.writes:
            atexit.register(self.write)
        else:
            lines = self.path.read_text().splitlines()
            self.answers.update(line.split() for line in lines)

    def write(self) -> None:
        lines = (f"{question} {answer}\n" for question, answer in sorted(self.answers.items()))
        self.path.write_text("".join(lines))

    def hold(self, question: object, answer: object) -> None:
        """Hold an answer to the one recorded, or record it where the file is written."""
        asked, said = digest(question), digest(answer)
        if self.writes:
            assert self.answers.setdefault(asked, said) == said, "one question, two answers"
            return
        assert asked in self.answers, f"no such question in {self.path.name}: {question}"
        assert self.answers[asked] == said, f"not what {self.path.name} has of: {question}"


@cache
def recorded(name: str) -> Recorded:
    return Recorded(name)

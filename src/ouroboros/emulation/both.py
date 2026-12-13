"""Run a program again with the other answer to each question it asked about its surroundings.

A program that checks whether it is watched does one thing when it thinks it
is and another when it thinks it is not. A machine that can be put back to the
moment of the question answers both ways, and the difference between the two
records is what the check decides.
"""

from __future__ import annotations

from dataclasses import dataclass

from ouroboros.emulation.engine import Engine, Event
from ouroboros.emulation.os.process import Process

# Events that say how a run ended or what was asked, which differ for no reason of the program's.
PLUMBING = {"environment check"}


@dataclass(slots=True, frozen=True)
class Difference:
    """What a program did only on one answer to one question."""

    question: str
    usual: str
    other: str
    only_usual: list[str]
    only_other: list[str]


def told(events: list[Event]) -> list[str]:
    return [f"{event.kind}: {event.detail}" for event in events if event.kind not in PLUMBING]


def both(engine: Engine, process: Process, steps: int) -> list[Difference]:
    """For each question the finished run asked, run on from it with the other answer.

    ponytail: one answer is changed at a time; questions first asked only on the
    other side are not followed further.
    """
    usual = list(engine.events)
    found = []
    for choice in list(process.choices):
        engine.restore(choice.saved)
        kept = len(engine.events)
        if callable(choice.other):
            choice.other()
            # Mark the asking as answered, so the changed field is not taken for a new question.
            process.forced = {(choice.question, choice.count): None}
        else:
            process.forced = {(choice.question, choice.count): choice.other}
        engine.start(choice.pc, steps=steps)
        after_usual, after_other = told(usual[kept:]), told(engine.events[kept:])
        found.append(
            Difference(
                choice.question,
                process.show(choice.usual),
                "the other answer" if callable(choice.other) else process.show(choice.other),
                [line for line in after_usual if line not in after_other],
                [line for line in after_other if line not in after_usual],
            )
        )
    process.forced = {}
    engine.events[:] = usual
    return found

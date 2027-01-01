"""Work that is stopped goes on where it stopped, and nothing is done twice."""

from __future__ import annotations

import gc
import json
import shutil
import subprocess
import sys
import weakref
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

import pytest
from tests.support import CORPUS, analysed

from ouroboros.__main__ import main
from ouroboros.analysis.session import Analysis
from ouroboros.api.command import INTERRUPTED
from ouroboros.db.program import ProgramDB
from ouroboros.passes import pipeline
from ouroboros.passes.pipeline import Made, PassPipeline, _refers_to, readers_of

# A child that decompiles and is killed outright in the middle of the fourth
# function, after that function's text is written but before it is committed.
KILLED_CHILD = """
import os, signal, sys
from ouroboros.__main__ import main
from ouroboros.db.program import ProgramDB

stored = ProgramDB.store_output
calls = 0

def store_then_die(self, function, emitter, text):
    global calls
    stored(self, function, emitter, text)
    calls += 1
    if calls == 4:
        os.kill(os.getpid(), signal.SIGKILL)

ProgramDB.store_output = store_then_die
main(["decompile", sys.argv[1], "-o", os.devnull])
"""


def binary_in(tmp_path: Path, name: str = "data.O2") -> Path:
    target = tmp_path / name
    shutil.copy(CORPUS / "elf-x86_64" / name, target)
    return target


def outputs(project: Path) -> dict[int, str | None]:
    with ProgramDB(project) as program:
        return {f.entry: program.output(f.entry, "c") for f in program.functions()}


def counts(project: Path) -> tuple[int, int]:
    """How many functions are done and how many are queued."""
    with ProgramDB(project) as program:
        (done,) = program.execute("SELECT count(*) FROM decompile_state").fetchone()
        (left,) = program.execute("SELECT count(*) FROM decompile_queue").fetchone()
        return done, left


def test_killed_run_resumes_to_the_same_output(tmp_path: Path) -> None:
    (tmp_path / "whole").mkdir()
    whole = binary_in(tmp_path / "whole")
    assert main(["decompile", str(whole), "-o", str(tmp_path / "whole.c")]) == 0
    (tmp_path / "killed").mkdir()
    killed = binary_in(tmp_path / "killed")
    child = subprocess.run([sys.executable, "-c", KILLED_CHILD, str(killed)], capture_output=True)
    assert child.returncode == -9, child.stderr.decode()[-400:]
    project = Path(f"{killed}.ouro")
    done, left = counts(project)
    assert done == 3 and left > 0, "three functions were committed, the fourth was in flight"
    stored = [text for text in outputs(project).values() if text is not None]
    assert len(stored) == 3, "the function in flight left nothing behind"
    assert main(["resume", str(killed)]) == 0
    assert counts(project)[1] == 0
    assert outputs(project) == outputs(Path(f"{whole}.ouro"))


def test_second_run_does_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    target = binary_in(tmp_path)
    assert main(["decompile", str(target), "-o", str(tmp_path / "a.c")]) == 0
    capsys.readouterr()
    assert main(["decompile", str(target), "-o", str(tmp_path / "b.c")]) == 0
    said = capsys.readouterr().err
    assert "decompile: 0 functions queued" in said and "decompile: 0 functions done" in said
    assert (tmp_path / "a.c").read_text() == (tmp_path / "b.c").read_text()


def test_a_changed_signature_requeues_only_the_callers(tmp_path: Path) -> None:
    target = binary_in(tmp_path, "basic.O0")
    assert main(["decompile", str(target), "-o", str(tmp_path / "a.c")]) == 0
    with ProgramDB(Path(f"{target}.ouro")) as program:
        analysis = Analysis(program)
        gcd, caller = program.function_named("gcd"), program.function_named("main")
        assert gcd is not None and caller is not None and gcd.signature
        changed = json.loads(gcd.signature) | {"params": 5}
        program.set_function(gcd.entry, signature=json.dumps(changed))
        assert PassPipeline().enqueue(analysis) == 1
        queued = [row[0] for row in program.execute("SELECT function FROM decompile_queue")]
        assert queued == [caller.entry]
        analysis.close()


def test_a_function_that_waits_for_its_first_turn_is_not_done_over(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    done: list[str] = []

    def compute(self: PassPipeline, analysis: Analysis, entry: int) -> Made:
        """Each function has another signature each time, and `main` has `gcd` done over."""
        function, gcd = analysis.program.function_at(entry), analysis.program.function_named("gcd")
        assert function is not None and gcd is not None
        done.append(function.name)
        signature = {"params": done.count(function.name), "returns": True}
        return Made("", signature, pairs=[gcd.entry] if function.name == "main" else [])

    monkeypatch.setattr(PassPipeline, "compute", compute)
    with analysed(tmp_path, CORPUS / "elf-x86_64" / "basic.O0") as analysis:
        list(PassPipeline().run(analysis))
    # Every function `main` calls has changed before `main` is done once.
    assert done.index("main") > done.index("classify") and done.count("gcd") == 2
    assert done.count("main") == 2


def test_a_renamed_symbol_requeues_who_refers_to_it(tmp_path: Path) -> None:
    target = binary_in(tmp_path, "basic.O0")
    assert main(["decompile", str(target), "-o", str(tmp_path / "a.c")]) == 0
    with ProgramDB(Path(f"{target}.ouro")) as program:
        analysis = Analysis(program)
        fib, caller = program.function_named("fib"), program.function_named("main")
        assert fib is not None and caller is not None
        program.rename_function(fib.entry, "fibonacci")
        PassPipeline().enqueue(analysis)
        queued = {row[0] for row in program.execute("SELECT function FROM decompile_queue")}
        # fib calls itself, so it refers to its own name too.
        assert queued == {caller.entry, fib.entry}
        analysis.close()


def test_interrupt_stops_cleanly_and_resume_finishes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    target = binary_in(tmp_path)
    real = PassPipeline.decompile
    calls = 0

    def interrupted(self: PassPipeline, analysis: Analysis, entry: int) -> str:
        nonlocal calls
        calls += 1
        if calls == 3:
            real(self, analysis, entry)
            raise KeyboardInterrupt
        return real(self, analysis, entry)

    monkeypatch.setattr(PassPipeline, "decompile", interrupted)
    assert main(["decompile", str(target), "-o", str(tmp_path / "a.c")]) == INTERRUPTED
    assert "ouro resume" in capsys.readouterr().err
    project = Path(f"{target}.ouro")
    assert counts(project)[0] == 2, "the function in flight was rolled back"
    assert sum(text is not None for text in outputs(project).values()) == 2
    monkeypatch.setattr(PassPipeline, "decompile", real)
    assert main(["resume", str(target)]) == 0
    assert counts(project)[1] == 0


def test_a_failing_function_is_recorded_and_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    target = binary_in(tmp_path, "basic.O0")
    real = PassPipeline.decompile

    def failing(self: PassPipeline, analysis: Analysis, entry: int) -> str:
        function = analysis.program.function_at(entry)
        if function is not None and function.name == "collatz":
            raise ValueError("made to fail")
        return real(self, analysis, entry)

    monkeypatch.setattr(PassPipeline, "decompile", failing)
    out = tmp_path / "a.c"
    assert main(["decompile", str(target), "-o", str(out)]) == 0
    assert "/* collatz: not decompiled: ValueError: made to fail */" in out.read_text()
    capsys.readouterr()
    assert main(["status", str(target)]) == 0
    said = capsys.readouterr().out
    assert "1 failed" in said and "collatz: ValueError: made to fail" in said
    # It is not tried again until something it is made from changes.
    assert main(["decompile", str(target), "-o", str(out)]) == 0
    assert "decompile: 0 functions queued" in capsys.readouterr().err


class Ring:
    """Something the collector tracks, and that only a collection frees."""

    def __init__(self) -> None:
        self.me = self


def is_frozen(thing: object) -> bool:
    """Whether collections leave `thing` out."""
    return not any(other is thing for other in gc.get_objects())


def test_what_outlives_a_function_is_left_out_of_later_collections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run freezes what each function left alive, and nothing a failure held."""
    real = PassPipeline.compute
    held: list[weakref.ref[Ring]] = []

    def failing(self: PassPipeline, analysis: Analysis, entry: int) -> Made:
        function = analysis.program.function_at(entry)
        if function is not None and function.name == "collatz":
            # The failure's traceback holds this frame, as it holds a function half done.
            ring = Ring()
            held.append(weakref.ref(ring))
            raise ValueError("made to fail")
        return real(self, analysis, entry)

    monkeypatch.setattr(PassPipeline, "compute", failing)
    # One thing made as each result is taken, and which of them are frozen at each result.
    made: list[Ring] = []
    frozen: list[list[bool]] = []
    freed: list[bool] = []
    failed_at = -1
    with analysed(tmp_path, CORPUS / "elf-x86_64" / "basic.O0") as analysis:
        for _entry, result in PassPipeline().run(analysis):
            if isinstance(result, Exception):
                failed_at = len(made)
            frozen.append([is_frozen(ring) for ring in made])
            freed.append(bool(held) and held[0]() is None)
            made.append(Ring())
    # The run ends with nothing frozen, whatever it froze on its way.
    assert gc.get_freeze_count() == 0
    assert 0 < failed_at < len(made) - 2, (failed_at, len(made))
    # What was alive when the first function was done is frozen before the second is.
    assert frozen[1] == [True]
    # Nothing is frozen while the failure may still be held, which a loop does until it
    # takes the result after it.
    assert frozen[failed_at + 1][failed_at] is False
    # What the failure held is collected before anything is frozen again.
    assert freed[failed_at : failed_at + 3] == [False, False, True]
    assert frozen[failed_at + 2][failed_at] is True


def test_a_worker_freezes_after_a_function_and_frees_a_failure_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    held: list[weakref.ref[Ring]] = []

    def compute(self: PassPipeline, analysis: Analysis, entry: int) -> Made:
        if entry:
            ring = Ring()
            held.append(weakref.ref(ring))
            raise ValueError("made to fail")
        return Made("text")

    monkeypatch.setattr(PassPipeline, "compute", compute)
    monkeypatch.setattr(pipeline, "_WORKER", object())
    mark = Ring()
    try:
        assert not is_frozen(mark)
        assert pipeline._work_one(PassPipeline(), 0) == Made("text")
        assert is_frozen(mark)
        assert pipeline._work_one(PassPipeline(), 1) == "ValueError: made to fail"
        assert held[0]() is None
    finally:
        gc.unfreeze()


@contextmanager
def collections() -> Generator[list[int]]:
    """Which generation each collection that begins meanwhile is of."""
    seen: list[int] = []

    def note(phase: str, told: dict[str, int]) -> None:
        if phase == "start":
            seen.append(told["generation"])

    gc.callbacks.append(note)
    try:
        yield seen
    finally:
        gc.callbacks.remove(note)


def test_the_collector_is_kept_from_a_function_and_frees_it_at_its_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    usual = gc.get_threshold()
    # More new objects than bring the collector, and fewer than it is held off for.
    many = 4 * usual[0]
    assert 0 < many < pipeline.HELD_OFF
    with collections() as seen:
        with pipeline.collected_at_its_end():
            rings = [Ring() for _ in range(many)]
            first = weakref.ref(rings[0])
            del rings
            assert seen == []
            assert first() is not None
        # One collection, of the new objects alone, and it freed what the function made.
        assert seen == [0]
    assert first() is None
    assert gc.get_threshold() == usual
    # Not held off, the collector does come for as many objects as that.
    monkeypatch.setattr(pipeline, "HELD_OFF", 0)
    with collections() as seen, pipeline.collected_at_its_end():
        rings = [Ring() for _ in range(many)]
        assert seen and len(rings) == many


def test_a_function_the_collector_came_to_is_collected_whole(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    usual = gc.get_threshold()
    monkeypatch.setattr(pipeline, "HELD_OFF", 2 * usual[0])
    with collections() as seen:
        with pipeline.collected_at_its_end():
            assert gc.get_threshold() == (2 * usual[0], *usual[1:])
            rings = [Ring() for _ in range(8 * usual[0])]
            # It came, and from then on it comes as often as it usually does.
            assert seen
            assert gc.get_threshold() == usual
            # Alive when the collector came, so no longer among the new objects.
            old = weakref.ref(rings[0])
            del rings
        assert seen[-1] == 2
    assert old() is None
    assert gc.get_threshold() == usual


def test_the_collector_is_as_it_was_after_a_function_that_failed() -> None:
    usual, told = gc.get_threshold(), list(gc.callbacks)
    with pytest.raises(ValueError, match="made to fail"), pipeline.collected_at_its_end():
        assert gc.get_threshold() != usual
        assert gc.callbacks != told
        raise ValueError("made to fail")
    assert gc.get_threshold() == usual
    assert gc.callbacks == told


def test_a_collector_that_never_comes_by_itself_is_left_so() -> None:
    usual = gc.get_threshold()
    gc.set_threshold(0, *usual[1:])
    try:
        with pipeline.collected_at_its_end():
            assert gc.get_threshold()[0] == 0
        assert gc.get_threshold()[0] == 0
    finally:
        gc.set_threshold(*usual)


def test_a_function_decompiled_leaves_the_collector_nothing(tmp_path: Path) -> None:
    with analysed(tmp_path, CORPUS / "elf-x86_64" / "basic.O0") as analysis:
        entry = next(f.entry for f in analysis.program.functions() if f.name == "collatz")
        decompiler = PassPipeline()
        # Once before, for what is made the first time any function is decompiled.
        decompiler.compute(analysis, entry)
        gc.collect()
        assert "collatz" in decompiler.compute(analysis, entry).text
        assert gc.collect() == 0


def test_a_function_is_done_again_where_another_reaches_into_its_data(tmp_path: Path) -> None:
    """Where nothing names the data, an object ends where the next one reached begins."""
    pipeline = PassPipeline()
    with analysed(tmp_path, CORPUS / "elf-x86_64" / "basic.stripped") as analysis:
        program = analysis.program
        list(pipeline.run(analysis))
        assert pipeline.enqueue(analysis) == 0
        # A number of 8 bytes that one function of the start-up code reads.
        handle = next(part for part in program.segments() if part.name == ".data").start + 8
        (read,) = program.xrefs_to(handle)
        holder = program.function_containing(read.source)
        assert holder is not None
        reader = holder.entry
        other = next(f.entry for f in program.functions() if not f.thunk and f.entry != reader)
        program.add_xref(other, handle + 4, "data")
        pipeline.enqueue(analysis)
        queued = [row[0] for row in program.execute("SELECT function FROM decompile_queue")]
        assert sorted(queued) == sorted([reader, other])


@pytest.mark.parametrize(
    ("name", "found"),
    [("elf-x86_64/data.O2", {"max_of"}), ("elf-aarch64/data.O1", {"apply", "reverse"})],
)
def test_a_function_whose_work_is_found_in_another_is_one_it_reads(
    name: str, found: set[str], tmp_path: Path
) -> None:
    pipeline = PassPipeline(emitter="c-high")
    with analysed(tmp_path, CORPUS / name) as analysis:
        program = analysis.program
        list(pipeline.run(analysis))
        assert pipeline.enqueue(analysis) == 0
        functions = {function.name: function for function in program.functions()}
        main = functions["main"].entry
        held = program.inlined(caller=main)
        assert {functions[one].entry for one in found} == set(held)
        for callee in (functions[one] for one in found):
            assert f"{callee.name}(" in (program.output(main, "c-high") or "")
            assert main in program.inlined(callee=callee.entry)
            assert callee.entry in _refers_to(analysis, main)
            before = callee, program.inlined(caller=callee.entry)
            assert readers_of(analysis, callee.entry, before, None) == []
            changed = json.loads(callee.signature or "{}") | {"params": 5}
            program.set_function(callee.entry, signature=json.dumps(changed))
            assert main in readers_of(analysis, callee.entry, before, None)
        pipeline.enqueue(analysis)
        queued = [row[0] for row in program.execute("SELECT function FROM decompile_queue")]
        assert main in queued

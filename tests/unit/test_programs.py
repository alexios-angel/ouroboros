"""The programs of the user's own that are started."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from ouroboros.core.programs import on_path


def test_no_program_is_taken_from_the_current_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows would look there first. The `PATH` names a folder, as an empty one ends the search
    before it begins."""
    for name in ("clang", "clang.exe"):
        (tmp_path / name).write_text("")
        (tmp_path / name).chmod(0o755)
    (tmp_path / "bin").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    before = dict(os.environ)
    assert on_path("clang") is None
    assert dict(os.environ) == before

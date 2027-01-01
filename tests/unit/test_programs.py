"""The programs of the user's own that are started."""

from __future__ import annotations

from pathlib import Path

import pytest

from ouroboros.core.programs import on_path


def test_no_program_is_taken_from_the_current_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows would look there first."""
    for name in ("clang", "clang.exe", "clang.bat"):
        (tmp_path / name).write_text("")
        (tmp_path / name).chmod(0o755)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", "")
    assert on_path("clang") is None

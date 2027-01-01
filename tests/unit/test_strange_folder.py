"""What lies in the folder where the user stands may have come with the file that is read."""

from __future__ import annotations

from importlib import import_module
from pathlib import Path

import pytest

import ouroboros.__main__  # noqa: F401


def test_no_module_is_made_from_a_file_in_the_current_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "strange.irdl").write_text("builtin.module { irdl.dialect @strange { } }")
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ModuleNotFoundError):
        import_module("strange")
    assert [one.name for one in tmp_path.iterdir()] == ["strange.irdl"]

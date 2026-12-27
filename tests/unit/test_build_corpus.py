"""The corpus programs name no folder of the machine they were built on."""

import re
from pathlib import Path

from tools.corpus.build_corpus import signed_again, without_paths

CORPUS = Path(__file__).parents[1] / "corpus"
BUILT_IN = "/src///////.cache"


def test_folders_are_written_over_in_place():
    data = b"\0/home/someone/work/a.c\0/home/someone/b.c\0"
    kept = without_paths(data, ["/home/someone/work", "/home/someone"])
    assert kept == b"\0/src" + b"/" * 15 + b"a.c\0/src" + b"/" * 10 + b"b.c\0"


def test_a_changed_mach_o_program_is_signed_again():
    data = (CORPUS / "macho-arm64" / "basic.O1").read_bytes()
    assert signed_again(data) == data
    changed = without_paths(data, [BUILT_IN])
    written_over = data.replace(BUILT_IN.encode(), b"/src".ljust(len(BUILT_IN), b"/"))
    assert len(changed) == len(data)
    assert changed != written_over != data
    assert signed_again(changed) == changed


def test_no_program_names_a_home_folder():
    home = re.compile(rb"/(?:home|Users)/(?!linuxbrew/)\w+/")
    # A project file, which `ouro` leaves beside a program it is run on, is none.
    beside = [path for path in CORPUS.glob("*-*/*") if path.is_file()]
    programs = [path for path in beside if path.suffix != ".ouro"]
    assert len(programs) > 50
    assert [path.name for path in programs if home.search(path.read_bytes())] == []

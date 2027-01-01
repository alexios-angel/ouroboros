"""Where the command `ouro` starts."""

import sys
from pathlib import Path


def main() -> int:
    """`ouro source` loads only what it needs. All other commands are in `__main__`, and so is
    what `ouro` does under another name."""
    if Path(sys.argv[0]).stem == "ouro" and sys.argv[1:2] == ["source"]:
        from ouroboros.api import source

        return source.main(sys.argv[2:])
    from ouroboros.__main__ import main as every_command

    return every_command()

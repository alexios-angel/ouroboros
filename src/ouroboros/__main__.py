"""The `ouro` command line."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from ouroboros import __version__
from ouroboros.core.registry import KINDS, registry


def _plugins_list(args: argparse.Namespace) -> int:
    for kind in KINDS:
        for name in registry.names(kind):
            print(f"{kind}\t{name}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ouro", description=__doc__)
    parser.add_argument("--version", action="version", version=f"ouro {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)
    plugins = commands.add_parser("plugins", help="inspect installed plugins")
    plugin_commands = plugins.add_subparsers(dest="plugins_command", required=True)
    listing = plugin_commands.add_parser("list", help="print every plugin as kind and name")
    listing.set_defaults(run=_plugins_list)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    result: int = args.run(args)
    return result


if __name__ == "__main__":
    sys.exit(main())

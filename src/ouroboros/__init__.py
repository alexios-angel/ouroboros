"""Ouroboros: a reverse engineering and decompilation suite."""

import sys

from xdsl.dialects import IRDLDialectFinder

__version__ = "0.1.0.dev0"

# `xdsl` makes a module that is missing from a file in the current folder, and writes another
# one beside it. What lies there may have come with the program.
sys.meta_path[:] = [one for one in sys.meta_path if not isinstance(one, IRDLDialectFinder)]

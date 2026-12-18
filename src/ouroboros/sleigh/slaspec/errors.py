"""The error every part of the SLEIGH compiler raises."""

from __future__ import annotations


class SleighError(Exception):
    pass


class PreprocessorError(SleighError):
    """An error in a directive, found before the source is parsed."""

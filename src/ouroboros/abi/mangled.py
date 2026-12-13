"""Names a C++ or Rust compiler wrote, read back.

A compiler packs a function's namespace, class and parameter types into its
symbol (`_ZNK6Square4areaEv`). The `demangle` package reads the schemes; this
module asks it, and says what `ouro` does with the answer: a name C can print,
and which runtime functions never return.
"""

from __future__ import annotations

from functools import lru_cache

import demangle

# The schemes read, and the language each one is evidence of.
LANGUAGES = {"itanium": "C++", "msvc": "C++", "rust": "Rust"}
# Runtime functions known by their readable name that never come back.
NEVER_RETURN = frozenset({
    "std::terminate", "std::unexpected", "std::rethrow_exception",
    "core::panicking::panic", "core::panicking::panic_fmt", "core::panicking::panic_nounwind",
    "core::panicking::panic_nounwind_fmt", "core::panicking::panic_bounds_check",
    "core::panicking::panic_explicit", "core::panicking::panic_cannot_unwind",
    "core::panicking::panic_in_cleanup", "core::panicking::panic_misaligned_pointer_dereference",
    "core::panicking::assert_failed", "core::panicking::assert_failed_inner",
    "core::option::unwrap_failed", "core::option::expect_failed", "core::result::unwrap_failed",
    "core::slice::index::slice_index_fail", "core::slice::index::slice_start_index_len_fail",
    "core::slice::index::slice_end_index_len_fail", "core::slice::index::slice_index_order_fail",
    "core::str::slice_error_fail", "core::cell::panic_already_borrowed",
    "core::cell::panic_already_mutably_borrowed", "alloc::alloc::handle_alloc_error",
    "alloc::raw_vec::capacity_overflow", "alloc::raw_vec::handle_error",
    "std::process::exit", "std::process::abort", "std::panicking::begin_panic",
    "std::panicking::begin_panic_handler", "std::panicking::rust_panic_with_hook",
    "std::rt::begin_panic", "std::sys::pal::unix::abort_internal",
})  # fmt: skip
# libstdc++ and libc++ keep one helper per exception they throw.
NEVER_RETURN_PREFIXES = ("std::__throw_", "std::__1::__throw_")
SPELLED = {"~": "destroy_", "operator new": "operator_new", "operator delete": "operator_delete"}


@lru_cache(maxsize=4096)
def read(name: str) -> demangle.Signature | None:
    """What a mangled name says, or None for a name no scheme reads."""
    if demangle.detect(name) not in LANGUAGES:
        return None
    try:
        return demangle.signature(name)
    except demangle.DemanglingError:
        return None


def plain(found: demangle.Signature) -> str:
    """A readable name without parameters or generic arguments: `core::panicking::panic`."""
    kept, depth = [], 0
    for letter in found.qualified_name or found.demangled:
        depth += letter == "<"
        if depth == 0:
            kept.append(letter)
        depth -= letter == ">"
    return "".join(kept).removesuffix("::")


def never_returns(name: str) -> bool:
    """Whether the function with this mangled name is known never to return."""
    found = read(name)
    if found is None:
        return False
    known = plain(found)
    return known in NEVER_RETURN or known.startswith(NEVER_RETURN_PREFIXES)


def identifier(found: demangle.Signature) -> str:
    """A C identifier that keeps as much of a readable name as C allows."""
    text = found.qualified_name or found.demangled
    for written, spelled in SPELLED.items():
        text = text.replace(written, spelled)
    letters = "".join(c if c.isascii() and c.isalnum() else " " for c in text)
    made = "_".join(letters.split())
    return made if made and not made[0].isdigit() else f"_{made}"

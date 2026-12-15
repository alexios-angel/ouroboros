#!/usr/bin/env -S uv run
"""Build the optional compiled parts of `ouro`.

There are two. `native/solver.rs` is the clause search and bit-blaster of
`ouroboros.solver` written again in Rust, built by `rustc` alone. The cargo
workspace in `native/` is the extension module `_ouro`, which holds the twin
of the instruction decoder; cargo fetches the crates it names from crates.io
the first time.

Both go to `build/native/` with the digests of the sources they were built
from, and the package uses each only while those digests still hold. Nothing
needs this to have been run: without it the Python answers.

`--check` builds nothing: it runs the workspace's formatter, its lints and its
own tests, which is what to run after changing the Rust.
"""

from __future__ import annotations

import argparse
import importlib.machinery
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from ouroboros.core import native
from ouroboros.solver import native as solver

# No build may take more memory than this: the machine has crashed under builds.
MEMORY = 3_000_000_000
WORKSPACE = native.ROOT / "native"
SOLVER = {"win32": "ouro_solver.dll", "darwin": "libouro_solver.dylib"}.get(
    sys.platform, "libouro_solver.so"
)
# What cargo calls the extension module, and what Python must find it as.
CARGO_MODULE = {"win32": "_ouro.dll", "darwin": "lib_ouro.dylib"}.get(sys.platform, "lib_ouro.so")
MODULE = "_ouro" + importlib.machinery.EXTENSION_SUFFIXES[0]


def capped() -> None:
    import resource

    resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))


def run(command: list[str], cwd: Path | None = None, env: dict[str, str] | None = None) -> int:
    limit = capped if os.name == "posix" else None
    return subprocess.run(command, cwd=cwd, env=env, preexec_fn=limit, check=False).returncode


def build_solver() -> int:
    if shutil.which("rustc") is None:
        print("rustc is not installed; the solver is not built, and the Python goes on answering")
        return 1
    manifest = native.BUILT / "manifest.json"
    # No manifest, no library: a build that fails half way leaves nothing to load.
    manifest.unlink(missing_ok=True)
    built = native.BUILT / SOLVER
    command = ["rustc", "--edition", "2021", "-O", "--crate-type", "cdylib"]
    if status := run([*command, str(solver.SOURCES["solver.rs"]), "-o", str(built)]):
        return status
    digests = {name: native.digest(path) for name, path in solver.SOURCES.items()}
    manifest.write_text(json.dumps({"library": SOLVER, "sources": digests}, indent=2) + "\n")
    solver.library.cache_clear()
    if solver.library() is None:
        print(f"built {built}, but it does not load")
        return 1
    print(f"built {built} ({built.stat().st_size} bytes)")
    return 0


def rust_sources() -> list[Path]:
    """Every file of the workspace that a build reads."""
    found = [WORKSPACE / "Cargo.toml", WORKSPACE / "Cargo.lock", WORKSPACE / ".cargo/config.toml"]
    crates = WORKSPACE / "crates"
    found += (p for p in crates.rglob("*") if p.suffix in (".rs", ".toml") and p.is_file())
    return sorted(found)


def build_module(jobs: int) -> int:
    if shutil.which("cargo") is None:
        print("cargo is not installed; `_ouro` is not built, and the Python goes on answering")
        return 1
    native.MANIFEST.unlink(missing_ok=True)
    # The module is built for the Python that runs this script, whichever cargo would find.
    settings = os.environ | {"PYO3_BUILD_EXTENSION_MODULE": "1", "PYO3_PYTHON": sys.executable}
    command = ["cargo", "build", "--release", "--locked", "-p", "ouro-python", "-j", str(jobs)]
    if status := run(command, cwd=WORKSPACE, env=settings):
        return status
    target = Path(os.environ.get("CARGO_TARGET_DIR", WORKSPACE / "target"))
    built = native.BUILT / MODULE
    # Put in place in one step, so a process that has the old module open keeps it whole.
    scratch = built.with_suffix(".new")
    shutil.copy2(target / "release" / CARGO_MODULE, scratch)
    os.replace(scratch, built)
    manifest = {
        "module": MODULE,
        "rust": {str(p.relative_to(WORKSPACE)): native.digest(p) for p in rust_sources()},
        "python": {
            part: native.digest(native.PACKAGE / part)
            for parts in native.TWINS.values()
            for part in parts
        },
    }
    native.MANIFEST.write_text(json.dumps(manifest, indent=2) + "\n")
    native.forget()
    missing = [name for name in native.TWINS if native.twin(name) is None]
    if missing:
        print(f"built {built}, but it does not load for: {', '.join(missing)}")
        return 1
    print(f"built {built} ({built.stat().st_size} bytes)")
    return 0


def check(jobs: int) -> int:
    """Format, lint and test the workspace. The first that fails is the answer."""
    settings = os.environ | {"PYO3_BUILD_EXTENSION_MODULE": "1", "PYO3_PYTHON": sys.executable}
    limit = ["-j", str(jobs)]
    for command in (
        ["cargo", "fmt", "--all", "--check"],
        [
            "cargo",
            "clippy",
            "--workspace",
            "--all-targets",
            "--locked",
            *limit,
            "--",
            "-D",
            "warnings",
        ],
        ["cargo", "test", "--workspace", "--locked", *limit],
    ):
        if status := run(command, cwd=WORKSPACE, env=settings):
            return status
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("-j", "--jobs", type=int, default=2, help="compilers cargo runs at once")
    parser.add_argument("--check", action="store_true", help="format, lint and test the Rust")
    args = parser.parse_args()
    if args.check:
        return check(args.jobs)
    native.BUILT.mkdir(parents=True, exist_ok=True)
    os.environ.pop("OURO_PURE", None)
    # Each is tried, so that one missing tool does not keep the other part back.
    return build_solver() | build_module(args.jobs)


if __name__ == "__main__":
    raise SystemExit(main())

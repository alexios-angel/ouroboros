#!/usr/bin/env -S uv run
"""Build the optional compiled parts of `ouro`.

They are the cargo workspace in `native/`, and there are two. The crate
`ouro-solver` is the clause search, the bit-blaster and the cheap layers of
`ouroboros.solver` written again in Rust, a library that `ctypes` loads. The
extension module `_ouro` holds the twins of the instruction decoder and of the
decompiler's `simplify`. Cargo fetches the crates the workspace names from
crates.io the first time.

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


def cargo_build(package: str, jobs: int, env: dict[str, str] | None = None) -> int:
    command = ["cargo", "build", "--release", "--locked", "-p", package, "-j", str(jobs)]
    return run(command, cwd=WORKSPACE, env=env)


def put(made: str, built: Path) -> None:
    """Put what cargo made in place in one step: a process with the old file open keeps it whole."""
    target = Path(os.environ.get("CARGO_TARGET_DIR", WORKSPACE / "target"))
    scratch = built.with_suffix(".new")
    shutil.copy2(target / "release" / made, scratch)
    os.replace(scratch, built)


def rust_sources() -> list[Path]:
    """Every file of the workspace that a build reads."""
    found = [WORKSPACE / "Cargo.toml", WORKSPACE / "Cargo.lock", WORKSPACE / ".cargo/config.toml"]
    crates = WORKSPACE / "crates"
    found += (p for p in crates.rglob("*") if p.suffix in (".rs", ".toml") and p.is_file())
    return sorted(found)


def rust_digests() -> dict[str, str]:
    return {str(p.relative_to(WORKSPACE)): native.digest(p) for p in rust_sources()}


def build_solver(jobs: int) -> int:
    manifest = native.BUILT / "manifest.json"
    # No manifest, no library: a build that fails half way leaves nothing to load.
    manifest.unlink(missing_ok=True)
    if status := cargo_build("ouro-solver", jobs):
        return status
    built = native.BUILT / SOLVER
    put(SOLVER, built)
    python = {name: native.digest(path) for name, path in solver.SOURCES.items()}
    made_from = {"library": SOLVER, "sources": python, "rust": rust_digests()}
    manifest.write_text(json.dumps(made_from, indent=2) + "\n")
    solver.library.cache_clear()
    if solver.library() is None:
        print(f"built {built}, but it does not load")
        return 1
    print(f"built {built} ({built.stat().st_size} bytes)")
    return 0


def build_module(jobs: int) -> int:
    native.MANIFEST.unlink(missing_ok=True)
    # The module is built for the Python that runs this script, whichever cargo would find.
    settings = os.environ | {"PYO3_BUILD_EXTENSION_MODULE": "1", "PYO3_PYTHON": sys.executable}
    if status := cargo_build("ouro-python", jobs, settings):
        return status
    built = native.BUILT / MODULE
    put(CARGO_MODULE, built)
    manifest = {
        "module": MODULE,
        "rust": rust_digests(),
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
    if shutil.which("cargo") is None:
        print("cargo is not installed; nothing is built, and the Python goes on answering")
        return 1
    if args.check:
        return check(args.jobs)
    native.BUILT.mkdir(parents=True, exist_ok=True)
    os.environ.pop("OURO_PURE", None)
    # Each is tried, so that one that does not build does not keep the other back.
    return build_solver(args.jobs) | build_module(args.jobs)


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env -S uv run
"""Build the optional compiled parts of `ouro`.

Today that is one library: `native/solver.rs`, the clause search and
bit-blaster of `ouroboros.solver` written again in Rust. It goes to
`build/native/` with the digests of the sources it was built from, and the
package uses it only while those digests still hold. Nothing needs this to
have been run: without it the Python answers.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys

from ouroboros.solver import native

# No build may take more memory than this: the machine has crashed under builds.
MEMORY = 3_000_000_000
LIBRARY = {"win32": "ouro_solver.dll", "darwin": "libouro_solver.dylib"}.get(
    sys.platform, "libouro_solver.so"
)


def capped() -> None:
    import resource

    resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))


def main() -> int:
    argparse.ArgumentParser(description=__doc__).parse_args()
    if shutil.which("rustc") is None:
        print("rustc is not installed; nothing built, and the Python goes on answering")
        return 1
    native.BUILT.mkdir(parents=True, exist_ok=True)
    manifest = native.BUILT / "manifest.json"
    # No manifest, no library: a build that fails half way leaves nothing to load.
    manifest.unlink(missing_ok=True)
    built = native.BUILT / LIBRARY
    command = ["rustc", "--edition", "2021", "-O", "--crate-type", "cdylib"]
    command += [str(native.SOURCES["solver.rs"]), "-o", str(built)]
    done = subprocess.run(command, preexec_fn=capped if os.name == "posix" else None, check=False)
    if done.returncode:
        return done.returncode
    digests = {name: native.digest(path) for name, path in native.SOURCES.items()}
    manifest.write_text(json.dumps({"library": LIBRARY, "sources": digests}, indent=2) + "\n")
    os.environ.pop("OURO_PURE", None)
    native.library.cache_clear()
    if native.library() is None:
        print(f"built {built}, but it does not load")
        return 1
    print(f"built {built} ({built.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

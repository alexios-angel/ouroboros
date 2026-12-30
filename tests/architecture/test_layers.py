"""The package keeps its layer order, has no import cycles and one compiled module."""

from __future__ import annotations

import ast
import re
import sys
import tomllib
from graphlib import CycleError, TopologicalSorter
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "src"
PACKAGE = SRC / "ouroboros"

# A package may import its own layer and the layers before it.
LAYERS = [
    {"_ouro", "core", "db", "ir", "solver"},
    {"sleigh", "loaders", "abi"},
    {"analysis", "emulation", "symbolic"},
    {"dialects", "passes"},
    {"codegen", "api", "ui"},
]
LAYER_OF = {name: index for index, names in enumerate(LAYERS) for name in names}
# What the passes of a folder may take from the folders beside it. What every language of C's
# family shares, `graph` and `clike`, knows of no one of them, nor of a machine.
FOLDERS: dict[str, set[str]] = {
    "graph": set(),
    "clike": {"graph"},
    "pcode": {"graph", "clike"},
    "bytecode": {"graph", "clike"},
    "js": {"graph", "clike"},
    "java": {"graph", "clike", "bytecode"},
    "c": {"graph", "clike", "pcode"},
    "machine": {"graph", "clike", "c"},
}
SHARED = {"graph", "clike"}
# All that those two may take from the rest of the package.
COMMON = (
    "ouroboros.core.",
    "ouroboros.db.",
    "ouroboros.analysis.flow",
    "ouroboros.dialects.clike",
    "ouroboros.dialects.cs",
    "ouroboros.dialects.upstream",
    "ouroboros.passes.context",
)
ALLOWED_THIRD_PARTY = {"xdsl", "lark", "demangle", "esprima"}
NATIVE_SUFFIXES = {".so", ".pyd", ".dll", ".dylib", ".c", ".cc", ".cpp", ".h", ".rs", ".java"}


def module_name(path: Path) -> str:
    parts = path.relative_to(SRC).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def is_type_checking(test: ast.expr) -> bool:
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def imports(path: Path, *, runtime_only: bool) -> set[str]:
    """Absolute names of every module `path` imports."""
    found: set[str] = set()
    package = module_name(path).split(".")
    if path.name != "__init__.py":
        package = package[:-1]

    def visit(node: ast.AST) -> None:
        if runtime_only and isinstance(node, ast.If) and is_type_checking(node.test):
            for child in node.orelse:
                visit(child)
            return
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = package[: len(package) - node.level + 1] if node.level else []
            stem = ".".join([*base, *(node.module.split(".") if node.module else [])])
            found.add(stem)
            found.update(f"{stem}.{alias.name}" for alias in node.names)
        for child in ast.iter_child_nodes(node):
            visit(child)

    visit(ast.parse(path.read_text(encoding="utf-8")))
    return found


FILES = sorted(PACKAGE.rglob("*.py"))
MODULES = {module_name(path): path for path in FILES}


def layer(module: str) -> int | None:
    parts = module.split(".")
    return LAYER_OF.get(parts[1]) if len(parts) > 1 else None


@pytest.mark.parametrize("path", FILES, ids=lambda p: module_name(p))
def test_imports_respect_layers(path: Path) -> None:
    own = layer(module_name(path))
    if own is None:
        return
    # The contracts name types from every layer, but only for the type checker.
    contracts = module_name(path) == "ouroboros.core.interfaces"
    for target in imports(path, runtime_only=contracts):
        if not target.startswith("ouroboros."):
            continue
        other = layer(target)
        assert other is not None and other <= own, f"{module_name(path)} imports {target}"


def folder_of(module: str) -> str | None:
    """The folder of `passes` a module is in."""
    parts = module.split(".")
    return parts[2] if parts[1:2] == ["passes"] and len(parts) > 3 else None


def strays(module: str, targets: set[str]) -> set[str]:
    """What a pass imports, of `targets`, that its folder may not know of."""
    own, found = folder_of(module), set()
    assert own is not None
    for target in targets:
        if target not in MODULES or MODULES[target].name == "__init__.py":
            continue
        other = folder_of(target)
        if other is None:
            known = own not in SHARED or target.startswith(COMMON)
        else:
            known = other == own or other in FOLDERS[own]
        if not known:
            found.add(target)
    return found


@pytest.mark.parametrize("module", [name for name in MODULES if folder_of(name)])
def test_a_pass_knows_only_what_its_folder_may(module: str) -> None:
    assert not strays(module, imports(MODULES[module], runtime_only=False))


def test_every_folder_of_passes_says_what_it_may_know() -> None:
    assert {folder_of(name) for name in MODULES} - {None} == set(FOLDERS)


def test_a_pass_that_languages_share_is_caught_asking_of_a_machine() -> None:
    machine = {"ouroboros.passes.pcode.flat", "ouroboros.emulation.vm"}
    fine = {"ouroboros.core.registry", "ouroboros.passes.graph.edges", "ouroboros.dialects.cs"}
    assert strays("ouroboros.passes.clike.copies", machine | fine) == machine
    assert not strays("ouroboros.passes.pcode.lift", machine | fine)


@pytest.mark.parametrize("path", FILES, ids=lambda p: module_name(p))
def test_only_stdlib_and_xdsl(path: Path) -> None:
    # The native packages the user allowed, each in its one module: Z3 and QuickJS.
    extra = {"ouroboros.solver.z3_backend": {"z3"}, "ouroboros.loaders.js_acorn": {"quickjs"}}.get(
        module_name(path), set()
    )
    for target in imports(path, runtime_only=False):
        top = target.split(".")[0]
        if top in extra:
            continue
        assert top in sys.stdlib_module_names or top in ALLOWED_THIRD_PARTY | {"ouroboros"}, (
            f"{module_name(path)} imports {target}"
        )


def test_no_module_is_longer_than_a_thousand_lines() -> None:
    lines = {name: path.read_text(encoding="utf-8").count("\n") for name, path in MODULES.items()}
    assert not {name: count for name, count in lines.items() if count > 1000}


def test_a_folder_of_many_modules_says_what_each_is_for() -> None:
    unsaid = set()
    for folder in {path.parent for path in FILES}:
        names = {path.stem for path in folder.glob("*.py")} - {"__init__"}
        if len(names) > 25:
            said = (folder / "__init__.py").read_text(encoding="utf-8")
            unsaid |= {f"{folder.name}/{name}" for name in names if f"`{name}`" not in said}
    assert not unsaid


def test_the_guide_names_files_that_are_there() -> None:
    named = re.findall(r"`([\w/-]+\.py)`", (PACKAGE / "README.md").read_text(encoding="utf-8"))
    gone = [n for n in named if not ((SRC.parent / n).exists() or any(PACKAGE.rglob(n)))]
    assert named and not gone


def test_every_package_has_a_layer() -> None:
    packages = {path.parent.name for path in PACKAGE.glob("*/*.py")}
    assert packages <= set(LAYER_OF), packages - set(LAYER_OF)


def test_no_import_cycles() -> None:
    graph = {
        name: {t for t in imports(path, runtime_only=True) if t in MODULES and t != name}
        for name, path in MODULES.items()
    }
    try:
        tuple(TopologicalSorter(graph).static_order())
    except CycleError as error:
        pytest.fail(f"import cycle: {' -> '.join(error.args[1])}")


def test_the_one_native_file_is_the_module_built_from_the_crates() -> None:
    native = [p for p in PACKAGE.rglob("*") if p.suffix.lower() in NATIVE_SUFFIXES]
    assert {p.relative_to(PACKAGE).as_posix().split(".")[0] for p in native} == {"_ouro"}, native


def test_the_module_is_built_again_when_a_source_changes() -> None:
    """`uv run` looks at the files its cache keys name, and at no others."""
    root = SRC.parent
    keys = tomllib.loads((root / "pyproject.toml").read_text())["tool"]["uv"]["cache-keys"]
    watched = {path for key in keys for path in root.glob(key["file"])}
    sources = {path for path in (root / "crates").rglob("*") if path.suffix in (".rs", ".toml")}
    sources |= {root / "Cargo.toml", root / "Cargo.lock", *(root / ".cargo").iterdir()}
    assert len(sources) > 50 and not sources - watched

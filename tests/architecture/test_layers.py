"""The package keeps its layer order, has no import cycles and stays pure Python."""

from __future__ import annotations

import ast
import sys
from graphlib import CycleError, TopologicalSorter
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "src"
PACKAGE = SRC / "ouroboros"

# A package may import its own layer and the layers before it.
LAYERS = [
    {"core", "db", "solver"},
    {"sleigh", "loaders", "abi"},
    {"analysis", "emulation", "symbolic"},
    {"dialects", "passes"},
    {"codegen", "api", "ui"},
]
LAYER_OF = {name: index for index, names in enumerate(LAYERS) for name in names}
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
        if target.split(".")[0] != "ouroboros":
            continue
        other = layer(target)
        assert other is not None and other <= own, f"{module_name(path)} imports {target}"


@pytest.mark.parametrize("path", FILES, ids=lambda p: module_name(p))
def test_only_stdlib_and_xdsl(path: Path) -> None:
    # Z3 is the one native package the user allowed, in this one module (CLAUDE.md hard rule 1).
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


def test_every_package_has_a_layer() -> None:
    packages = {p.name for p in PACKAGE.iterdir() if p.is_dir() and p.name != "__pycache__"}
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


def test_no_native_files() -> None:
    native = [p for p in PACKAGE.rglob("*") if p.suffix.lower() in NATIVE_SUFFIXES]
    assert not native, native

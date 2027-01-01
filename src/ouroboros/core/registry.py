"""Finds plugins and hands them out by kind and name.

Plugins arrive two ways: a `@register_*` decorator on the class, or an entry
point in another package's `pyproject.toml` under `ouroboros.<kind>`.
"""

from __future__ import annotations

from collections.abc import Callable
from importlib import import_module
from importlib.metadata import entry_points
from typing import Any, TypeVar

from ouroboros.core.interfaces import (
    AnalyzerPass,
    BinaryLoader,
    CodeEmitter,
    DecompilerPass,
    Frontend,
    Observer,
    PcodeInjector,
    Solver,
    Suggester,
    TargetABI,
    View,
)

T = TypeVar("T", bound=type)

KINDS: dict[str, type] = {
    "loaders": BinaryLoader,
    "abis": TargetABI,
    "injectors": PcodeInjector,
    "analyzers": AnalyzerPass,
    "passes": DecompilerPass,
    "emitters": CodeEmitter,
    "suggesters": Suggester,
    "solvers": Solver,
    "frontends": Frontend,
    "views": View,
    "observers": Observer,
}

# Modules of this package that register plugins when imported, by the kind of these. They are
# named as text so that this module never imports a higher layer itself.
BUILTIN_MODULES: dict[str, list[str]] = {
    "loaders": [
        "ouroboros.loaders.elf",
        "ouroboros.loaders.ape",
        "ouroboros.loaders.pe",
        "ouroboros.loaders.macho",
        "ouroboros.loaders.hexfile",
        "ouroboros.loaders.raw",
        "ouroboros.loaders.javaclass",
        "ouroboros.loaders.javascript",
        "ouroboros.loaders.java_source",
        "ouroboros.loaders.c_source",
        "ouroboros.loaders.pyc",
    ],
    "abis": ["ouroboros.abi.profiles"],
    "analyzers": [
        "ouroboros.analysis.disassembler",
        "ouroboros.analysis.jumptables",
        "ouroboros.analysis.environment",
        "ouroboros.analysis.flow",
        "ouroboros.analysis.trampolines",
        "ouroboros.analysis.signatures",
        "ouroboros.analysis.crypto",
        "ouroboros.analysis.libraries",
        "ouroboros.analysis.languages",
        "ouroboros.analysis.packing",
        "ouroboros.analysis.fingerprints",
        "ouroboros.analysis.syscalls",
        "ouroboros.analysis.roots",
    ],
    "passes": [
        "ouroboros.passes.pcode.heritage",
        "ouroboros.passes.pcode.simplify",
        "ouroboros.passes.pcode.known_bits",
        "ouroboros.passes.pcode.unflatten",
        "ouroboros.passes.pcode.mba",
        "ouroboros.passes.pcode.idioms",
        "ouroboros.passes.pcode.double_prec",
        "ouroboros.passes.pcode.atomics",
        "ouroboros.passes.pcode.system",
        "ouroboros.passes.pcode.results",
        "ouroboros.passes.pcode.unread",
        "ouroboros.passes.pcode.types",
        "ouroboros.passes.pcode.shared",
        "ouroboros.passes.pcode.structuring",
        "ouroboros.passes.pcode.merge",
        "ouroboros.passes.pcode.to_clike",
        "ouroboros.passes.clike.operators",
        "ouroboros.passes.clike.copies",
        "ouroboros.passes.clike.coalesce",
        "ouroboros.passes.clike.returns",
        "ouroboros.passes.clike.labelled",
        "ouroboros.passes.clike.declare",
        "ouroboros.passes.clike.loops",
        "ouroboros.passes.clike.branches",
        "ouroboros.passes.clike.guards",
        "ouroboros.passes.machine.outline",
        "ouroboros.passes.machine.pointers",
        "ouroboros.passes.clike.narrow",
        "ouroboros.passes.c.main",
        "ouroboros.passes.c.library",
        "ouroboros.passes.c.casts",
        "ouroboros.passes.c.convert",
        "ouroboros.passes.machine.tables",
        "ouroboros.passes.clike.abstractions",
        "ouroboros.passes.c.fills",
        "ouroboros.passes.clike.parts",
        "ouroboros.passes.js.fold",
        "ouroboros.passes.bytecode.stack_values",
        "ouroboros.passes.bytecode.jvm_to_clike",
        "ouroboros.passes.java.convert",
        "ouroboros.passes.c.lower",
    ],
    "emitters": [
        "ouroboros.codegen.c_printer",
        "ouroboros.codegen.c_writer",
        "ouroboros.codegen.mlir_printer",
        "ouroboros.codegen.rust_printer",
        "ouroboros.codegen.bytecode_printer",
        "ouroboros.codegen.java_writer",
        "ouroboros.codegen.python_printer",
        "ouroboros.codegen.js_printer",
    ],
    "suggesters": ["ouroboros.codegen.suggesters"],
    "solvers": [
        "ouroboros.solver.solve",
        "ouroboros.solver.z3_backend",
    ],
    "frontends": [
        "ouroboros.passes.java.statements",
        "ouroboros.passes.frontends",
        "ouroboros.passes.c.source",
    ],
    "views": ["ouroboros.analysis.similarity"],
    "observers": ["ouroboros.emulation.observers"],
}


class PluginError(Exception):
    pass


class PluginRegistry:
    __slots__ = ("_discovered", "_plugins")

    def __init__(self) -> None:
        self._plugins: dict[str, dict[str, Any]] = {kind: {} for kind in KINDS}
        self._discovered: set[str] = set()

    def register(self, kind: str, plugin_class: type) -> None:
        protocol = KINDS[kind]
        plugin = plugin_class()
        if not isinstance(plugin, protocol):
            raise PluginError(f"{plugin_class.__qualname__} does not satisfy {protocol.__name__}")
        name = plugin.name
        known = self._plugins[kind].get(name)
        if known is not None and type(known) is not plugin_class:
            raise PluginError(f"two {kind} plugins are named {name!r}")
        self._plugins[kind][name] = plugin

    def discover(self, kind: str) -> None:
        """Import the built-in modules and every installed entry point with plugins of a kind."""
        if kind in self._discovered:
            return
        self._discovered.add(kind)
        for module in BUILTIN_MODULES.get(kind, ()):
            import_module(module)
        for entry in entry_points(group=f"ouroboros.{kind}"):
            loaded = entry.load()
            if isinstance(loaded, type):
                self.register(kind, loaded)

    def get(self, kind: str, name: str) -> Any:
        if name not in self._plugins.get(kind, ()):
            self.discover(kind)
        try:
            return self._plugins[kind][name]
        except KeyError:
            raise PluginError(f"no {kind} plugin named {name!r}") from None

    def all(self, kind: str) -> list[Any]:
        self.discover(kind)
        return list(self._plugins[kind].values())

    def names(self, kind: str) -> list[str]:
        self.discover(kind)
        return sorted(self._plugins[kind])


registry = PluginRegistry()


def _decorator(kind: str) -> Callable[[T], T]:
    def register(plugin_class: T) -> T:
        registry.register(kind, plugin_class)
        return plugin_class

    return register


register_loader = _decorator("loaders")
register_abi = _decorator("abis")
register_injector = _decorator("injectors")
register_analyzer = _decorator("analyzers")
register_pass = _decorator("passes")
register_emitter = _decorator("emitters")
register_suggester = _decorator("suggesters")
register_solver = _decorator("solvers")
register_frontend = _decorator("frontends")
register_view = _decorator("views")
register_observer = _decorator("observers")

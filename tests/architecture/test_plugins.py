"""Every built-in plugin module registers something that meets its Protocol."""

import re
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace

import pytest

import ouroboros
from ouroboros.core.registry import (
    BUILTIN_MODULES,
    KINDS,
    PluginError,
    PluginRegistry,
    registry,
)

NAMED = {(kind, module) for kind, modules in BUILTIN_MODULES.items() for module in modules}


def test_builtin_modules_import() -> None:
    for _, module in NAMED:
        import_module(module)


def test_every_module_with_a_plugin_is_named_under_its_kind() -> None:
    """A plugin of a module that is not would be there only while something else needs it."""
    source = Path(ouroboros.__file__).parent
    with_one = {
        (
            next(kind for kind in KINDS if kind.startswith(what)),
            ".".join(path.relative_to(source.parent).with_suffix("").parts),
        )
        for path in source.rglob("*.py")
        for what in re.findall(r"^@register_(\w+)", path.read_text(), re.MULTILINE)
    }
    assert with_one == NAMED


def test_registered_plugins_satisfy_their_protocol() -> None:
    for kind, protocol in KINDS.items():
        for plugin in registry.all(kind):
            assert isinstance(plugin, protocol), (kind, plugin)
            assert isinstance(plugin.name, str) and plugin.name


def test_a_plugin_of_another_package_is_found_once_its_kind_is_asked_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Other:
        name = "other"

        def available(self) -> bool:
            return True

        def search(self, conditions: list[object], budget: int) -> None:
            pass

    asked = []

    def entry_points(group: str) -> list[SimpleNamespace]:
        asked.append(group)
        return [SimpleNamespace(load=lambda: Other)] if group == "ouroboros.solvers" else []

    monkeypatch.setattr("ouroboros.core.registry.entry_points", entry_points)
    fresh = PluginRegistry()
    with pytest.raises(PluginError):
        fresh.get("views", "other")
    for _ in range(2):
        assert isinstance(fresh.get("solvers", "other"), Other)
        assert fresh.names("solvers") == ["other"]
    assert asked == ["ouroboros.views", "ouroboros.solvers"]

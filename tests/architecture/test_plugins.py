"""Every built-in plugin module registers something that meets its Protocol."""

from importlib import import_module

from ouroboros.core.registry import BUILTIN_MODULES, KINDS, registry


def test_builtin_modules_import() -> None:
    for module in BUILTIN_MODULES:
        import_module(module)


def test_registered_plugins_satisfy_their_protocol() -> None:
    for kind, protocol in KINDS.items():
        for plugin in registry.all(kind):
            assert isinstance(plugin, protocol), (kind, plugin)
            assert isinstance(plugin.name, str) and plugin.name

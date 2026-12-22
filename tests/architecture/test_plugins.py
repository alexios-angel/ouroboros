"""Every built-in plugin module registers something that meets its Protocol."""

import re
from importlib import import_module
from pathlib import Path

import ouroboros
from ouroboros.core.registry import BUILTIN_MODULES, KINDS, registry


def test_builtin_modules_import() -> None:
    for module in BUILTIN_MODULES:
        import_module(module)


def test_every_module_with_a_plugin_is_named() -> None:
    """A plugin of a module that is not would be there only while something else needs it."""
    source = Path(ouroboros.__file__).parent
    with_one = {
        ".".join(path.relative_to(source.parent).with_suffix("").parts)
        for path in source.rglob("*.py")
        if re.search(r"^@register_", path.read_text(), re.MULTILINE)
    }
    assert with_one == set(BUILTIN_MODULES)


def test_registered_plugins_satisfy_their_protocol() -> None:
    for kind, protocol in KINDS.items():
        for plugin in registry.all(kind):
            assert isinstance(plugin, protocol), (kind, plugin)
            assert isinstance(plugin.name, str) and plugin.name

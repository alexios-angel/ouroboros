import mmap
from pathlib import Path

import pytest

from ouroboros.__main__ import build_parser, main
from ouroboros.core.events import EventBus
from ouroboros.core.io import BinaryBuffer
from ouroboros.core.registry import PluginError, PluginRegistry


@pytest.mark.parametrize("size", [0, 5, mmap.PAGESIZE - 1, mmap.PAGESIZE, mmap.PAGESIZE * 3 + 7])
def test_binary_buffer_reads_any_size(tmp_path: Path, size: int) -> None:
    data = bytes(i % 251 for i in range(size))
    path = tmp_path / "blob"
    path.write_bytes(data)
    with BinaryBuffer(path) as buf:
        assert len(buf) == size
        assert buf.read(0, size) == data
        assert buf.read(size, 4) == b""
        if size >= 5:
            assert buf.unpack_from("<I", 1) == (int.from_bytes(data[1:5], "little"),)
            assert buf.find(data[3:5]) == 3
    # The file must be free again: Windows refuses to delete a mapped file.
    path.unlink()


def test_event_bus_calls_handlers_in_order() -> None:
    bus, seen = EventBus(), []
    bus.subscribe("t", lambda x: seen.append(("a", x)))
    second = lambda x: seen.append(("b", x))  # noqa: E731
    bus.subscribe("t", second)
    bus.publish("t", 1)
    bus.unsubscribe("t", second)
    bus.publish("t", 2)
    bus.publish("nobody", 3)
    assert seen == [("a", 1), ("b", 1), ("a", 2)]


def test_a_process_that_runs_several_commands_builds_the_parser_once() -> None:
    assert build_parser() is build_parser()


class GoodLoader:
    name = "good"

    def sniff(self, buf: BinaryBuffer) -> int:
        return 0

    def load(self, buf: BinaryBuffer, program: object) -> None:
        pass


class NotALoader:
    name = "bad"


class OtherGoodLoader(GoodLoader):
    pass


def test_registry_checks_the_protocol_and_names() -> None:
    reg = PluginRegistry()
    reg.register("loaders", GoodLoader)
    assert reg.names("loaders") == ["good"]
    assert isinstance(reg.get("loaders", "good"), GoodLoader)
    with pytest.raises(PluginError, match="does not satisfy BinaryLoader"):
        reg.register("loaders", NotALoader)
    with pytest.raises(PluginError, match="two loaders plugins"):
        reg.register("loaders", OtherGoodLoader)
    with pytest.raises(PluginError, match="no loaders plugin named"):
        reg.get("loaders", "missing")


def test_cli_lists_plugins(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["plugins", "list"]) == 0
    capsys.readouterr()

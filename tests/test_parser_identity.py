from pathlib import Path

from std.collections import FrozenOrderedDict
from std.result import Err, catching
lazy from std.collections import OrderedMapping

from librarian.shell.syntax import ParserIdentity


def _contents(modules: OrderedMapping[str, Path]) -> OrderedMapping[str, bytes]:
    return FrozenOrderedDict(
        (name, path.read_bytes()) for name, path in modules.items()
    )


def test_another_installation_can_link_and_unlink_a_loaded_parser(
    tmp_path: Path,
) -> None:
    binding = tmp_path / "parser.so"
    _ = binding.write_bytes(b"original")
    files = FrozenOrderedDict[str, Path]((("parser", binding),))
    loaded = ParserIdentity.read(files)
    sibling = tmp_path / "other.so"
    sibling.hardlink_to(binding)
    assert loaded.current(files) == loaded.digest
    sibling.unlink()
    assert loaded.current(files) == loaded.digest


def test_a_changed_parser_cannot_replace_the_loaded_identity(
    tmp_path: Path,
) -> None:
    binding = tmp_path / "parser.so"
    _ = binding.write_bytes(b"original")
    files = FrozenOrderedDict[str, Path]((("parser", binding),))
    loaded = ParserIdentity.read(files)
    sibling = tmp_path / "other.so"
    sibling.hardlink_to(binding)
    _ = sibling.write_bytes(b"changed!")
    assert loaded.current(files) is None
    assert loaded.current(files) is None
    _ = sibling.write_bytes(b"original")
    assert loaded.current(files) == loaded.digest
    assert loaded.current(FrozenOrderedDict((("parser", sibling),))) is None
    binding.unlink()
    observed = catching(OSError)(loaded.current)
    assert isinstance(observed(files), Err)


def test_a_link_during_capture_requires_a_stable_second_read(
    tmp_path: Path,
) -> None:
    source = tmp_path / "parser.so"
    _ = source.write_bytes(b"original")
    files = FrozenOrderedDict[str, Path]((("parser", source),))
    link = tmp_path / "link"

    def shared(
        modules: OrderedMapping[str, Path],
    ) -> OrderedMapping[str, bytes]:
        data = _contents(modules)
        if not link.exists():
            link.hardlink_to(source)
        return data

    loaded = ParserIdentity.read(files, reader=shared)
    assert loaded.current(files) == loaded.digest

    def unstable(
        modules: OrderedMapping[str, Path],
    ) -> OrderedMapping[str, bytes]:
        data = _contents(modules)
        if link.exists():
            link.unlink()
        else:
            link.hardlink_to(source)
        return data

    observe = catching(OSError)(ParserIdentity.read)
    assert isinstance(observe(files, reader=unstable), Err)


def test_a_change_during_parser_capture_cannot_establish_a_new_identity(
    tmp_path: Path,
) -> None:
    source = tmp_path / "parser.so"
    _ = source.write_bytes(b"original")
    files = FrozenOrderedDict[str, Path]((("parser", source),))

    def edited(
        modules: OrderedMapping[str, Path],
    ) -> OrderedMapping[str, bytes]:
        data = _contents(modules)
        if data.get("parser") == b"original":
            _ = source.write_bytes(b"changed!")
        return data

    observe = catching(OSError)(ParserIdentity.read)
    assert isinstance(observe(files, reader=edited), Err)

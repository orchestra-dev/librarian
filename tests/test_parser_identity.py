from pathlib import Path

from std.collections import FrozenOrderedDict
from std.result import Err, catching

from librarian.shell.syntax import ParserIdentity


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

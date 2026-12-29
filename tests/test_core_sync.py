from typing import Final

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from tree_sitter import Parser
lazy from tree_sitter import Point

from librarian.core.digests import blob_id
from librarian.core.fixtures import FixtureRequest
from librarian.core.imports import UsedBy
from librarian.core.languages import Grammar, parser_for
from librarian.core.sync import (
    FileStat,
    NameRow,
    ReadFile,
    StoredFile,
    WorktreePath,
    changed,
    graphed,
    parsed,
    read_files,
    removed,
    to_read,
    touched,
)
from tests.support import repo_path, symbol, symbols

OLD: Final = FileStat(mtime_ns=1, size=10)
NEW: Final = FileStat(mtime_ns=2, size=10)
GROWN: Final = FileStat(mtime_ns=1, size=11)


def stored(path_text: str, digest: str) -> StoredFile:
    return StoredFile(
        path=WorktreePath(path_text),
        hash=digest,
        mtime_ns=OLD.mtime_ns,
        size=OLD.size,
    )


def read(path_text: str, data: bytes) -> ReadFile:
    return ReadFile(
        path=WorktreePath(path_text), hash=blob_id(data), stat=NEW, data=data
    )


def test_only_files_of_a_known_language_are_graphed() -> None:
    paths = ("a.py", "README.md", "b.rs", "c.tsx", "Makefile")
    assert graphed(FrozenList(paths)) == FrozenList(("a.py", "b.rs", "c.tsx"))


def test_read_files_hash_what_was_read_and_skip_what_was_not() -> None:
    stale = FrozenOrderedDict[str, FileStat]((("a.py", NEW), ("gone.py", NEW)))
    contents = FrozenOrderedDict[str, bytes]((("a.py", b"x"),))
    assert read_files(stale, contents=contents) == FrozenList((
        read("a.py", b"x"),
    ))


def test_stored_files_missing_from_disk_are_removed() -> None:
    files = FrozenOrderedDict[str, StoredFile]((
        ("a.py", stored("a.py", "1")),
        ("b.py", stored("b.py", "2")),
    ))
    assert removed(
        files, present=FrozenOrderedDict((("a.py", OLD),))
    ) == FrozenList(("b.py",))


def test_new_files_and_files_whose_stat_moved_are_read() -> None:
    files = FrozenOrderedDict[str, StoredFile]((
        ("same.py", stored("same.py", "1")),
        ("moved.py", stored("moved.py", "2")),
        ("grown.py", stored("grown.py", "3")),
    ))
    present = FrozenOrderedDict[str, FileStat]((
        ("same.py", OLD),
        ("moved.py", NEW),
        ("grown.py", GROWN),
        ("new.py", OLD),
    ))
    assert to_read(files, present=present) == FrozenOrderedDict((
        ("moved.py", NEW),
        ("grown.py", GROWN),
        ("new.py", OLD),
    ))


def test_read_files_split_into_changed_and_only_touched() -> None:
    same = read("same.py", b"x")
    edited = read("edited.py", b"y")
    new = read("new.py", b"z")
    files = FrozenOrderedDict[str, StoredFile]((
        ("same.py", stored("same.py", same.hash)),
        ("edited.py", stored("edited.py", "stale")),
    ))
    batch = FrozenList((same, edited, new))
    assert changed(files, read=batch) == FrozenList((edited, new))
    assert touched(files, read=batch) == FrozenList((same,))
    unchanged = ReadFile(
        path=same.path, hash=same.hash, stat=OLD, data=same.data
    )
    assert not touched(files, read=FrozenList((unchanged,)))


def test_a_stored_file_reports_its_stat() -> None:
    assert stored("a.py", "1").stat == OLD


def test_a_parsed_file_lists_its_symbols_and_the_names_they_use() -> None:
    source = b"def f():\n    return g()\n"
    path = repo_path("a.py")
    found = parsed(path, data=source, parsers=parser_for)
    function, toplevel = symbols("a.py::f", "a.py::<toplevel>")
    assert [symbol.id for symbol in found.symbols] == [function, toplevel]
    assert found.names == FrozenList((
        NameRow(src=function, name="g", path=path),
    ))


def test_a_second_rust_request_can_parse_during_the_first() -> None:
    path = repo_path("second.rs")

    def source(offset: int, _position: Point) -> bytes:
        if offset:
            return b""
        found = parsed(path, data=b"fn other() { call(); }", parsers=parser_for)
        other = symbol("second.rs::other")
        assert found.names == FrozenList((
            NameRow(src=other, name="call", path=path),
        ))
        return b"fn first() {}"

    outer = parser_for(Grammar.RUST)
    tree = outer.parse(source)
    assert not tree.root_node.has_error


def test_a_parsed_file_derives_everything_from_one_parse() -> None:
    calls = iter(range(1))

    def once(grammar: Grammar) -> Parser:
        _ = next(calls)
        return parser_for(grammar)

    source = b"import os\n\n\ndef test_f(tmp=os.sep):\n    return g(tmp)\n"
    path = repo_path("test_a.py")
    found = parsed(path, data=source, parsers=once)
    test, toplevel = symbols("test_a.py::test_f", "test_a.py::<toplevel>")
    assert [symbol.id for symbol in found.symbols] == [test, toplevel]
    assert found.names == FrozenList((NameRow(src=test, name="g", path=path),))
    users = UsedBy(symbols=FrozenOrderedSet((toplevel, test)))
    assert [
        (each.target, each.member, each.owner, each.users)
        for each in found.imports
    ] == [
        (target, member, toplevel, users)
        for target in ("os.py", "os/__init__.py")
        for member in ("", "sep")
    ]
    assert found.requests == FrozenList((
        FixtureRequest(requester=test, name="tmp"),
    ))

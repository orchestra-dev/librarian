from fnmatch import fnmatchcase
from itertools import accumulate, islice
from typing import Final, NewType, final, override

from std.collections import FrozenList, FrozenOrderedSet, OrderedSequence
from std.record import record

from librarian.core.tree import ROOT, SEPARATOR, File, RepoPath, Role

CollectionGlob = NewType("CollectionGlob", str)

PYTHON_SUFFIX: Final = ".py"
GLOB_MARKS: Final = FrozenOrderedSet(("*", "?", "["))
UNCOLLECTED: Final = FrozenOrderedSet((Role.DATA, Role.DEPENDENCY))


@final
@record
class CollectionSettings:
    files: FrozenList[CollectionGlob]
    classes: FrozenList[str]
    functions: FrozenList[str]
    paths: FrozenList[CollectionGlob]
    skipped: FrozenList[str]
    ignored: FrozenOrderedSet[RepoPath]
    ignored_globs: FrozenList[CollectionGlob]


DEFAULT_COLLECTION: Final = CollectionSettings(
    files=FrozenList((
        CollectionGlob("test_*.py"),
        CollectionGlob("*_test.py"),
    )),
    classes=FrozenList(("Test",)),
    functions=FrozenList(("test",)),
    paths=FrozenList(),
    skipped=FrozenList((
        "*.egg",
        ".*",
        "_darcs",
        "build",
        "CVS",
        "dist",
        "node_modules",
        "venv",
        "{arch}",
    )),
    ignored=FrozenOrderedSet(),
    ignored_globs=FrozenList(),
)


@final
@record
class Miscollected:
    reason: str

    @override
    def __str__(self) -> str:
        return f"[tool.pytest] {self.reason}"


def _within(path: RepoPath) -> FrozenList[RepoPath]:
    return FrozenList(
        islice(accumulate(path.parts, RepoPath.child, initial=ROOT), 1, None)
    )


def _matches(pattern: str, *, path: RepoPath) -> bool:
    return (
        fnmatchcase(f"{SEPARATOR}{path}", f"*{SEPARATOR}{pattern}")
        if SEPARATOR in pattern
        else fnmatchcase(path.name or "", pattern)
    )


def _under_paths(path: RepoPath, *, collection: CollectionSettings) -> bool:
    return not collection.paths or any(
        fnmatchcase(str(each), pattern)
        for each in _within(path)
        for pattern in collection.paths
    )


def _ignored(path: RepoPath, *, collection: CollectionSettings) -> bool:
    return any(
        each in collection.ignored
        or any(
            fnmatchcase(str(each), glob) for glob in collection.ignored_globs
        )
        for each in _within(path)
    )


def _skipped(path: RepoPath, *, collection: CollectionSettings) -> bool:
    return any(
        _matches(pattern, path=directory)
        for directory in _within(path.parent)
        for pattern in collection.skipped
    )


def collected_file(file: File, *, collection: CollectionSettings) -> bool:
    path = file.path
    return (
        file.role not in UNCOLLECTED
        and str(path).endswith(PYTHON_SUFFIX)
        and any(_matches(pattern, path=path) for pattern in collection.files)
        and _under_paths(path, collection=collection)
        and not _ignored(path, collection=collection)
        and not _skipped(path, collection=collection)
    )


def collected_name(name: str, *, patterns: OrderedSequence[str]) -> bool:
    return any(
        name.startswith(pattern)
        or (not GLOB_MARKS.isdisjoint(pattern) and fnmatchcase(name, pattern))
        for pattern in patterns
    )

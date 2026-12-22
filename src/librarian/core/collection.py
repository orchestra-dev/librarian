from fnmatch import fnmatchcase
from itertools import accumulate, islice
from json import dumps
from typing import Final, NewType, final, override

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedSequence,
)
from std.record import record

from librarian.core.digests import Digest, content_digest
from librarian.core.tree import ROOT, SEPARATOR, File, RepoPath, Role, Segment

CollectionGlob = NewType("CollectionGlob", str)

PYTEST_CONFIGS: Final = FrozenOrderedSet((
    Segment("pytest.toml"),
    Segment(".pytest.toml"),
    Segment("pytest.ini"),
    Segment(".pytest.ini"),
    Segment("pyproject.toml"),
    Segment("tox.ini"),
    Segment("setup.cfg"),
))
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
    root: RepoPath = ROOT
    pythonpath: FrozenList[RepoPath] = FrozenList()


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


@final
@record
class PytestDiscovery:
    settings: FrozenOrderedDict[RepoPath, CollectionSettings]
    ignored: FrozenOrderedSet[RepoPath] = FrozenOrderedSet()
    ignored_globs: FrozenList[CollectionGlob] = FrozenList()

    @classmethod
    def at_root(cls, settings: CollectionSettings) -> PytestDiscovery:
        return cls(settings=FrozenOrderedDict(((ROOT, settings),)))

    @property
    def python_roots(self) -> FrozenList[RepoPath]:
        return FrozenList(
            FrozenOrderedSet(
                root
                for _, settings in sorted(self.settings.items())
                for root in settings.pythonpath
            )
        )

    def for_path(self, path: RepoPath) -> CollectionSettings:
        return next(
            (
                found
                for directory in reversed((ROOT, *_within(path.parent)))
                if (found := self.settings.get(directory)) is not None
            ),
            DEFAULT_COLLECTION,
        )

    def includes(self, file: File) -> bool:
        return (
            file.role not in UNCOLLECTED
            and str(file.path).endswith(PYTHON_SUFFIX)
            and collected_file(file, collection=self.for_path(file.path))
            and not _ignored(file.path, collection=self)
        )


DEFAULT_DISCOVERY: Final = PytestDiscovery.at_root(DEFAULT_COLLECTION)


def fixture_config(collection: PytestDiscovery) -> Digest:
    settings = FrozenList(
        (
            str(root),
            local.functions,
            local.classes,
            local.files,
            local.paths,
            local.skipped,
            FrozenList(map(str, local.ignored)),
            local.ignored_globs,
            FrozenList(map(str, local.pythonpath)),
        )
        for root, local in sorted(collection.settings.items())
    )
    return content_digest(
        dumps((
            settings,
            FrozenList(map(str, collection.ignored)),
            collection.ignored_globs,
        )).encode()
    )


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


def _start(
    path: RepoPath,
    *,
    collection: CollectionSettings,
) -> RepoPath | None:
    if not collection.paths:
        return ROOT
    return next(
        (
            each
            for each in reversed((ROOT, *_within(path)))
            if any(
                fnmatchcase(str(each), pattern) for pattern in collection.paths
            )
        ),
        None,
    )


def _ignored(
    path: RepoPath,
    *,
    collection: CollectionSettings | PytestDiscovery,
) -> bool:
    return any(
        each in collection.ignored
        or any(
            fnmatchcase(str(each), glob) for glob in collection.ignored_globs
        )
        for each in _within(path)
    )


def _skipped(
    path: RepoPath,
    *,
    start: RepoPath,
    collection: CollectionSettings,
) -> bool:
    return any(
        _matches(pattern, path=directory)
        for directory in _within(path.parent)
        if len(directory.parts) > len(start.parts)
        for pattern in collection.skipped
    )


def collected_file(file: File, *, collection: CollectionSettings) -> bool:
    path = RepoPath(
        parts=FrozenList(file.path.parts[len(collection.root.parts) :])
    )
    return (
        file.role not in UNCOLLECTED
        and str(path).endswith(PYTHON_SUFFIX)
        and any(_matches(pattern, path=path) for pattern in collection.files)
        and (start := _start(path, collection=collection)) is not None
        and not _ignored(path, collection=collection)
        and not _skipped(path, start=start, collection=collection)
    )


def collected_name(name: str, *, patterns: OrderedSequence[str]) -> bool:
    return any(
        name.startswith(pattern)
        or (not GLOB_MARKS.isdisjoint(pattern) and fnmatchcase(name, pattern))
        for pattern in patterns
    )

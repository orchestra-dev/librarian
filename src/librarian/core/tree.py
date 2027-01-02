from collections.abc import Iterable
from enum import StrEnum, auto
from fnmatch import fnmatchcase
from functools import lru_cache, reduce
from itertools import dropwhile, islice
from pathlib import PurePosixPath
from typing import Final, NewType, final, override

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedSequence,
)
from std.consumers import related
from std.record import record
from std.result import Err, Ok, Result

Segment = NewType("Segment", str)

RECENT_PATHS: Final = 1 << 16
SEPARATOR: Final = "/"
DEPENDENCIES: Final = Segment("@deps")
BYTECODE: Final = Segment("__pycache__")


class Fault(StrEnum):
    EMPTY = auto()
    CURRENT = auto()
    PARENT = auto()
    SEPARATOR = auto()


class Language(StrEnum):
    PYTHON = auto()
    RUST = auto()
    TYPESCRIPT = auto()
    JAVASCRIPT = auto()
    MARKDOWN = auto()
    TOML = auto()
    OTHER = auto()

    @property
    def script(self) -> bool:
        return self in {Language.JAVASCRIPT, Language.TYPESCRIPT}

    @property
    def code(self) -> bool:
        return self.script or self in {Language.PYTHON, Language.RUST}


class Role(StrEnum):
    SOURCE = auto()
    TEST = auto()
    DATA = auto()
    DOC = auto()
    CONFIG = auto()
    DEPENDENCY = auto()

    @property
    def collectable(self) -> bool:
        return self not in {Role.DATA, Role.DEPENDENCY}


FAULTS: Final = FrozenOrderedDict[str, Fault](
    ("", Fault.EMPTY), (".", Fault.CURRENT), ("..", Fault.PARENT)
)
LANGUAGES: Final = FrozenOrderedDict[str, Language](
    (".py", Language.PYTHON),
    (".pyi", Language.PYTHON),
    (".rs", Language.RUST),
    (".ts", Language.TYPESCRIPT),
    (".tsx", Language.TYPESCRIPT),
    (".mts", Language.TYPESCRIPT),
    (".cts", Language.TYPESCRIPT),
    (".js", Language.JAVASCRIPT),
    (".jsx", Language.JAVASCRIPT),
    (".mjs", Language.JAVASCRIPT),
    (".cjs", Language.JAVASCRIPT),
    (".md", Language.MARKDOWN),
    (".toml", Language.TOML),
)
CODE: Final = FrozenOrderedSet.of(
    language for language in Language if language.code
)
TEST_NAMES: Final = FrozenList(
    "test_*.py",
    "*_test.py",
    "conftest.py",
    "*_test.rs",
    "tests.rs",
    "*_tests.rs",
    "*.test.ts",
    "*.test.tsx",
    "*.spec.ts",
    "*.spec.tsx",
    "*.test.js",
    "*.spec.js",
)
TEST_DIRECTORIES: Final = FrozenOrderedSet(
    Segment("tests"), Segment("test"), Segment("__tests__")
)
DATA_DIRECTORIES: Final = FrozenOrderedSet(Segment("data"), Segment("fixtures"))
DOC_DIRECTORIES: Final = FrozenOrderedSet(Segment("docs"), Segment("doc"))
SOURCE_DIRECTORIES: Final = FrozenOrderedSet(Segment("src"))


@final
@record
class InvalidSegment:
    text: str
    fault: Fault


@final
@record
class InvalidPath:
    text: str
    segment: InvalidSegment

    @override
    def __str__(self) -> str:
        found = self.segment
        return f"{self.text!r} has a bad segment {found.text!r} ({found.fault})"


@final
@record
class RepoPath:
    parts: FrozenList[Segment]

    @classmethod
    def from_text(cls, text: str, /) -> Result[RepoPath, InvalidPath]:
        match parse_path(text):
            case InvalidPath() as failure:
                return Err(failure)
            case found:
                return Ok(found)

    def to_text(self) -> str:
        return str(self)

    @override
    def __str__(self) -> str:
        return SEPARATOR.join(self.parts)

    def __lt__(self, other: RepoPath) -> bool:
        return self.parts < other.parts

    def child(self, name: Segment) -> RepoPath:
        return RepoPath(parts=FrozenList(*self.parts, name))

    @property
    def parent(self) -> RepoPath:
        return RepoPath(parts=FrozenList.of(self.parts[:-1]))

    @property
    def name(self) -> Segment | None:
        match self.parts:
            case [*_, last]:
                return last
            case _:
                return None


ROOT: Final = RepoPath(parts=FrozenList())


def _step(parts: OrderedSequence[str], part: str) -> FrozenList[str]:
    match (part, parts):
        case ("." | "", _):
            return FrozenList.of(parts)
        case ("..", [*parent, _]):
            return FrozenList.of(parent)
        case ("..", _):
            return FrozenList.of(parts)
        case _:
            return FrozenList(*parts, part)


def normalized(path_text: str) -> str:
    reduced = reduce(_step, path_text.split(SEPARATOR), FrozenList[str]())
    return SEPARATOR.join(reduced)


@final
@record
class File:
    path: RepoPath
    language: Language
    role: Role


@final
@record
class Directory:
    path: RepoPath
    children: FrozenList[Directory | File]


@final
@record
class Untracked:
    path: RepoPath


@final
@record
class NotAFile:
    path: RepoPath


@final
@record
class NotADirectory:
    path: RepoPath


@final
@record
class FileTree:
    root: Directory
    nodes: FrozenOrderedDict[RepoPath, Directory | File]

    def directory(
        self,
        path: RepoPath,
    ) -> Directory | Untracked | NotADirectory:
        match self.nodes.get(path):
            case Directory() as found:
                return found
            case File():
                return NotADirectory(path=path)
            case _:
                return Untracked(path=path)

    def file(self, path: RepoPath) -> File | Untracked | NotAFile:
        match self.nodes.get(path):
            case File() as found:
                return found
            case Directory():
                return NotAFile(path=path)
            case _:
                return Untracked(path=path)


def parse_segment(text: str) -> Segment | InvalidSegment:
    match FAULTS.get(text):
        case Fault() as fault:
            return InvalidSegment(text=text, fault=fault)
        case _ if SEPARATOR in text:
            return InvalidSegment(text=text, fault=Fault.SEPARATOR)
        case _:
            return Segment(text)


@lru_cache(maxsize=RECENT_PATHS)
def parse_path(text: str) -> RepoPath | InvalidPath:
    parsed = FrozenList.of(
        parse_segment(part) for part in text.split(SEPARATOR)
    )
    match FrozenList.of(
        found for found in parsed if isinstance(found, InvalidSegment)
    ):
        case [first, *_]:
            return InvalidPath(text=text, segment=first)
        case _:
            return RepoPath(
                parts=FrozenList.of(
                    found for found in parsed if isinstance(found, str)
                )
            )


def parse_paths(
    texts: Iterable[str],
) -> OrderedSequence[RepoPath] | InvalidPath:
    parsed = FrozenList.of(parse_path(text) for text in texts)
    match FrozenList.of(
        found for found in parsed if isinstance(found, InvalidPath)
    ):
        case [first, *_]:
            return first
        case _:
            return FrozenList.of(
                found for found in parsed if isinstance(found, RepoPath)
            )


def is_bytecode(path: RepoPath) -> bool:
    return BYTECODE in path.parts


def language_of(path: RepoPath) -> Language:
    return LANGUAGES.get(PurePosixPath(*path.parts).suffix, Language.OTHER)


def _test_name(name: Segment) -> bool:
    return any(fnmatchcase(name, pattern) for pattern in TEST_NAMES)


def _test_data(directories: Iterable[Segment]) -> bool:
    def outside_tests(name: Segment) -> bool:
        return name not in TEST_DIRECTORIES

    below = dropwhile(outside_tests, directories)
    return not DATA_DIRECTORIES.isdisjoint(islice(below, 1, None))


def role_of(path: RepoPath, *, language: Language) -> Role:
    match path.parts:
        case [first, *_] if first == DEPENDENCIES:
            return Role.DEPENDENCY
        case [*directories, _] if _test_data(directories):
            return Role.DATA
        case [*directories, name] if _test_name(
            name
        ) or not TEST_DIRECTORIES.isdisjoint(directories):
            return Role.TEST
        case [*directories, _] if (
            language is Language.MARKDOWN
            or not DOC_DIRECTORIES.isdisjoint(directories)
        ):
            return Role.DOC
        case [*directories, _] if (
            language in CODE or not SOURCE_DIRECTORIES.isdisjoint(directories)
        ):
            return Role.SOURCE
        case _:
            return Role.CONFIG


def classify(path: RepoPath) -> File:
    language = language_of(path)
    return File(
        path=path, language=language, role=role_of(path, language=language)
    )


def _node(path: RepoPath, *, files: OrderedSequence[File]) -> Directory | File:
    match files:
        case [File(path=found) as only] if found == path:
            return only
        case _:
            return _directory(path, files=files)


def _directory(path: RepoPath, *, files: OrderedSequence[File]) -> Directory:
    depth = len(path.parts)
    groups = (
        FrozenList.of(
            (next(islice(file.path.parts, depth, None)), file) for file in files
        )
        ^ related()
    )
    return Directory(
        path=path,
        children=FrozenList.of(
            _node(path.child(name), files=FrozenList.of(members))
            for name, members in groups.items()
        ),
    )


def _nodes(node: Directory | File) -> FrozenList[Directory | File]:
    match node:
        case Directory(children=children):
            return FrozenList(
                node, *(found for child in children for found in _nodes(child))
            )
        case _:
            return FrozenList(node)


def mounted_tree(
    tracked: Iterable[str],
    *,
    mounted: Iterable[RepoPath],
) -> FileTree | InvalidPath:
    match parse_paths(tracked):
        case InvalidPath() as invalid:
            return invalid
        case paths:
            return file_tree(FrozenList(*paths, *mounted))


def file_tree(paths: OrderedSequence[RepoPath]) -> FileTree:
    root = _directory(
        ROOT,
        files=FrozenList.of(
            classify(path) for path in sorted(FrozenOrderedSet.of(paths))
        ),
    )
    return FileTree(
        root=root,
        nodes=FrozenOrderedDict.of_pairs(
            (node.path, node) for node in _nodes(root)
        ),
    )

from enum import StrEnum, auto
from pathlib import Path, PurePosixPath
from typing import Final, final

from pygit2 import Signature, init_repository
from std.collections import FrozenOrderedDict, FrozenOrderedSet
from std.effect import effect
from std.files import ensured_directory, read, write
from std.record import record
from std.result import Ok, raised, value
lazy from pygit2 import Repository
lazy from std.collections import OrderedMapping

from librarian.core.holds import Commit
from librarian.shell.runtime import run


class Scenario(StrEnum):
    COLD = auto()
    UNCHANGED = auto()
    LOCAL_EDIT = auto()
    DEPENDENCY_EDIT = auto()
    CONFIGURATION_EDIT = auto()
    REVERT = auto()


class DataDeclaration(StrEnum):
    DECLARED = auto()
    UNDECLARED = auto()


@final
@record
class Edit:
    path: PurePosixPath
    before: bytes
    after: bytes


LOCAL: Final = Edit(
    path=PurePosixPath("shop/lazy.py"),
    before=b"return value * SCALE",
    after=b"return SCALE * value",
)
DEPENDENCY: Final = Edit(
    path=PurePosixPath("shop/rates.json"),
    before=b'{"vat": 1.25}',
    after=b'{"vat": 1.20}',
)
CONFIGURATION: Final = Edit(
    path=PurePosixPath("pyproject.toml"),
    before=b'testpaths = ["tests"]',
    after=b'testpaths = ["tests"]\naddopts = ["--strict-markers"]',
)
UNDECLARED: Final = Edit(
    path=PurePosixPath("pyproject.toml"),
    before=b'\n[tool.librarian]\ndata = ["shop/rates.json"]\n',
    after=b"",
)
EDITS: Final = FrozenOrderedDict.of({
    Scenario.LOCAL_EDIT: LOCAL,
    Scenario.DEPENDENCY_EDIT: DEPENDENCY,
    Scenario.CONFIGURATION_EDIT: CONFIGURATION,
})


@final
class FixtureChangedError(ValueError):
    def __init__(self, path: PurePosixPath) -> None:
        super().__init__(f"shop no longer has the expected contents in {path}")


def _changed(content: bytes, *, edit: Edit) -> bytes:
    if content.count(edit.before) != 1:
        raise FixtureChangedError(edit.path)
    return content.replace(edit.before, edit.after, 1)


def baseline(
    sources: OrderedMapping[str, bytes],
    *,
    declaration: DataDeclaration,
) -> OrderedMapping[str, bytes]:
    if declaration is DataDeclaration.DECLARED:
        return sources
    path = UNDECLARED.path.as_posix()
    match sources.get(path):
        case None:
            raise FixtureChangedError(UNDECLARED.path)
        case content:
            return FrozenOrderedDict.of(sources) | FrozenOrderedDict((
                path,
                _changed(content, edit=UNDECLARED),
            ))


@effect
async def _write(path: Path, *, content: bytes) -> Ok[None]:
    raised(await (path.parent >> ensured_directory))
    raised(await (content >> write(bytes) >> path))
    return Ok(None)


def _commit(repository: Repository, *, scenario: Scenario) -> Commit:
    index = repository.index
    index.write()
    author = Signature("measurement", "measurement@example.invalid", 1, 0)
    create_commit = repository.create_commit(
        "HEAD",
        author,
        author,
        str(scenario),
        index.write_tree(),
        [] if repository.head_is_unborn else [repository.head.target],
    )
    return Commit(str(create_commit))


def prepare(root: Path, *, sources: OrderedMapping[str, bytes]) -> Repository:
    for name, content in sources.items():
        value(_write(root / name, content=content) > run)
    repository = init_repository(root)
    for source in sources:
        repository.index.add(source)
    _ = _commit(repository, scenario=Scenario.COLD)
    return repository


def _path(edit: Edit) -> str:
    return edit.path.as_posix()


def _replacements(
    root: Path,
    *,
    scenario: Scenario,
    sources: OrderedMapping[str, bytes],
) -> OrderedMapping[str, bytes]:
    if scenario is Scenario.REVERT:
        mapped_path = map(_path, EDITS.values())
        reverted = FrozenOrderedSet.of(mapped_path)
        return FrozenOrderedDict.of_pairs(
            (path, content)
            for path, content in sources.items()
            if path in reverted
        )
    if edit := EDITS.get(scenario):
        original = raised((root / edit.path) >> read(bytes) > run)
        return FrozenOrderedDict((_path(edit), _changed(original, edit=edit)))
    return FrozenOrderedDict()


def advance(
    repository: Repository,
    *,
    scenario: Scenario,
    sources: OrderedMapping[str, bytes],
) -> Commit:
    root = Path(repository.workdir)
    replacements = _replacements(root, scenario=scenario, sources=sources)
    if not replacements:
        return Commit(str(repository.head.target))
    for name, content in replacements.items():
        value(_write(root / name, content=content) > run)
        repository.index.add(name)
    return _commit(repository, scenario=scenario)

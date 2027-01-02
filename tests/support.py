from pathlib import Path
from sys import executable
from typing import Final, Protocol, TypeForm, final
lazy from collections.abc import Iterable

from mcp.client import Client
from pygit2 import Commit, Oid, Repository, Signature, init_repository
from std.codec import Toml, validated
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
)
from std.record import record
from std.result import raised
lazy from mcp_types import CallToolResult, RequestParamsMeta

from librarian.core.digests import Digest, FileDigest, Mode, blob_id
from librarian.core.keys import KEY_FORMAT, NoIndex, Pins, Version
from librarian.core.languages import parser_for
from librarian.core.reaches import ReadAnalysis
from librarian.core.recordings import CaseRecording, ModuleRecording
from librarian.core.scip import IndexerPin
from librarian.core.settings import SettingDigests, config_settings
from librarian.core.symbols import (
    Class,
    Function,
    ParsedSource,
    Position,
    Span,
    SymbolId,
    parse_symbol_id,
    parsed_source,
)
from librarian.core.tree import Directory, File, RepoPath, parse_path
from librarian.core.units import (
    Check,
    Recorded,
    RuleId,
    RuleTool,
    Tool,
    ToolName,
)
lazy from librarian.core.keys import Snapshot
lazy from librarian.core.reaches import UnitKey
lazy from librarian.core.tree import FileTree
lazy from librarian.core.units import Unit

UNRECORDED_BODY: Final = Digest("")
RECORDER: Final = "librarian.shell.interfaces.recorder"
PYTEST_READS: Final = "librarian.shell.interfaces.pytest_reads"
PYTHON: Final = executable
PINS: Final = Pins(
    key_format=KEY_FORMAT,
    librarian=Version("0.1.0"),
    python=None,
    interpreter=None,
    indexers=FrozenList(IndexerPin(name="indexer", version="1")),
    index=NoIndex(),
)
BILLING: Final = '''\
import math

RATE = 0.25


def total(items):
    return sum(i.price for i in items)


class Invoice:
    """An invoice."""

    currency = "SEK"

    def amount(self):
        return total(self.items)

    @property
    def vat(self):
        return self.amount() * RATE
'''


def unit_keys(
    units: Iterable[Unit],
    *,
    snapshot: Snapshot,
) -> FrozenOrderedDict[Unit, UnitKey]:
    analysis = ReadAnalysis(snapshot)
    return analysis.key(units).keys


def sample(file_name: str) -> str:
    return (Path(__file__).parent / file_name).read_text(encoding="utf-8")


def write_file(root: Path, file_name: str, text: str) -> None:
    target = root / file_name
    target.parent.mkdir(parents=True, exist_ok=True)
    _ = target.write_text(text)


@final
@record
class FakeClock:
    now: float = 1_000_000.0

    def __call__(self) -> float:
        return self.now


def init(root: Path) -> None:
    _ = init_repository(root)


def stage(root: Path, *file_names: str) -> None:
    index = Repository(root).index
    for path in file_names:
        index.add(path)
    if not file_names:
        index.add_all()
    index.write()


def commit(root: Path, message: str) -> None:
    repository = Repository(root)
    author = Signature("t", "t@example.com")
    _ = repository.create_commit(
        "HEAD",
        author,
        author,
        message,
        repository.index.write_tree(),
        [] if repository.head_is_unborn else [repository.head.target],
    )


def unrelated_branch(root: Path, name: str) -> None:
    repository = Repository(root)
    author = Signature("t", "t@example.com")
    _ = repository.create_commit(
        f"refs/heads/{name}",
        author,
        author,
        name,
        repository.index.write_tree(),
        list[Oid](),
    )


def add_worktree(root: Path, name: str, path: Path) -> None:
    repository = Repository(root)
    branch = repository.branches.local.create(
        name, repository.head.peel(Commit)
    )
    _ = repository.add_worktree(name, str(path), branch)


async def call_tool(
    client: Client,
    name: str,
    *,
    meta: RequestParamsMeta,
    **arguments: object,
) -> CallToolResult:
    return await client.call_tool(name, arguments, meta=meta)


def entry[K, V](mapping: OrderedMapping[K, V], key: K) -> V:
    value = mapping.get(key)
    assert value is not None
    return value


def symbol(text: str) -> SymbolId:
    parsed = parse_symbol_id(text)
    assert isinstance(parsed, SymbolId)
    return parsed


def symbols(*texts: str) -> FrozenList[SymbolId]:
    return FrozenList.of(map(symbol, texts))


def ran_case(
    test: str,
    *,
    ran: Iterable[SymbolId],
    opened: Iterable[RepoPath] = (),
    body: Digest = UNRECORDED_BODY,
) -> FrozenList[CaseRecording]:
    return FrozenList(
        CaseRecording(
            test=symbol(test),
            case=None,
            body=body,
            symbols=FrozenOrderedSet.of(ran),
            opened=FrozenOrderedSet.of(opened),
        )
    )


def module_ran(
    path_text: str,
    *,
    ran: Iterable[SymbolId] = (),
    opened: Iterable[RepoPath] = (),
    body: Digest = UNRECORDED_BODY,
) -> ModuleRecording:
    return ModuleRecording(
        path=repo_path(path_text),
        body=body,
        symbols=FrozenOrderedSet.of(ran),
        opened=FrozenOrderedSet.of(opened),
    )


def function_named(text: str) -> Function:
    return Function(
        id=symbol(text),
        parent=None,
        span=Span(
            start=Position(line=1, column=0), end=Position(line=2, column=0)
        ),
        name_at=Position(line=1, column=4),
        signature=Digest("signature"),
        body=Digest("body"),
    )


def class_named(text: str) -> Class:
    return Class(
        id=symbol(text),
        parent=None,
        span=Span(
            start=Position(line=1, column=0), end=Position(line=2, column=0)
        ),
        name_at=Position(line=1, column=6),
        signature=Digest("signature"),
        body=Digest("body"),
    )


TESTS: Final = """\
from billing import Invoice


def test_amount():
    assert Invoice().amount() == 0


def helper():
    return 1
"""


def repo_path(text: str) -> RepoPath:
    parsed = parse_path(text)
    assert isinstance(parsed, RepoPath)
    return parsed


def source_of(file_name: str, *, source: bytes) -> ParsedSource:
    parsed = parsed_source(
        repo_path(file_name), source=source, parsers=parser_for
    )
    assert parsed is not None
    return parsed


def tracked_file(tree: FileTree, text: str) -> File:
    found = tree.file(repo_path(text))
    assert isinstance(found, File)
    return found


def tracked_directory(tree: FileTree, text: str) -> Directory:
    found = tree.directory(repo_path(text))
    assert isinstance(found, Directory)
    return found


IMPLICIT_MODULE: Final = "src/pkg/implicit.py"


def regular(text: str) -> FileDigest:
    return FileDigest(content=Digest(text), mode=Mode.REGULAR)


def written(text: str) -> FileDigest:
    return FileDigest(content=blob_id(text.encode()), mode=Mode.REGULAR)


@final
@record
class Answer[T]:
    result: T


class Structured(Protocol):
    @property
    def structured_content(self) -> object: ...


def answer[T](found: Structured, *, schema: TypeForm[Answer[T]]) -> T:
    return raised(validated(found.structured_content, schema)).result


PYTEST: Final = Check(
    tool=Tool(name=ToolName("pytest"), version=Version("1.0.0")),
    rule=RuleTool(id=RuleId("pytest")),
    config=FrozenList(),
    reach=Recorded(),
)


def toml_settings(text: str) -> SettingDigests:
    parsed = raised(Toml.parse(text))
    return config_settings(parsed, content=Digest(text))


def push_head(repository: Repository) -> None:
    branch = repository.head.name
    repository.remotes.add_push("origin", f"{branch}:{branch}")
    [origin] = repository.remotes
    origin.push(origin.push_refspecs)

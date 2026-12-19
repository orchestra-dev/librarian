from dataclasses import replace
from hashlib import sha1
from json import dumps
from typing import Final, final
lazy from collections.abc import Iterator

from pydantic import TypeAdapter, ValidationError
from std.collections import FrozenList, FrozenOrderedSet, grouped
from std.record import record
from std.result import Ok, catching
lazy from std.collections import OrderedSet

from librarian.core.digests import Digest, blob_id
from librarian.core.recordings import (
    CaseName,
    ModuleName,
    case_names,
    module_name,
)
from librarian.shell.wire import Listed, WireId, WirePath
lazy from librarian.core.recordings import (
    CaseRecording,
    ModuleRecording,
    Recording,
)
lazy from librarian.core.symbols import SymbolId
lazy from librarian.core.tree import RepoPath


@final
@record
class WireRunFile:
    path: WirePath
    names: Listed[str]


@final
@record
class WireClosure:
    files: Listed[Digest]


@final
@record
class WireOpened:
    paths: Listed[WirePath]


@final
@record
class WireCaseRun:
    test: WireId
    case: str | None
    body: Digest
    module: Digest
    closure: Digest
    opened: Digest
    noted_at: int

    @property
    def name(self) -> CaseName:
        return CaseName(
            test=self.test, case=self.case, body=self.body, module=self.module
        )


@final
@record
class WireModuleRun:
    path: WirePath
    body: Digest
    closure: Digest
    opened: Digest
    noted_at: int

    @property
    def name(self) -> ModuleName:
        return ModuleName(path=self.path, body=self.body)


RUN_FILE: Final = TypeAdapter(WireRunFile)
CLOSURE: Final = TypeAdapter(WireClosure)
OPENED: Final = TypeAdapter(WireOpened)
CASE: Final = TypeAdapter(WireCaseRun)
MODULE: Final = TypeAdapter(WireModuleRun)
type WireRun = WireCaseRun | WireModuleRun
RUN: Final = TypeAdapter(WireRun)


def _about_names(*names: str | None) -> Digest:
    text = dumps(names)
    return Digest(sha1(text.encode(), usedforsecurity=False).hexdigest())


def about_run(name: CaseName | ModuleName) -> Digest:
    if isinstance(name, CaseName):
        return _about_names(
            "case", str(name.test), name.case, name.body, name.module
        )
    return _about_names("module", str(name.path), name.body)


def _path(symbol: SymbolId) -> RepoPath:
    return symbol.path


def _content(data: bytes) -> tuple[Digest, str]:
    return blob_id(data + b"\n"), data.decode()


def _file_notes(symbols: OrderedSet[SymbolId]) -> Iterator[tuple[Digest, str]]:
    for path, members in grouped(sorted(symbols), by=_path).items():
        file = WireRunFile(
            path=path,
            names=FrozenList(str(symbol.qualname) for symbol in members),
        )
        yield _content(RUN_FILE.dump_json(file))


def opened_note(paths: OrderedSet[RepoPath]) -> tuple[Digest, str]:
    opened = WireOpened(paths=FrozenList(sorted(paths)))
    return _content(OPENED.dump_json(opened))


def _run(
    name: CaseName | ModuleName,
    *,
    ran: CaseRecording | ModuleRecording,
    noted_at: int,
) -> Iterator[tuple[Digest, str]]:
    files = FrozenList(_file_notes(ran.symbols))
    members = WireClosure(files=FrozenList(digest for digest, _ in files))
    closure, symbols = _content(CLOSURE.dump_json(members))
    opened, paths = opened_note(ran.opened)
    yield from files
    yield closure, symbols
    yield opened, paths
    if isinstance(name, CaseName):
        data = CASE.dump_json(
            WireCaseRun(
                test=name.test,
                case=name.case,
                body=name.body,
                module=name.module,
                closure=closure,
                opened=opened,
                noted_at=noted_at,
            )
        )
    else:
        data = MODULE.dump_json(
            WireModuleRun(
                path=name.path,
                body=name.body,
                closure=closure,
                opened=opened,
                noted_at=noted_at,
            )
        )
    yield about_run(name), data.decode()


def run_lines(
    recording: Recording, *, noted_at: int
) -> Iterator[tuple[str, str]]:
    yield from _run(
        module_name(recording.module), ran=recording.module, noted_at=noted_at
    )
    for name, ran in case_names(recording).items():
        yield from _run(name, ran=ran, noted_at=noted_at)


@catching(ValidationError, TypeError, AttributeError)
def _read(text: str) -> WireRun:
    return RUN.validate_json(text)


def read_run(text: str) -> WireRun | None:
    found = _read(text)
    return found.value if isinstance(found, Ok) else None


def _identity(text: str) -> WireRun | str:
    run = read_run(text)
    return replace(run, noted_at=0) if run is not None else text


def fresh_lines(text: str, *, new: OrderedSet[str]) -> Iterator[str]:
    added = new - FrozenOrderedSet(text.splitlines())
    if not text or not added:
        yield from added
        return
    seen = FrozenOrderedSet(map(_identity, text.splitlines()))
    for line in added:
        if _identity(line) not in seen:
            yield line


def _age(text: str) -> int:
    found = read_run(text)
    return found.noted_at if found is not None else 0


def distinct_runs(text: str) -> str:
    lines = text.splitlines()
    if len(lines) <= 1:
        return text
    groups = grouped(lines, by=_identity)
    return "".join(f"{max(same, key=_age)}\n" for same in groups.values())

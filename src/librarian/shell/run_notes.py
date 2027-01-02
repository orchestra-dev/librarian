from hashlib import sha1
from json import dumps
from typing import Final, final
lazy from collections.abc import Iterator

from std.codec import Codec, Json, Tags
from std.collections import FrozenList, FrozenOrderedSet
from std.consumers import grouped
from std.record import amend, record, to
from std.result import Ok, raised
lazy from std.collections import OrderedSet

from librarian.core.digests import Digest, blob_id
from librarian.core.recordings import (
    CaseName,
    ModuleName,
    case_names,
    module_name,
)
from librarian.shell.wire import WireId, WirePath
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
    names: FrozenList[str]


@final
@record
class WireClosure:
    files: FrozenList[Digest]


@final
@record
class WireOpened:
    paths: FrozenList[WirePath]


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


RUN_FILE: Final = Json(WireRunFile, tags=Tags.OMITTED)
CLOSURE: Final = Json(WireClosure, tags=Tags.OMITTED)
OPENED: Final = Json(WireOpened, tags=Tags.OMITTED)
CASE: Final = Json(WireCaseRun, tags=Tags.OMITTED)
MODULE: Final = Json(WireModuleRun, tags=Tags.OMITTED)
type WireRun = WireCaseRun | WireModuleRun
RUN: Final = Json(WireRun, tags=Tags.OMITTED)


def _about_names(*names: str | None) -> Digest:
    text = dumps(names)
    return Digest(sha1(text.encode(), usedforsecurity=False).hexdigest())


def about_run(name: CaseName | ModuleName) -> Digest:
    match name:
        case CaseName():
            return _about_names(
                "case", str(name.test), name.case, name.body, name.module
            )
        case _:
            pass
    return _about_names("module", str(name.path), name.body)


def _path(symbol: SymbolId) -> RepoPath:
    return symbol.path


def _content[T](item: T, *, codec: Codec[str, T]) -> tuple[Digest, str]:
    data = raised(codec.render(item))
    return blob_id(data.encode() + b"\n"), data


def _file_notes(symbols: OrderedSet[SymbolId]) -> Iterator[tuple[Digest, str]]:
    for path, members in (sorted(symbols) ^ grouped(by=_path)).items():
        file = WireRunFile(
            path=path,
            names=FrozenList.of(str(symbol.qualname) for symbol in members),
        )
        yield _content(file, codec=RUN_FILE)


def opened_note(paths: OrderedSet[RepoPath]) -> tuple[Digest, str]:
    opened = WireOpened(paths=FrozenList.of(sorted(paths)))
    return _content(opened, codec=OPENED)


def _run(
    name: CaseName | ModuleName,
    *,
    ran: CaseRecording | ModuleRecording,
    noted_at: int,
) -> Iterator[tuple[Digest, str]]:
    files = FrozenList.of(_file_notes(ran.symbols))
    members = WireClosure(files=FrozenList.of(digest for digest, _ in files))
    closure, symbols = _content(members, codec=CLOSURE)
    opened, paths = opened_note(ran.opened)
    yield from files
    yield closure, symbols
    yield opened, paths
    match name:
        case CaseName():
            data = raised(
                CASE.render(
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
            )
        case _:
            data = raised(
                MODULE.render(
                    WireModuleRun(
                        path=name.path,
                        body=name.body,
                        closure=closure,
                        opened=opened,
                        noted_at=noted_at,
                    )
                )
            )
    yield about_run(name), data


def run_lines(
    recording: Recording,
    *,
    noted_at: int,
) -> Iterator[tuple[str, str]]:
    yield from _run(
        module_name(recording.module), ran=recording.module, noted_at=noted_at
    )
    for name, ran in case_names(recording).items():
        yield from _run(name, ran=ran, noted_at=noted_at)


def read_run(text: str) -> WireRun | None:
    found = RUN.parse(text)
    return found.value if isinstance(found, Ok) else None


def _identity(text: str) -> WireRun | str:
    match read_run(text):
        case WireCaseRun() as run:
            return amend(run, to(WireCaseRun, noted_at=0))
        case WireModuleRun() as run:
            return amend(run, to(WireModuleRun, noted_at=0))
        case None:
            return text


def fresh_lines(text: str, *, new: OrderedSet[str]) -> Iterator[str]:
    added = new - FrozenOrderedSet.of(text.splitlines())
    if not text or not added:
        yield from added
        return
    mapped_identity = map(_identity, text.splitlines())
    seen = FrozenOrderedSet.of(mapped_identity)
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
    groups = lines ^ grouped(by=_identity)
    return "".join(f"{max(same, key=_age)}\n" for same in groups.values())

from itertools import chain
from typing import final
lazy from collections.abc import Callable, Iterable, Iterator

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
)
from std.consumers import grouped
from std.record import record
from std.result import Ok
lazy from std.collections import OrderedMapping, OrderedSet

from librarian.core.digests import Digest, blob_id
from librarian.core.recordings import CaseName, ModuleName
from librarian.core.symbols import TOPLEVEL, SymbolId, body_of, extract
from librarian.shell.run_notes import (
    CLOSURE,
    OPENED,
    RUN_FILE,
    about_run,
    read_run,
)
lazy from librarian.core.tree import RepoPath
lazy from librarian.shell.run_notes import WireRun

type RunName = CaseName | ModuleName
type Versions = Callable[[RepoPath], Iterable[bytes]]


def _path(name: RunName) -> RepoPath:
    return name.test.path if isinstance(name, CaseName) else name.path


def _matches(
    path: RepoPath,
    *,
    data: bytes,
    wanted: OrderedSet[RunName],
) -> Iterator[RunName]:
    symbols = extract(path, source=data)
    match symbols.get(SymbolId(path=path, qualname=TOPLEVEL)):
        case None:
            return
        case module:
            body = body_of(module)
    for name in wanted:
        match name:
            case ModuleName() if name.body == body:
                yield name
            case CaseName() if (
                name.module == body
                and (test := symbols.get(name.test)) is not None
                and body_of(test) == name.body
            ):
                yield name
            case _:
                pass


def _missing(
    names: Iterable[RunName],
    *,
    versions: Versions,
) -> Iterator[RunName]:
    for path, candidates in (names ^ grouped(by=_path)).items():
        wanted = FrozenOrderedSet.of(candidates)
        matched = FrozenOrderedSet.of(
            found
            for data in versions(path)
            for found in _matches(path, data=data, wanted=wanted)
        )
        yield from wanted - matched


@final
@record
class _Row:
    about: str
    text: str
    run: WireRun | None


def _rows(notes: OrderedMapping[str, str]) -> Iterator[_Row]:
    for about, text in notes.items():
        if blob_id(text.encode()) != about:
            for line in text.splitlines(keepends=True):
                yield _Row(about=about, text=line, run=read_run(line))


def _old(row: _Row, *, before: int) -> bool:
    run = row.run
    return (
        run is not None
        and run.noted_at < before
        and about_run(run.name) == row.about
    )


def _references(
    rows: Iterable[_Row],
    *,
    content: OrderedMapping[str, str],
) -> OrderedSet[Digest]:
    roots = FrozenOrderedSet.of(
        ref
        for row in rows
        if (run := row.run) is not None
        for ref in (run.opened, run.closure)
    )
    return roots | FrozenOrderedSet.of(
        file
        for digest in roots
        if (text := content.get(digest)) is not None
        and isinstance(parsed := CLOSURE.parse(text), Ok)
        for file in parsed.value.files
    )


def _payload(text: str) -> bool:
    return any(
        isinstance(wire.parse(text), Ok) for wire in (CLOSURE, OPENED, RUN_FILE)
    )


def _subject(row: _Row) -> str:
    return row.about


def retained(
    notes: OrderedMapping[str, str],
    *,
    before: int,
    versions: Versions,
) -> OrderedMapping[str, str]:
    rows = FrozenList.of(_rows(notes))
    old = FrozenList.of(row for row in rows if _old(row, before=before))
    missing = FrozenOrderedSet.of(
        _missing(
            (row.run.name for row in old if row.run is not None),
            versions=versions,
        )
    )
    if not missing:
        return notes
    removed = FrozenOrderedSet.of(
        row for row in old if row.run is not None and row.run.name in missing
    )
    kept = FrozenList.of(row for row in rows if row not in removed)
    discarded = _references(removed, content=notes) - _references(
        kept, content=notes
    )
    subjects = FrozenOrderedSet.of(row.about for row in rows)
    return FrozenOrderedDict.of_pairs(
        chain(
            (
                (about, text)
                for about, text in notes.items()
                if about not in subjects
                and (about not in discarded or not _payload(text))
            ),
            (
                (about, "".join(row.text for row in same))
                for about, same in (kept ^ grouped(by=_subject)).items()
            ),
        )
    )

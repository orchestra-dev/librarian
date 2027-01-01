from operator import attrgetter
from typing import assert_never, final
lazy from pathlib import PurePosixPath

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
)
from std.record import record

from librarian.core.symbols import (
    SymbolId,
    body_of,
    extract,
    scope_of,
    signature_of,
)
lazy from librarian.core.symbols import Symbol
lazy from librarian.core.tree import RepoPath


@final
@record
class StagedFile:
    path: PurePosixPath
    old: bytes | None
    new: bytes | None


@final
@record
class SymbolAdded:
    symbol_id: SymbolId
    parent: SymbolId


@final
@record
class SymbolRemoved:
    symbol_id: SymbolId
    parent: SymbolId


@final
@record
class SignatureChanged:
    symbol_id: SymbolId
    parent: SymbolId


@final
@record
class BodyChanged:
    symbol_id: SymbolId
    parent: SymbolId


type Change = SymbolAdded | SymbolRemoved | SignatureChanged | BodyChanged


def change_label(change: Change) -> str:
    match change:
        case SymbolAdded():
            return "added"
        case SymbolRemoved():
            return "removed"
        case SignatureChanged():
            return "signature"
        case BodyChanged():
            return "body"
        case _:
            assert_never(change)


def change_line(change: Change) -> str:
    return f"{change_label(change):<9} {change.symbol_id}"


def _modified(sid: SymbolId, *, before: Symbol, after: Symbol) -> Change | None:
    parent = scope_of(after)
    if signature_of(before) != signature_of(after):
        return SignatureChanged(symbol_id=sid, parent=parent)
    if body_of(before) != body_of(after):
        return BodyChanged(symbol_id=sid, parent=parent)
    return None


def _change(
    sid: SymbolId,
    *,
    before: Symbol | None,
    after: Symbol | None,
) -> Change | None:
    match before, after:
        case None, None:
            return None
        case None, added:
            return SymbolAdded(symbol_id=sid, parent=scope_of(added))
        case removed, None:
            return SymbolRemoved(symbol_id=sid, parent=scope_of(removed))
        case _, _:
            return _modified(sid, before=before, after=after)


def diff_symbols[O: Symbol, N: Symbol](
    old: OrderedMapping[SymbolId, O],
    *,
    new: OrderedMapping[SymbolId, N],
) -> FrozenList[Change]:
    changes = (
        _change(sid, before=old.get(sid), after=new.get(sid))
        for sid in FrozenOrderedSet(*new, *old)
    )
    ordered = sorted(
        (change for change in changes if change is not None),
        key=attrgetter("symbol_id"),
    )
    return FrozenList.of(ordered)


def source_symbols(
    path: RepoPath,
    *,
    source: bytes | None,
) -> OrderedMapping[SymbolId, Symbol]:
    return (
        extract(path, source=source)
        if source is not None
        else FrozenOrderedDict()
    )

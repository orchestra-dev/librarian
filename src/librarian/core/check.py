from enum import Enum, auto
from itertools import chain
from typing import Final, assert_never, final

from std.collections import (
    FrozenList,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
)
from std.record import amend, record, to

from librarian.core.claims import Edit, Module, Terms, describe
from librarian.core.diff import (
    BodyChanged,
    Change,
    SignatureChanged,
    SymbolAdded,
    SymbolRemoved,
    diff_symbols,
    source_symbols,
)
from librarian.core.holds import Aspect, Auto, Stated
from librarian.core.settings import Setting, changed_settings
from librarian.core.symbols import File, TopLevel, scope_of
from librarian.core.tree import classify
lazy from librarian.core.claims import ClaimResult, Held, Target
lazy from librarian.core.holds import Conflict
lazy from librarian.core.settings import SettingDigests
lazy from librarian.core.symbols import Symbol, SymbolId
lazy from librarian.core.tree import RepoPath

BLOCKED: Final = (
    "Librarian blocked this edit: it clashes with another agent's hold."
)


def renewable(held: Held) -> bool:
    match held.terms.intent:
        case Auto():
            return False
        case Stated():
            return True
        case _:
            assert_never(held.terms.intent)


OPTIONS: Final = "Options: leave these symbols alone and do the rest of your task, wait and retry later, or ask the holder via the Conductor. A body change clashes only with another write of that body or its signature, and a new function only with the same name or a signature change of its class."


class DecisionStatus(Enum):
    ALLOWED = auto()
    BLOCKED = auto()


@final
@record
class Decision:
    status: DecisionStatus
    changes: FrozenList[Change]
    conflicts: FrozenList[Conflict]
    message: str

    @property
    def allowed(self) -> bool:
        return self.status is DecisionStatus.ALLOWED


@final
@record
class Proposed:
    changes: FrozenList[Change]
    edits: FrozenOrderedSet[Edit]

    def automatic(self) -> Terms:
        return Terms(edits=self.edits, reads=FrozenList(), intent=Auto())


def _scope(
    symbol: Symbol,
    *,
    symbols: OrderedMapping[SymbolId, Symbol],
) -> Target:
    match symbols.get(scope_of(symbol)):
        case None:
            return Module(path=symbol.id.path)
        case parent:
            return parent


def _outline(symbol: Symbol) -> Aspect:
    match symbol:
        case TopLevel() | File():
            return Aspect.BODY
        case _:
            return Aspect.SIGNATURE


def required(
    change: Change,
    *,
    before: OrderedMapping[SymbolId, Symbol],
    after: OrderedMapping[SymbolId, Symbol],
) -> FrozenList[Edit]:
    match (change, before.get(change.symbol_id), after.get(change.symbol_id)):
        case SymbolAdded(), _, added if added is not None:
            return FrozenList(
                Edit(
                    target=_scope(added, symbols=after), aspect=Aspect.MEMBERS
                ),
                Edit(target=added, aspect=_outline(added)),
            )
        case SymbolRemoved(), removed, _ if removed is not None:
            return FrozenList(Edit(target=removed, aspect=_outline(removed)))
        case SignatureChanged(), _, changed if changed is not None:
            return FrozenList(Edit(target=changed, aspect=Aspect.SIGNATURE))
        case BodyChanged(), _, changed if changed is not None:
            return FrozenList(Edit(target=changed, aspect=Aspect.BODY))
        case _:
            return FrozenList()


def proposed(
    path: RepoPath,
    *,
    old: bytes | None,
    new: bytes | None,
) -> Proposed:
    before, after = (
        source_symbols(path, source=old),
        source_symbols(path, source=new),
    )
    changes = diff_symbols(before, new=after)
    return Proposed(
        changes=changes,
        edits=FrozenOrderedSet.of(
            edit
            for change in changes
            for edit in required(change, before=before, after=after)
        ),
    )


def config_proposed(
    proposal: Proposed,
    *,
    path: RepoPath,
    before: SettingDigests,
    after: SettingDigests,
) -> Proposed:
    return amend(
        proposal,
        to(
            Proposed,
            edits=FrozenOrderedSet.of(
                Edit(
                    target=Setting(file=classify(path), path=key),
                    aspect=Aspect.BODY,
                )
                for key in changed_settings(before, after=after)
            ),
        ),
    )


def combined(parts: OrderedSequence[Proposed]) -> Proposed:
    return Proposed(
        changes=FrozenList.of(
            chain.from_iterable(part.changes for part in parts)
        ),
        edits=FrozenOrderedSet.of(
            chain.from_iterable(part.edits for part in parts)
        ),
    )


def decide(
    changes: OrderedSequence[Change],
    *,
    result: ClaimResult,
) -> Decision:
    if result.ok:
        return Decision(
            status=DecisionStatus.ALLOWED,
            changes=FrozenList.of(changes),
            conflicts=FrozenList(),
            message="",
        )
    message = (
        f"Librarian: {result.error}"
        if result.error is not None
        else format_conflicts(result.conflicts)
    )
    return Decision(
        status=DecisionStatus.BLOCKED,
        changes=FrozenList.of(changes),
        conflicts=result.conflicts,
        message=message,
    )


def format_conflicts(conflicts: OrderedSequence[Conflict]) -> str:
    return "\n".join((
        BLOCKED,
        *(f"  - {describe(conflict)}" for conflict in conflicts),
        OPTIONS,
    ))

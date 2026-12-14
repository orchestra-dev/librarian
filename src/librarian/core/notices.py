from typing import final
lazy from collections.abc import Sequence

from std.collections import FrozenList, FrozenOrderedSet
from std.record import record
lazy from std.collections import OrderedSet

from librarian.core.claims import Terms, claim_of, hold_of, owns, part_of
from librarian.core.holds import Auto, drifted, fingerprint, touched, written
lazy from librarian.core.claims import Edit, Held, Owner
lazy from librarian.core.holds import (
    AgentName,
    Commit,
    HoldId,
    WorktreeRoot,
    Written,
)
lazy from librarian.core.keys import Key, Snapshot


@final
@record
class Message:
    hold: HoldId
    agent: AgentName
    text: str


@final
@record
class Notice:
    id: int
    hold: HoldId
    agent: AgentName
    message: str


@final
@record
class Rebased:
    hold: HoldId
    fingerprint: Key
    base: Commit | None


@final
@record
class Drift:
    messages: FrozenList[Message]
    rebased: FrozenList[Rebased]


def _named(written: Written) -> str:
    return f"the {part_of(written.subject, aspect=written.aspect)} of {written.subject}"


def committed(author: AgentName, *, touched: OrderedSet[Written]) -> str:
    return f"{author} changed " + "; ".join(map(_named, touched))


def moved(head: Commit | None) -> str:
    return f"HEAD moved to {head}"


def _message(cause: str, *, held: Held) -> Message:
    return Message(
        hold=held.id,
        agent=held.agent,
        text=f"{cause}. Your hold {held.id} reads what changed: re-read it before relying on the old contract.",
    )


def _rebased(held: Held, *, session: Snapshot, base: Commit | None) -> Rebased:
    return Rebased(
        hold=held.id,
        fingerprint=fingerprint(
            hold_of(held, tree=session.tree).claim, session=session
        ),
        base=base,
    )


@final
@record
class AgentAt:
    agent: AgentName
    worktree: WorktreeRoot


@final
@record
class Author:
    agent: AgentName
    owner: Owner
    worktree: WorktreeRoot


def _behind(held: Held, *, holder: AgentAt, head: Commit | None) -> bool:
    return (
        held.agent == holder.agent
        and held.worktree == holder.worktree
        and held.base != head
    )


def _touched_by(
    held: Held, *, writes: OrderedSet[Written], session: Snapshot
) -> FrozenOrderedSet[Written]:
    tree = session.tree
    return touched(
        hold_of(held, tree=tree).claim,
        writes=writes,
        tree=tree,
        graph=session.graph,
    )


def by_others(
    live: Sequence[Held],
    *,
    author: Author,
    edits: Sequence[Edit],
    session: Snapshot,
    base: Commit | None,
) -> Drift:
    tree = session.tree
    commit = claim_of(
        author.agent,
        terms=Terms(edits=FrozenList(edits), reads=FrozenList(), intent=Auto()),
        tree=tree,
    )
    writes = written(commit, tree=tree, graph=session.graph)
    return Drift(
        messages=FrozenList(
            _message(committed(author.agent, touched=found), held=held)
            for held in live
            if not owns(author.owner, held=held)
            and (found := _touched_by(held, writes=writes, session=session))
        ),
        rebased=FrozenList(
            _rebased(held, session=session, base=base)
            for held in live
            if held.worktree == author.worktree
        ),
    )


def since_base(
    live: Sequence[Held],
    *,
    holder: AgentAt,
    session: Snapshot,
    head: Commit | None,
) -> Drift:
    considered = FrozenList(
        held for held in live if _behind(held, holder=holder, head=head)
    )
    return Drift(
        messages=FrozenList(
            _message(moved(head), held=held)
            for held in considered
            if drifted(hold_of(held, tree=session.tree), session=session)
        ),
        rebased=FrozenList(
            _rebased(held, session=session, base=head) for held in considered
        ),
    )

from typing import final
lazy from collections.abc import Iterable

from std.collections import FrozenList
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


def _rebased(held: Held, *, snapshot: Snapshot, base: Commit | None) -> Rebased:
    return Rebased(
        hold=held.id,
        fingerprint=fingerprint(
            hold_of(held, tree=snapshot.tree).claim, snapshot=snapshot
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
    held: Held, *, writes: OrderedSet[Written], snapshot: Snapshot
) -> OrderedSet[Written]:
    tree = snapshot.tree
    return touched(
        hold_of(held, tree=tree).claim,
        writes=writes,
        tree=tree,
        graph=snapshot.graph,
    )


def by_others(
    live: Iterable[Held],
    *,
    author: Author,
    edits: Iterable[Edit],
    snapshot: Snapshot,
    base: Commit | None,
) -> Drift:
    tree = snapshot.tree
    commit = claim_of(
        author.agent,
        terms=Terms(edits=FrozenList(edits), reads=FrozenList(), intent=Auto()),
        tree=tree,
    )
    writes = written(commit, tree=tree, graph=snapshot.graph)
    listed = FrozenList(live)
    return Drift(
        messages=FrozenList(
            _message(committed(author.agent, touched=found), held=held)
            for held in listed
            if not owns(author.owner, held=held)
            and (found := _touched_by(held, writes=writes, snapshot=snapshot))
        ),
        rebased=FrozenList(
            _rebased(held, snapshot=snapshot, base=base)
            for held in listed
            if held.worktree == author.worktree
        ),
    )


def since_base(
    live: Iterable[Held],
    *,
    holder: AgentAt,
    snapshot: Snapshot,
    head: Commit | None,
) -> Drift:
    considered = FrozenList(
        held for held in live if _behind(held, holder=holder, head=head)
    )
    return Drift(
        messages=FrozenList(
            _message(moved(head), held=held)
            for held in considered
            if drifted(hold_of(held, tree=snapshot.tree), snapshot=snapshot)
        ),
        rebased=FrozenList(
            _rebased(held, snapshot=snapshot, base=head) for held in considered
        ),
    )

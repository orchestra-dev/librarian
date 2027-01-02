from typing import final
lazy from collections.abc import Iterable

from std.collections import FrozenList
from std.record import record
lazy from std.collections import OrderedSet

from librarian.core.claims import Terms, claim_of, hold_of, owns, part_of
from librarian.core.holds import drifted, fingerprint, touched, written
lazy from librarian.core.agents import AgentName
lazy from librarian.core.claims import Held, Owner
lazy from librarian.core.holds import (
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
    head: Commit | None

    def behind(self, held: Held) -> bool:
        return (
            held.agent == self.agent
            and held.worktree == self.worktree
            and held.base != self.head
        )

    def since_base(self, live: Iterable[Held], *, snapshot: Snapshot) -> Drift:
        considered = FrozenList.of(filter(self.behind, live))
        return Drift(
            messages=FrozenList.of(
                _message(moved(self.head), held=held)
                for held in considered
                if drifted(hold_of(held, tree=snapshot.tree), snapshot=snapshot)
            ),
            rebased=FrozenList.of(
                _rebased(held, snapshot=snapshot, base=self.head)
                for held in considered
            ),
        )


@final
@record
class Author:
    agent: AgentName
    owner: Owner
    worktree: WorktreeRoot
    base: Commit | None


def _touched_by(
    held: Held,
    *,
    writes: OrderedSet[Written],
    snapshot: Snapshot,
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
    terms: Terms,
    snapshot: Snapshot,
) -> Drift:
    tree = snapshot.tree
    commit = claim_of(
        author.agent,
        terms=terms,
        tree=tree,
    )
    writes = written(commit, tree=tree, graph=snapshot.graph)
    listed = FrozenList.of(live)
    return Drift(
        messages=FrozenList.of(
            _message(committed(author.agent, touched=found), held=held)
            for held in listed
            if not owns(author.owner, held=held)
            and (found := _touched_by(held, writes=writes, snapshot=snapshot))
        ),
        rebased=FrozenList.of(
            _rebased(held, snapshot=snapshot, base=author.base)
            for held in listed
            if held.worktree == author.worktree
        ),
    )

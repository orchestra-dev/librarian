from typing import Final

import pytest
from std.collections import FrozenList, FrozenOrderedSet
from std.record import amend, to

from librarian.core.agents import (
    AgentName,
    Named,
    Session,
    SessionId,
    Subagent,
    identity,
    name_of,
)
from librarian.core.claims import Held, Terms, owner_of, owns
from librarian.core.holds import HoldId, Stated, WorktreeRoot
from librarian.core.keys import Key

S: Final = SessionId("s")
HERE: Final = WorktreeRoot("/repo")
THERE: Final = WorktreeRoot("/lane")
LANE: Final = Subagent(session=S, agent="x")
HELD: Final = Held(
    id=HoldId(1),
    holder=LANE,
    terms=Terms(
        edits=FrozenOrderedSet(), reads=FrozenList(), intent=Stated(text="")
    ),
    fingerprint=Key("k"),
    base=None,
    worktree=HERE,
    expires_at=0.0,
)


def test_librarian_agent_wins_then_the_subagent_then_the_session() -> None:
    assert identity(named="a", session="s", agent="x") == Named(
        name=AgentName("a")
    )
    assert identity(named=None, session="s", agent="x") == LANE
    assert identity(named="", session="s", agent="") == Session(id=S)
    assert identity(named=None, session=None, agent="x") is None


@pytest.mark.parametrize(
    ("agent", "name"),
    FrozenList((
        (Named(name=AgentName("a")), "a"),
        (Session(id=S), "s"),
        (LANE, "s/x"),
    )),
)
def test_a_name_joins_the_session_and_the_subagent(
    agent: Named | Session | Subagent,
    name: str,
) -> None:
    assert name_of(agent) == name


@pytest.mark.parametrize("committer", FrozenList((Session(id=S), LANE)))
def test_a_session_owns_its_subagents_holds_in_its_worktree_only(
    committer: Session | Subagent,
) -> None:
    owner = owner_of(committer, worktree=HERE)
    assert owns(owner, held=HELD)
    assert not owns(owner, held=amend(HELD, to(Held, worktree=THERE)))
    assert not owns(
        owner,
        held=amend(
            HELD, to(Held, holder=Subagent(session=SessionId("t"), agent="x"))
        ),
    )
    assert not owns(
        owner, held=amend(HELD, to(Held, holder=Named(name=AgentName("s"))))
    )
    assert owns(
        owner,
        held=amend(
            HELD, to(Held, holder=Named(name=AgentName("issue"), session=S))
        ),
    )


def test_a_named_committer_owns_its_named_holds_anywhere() -> None:
    owner = owner_of(Named(name=AgentName("s/x")), worktree=THERE)
    assert owns(owner, held=HELD)
    assert not owns(owner, held=amend(HELD, to(Held, holder=Session(id=S))))

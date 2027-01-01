from typing import Final

from std.collections import FrozenList, FrozenOrderedSet, OrderedSequence
from std.record import amend, to

from librarian.core.agents import AgentName
from librarian.core.check import (
    BLOCKED,
    OPTIONS,
    Decision,
    DecisionStatus,
    Proposed,
    combined,
    decide,
    format_conflicts,
    proposed,
)
from librarian.core.claims import (
    ClaimResult,
    Edit,
    Module,
    describe,
    target_subject,
)
from librarian.core.diff import BodyChanged
from librarian.core.holds import (
    Agent,
    Aspect,
    Auto,
    BothWrite,
    Claim,
    Hold,
    HoldId,
    Stated,
    Written,
)
from librarian.core.keys import Key
from librarian.core.notices import committed
from tests.support import repo_path, symbol

A: Final = repo_path("a.py")
F: Final = symbol("a.py::f")
SCOPE: Final = symbol("a.py::")
SOURCE: Final = b"def f():\n    return 1\n\n\nclass C:\n    def m(self):\n        return 1\n"
OTHER: Final = Hold(
    id=HoldId(1),
    claim=Claim(
        holder=Agent(name=AgentName("other")),
        writes=FrozenList(),
        reads=FrozenList(),
        intent=Stated(text="fix"),
    ),
    fingerprint=Key("k"),
    base=None,
)


def _edits(new: bytes) -> OrderedSequence[tuple[str, Aspect]]:
    return FrozenList(
        (str(target_subject(edit.target)), edit.aspect)
        for edit in proposed(A, old=SOURCE, new=new).edits
    )


def test_a_body_change_needs_a_body_write() -> None:
    assert _edits(
        SOURCE.replace(b"return 1\n\n", b"return 2\n\n", 1)
    ) == FrozenList((("a.py::f", Aspect.BODY),))


def test_a_signature_change_needs_a_signature_write() -> None:
    assert _edits(SOURCE.replace(b"def f():", b"def f(x):")) == FrozenList((
        ("a.py::f", Aspect.SIGNATURE),
    ))


def test_a_removal_needs_a_signature_write() -> None:
    assert _edits(
        SOURCE.replace(b"def f():\n    return 1\n\n\n", b"")
    ) == FrozenList((("a.py::f", Aspect.SIGNATURE),))


def test_an_addition_needs_its_scope_members_and_its_signature() -> None:
    top = SOURCE + b"\n\ndef g():\n    pass\n"
    assert _edits(top) == FrozenList((
        ("a.py::", Aspect.MEMBERS),
        ("a.py::g", Aspect.SIGNATURE),
    ))
    method = SOURCE + b"\n    def n(self):\n        pass\n"
    assert _edits(method) == FrozenList((
        ("a.py::C", Aspect.MEMBERS),
        ("a.py::C.n", Aspect.SIGNATURE),
    ))


def test_a_new_file_needs_its_module_members_and_its_body() -> None:
    notes = repo_path("notes.yaml")
    assert FrozenList(
        (str(target_subject(edit.target)), edit.aspect)
        for edit in proposed(notes, old=None, new=b"a: 1\n").edits
    ) == FrozenList((
        ("notes.yaml::", Aspect.MEMBERS),
        ("notes.yaml::*", Aspect.BODY),
    ))


def test_an_unchanged_source_proposes_nothing() -> None:
    assert proposed(A, old=SOURCE, new=SOURCE) == Proposed(
        changes=FrozenList(), edits=FrozenOrderedSet()
    )


def test_combined_proposals_keep_each_edit_once() -> None:
    edit = Edit(target=Module(path=A), aspect=Aspect.MEMBERS)
    change = BodyChanged(symbol_id=F, parent=SCOPE)
    part = Proposed(
        changes=FrozenList((change,)), edits=FrozenOrderedSet((edit,))
    )
    assert combined(FrozenList((part, part))) == Proposed(
        changes=FrozenList((change, change)), edits=FrozenOrderedSet((edit,))
    )


def test_a_granted_claim_allows_the_changes() -> None:
    changes = FrozenList((BodyChanged(symbol_id=F, parent=SCOPE),))
    decision = decide(
        changes,
        result=ClaimResult(
            granted=FrozenList(), conflicts=FrozenList(), error=None
        ),
    )
    assert decision == Decision(
        status=DecisionStatus.ALLOWED,
        changes=changes,
        conflicts=FrozenList(),
        message="",
    )


def test_an_error_blocks_with_the_error() -> None:
    decision = decide(
        FrozenList(),
        result=ClaimResult(
            granted=FrozenList(), conflicts=FrozenList(), error="cap reached"
        ),
    )
    assert decision == Decision(
        status=DecisionStatus.BLOCKED,
        changes=FrozenList(),
        conflicts=FrozenList(),
        message="Librarian: cap reached",
    )


def test_conflicts_block_with_each_holder_listed() -> None:
    changes = FrozenList((BodyChanged(symbol_id=F, parent=SCOPE),))
    conflicts = FrozenList((
        BothWrite(hold=OTHER, subject=F, wanted=Aspect.BODY, held=Aspect.BODY),
    ))
    decision = decide(
        changes,
        result=ClaimResult(
            granted=FrozenList(), conflicts=conflicts, error=None
        ),
    )
    assert decision == Decision(
        status=DecisionStatus.BLOCKED,
        changes=changes,
        conflicts=conflicts,
        message=format_conflicts(conflicts),
    )
    assert (
        format_conflicts(conflicts)
        == f"{BLOCKED}\n  - a.py::f: you write its body, other writes its body (intent: 'fix')\n{OPTIONS}"
    )


def test_a_conflict_with_a_hook_hold_names_the_hook() -> None:
    hooked = amend(
        OTHER, to(Hold, claim=amend(OTHER.claim, to(Claim, intent=Auto())))
    )
    assert describe(
        BothWrite(hold=hooked, subject=F, wanted=Aspect.BODY, held=Aspect.BODY)
    ) == (
        "a.py::f: you write its body, other writes its body (taken by the write hook)"
    )


def test_a_commit_names_what_it_changed() -> None:
    touched = FrozenOrderedSet((
        Written(subject=F, aspect=Aspect.BODY),
        Written(subject=F, aspect=Aspect.SIGNATURE),
    ))
    assert committed(AgentName("me"), touched=touched) == (
        f"me changed the body of {F}; the signature of {F}"
    )

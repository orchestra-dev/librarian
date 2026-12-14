from typing import Final
lazy from collections.abc import Mapping

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet

from librarian.core.components import NO_MEMO, Merkle, merkle
from librarian.core.keys import Key

LINKS: Final = FrozenOrderedDict[str, FrozenOrderedSet[str]]((
    ("test", FrozenOrderedSet(("caller",))),
    ("caller", FrozenOrderedSet(("edited", "leaf"))),
    ("edited", FrozenOrderedSet(("cycle",))),
    ("cycle", FrozenOrderedSet(("edited", "leaf"))),
    ("other", FrozenOrderedSet(("leaf",))),
    ("leaf", FrozenOrderedSet[str]()),
))
BODIES: Final = FrozenOrderedDict[str, str](
    (name, f"{name}:1") for name in LINKS
)


EVERY: Final = FrozenList(LINKS)


def _digested(
    bodies: Mapping[str, str],
    *,
    starts: FrozenList[str] = EVERY,
    previous: FrozenOrderedDict[str, Key] = NO_MEMO,
) -> Merkle[str]:
    return merkle(
        starts,
        links=LINKS.__getitem__,
        own=bodies.__getitem__,
        previous=previous,
    )


def _components(found: Merkle[str]) -> FrozenOrderedSet[FrozenOrderedSet[str]]:
    return FrozenOrderedSet(
        FrozenOrderedSet(sorted(each)) for each in found.hashed
    )


def test_editing_one_node_redigests_only_the_components_above_it() -> None:
    before = _digested(BODIES)
    edited = BODIES | FrozenOrderedDict[str, str]((("edited", "edited:2"),))
    after = _digested(edited, previous=before.memo)
    assert _components(after) == FrozenOrderedSet((
        FrozenOrderedSet(("cycle", "edited")),
        FrozenOrderedSet(("caller",)),
        FrozenOrderedSet(("test",)),
    ))
    changed = FrozenOrderedSet(
        node
        for node, digest in after.digests.items()
        if before.digests[node] != digest
    )
    assert changed == FrozenOrderedSet(("test", "caller", "edited", "cycle"))


def test_an_unchanged_graph_redigests_nothing() -> None:
    before = _digested(BODIES)
    assert not _digested(BODIES, previous=before.memo).hashed


def test_a_cycle_shares_one_digest() -> None:
    found = _digested(BODIES).digests
    assert found["edited"] == found["cycle"]
    assert found["caller"] != found["edited"]


def test_digests_do_not_depend_on_where_the_walk_starts() -> None:
    forward = _digested(BODIES).digests
    backward = _digested(BODIES, starts=FrozenList(reversed(LINKS))).digests
    assert all(backward[node] == digest for node, digest in forward.items())


def test_a_walk_digests_only_what_its_starts_reach() -> None:
    found = _digested(BODIES, starts=FrozenList(("other",)))
    assert FrozenOrderedSet(found.digests) == FrozenOrderedSet((
        "other",
        "leaf",
    ))

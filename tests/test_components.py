from typing import Final

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
)

from librarian.core.components import merkle, versions
from librarian.core.keys import Key

LINKS: Final = FrozenOrderedDict[str, FrozenOrderedSet[str]](
    ("test", FrozenOrderedSet("caller")),
    ("caller", FrozenOrderedSet("edited", "leaf")),
    ("edited", FrozenOrderedSet("cycle")),
    ("cycle", FrozenOrderedSet("edited", "leaf")),
    ("other", FrozenOrderedSet("leaf")),
    ("leaf", FrozenOrderedSet[str]()),
)
BODIES: Final = FrozenOrderedDict[str, str].of_pairs(
    (name, f"{name}:1") for name in LINKS
)


EVERY: Final = FrozenList.of(LINKS)


def _digested(
    bodies: OrderedMapping[str, str],
    *,
    starts: OrderedSequence[str] = EVERY,
) -> OrderedMapping[str, Key]:
    return merkle(starts, edges=LINKS, owns=bodies)


def test_editing_one_node_changes_only_the_digests_above_it() -> None:
    before = _digested(BODIES)
    edited = BODIES | FrozenOrderedDict[str, str](("edited", "edited:2"))
    after = _digested(edited)
    changed = FrozenOrderedSet.of(
        node for node, digest in after.items() if before.get(node) != digest
    )
    assert changed == FrozenOrderedSet("test", "caller", "edited", "cycle")


def test_a_cycle_shares_one_digest() -> None:
    found = _digested(BODIES)
    assert found.get("edited") == found.get("cycle")
    assert found.get("caller") != found.get("edited")


def test_digests_do_not_depend_on_where_the_walk_starts() -> None:
    forward = _digested(BODIES)
    starts = FrozenList.of(reversed(LINKS))
    backward = _digested(BODIES, starts=starts)
    assert backward == forward


def test_a_walk_digests_only_what_its_starts_reach() -> None:
    found = _digested(BODIES, starts=FrozenList("other"))
    assert FrozenOrderedSet.of(found) == FrozenOrderedSet("other", "leaf")


DEEP: Final = 5000


def _symbol(depth: int) -> str:
    return f"symbol{depth}"


def test_a_chain_deeper_than_the_stack_digests_every_symbol() -> None:
    chain = FrozenOrderedDict.of_pairs(
        (
            _symbol(depth),
            FrozenOrderedSet.of(
                _symbol(callee) for callee in range(depth + 1, DEEP)[:1]
            ),
        )
        for depth in range(DEEP)
    )
    found = merkle(
        FrozenList(_symbol(0)),
        edges=chain,
        owns=FrozenOrderedDict.of_pairs((name, name) for name in chain),
    )
    unique_values = FrozenOrderedSet.of(found.values())
    assert len(unique_values) == DEEP


def test_a_body_edit_reuses_the_untouched_branch_of_a_cycle() -> None:
    before = versions(LINKS, owns=BODIES)
    edited = BODIES | FrozenOrderedDict[str, str](("edited", "edited:2"))
    after = versions(LINKS, owns=edited, previous=before)
    assert after.digests == _digested(edited)
    assert before.digests == _digested(BODIES)
    assert after.callers is before.callers
    assert after.digests.get("leaf") is before.digests.get("leaf")
    assert after.digests.get("other") is before.digests.get("other")
    assert versions(LINKS, owns=edited, previous=after) is after


def test_splitting_and_rejoining_a_cycle_matches_fresh_components() -> None:
    before = versions(LINKS, owns=BODIES)
    broken = LINKS | FrozenOrderedDict[str, FrozenOrderedSet[str]]((
        "cycle",
        FrozenOrderedSet("leaf"),
    ))
    split = versions(broken, owns=BODIES, previous=before)
    assert split.digests == merkle(EVERY, edges=broken, owns=BODIES)
    assert split.digests.get("edited") != split.digests.get("cycle")
    assert versions(LINKS, owns=BODIES, previous=split) == before


def test_a_redirect_replaces_the_old_closure_and_tracks_implicit_leaves() -> (
    None
):
    before = versions(LINKS, owns=BODIES)
    moved = FrozenOrderedDict[str, FrozenOrderedSet[str]]((
        "test",
        FrozenOrderedSet("new"),
    ))
    after = versions(moved, owns=BODIES, previous=before)
    updated = BODIES | FrozenOrderedDict[str, str](("new", "new:1"))
    changed = versions(moved, owns=updated, previous=after)
    assert after.digests == merkle(
        FrozenList.of(moved), edges=moved, owns=BODIES
    )
    assert changed.digests == merkle(
        FrozenList.of(moved), edges=moved, owns=updated
    )
    assert changed.digests.get("test") != after.digests.get("test")
    assert versions(LINKS, owns=BODIES, previous=changed) == before

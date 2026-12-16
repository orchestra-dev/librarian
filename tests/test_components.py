from typing import Final

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
)

from librarian.core.components import merkle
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
    bodies: OrderedMapping[str, str], *, starts: OrderedSequence[str] = EVERY
) -> OrderedMapping[str, Key]:
    return merkle(starts, edges=LINKS, owns=bodies)


def test_editing_one_node_changes_only_the_digests_above_it() -> None:
    before = _digested(BODIES)
    edited = BODIES | FrozenOrderedDict[str, str]((("edited", "edited:2"),))
    after = _digested(edited)
    changed = FrozenOrderedSet(
        node for node, digest in after.items() if before.get(node) != digest
    )
    assert changed == FrozenOrderedSet(("test", "caller", "edited", "cycle"))


def test_a_cycle_shares_one_digest() -> None:
    found = _digested(BODIES)
    assert found.get("edited") == found.get("cycle")
    assert found.get("caller") != found.get("edited")


def test_digests_do_not_depend_on_where_the_walk_starts() -> None:
    forward = _digested(BODIES)
    backward = _digested(BODIES, starts=FrozenList(reversed(LINKS)))
    assert backward == forward


def test_a_walk_digests_only_what_its_starts_reach() -> None:
    found = _digested(BODIES, starts=FrozenList(("other",)))
    assert FrozenOrderedSet(found) == FrozenOrderedSet(("other", "leaf"))


DEEP: Final = 5000


def _symbol(depth: int) -> str:
    return f"symbol{depth}"


def test_a_chain_deeper_than_the_stack_digests_every_symbol() -> None:
    chain = FrozenOrderedDict(
        (
            _symbol(depth),
            FrozenOrderedSet(
                _symbol(callee) for callee in range(depth + 1, DEEP)[:1]
            ),
        )
        for depth in range(DEEP)
    )
    found = merkle(
        FrozenList((_symbol(0),)),
        edges=chain,
        owns=FrozenOrderedDict((name, name) for name in chain),
    )
    assert len(FrozenOrderedSet(found.values())) == DEEP

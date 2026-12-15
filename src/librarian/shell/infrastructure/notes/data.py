from hashlib import sha1
from typing import Final
lazy from collections.abc import Iterator, Sequence

from pydantic import TypeAdapter, ValidationError
from pygit2 import Object, Signature, Tree
from std.collections import FrozenList, FrozenOrderedSet

from librarian.core.digests import Digest
from librarian.core.grouping import group
from librarian.core.observations import Accumulate, Kind
from librarian.shell.wire import WireObserved
lazy from librarian.core.keys import Key
lazy from librarian.core.outcomes import Observed

RECORDER: Final = Signature("librarian", "librarian@localhost")
ATTEMPTS: Final = 3
FANOUT: Final = 2
OUTCOMES: Final = Kind(name="outcomes", merge=Accumulate())
OBSERVED_WIRE: Final = TypeAdapter(WireObserved)
TOKENS: Final = ("GH_TOKEN", "GITHUB_TOKEN")


def decoded[T](wire: TypeAdapter[T], *, text: str) -> T | None:
    try:
        return wire.validate_json(text)
    except ValidationError:
        return None


def lines[T](wire: TypeAdapter[T], *, text: str) -> FrozenList[T]:
    values = (decoded(wire, text=line) for line in text.splitlines())
    return FrozenList(each for each in values if each is not None)


def about_key(key: Key) -> Digest:
    return Digest(sha1(key.encode(), usedforsecurity=False).hexdigest())


def decode_observations(text: str) -> FrozenList[Observed]:
    noted = lines(OBSERVED_WIRE, text=text)
    return FrozenList(each.observed for each in noted)


def _subtree(tree: Tree | None, *, head: str) -> Tree | None:
    match tree / head if tree is not None and head in tree else None:
        case Tree() as found:
            return found
        case _:
            return None


def found_notes(
    tree: Tree | None, *, abouts: Sequence[str]
) -> Iterator[tuple[str, Object]]:
    if tree is None:
        return
    flat = FrozenOrderedSet(about for about in abouts if about in tree)
    for about in flat:
        yield about, tree / about
    heads = group(
        FrozenList(
            (about[:FANOUT], about[FANOUT:])
            for about in abouts
            if about not in flat
        )
    )
    for head, rests in heads.items():
        below = found_notes(
            _subtree(tree, head=head), abouts=FrozenList(rests)
        )
        for rest, entry in below:
            yield f"{head}{rest}", entry

from hashlib import sha1
from typing import Final, final
lazy from collections.abc import Iterator

from pydantic import TypeAdapter, ValidationError
from pygit2 import GitError, Object, Oid, Signature, Tree
from std.collections import (
    FrozenList,
    FrozenOrderedSet,
    OrderedCollection,
    OrderedSequence,
)
from std.result import Err, Ok, catching

from librarian.core.digests import Digest
from librarian.core.grouping import group
from librarian.core.observations import Accumulate, Kind
from librarian.shell.wire import WireObserved
lazy from librarian.core.keys import Key
lazy from librarian.core.outcomes import Observed

RECORDER: Final = Signature("librarian", "librarian@localhost")
ATTEMPTS: Final = 3
FANOUT: Final = 2
OUTCOME_KIND: Final = Kind(name="outcomes", merge=Accumulate())
WIRE_OBSERVATION: Final = TypeAdapter(WireObserved)
TOKENS: Final = ("GH_TOKEN", "GITHUB_TOKEN")


@final
class OutcomeRevisionError(ValueError):
    def __init__(self, revision: str) -> None:
        super().__init__(f"Invalid outcome revision {revision!r}")


@catching(GitError, ValueError)
def _oid(revision: str) -> Oid:
    return Oid(hex=revision)


def outcome_oid(revision: str) -> Oid:
    found = _oid(revision)
    if isinstance(found, Err):
        raise OutcomeRevisionError(revision) from found.error
    return found.value


@catching(ValidationError)
def _decode[T](wire: TypeAdapter[T], *, text: str) -> T:
    return wire.validate_json(text)


def decoded[T](wire: TypeAdapter[T], *, text: str) -> T | None:
    found = _decode(wire, text=text)
    return found.value if isinstance(found, Ok) else None


def lines[T](wire: TypeAdapter[T], *, text: str) -> OrderedSequence[T]:
    values = (decoded(wire, text=line) for line in text.splitlines())
    return FrozenList(each for each in values if each is not None)


def about_key(key: Key) -> Digest:
    return Digest(sha1(key.encode(), usedforsecurity=False).hexdigest())


def decode_observations(text: str) -> OrderedSequence[Observed]:
    noted = lines(WIRE_OBSERVATION, text=text)
    return FrozenList(each.observed for each in noted)


def subtree(tree: Tree | None, *, head: str) -> Tree | None:
    match tree / head if tree is not None and head in tree else None:
        case Tree() as found:
            return found
        case _:
            return None


def found_notes(
    tree: Tree | None, *, abouts: OrderedCollection[str]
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
        below = found_notes(subtree(tree, head=head), abouts=rests)
        for rest, entry in below:
            yield f"{head}{rest}", entry

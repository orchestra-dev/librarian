from hashlib import sha1
from typing import Final, final
lazy from collections.abc import Iterable, Iterator

from pygit2 import GitError, Object, Oid, Repository, Signature, Tree
from pygit2.enums import FileMode
from std.codec import Codec, Json, Tags, Utf8
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    OrderedCollection,
    OrderedMapping,
    OrderedSequence,
)
from std.consumers import related
from std.result import Err, Ok, catching, collected, raised, value

from librarian.core.digests import Digest
from librarian.shell.wire import WireObserved
lazy from librarian.core.keys import Key

RECORDER: Final = Signature("librarian", "librarian@localhost")
ATTEMPTS: Final = 3
FANOUT: Final = 2
MAX_LEAVES: Final = 4096
WIRE_OBSERVATION: Final = Json(WireObserved, tags=Tags.OMITTED)
TOKENS: Final = ("GH_TOKEN", "GITHUB_TOKEN")


def note_commit(repository: Repository, *, message: str, tree: Oid) -> Oid:
    return repository.create_commit(None, RECORDER, RECORDER, message, tree, [])


@final
class OutcomeRevisionError(ValueError):
    def __init__(self, revision: str) -> None:
        super().__init__(f"Invalid outcome revision {revision!r}")


@catching(GitError, ValueError)
def _oid(revision: str) -> Oid:
    return Oid(hex=revision)


def outcome_oid(revision: str) -> Oid:
    found = _oid(revision)
    match found:
        case Err():
            raise OutcomeRevisionError(revision) from found.error
        case _:
            pass
    return found.value


def lines[T](wire: Codec[str, T], *, data: bytes) -> OrderedSequence[T]:
    match Utf8.parse(data):
        case Ok(text) if text:
            records = text.removesuffix("\n").split("\n")
            found = collected(map(wire.parse, records))
            return value(found | Ok(FrozenList[T]()))
        case _:
            return FrozenList()


def encoded[T](wire: Codec[str, T], *, values: Iterable[T]) -> bytes:
    return b"".join(
        raised(wire.render(value)).encode() + b"\n" for value in values
    )


def about_key(key: Key) -> Digest:
    return Digest(sha1(key.encode(), usedforsecurity=False).hexdigest())


def subtree(tree: Tree | None, *, head: str) -> Tree | None:
    match tree / head if tree is not None and head in tree else None:
        case Tree() as found:
            return found
        case _:
            return None


def found_notes(
    tree: Tree | None,
    *,
    abouts: OrderedCollection[str],
) -> Iterator[tuple[str, Object]]:
    if tree is None:
        return
    heads = (
        FrozenList.of((about[:FANOUT], about[FANOUT:]) for about in abouts)
        ^ related()
    )
    for head, rests in heads.items():
        match subtree(tree, head=head):
            case None:
                pass
            case child if _branched(child):
                for rest, entry in found_notes(child, abouts=rests):
                    yield f"{head}{rest}", entry
            case child:
                for rest in rests:
                    if rest in child:
                        yield f"{head}{rest}", child / rest


def _branched(tree: Tree) -> bool:
    first = next(iter(tree), None)
    return isinstance(first, Tree)


def notes_tree(
    repository: Repository,
    *,
    blobs: OrderedMapping[str, Oid],
    previous: Tree | None = None,
) -> Oid:
    tree = (
        repository.TreeBuilder(previous)
        if previous is not None
        else repository.TreeBuilder()
    )
    buckets = (
        FrozenList.of(
            (about[:FANOUT], (about[FANOUT:], blob))
            for about, blob in blobs.items()
        )
        ^ related()
    )
    for head, entries in buckets.items():
        child = _bucket(
            repository,
            entries=entries,
            previous=subtree(previous, head=head),
        )
        tree.insert(head, child, FileMode.TREE)
    return tree.write()


def _bucket(
    repository: Repository,
    *,
    entries: OrderedCollection[tuple[str, Oid]],
    previous: Tree | None,
) -> Oid:
    if (previous is None and len(entries) > MAX_LEAVES) or (
        previous is not None and _branched(previous)
    ):
        return notes_tree(
            repository,
            blobs=FrozenOrderedDict.of_pairs(entries),
            previous=previous,
        )
    bucket = (
        repository.TreeBuilder(previous)
        if previous is not None
        else repository.TreeBuilder()
    )
    for name, blob in entries:
        bucket.insert(name, blob, FileMode.BLOB)
    return bucket.write()

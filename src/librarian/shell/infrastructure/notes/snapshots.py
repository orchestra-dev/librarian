lazy from collections.abc import Iterable

from pygit2 import Blob, Oid, Repository, Tree
from std.collections import (
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedCollection,
    OrderedMapping,
    OrderedSet,
)
from std.consumers import related

from librarian.core.outcomes import agreed
from librarian.shell.infrastructure.notes.data import (
    WIRE_OBSERVATION,
    about_key,
    encoded,
    found_notes,
    lines,
    note_commit,
    notes_tree,
)
lazy from librarian.core.digests import Digest
lazy from librarian.core.keys import Key
lazy from librarian.core.outcomes import Noted
lazy from librarian.shell.wire import WireObserved


def _retained(
    repository: Repository,
    *,
    keys: OrderedCollection[str],
    sources: Iterable[Oid],
) -> OrderedMapping[str, FrozenOrderedSet[WireObserved]]:
    trees = (
        repository.revparse_single(str(source)).peel(Tree)
        for source in FrozenOrderedSet.of(sources)
    )
    entries = (
        pair for tree in trees for pair in found_notes(tree, abouts=keys)
    )
    return (
        (about, observed)
        for about, entry in entries
        for observed in lines(WIRE_OBSERVATION, data=entry.peel(Blob).data)
    ) ^ related()


def materialize(
    repository: Repository,
    *,
    keys: Iterable[Key],
    sources: Iterable[Oid],
    message: str = "Snapshot outcomes",
) -> Oid:
    abouts = FrozenOrderedSet.of(about_key(key) for key in keys)
    retained = _retained(repository, keys=abouts, sources=sources)
    tree = notes_tree(
        repository,
        blobs=FrozenOrderedDict.of_pairs(
            (
                about,
                repository.create_blob(
                    encoded(WIRE_OBSERVATION, values=observations)
                ),
            )
            for about, observations in retained.items()
        ),
    )
    return note_commit(repository, message=message, tree=tree)


def rejected_reads(
    wanted: OrderedMapping[Key, Digest],
    *,
    tree: Tree | None,
) -> OrderedSet[Key]:
    rejected = FrozenOrderedSet.of(
        about for about, _ in found_notes(tree, abouts=wanted.values())
    )
    return FrozenOrderedSet.of(
        key for key, about in wanted.items() if about in rejected
    )


def noted(
    repository: Repository,
    *,
    keys: Iterable[Key],
    sources: Iterable[Oid],
    rejections: Tree | None = None,
) -> OrderedMapping[Key, Noted | None]:
    wanted = FrozenOrderedDict.of_pairs((key, about_key(key)) for key in keys)
    rejected = rejected_reads(wanted, tree=rejections)
    permitted = FrozenOrderedSet.of(
        about for key, about in wanted.items() if key not in rejected
    )
    retained = _retained(repository, keys=permitted, sources=sources)
    return FrozenOrderedDict.of_pairs(
        (key, agreed(each.observed for each in retained.get(about, ())))
        for key, about in wanted.items()
    )

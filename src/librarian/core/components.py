from dataclasses import replace
from functools import partial, reduce
from hashlib import sha256
from json import dumps
from typing import Final, final
lazy from collections.abc import Callable, Hashable, Iterable

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record

from librarian.core.keys import Key

NO_MEMO: Final = FrozenOrderedDict[str, Key]()


@final
@record
class Open:
    index: int
    depth: int


@final
@record
class Closed:
    digest: Key


type Seen = Open | Closed | None


@final
@record
class _Graph:
    successors: FrozenList[FrozenList[int]]
    owns: FrozenList[str]
    previous: FrozenOrderedDict[str, Key]


@final
@record
class _Digested:
    document: str
    digest: Key
    members: FrozenList[int]
    fresh: bool


@final
@record
class _State:
    seen: FrozenList[Seen]
    entered: int
    stack: FrozenList[int]
    digested: FrozenList[_Digested]


@final
@record
class _Visited:
    state: _State
    low: int


@final
@record
class Merkle[K: Hashable]:
    digests: FrozenOrderedDict[K, Key]
    memo: FrozenOrderedDict[str, Key]
    hashed: FrozenList[FrozenOrderedSet[K]]


def _linked[K: Hashable](
    linked: FrozenOrderedDict[K, FrozenOrderedSet[K]],
    *,
    frontier: FrozenOrderedSet[K],
    links: Callable[[K], Iterable[K]],
) -> FrozenOrderedDict[K, FrozenOrderedSet[K]]:
    found = linked | FrozenOrderedDict(
        (node, FrozenOrderedSet(links(node))) for node in frontier
    )
    new = FrozenOrderedSet(
        target
        for node in frontier
        for target in found[node]
        if target not in found
    )
    if not new:
        return found
    return _linked(found, frontier=new, links=links)


def _replaced(
    seen: FrozenList[Seen], *, at: int, value: Seen
) -> FrozenList[Seen]:
    return FrozenList((*seen[:at], value, *seen[at + 1 :]))


def _after(
    members: Iterable[int], *, seen: FrozenList[Seen], graph: _Graph
) -> FrozenList[Key]:
    found = FrozenOrderedSet(
        seen[target]
        for member in members
        for target in graph.successors[member]
    )
    return FrozenList(
        sorted(
            FrozenOrderedSet(
                each.digest for each in found if isinstance(each, Closed)
            )
        )
    )


def _closed(state: _State, *, opened: Open, graph: _Graph) -> _State:
    members = state.stack[opened.depth :]
    document = dumps(
        (
            sorted(graph.owns[member] for member in members),
            _after(members, seen=state.seen, graph=graph),
        ),
        separators=(",", ":"),
    )
    known = graph.previous.get(document)
    digest = (
        known
        if known is not None
        else Key(sha256(document.encode()).hexdigest())
    )
    closed = Closed(digest=digest)
    return _State(
        seen=reduce(
            lambda seen, member: _replaced(seen, at=member, value=closed),
            members,
            state.seen,
        ),
        entered=state.entered,
        stack=state.stack[: opened.depth],
        digested=FrozenList((
            *state.digested,
            _Digested(
                document=document,
                digest=digest,
                members=members,
                fresh=known is None,
            ),
        )),
    )


def _edge(visited: _Visited, target: int, *, graph: _Graph) -> _Visited:
    match visited.state.seen[target]:
        case None:
            inner = _visit(target, state=visited.state, graph=graph)
            return replace(inner, low=min(visited.low, inner.low))
        case Open(index=index):
            return replace(visited, low=min(visited.low, index))
        case _:
            return visited


def _visit(node: int, *, state: _State, graph: _Graph) -> _Visited:
    opened = Open(index=state.entered, depth=len(state.stack))
    entered = _State(
        seen=_replaced(state.seen, at=node, value=opened),
        entered=state.entered + 1,
        stack=FrozenList((*state.stack, node)),
        digested=state.digested,
    )
    visited = reduce(
        partial(_edge, graph=graph),
        graph.successors[node],
        _Visited(state=entered, low=opened.index),
    )
    if visited.low < opened.index:
        return visited
    return replace(
        visited, state=_closed(visited.state, opened=opened, graph=graph)
    )


def _started(state: _State, start: int, *, graph: _Graph) -> _State:
    if state.seen[start] is not None:
        return state
    return _visit(start, state=state, graph=graph).state


def merkle[K: Hashable](
    starts: Iterable[K],
    *,
    links: Callable[[K], Iterable[K]],
    own: Callable[[K], str],
    previous: FrozenOrderedDict[str, Key] = NO_MEMO,
) -> Merkle[K]:
    seeds = FrozenOrderedSet(starts)
    linked = _linked(FrozenOrderedDict(), frontier=seeds, links=links)
    nodes = FrozenList(linked)
    index = FrozenOrderedDict((node, at) for at, node in enumerate(nodes))
    graph = _Graph(
        successors=FrozenList(
            FrozenList(index[target] for target in linked[node])
            for node in nodes
        ),
        owns=FrozenList(own(node) for node in nodes),
        previous=previous,
    )
    state = reduce(
        partial(_started, graph=graph),
        (index[seed] for seed in seeds),
        _State(
            seen=FrozenList[Seen](None for _ in nodes),
            entered=0,
            stack=FrozenList(),
            digested=FrozenList(),
        ),
    )
    return Merkle(
        digests=FrozenOrderedDict(
            (node, seen.digest)
            for node, seen in zip(nodes, state.seen, strict=True)
            if isinstance(seen, Closed)
        ),
        memo=FrozenOrderedDict(
            (each.document, each.digest) for each in state.digested
        ),
        hashed=FrozenList(
            FrozenOrderedSet(nodes[member] for member in each.members)
            for each in state.digested
            if each.fresh
        ),
    )

from dataclasses import replace
from functools import partial, reduce
from hashlib import sha256
from json import dumps
from typing import Final, final
lazy from collections.abc import Hashable, Mapping, Sequence

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record

from librarian.core.keys import Key

NO_SUCCESSORS: Final = FrozenList[int]()


@final
@record
class _Graph:
    successors: FrozenOrderedDict[int, FrozenList[int]]
    owns: FrozenOrderedDict[int, str]


@final
@record
class _State:
    entered: int
    stack: FrozenList[int]
    opened: FrozenOrderedDict[int, int]
    closed: FrozenOrderedDict[int, Key]


@final
@record
class _Visited:
    state: _State
    low: int


def _after(
    members: Sequence[int], *, state: _State, graph: _Graph
) -> FrozenList[Key]:
    found = FrozenOrderedSet(
        digest
        for member in members
        for target in graph.successors.get(member, NO_SUCCESSORS)
        if (digest := state.closed.get(target)) is not None
    )
    return FrozenList(sorted(found))


def _closed(state: _State, *, depth: int, graph: _Graph) -> _State:
    members = state.stack[depth:]
    leaving = FrozenOrderedSet(members)
    document = dumps(
        (
            sorted(graph.owns.get(member, "") for member in members),
            _after(members, state=state, graph=graph),
        ),
        separators=(",", ":"),
    )
    digest = Key(sha256(document.encode()).hexdigest())
    return _State(
        entered=state.entered,
        stack=state.stack[:depth],
        opened=FrozenOrderedDict(
            (node, index)
            for node, index in state.opened.items()
            if node not in leaving
        ),
        closed=state.closed
        | FrozenOrderedDict((member, digest) for member in members),
    )


def _edge(visited: _Visited, target: int, *, graph: _Graph) -> _Visited:
    state = visited.state
    match state.opened.get(target):
        case int() as index:
            return replace(visited, low=min(visited.low, index))
        case _ if target in state.closed:
            return visited
        case _:
            inner = _visit(target, state=state, graph=graph)
            return replace(inner, low=min(visited.low, inner.low))


def _visit(node: int, *, state: _State, graph: _Graph) -> _Visited:
    index, depth = state.entered, len(state.stack)
    entered = _State(
        entered=index + 1,
        stack=FrozenList((*state.stack, node)),
        opened=state.opened | FrozenOrderedDict(((node, index),)),
        closed=state.closed,
    )
    visited = reduce(
        partial(_edge, graph=graph),
        graph.successors.get(node, NO_SUCCESSORS),
        _Visited(state=entered, low=index),
    )
    if visited.low < index:
        return visited
    return replace(
        visited, state=_closed(visited.state, depth=depth, graph=graph)
    )


def _started(state: _State, start: int, *, graph: _Graph) -> _State:
    if start in state.opened or start in state.closed:
        return state
    return _visit(start, state=state, graph=graph).state


def merkle[K: Hashable](
    starts: Sequence[K],
    *,
    edges: Mapping[K, FrozenOrderedSet[K]],
    owns: Mapping[K, str],
) -> FrozenOrderedDict[K, Key]:
    nodes = FrozenOrderedSet((
        *starts,
        *edges,
        *(target for targets in edges.values() for target in targets),
    ))
    ids = FrozenOrderedDict((node, at) for at, node in enumerate(nodes))
    graph = _Graph(
        successors=FrozenOrderedDict(
            (
                at,
                FrozenList(
                    found
                    for target in targets
                    if (found := ids.get(target)) is not None
                ),
            )
            for node, targets in edges.items()
            if (at := ids.get(node)) is not None
        ),
        owns=FrozenOrderedDict(
            (at, own)
            for node, own in owns.items()
            if (at := ids.get(node)) is not None
        ),
    )
    state = reduce(
        partial(_started, graph=graph),
        (at for start in starts if (at := ids.get(start)) is not None),
        _State(
            entered=0,
            stack=FrozenList(),
            opened=FrozenOrderedDict(),
            closed=FrozenOrderedDict(),
        ),
    )
    return FrozenOrderedDict(
        (node, digest)
        for node, at in ids.items()
        if (digest := state.closed.get(at)) is not None
    )

from dataclasses import replace
from functools import partial, reduce
from hashlib import sha256
from json import dumps
from typing import Final, final
lazy from collections.abc import Iterable

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
    OrderedSet,
    grouped,
)
from std.record import record

from librarian.core.closures import reachable
from librarian.core.grouping import group
from librarian.core.keys import Key

NO_SUCCESSORS: Final = FrozenList[int]()
BUCKET: Final = 64


type _Table[V] = FrozenOrderedDict[int, FrozenOrderedDict[int, V]]


def _bucket[V](entry: tuple[int, V]) -> int:
    node, _ = entry
    return node // BUCKET


def _holding[V](table: _Table[V], bucket: int) -> FrozenOrderedDict[int, V]:
    return table.get(bucket, FrozenOrderedDict[int, V]())


def _get[V](table: _Table[V], node: int) -> V | None:
    found = _holding(table, node // BUCKET)
    return found.get(node)


def _put[V](table: _Table[V], entries: Iterable[tuple[int, V]]) -> _Table[V]:
    buckets = grouped(entries, by=_bucket)
    return table | FrozenOrderedDict(
        (
            bucket,
            _holding(table, bucket) | FrozenOrderedDict(items),
        )
        for bucket, items in buckets.items()
    )


@final
@record
class _Graph:
    starts: FrozenList[int]
    successors: FrozenOrderedDict[int, FrozenList[int]]
    owns: FrozenOrderedDict[int, str]


@final
@record
class _Frame:
    successors: FrozenList[int]
    index: int
    low: int
    at: int
    depth: int
    below: _Frame | None


@final
@record
class _State:
    entered: int
    started: int
    frames: _Frame | None
    stack: FrozenList[int]
    opened: _Table[int]
    closed: _Table[Key]


def _framed(state: _State, frames: _Frame | None) -> _State:
    return _State(
        entered=state.entered,
        started=state.started,
        frames=frames,
        stack=state.stack,
        opened=state.opened,
        closed=state.closed,
    )


def _lowered(frame: _Frame, *, low: int, at: int) -> _Frame:
    return _Frame(
        successors=frame.successors,
        index=frame.index,
        low=min(frame.low, low),
        at=at,
        depth=frame.depth,
        below=frame.below,
    )


def _after(
    members: OrderedSequence[int], *, state: _State, graph: _Graph
) -> FrozenList[Key]:
    found = FrozenOrderedSet(
        digest
        for member in members
        for target in graph.successors.get(member, NO_SUCCESSORS)
        if (digest := _get(state.closed, target)) is not None
    )
    return FrozenList(sorted(found))


def _closed(state: _State, *, depth: int, graph: _Graph) -> _State:
    members = state.stack[depth:]
    document = dumps(
        (
            sorted(graph.owns.get(member, "") for member in members),
            _after(members, state=state, graph=graph),
        ),
        separators=(",", ":"),
    )
    digest = Key(sha256(document.encode()).hexdigest())
    return replace(
        state,
        stack=state.stack[:depth],
        closed=_put(state.closed, ((member, digest) for member in members)),
    )


def _entered(
    state: _State, *, node: int, below: _Frame | None, graph: _Graph
) -> _State:
    index = state.entered
    return replace(
        state,
        entered=index + 1,
        frames=_Frame(
            successors=graph.successors.get(node, NO_SUCCESSORS),
            index=index,
            low=index,
            at=0,
            depth=len(state.stack),
            below=below,
        ),
        stack=FrozenList((*state.stack, node)),
        opened=_put(state.opened, ((node, index),)),
    )


def _finished(state: _State, *, frame: _Frame, graph: _Graph) -> _State:
    left = (
        state
        if frame.low < frame.index
        else _closed(state, depth=frame.depth, graph=graph)
    )
    match frame.below:
        case _Frame() as below:
            return _framed(left, _lowered(below, low=frame.low, at=below.at))
        case _:
            return _framed(left, None)


def _followed(state: _State, *, frame: _Frame, graph: _Graph) -> _State:
    ahead = frame.at + 1
    match frame.successors[frame.at : ahead]:
        case (target,) if _get(state.closed, target) is not None:
            return _framed(state, _lowered(frame, low=frame.low, at=ahead))
        case (target,):
            match _get(state.opened, target):
                case int() as index:
                    return _framed(state, _lowered(frame, low=index, at=ahead))
                case _:
                    moved = _lowered(frame, low=frame.low, at=ahead)
                    return _entered(
                        state, node=target, below=moved, graph=graph
                    )
        case _:
            return _finished(state, frame=frame, graph=graph)


def _started(state: _State, *, graph: _Graph) -> _State:
    match graph.starts[state.started : state.started + 1]:
        case (start,) if _get(state.opened, start) is not None:
            return replace(state, started=state.started + 1)
        case (start,):
            return _entered(
                replace(state, started=state.started + 1),
                node=start,
                below=None,
                graph=graph,
            )
        case _:
            return state


def _step(state: _State, _: int, *, graph: _Graph) -> _State:
    match state.frames:
        case _Frame() as frame:
            return _followed(state, frame=frame, graph=graph)
        case _:
            return _started(state, graph=graph)


def _merkle[K](
    starts: OrderedSequence[K],
    *,
    edges: OrderedMapping[K, FrozenOrderedSet[K]],
    owns: OrderedMapping[K, str],
    boundary: OrderedMapping[K, Key],
) -> OrderedMapping[K, Key]:
    nodes = FrozenOrderedSet((
        *starts,
        *edges,
        *(target for targets in edges.values() for target in targets),
    ))
    ids = FrozenOrderedDict((node, at) for at, node in enumerate(nodes))
    graph = _Graph(
        starts=FrozenList(
            at for start in starts if (at := ids.get(start)) is not None
        ),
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
            for node, at in ids.items()
            if (own := owns.get(node)) is not None
        ),
    )
    steps = (
        len(graph.starts) + len(ids) + sum(map(len, graph.successors.values()))
    )
    state = reduce(
        partial(_step, graph=graph),
        range(steps),
        _State(
            entered=0,
            started=0,
            frames=None,
            stack=FrozenList(),
            opened=FrozenOrderedDict(),
            closed=_put(
                FrozenOrderedDict[int, FrozenOrderedDict[int, Key]](),
                (
                    (at, digest)
                    for node, at in ids.items()
                    if (digest := boundary.get(node)) is not None
                ),
            ),
        ),
    )
    return FrozenOrderedDict(
        (node, digest)
        for node, at in ids.items()
        if (digest := _get(state.closed, at)) is not None
    )


def merkle[K](
    starts: OrderedSequence[K],
    *,
    edges: OrderedMapping[K, FrozenOrderedSet[K]],
    owns: OrderedMapping[K, str],
) -> OrderedMapping[K, Key]:
    return _merkle(
        starts, edges=edges, owns=owns, boundary=FrozenOrderedDict[K, Key]()
    )


@final
@record
class Versions[K]:
    edges: FrozenOrderedDict[K, FrozenOrderedSet[K]]
    callers: FrozenOrderedDict[K, FrozenOrderedSet[K]]
    owns: FrozenOrderedDict[K, str]
    digests: FrozenOrderedDict[K, Key]


def callers_of[K](
    edges: OrderedMapping[K, FrozenOrderedSet[K]],
) -> FrozenOrderedDict[K, FrozenOrderedSet[K]]:
    return FrozenOrderedDict.of(
        group(
            (target, node)
            for node, targets in edges.items()
            for target in targets
        )
    )


def _affected[K](
    changed: OrderedSet[K], *, callers: OrderedMapping[K, FrozenOrderedSet[K]]
) -> OrderedSet[K]:
    def users(node: K) -> FrozenOrderedSet[K]:
        return callers.get(node, FrozenOrderedSet[K]())

    return FrozenOrderedSet(node for node, _ in reachable(changed, links=users))


def versions[K](
    links: OrderedMapping[K, FrozenOrderedSet[K]],
    *,
    owns: OrderedMapping[K, str],
    previous: Versions[K] | None = None,
) -> Versions[K]:
    leaves = FrozenOrderedDict(
        (target, FrozenOrderedSet[K]())
        for targets in links.values()
        for target in targets
        if target not in links
    )
    edges = FrozenOrderedDict.of(links) | leaves
    if previous is None:
        return Versions(
            edges=edges,
            callers=callers_of(edges),
            owns=FrozenOrderedDict.of(owns),
            digests=FrozenOrderedDict.of(
                merkle(FrozenList(edges), edges=edges, owns=owns)
            ),
        )
    changed = FrozenOrderedSet(
        node
        for node, targets in edges.items()
        if previous.edges.get(node) != targets
        or previous.owns.get(node) != owns.get(node)
    )
    if not changed and len(edges) == len(previous.edges):
        return previous
    callers = previous.callers if previous.edges == edges else callers_of(edges)
    affected = _affected(changed, callers=callers)
    kept = FrozenOrderedDict(
        (node, digest)
        for node, digest in previous.digests.items()
        if node in edges and node not in affected
    )
    fresh = _merkle(
        FrozenList(affected),
        edges=FrozenOrderedDict(
            (node, targets)
            for node in affected
            if (targets := edges.get(node)) is not None
        ),
        owns=owns,
        boundary=kept,
    )
    return Versions(
        edges=edges,
        callers=callers,
        owns=FrozenOrderedDict.of(owns),
        digests=kept | FrozenOrderedDict.of(fresh),
    )

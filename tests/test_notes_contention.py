from concurrent.futures import Future, ProcessPoolExecutor, wait
from functools import partial
from socket import socket, socketpair
from typing import Final
lazy from pathlib import Path

from pygit2 import Repository, init_repository
from std.codec import Json, Tags
from std.collections import FrozenList, FrozenOrderedDict
lazy from std.collections import OrderedSequence

from librarian.core.digests import Digest
from librarian.shell.infrastructure.notes.store import LOCAL_OUTCOMES, Log

SEEN: Final = "c2"
WIRE: Final = Json(str, tags=Tags.OMITTED)
OURS: Final = Digest("a" * 40)
THEIRS: Final = Digest("b" * 40)
GRACE_SECONDS: Final = 0.5
WAIT_SECONDS: Final = 10.0
COMPUTED: Final = "computed"
ONCE: Final = "computed\n"


def _log(path: Path) -> Log[str]:
    return Log(
        repository=Repository(str(path)),
        ref=LOCAL_OUTCOMES,
        wire=WIRE,
    )


def _put_when_told(repo: Path, *, go: socket) -> None:
    go.settimeout(WAIT_SECONDS)
    assert go.recv(1) == b"+"
    _log(repo).add(FrozenOrderedDict(((THEIRS, SEEN),)))


def _overlapping(
    _noted: OrderedSequence[str],
    _value: str,
    *,
    signals: Path,
    theirs: Future[None],
    go: socket,
) -> bool:
    if not (signals / COMPUTED).exists():
        go.sendall(b"+")
        _ = wait((theirs,), timeout=GRACE_SECONDS)
    with (signals / COMPUTED).open("a") as computed:
        _ = computed.write(ONCE)
    return False


def test_a_write_that_overlaps_another_computes_its_batch_once(
    tmp_path: Path,
) -> None:
    repo, signals = tmp_path / "repo", tmp_path / "signals"
    _ = init_repository(repo)
    signals.mkdir()
    go, worker = socketpair()
    with go, worker, ProcessPoolExecutor(1) as pool:
        theirs = pool.submit(_put_when_told, repo, go=worker)
        known = partial(_overlapping, signals=signals, theirs=theirs, go=go)
        _log(repo).add(FrozenOrderedDict(((OURS, SEEN),)), known=known)
        theirs.result()
    assert (signals / COMPUTED).read_text() == ONCE
    assert _log(repo).get(OURS) == FrozenList((SEEN,))
    assert _log(repo).get(THEIRS) == FrozenList((SEEN,))

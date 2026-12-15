from functools import partial
from pathlib import Path
lazy from collections.abc import Callable, Iterable

from std.collections import FrozenList, OrderedSequence
from std.effect import Effect, threaded


def _found(search: Callable[[], Iterable[Path]]) -> OrderedSequence[Path]:
    return FrozenList(search())


def glob_paths(path: Path, pattern: str) -> Effect[OrderedSequence[Path]]:
    return threaded(partial(_found, partial(path.glob, pattern)))

import re
from collections.abc import Iterable
from dataclasses import field
from fnmatch import fnmatchcase
from heapq import nlargest
from itertools import batched
from pathlib import PurePosixPath
from statistics import median
from typing import Final, assert_never, final

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
    OrderedSet,
)
from std.record import record

from librarian.core.keys import Key
from librarian.core.symbols import SymbolId
from librarian.core.tree import File, FileTree, Language, Role

COMMITS: Final = "--commits"


BUDGET: Final = "--budget"


COMMIT_LIMIT: Final = "--commit-limit"


RUNS: Final = "--runs"


FLAGS: Final = FrozenOrderedSet((COMMITS, BUDGET, COMMIT_LIMIT, RUNS))


PASSED: Final = FrozenOrderedSet((0, 5))


PARAMETERS: Final = "["


LIMIT: Final = 10.0


TEST_FILE: Final = "test_*.py"


FAILED: Final = FrozenList(("FAILED ", "ERROR "))


NODE_SEPARATOR: Final = "::"


REASON_SEPARATOR: Final = " - "


DURATION: Final = re.compile(
    r"(\d+(?:\.\d+)?)s (?:setup|call|teardown) +([^\s:]+)::"
)


SLOWEST: Final = 5


HEADER: Final = FrozenList((
    "commit",
    "ran",
    "tests",
    "keyed s",
    "full s",
    "rebuild s",
    "refresh s",
    "keying s",
    "failed",
    "missed",
    "stale passed, suite failed",
))


@final
@record
class Options:
    commits: int = 50
    budget: float = 2300.0
    commit_limit: float = 120.0
    runs: int = 5


@final
@record
class Timings:
    rebuild: float
    refresh: float
    keying: float


@final
@record
class Replayed:
    commit: str
    keyed_status: int
    full_status: int
    tests: int
    ran: FrozenOrderedSet[str]
    keyed_seconds: float
    full_seconds: float
    timings: Timings
    failed: FrozenOrderedSet[str]
    missed: FrozenOrderedSet[str]
    keyed_files: FrozenOrderedDict[PurePosixPath, float] = field(
        default_factory=FrozenOrderedDict[PurePosixPath, float]
    )
    full_files: FrozenOrderedDict[PurePosixPath, float] = field(
        default_factory=FrozenOrderedDict[PurePosixPath, float]
    )


@final
@record
class Slow:
    path: PurePosixPath
    keyed_seconds: float
    reruns: int
    full_seconds: float


@final
@record
class Skipped:
    commit: str
    reason: str


type Step = Replayed | Skipped


@final
@record
class Stopped:
    reason: str


@final
@record
class Cost:
    plain: FrozenList[float] = field(default_factory=FrozenList[float])
    recorded: FrozenList[float] = field(default_factory=FrozenList[float])


@final
@record
class Overhead:
    pairs: int
    plain: float
    recorded: float

    @property
    def percent(self) -> float:
        return (self.recorded / self.plain - 1) * 100


@final
@record
class Replay:
    steps: FrozenList[Step] = field(default_factory=FrozenList[Step])
    passed: FrozenOrderedDict[str, Key] = field(
        default_factory=FrozenOrderedDict[str, Key]
    )
    stopped: Stopped | None = None
    longest: float = 0.0


def _flag(pair: Iterable[str]) -> tuple[str, str] | None:
    match FrozenList(pair):
        case [flag, value] if flag in FLAGS and value.isdigit():
            return flag, value
        case _:
            return None


def options(arguments: Iterable[str]) -> Options | None:
    pairs = FrozenList(
        _flag(pair) for pair in batched(arguments, 2, strict=False)
    )
    given = FrozenOrderedDict(pair for pair in pairs if pair is not None)
    if len(given) != len(pairs):
        return None
    defaults = Options()
    return Options(
        commits=int(given.get(COMMITS, defaults.commits)),
        budget=float(given.get(BUDGET, defaults.budget)),
        commit_limit=float(given.get(COMMIT_LIMIT, defaults.commit_limit)),
        runs=int(given.get(RUNS, defaults.runs)),
    )


def is_test_file(file: File) -> bool:
    *_, name = file.path.parts
    return (
        file.role is Role.TEST
        and file.language is Language.PYTHON
        and fnmatchcase(name, TEST_FILE)
    )


def suite_files(tree: FileTree) -> OrderedSequence[File]:
    return FrozenList(
        node
        for node in tree.nodes.values()
        if isinstance(node, File) and is_test_file(node)
    )


def node_id(test: SymbolId) -> str:
    return NODE_SEPARATOR.join((str(test.path), *test.qualname.parts))


def chosen(
    keys: OrderedMapping[str, Key | None], *, passed: OrderedMapping[str, Key]
) -> OrderedSet[str]:
    return FrozenOrderedSet(
        node
        for node, key in keys.items()
        if key is None or passed.get(node) != key
    )


def within(node: str, *, entry: str) -> bool:
    return node == entry or node.startswith(f"{entry}{NODE_SEPARATOR}")


def _any_within(node: str, *, entries: Iterable[str]) -> bool:
    return any(within(node, entry=entry) for entry in entries)


def passing(
    passed: OrderedMapping[str, Key],
    *,
    rekeyed: OrderedMapping[str, Key],
    failed: Iterable[str],
) -> OrderedMapping[str, Key]:
    failures = FrozenList(failed)
    return FrozenOrderedDict(
        (node, key)
        for node, key in (FrozenOrderedDict.of(passed) | rekeyed).items()
        if not _any_within(node, entries=failures)
    )


def missed(failed: Iterable[str], *, ran: Iterable[str]) -> OrderedSet[str]:
    stale = FrozenList(ran)
    return FrozenOrderedSet(
        node for node in failed if not _any_within(node, entries=stale)
    )


def unsafe(step: Replayed) -> bool:
    return step.keyed_status in PASSED and step.full_status not in PASSED


def _failed_test(line: str) -> str | None:
    for prefix in FAILED:
        if line.startswith(prefix):
            node, _, _ = line.removeprefix(prefix).partition(REASON_SEPARATOR)
            test, _, _ = node.partition(PARAMETERS)
            return test.strip()
    return None


def failed_tests(output: str) -> OrderedSet[str]:
    return FrozenOrderedSet(
        test
        for line in output.splitlines()
        if (test := _failed_test(line)) is not None
    )


def overhead(cost: Cost) -> Overhead | None:
    pairs = min(len(cost.plain), len(cost.recorded))
    if not pairs:
        return None
    return Overhead(
        pairs=pairs,
        plain=median(cost.plain[:pairs]),
        recorded=median(cost.recorded[:pairs]),
    )


def cost_line(cost: Cost) -> str:
    match overhead(cost):
        case None:
            return "suite wall: no pair of runs finished\n"
        case found:
            return (
                f"suite wall, median of {found.pairs} alternating runs each:"
                f" {found.plain:.2f}s without the recorder,"
                f" {found.recorded:.2f}s with it"
                f" ({found.percent:+.1f}%, limit {LIMIT:g}%)\n"
            )


def _duration(line: str) -> tuple[PurePosixPath, float] | None:
    match DURATION.match(line):
        case None:
            return None
        case found:
            seconds, path = found.groups()
            return PurePosixPath(path), float(seconds)


def file_seconds(output: str) -> OrderedMapping[PurePosixPath, float]:
    timed = FrozenList(
        each
        for line in output.splitlines()
        if (each := _duration(line)) is not None
    )
    return FrozenOrderedDict(
        (path, sum(seconds for each, seconds in timed if each == path))
        for path in FrozenOrderedSet(path for path, _ in timed)
    )


def _slow_seconds(slow: Slow) -> float:
    return slow.keyed_seconds


def slowest(replayed: OrderedSequence[Replayed]) -> FrozenList[Slow]:
    paths = FrozenOrderedSet(
        path for step in replayed for path in step.keyed_files
    )
    every = (
        Slow(
            path=path,
            keyed_seconds=sum(
                step.keyed_files.get(path, 0.0) for step in replayed
            ),
            reruns=sum(
                any(within(node, entry=path.as_posix()) for node in step.ran)
                for step in replayed
            ),
            full_seconds=sum(
                step.full_files.get(path, 0.0) for step in replayed
            ),
        )
        for path in paths
    )
    return FrozenList(nlargest(SLOWEST, every, key=_slow_seconds))


def _slow_line(slow: Slow) -> str:
    return (
        f"  {slow.path}: keyed {slow.keyed_seconds:.0f}s over"
        f" {slow.reruns} runs, full {slow.full_seconds:.0f}s\n"
    )


def _cell(value: str | float | FrozenOrderedSet[str]) -> str:
    match value:
        case float():
            return f"{value:.1f}"
        case FrozenOrderedSet():
            return ", ".join(value) or "-"
        case _:
            return str(value)


def row(step: Step) -> str:
    match step:
        case Replayed():
            cells = (
                step.commit[:7],
                len(step.ran),
                step.tests,
                step.keyed_seconds,
                step.full_seconds,
                step.timings.rebuild,
                step.timings.refresh,
                step.timings.keying,
                step.failed,
                step.missed,
                "UNSAFE" if unsafe(step) else "-",
            )
            return " | ".join(_cell(each) for each in cells)
        case Skipped():
            return f"{step.commit[:7]} | skipped: {step.reason}"
        case _:
            assert_never(step)


def summary(replay: Replay) -> str:
    replayed = FrozenList(
        step for step in replay.steps if isinstance(step, Replayed)
    )
    skipped = len(replay.steps) - len(replayed)
    if not replayed:
        return f"replayed 0 commits, skipped {skipped}\n"
    ran = FrozenList(len(step.ran) for step in replayed)
    tests = FrozenList(step.tests for step in replayed)
    keyed = sum(step.keyed_seconds for step in replayed)
    full = sum(step.full_seconds for step in replayed)
    rebuild = sum(step.timings.rebuild for step in replayed)
    refresh = sum(step.timings.refresh for step in replayed)
    keying = sum(step.timings.keying for step in replayed)
    saved = full - keyed
    misses = FrozenList(
        f"{step.commit[:7]} {missed}"
        for step in replayed
        for missed in step.missed
    )
    flagged = FrozenList(step.commit[:7] for step in replayed if unsafe(step))
    stopped = replay.stopped.reason if replay.stopped else "ran to the end"
    return (
        f"replayed {len(replayed)} commits, skipped {skipped}, {stopped}\n"
        f"tests run by keys: {sum(ran)} of {sum(tests)},"
        f" median {median(ran):g} of {median(tests):g} per commit\n"
        f"pytest time: keyed {keyed:.0f}s, full {full:.0f}s,"
        f" saved {saved:.0f}s\n"
        f"index: rebuild {rebuild:.0f}s, refresh {refresh:.0f}s,"
        f" keying {keying:.0f}s\n"
        f"saved after refresh and keying {saved - refresh - keying:.0f}s,"
        f" after rebuild too {saved - refresh - keying - rebuild:.0f}s\n"
        f"misses: {', '.join(misses) or 'none'}\n"
        "stale tests passed but the suite failed:"
        f" {', '.join(flagged) or 'none'}\n"
        "slowest keyed files:\n"
        f"{''.join(map(_slow_line, slowest(replayed)))}"
    )

import re
from collections.abc import Iterable, Iterator
from dataclasses import field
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
)
from std.record import record

from librarian.core.collection import DEFAULT_DISCOVERY, PytestDiscovery
from librarian.core.symbols import SymbolId
from librarian.core.tree import File, FileTree
from tools.replay_results import CaseResult, Outcome, Suite, grouped_cases

COMMITS: Final = "--commits"


BUDGET: Final = "--budget"


COMMIT_LIMIT: Final = "--commit-limit"


RUNS: Final = "--runs"


FLAGS: Final = FrozenOrderedSet((COMMITS, BUDGET, COMMIT_LIMIT, RUNS))


LIMIT: Final = 10.0


NODE_SEPARATOR: Final = "::"


DURATION: Final = re.compile(
    r"(\d+(?:\.\d+)?)s (?:setup|call|teardown) +([^\s:]+)::"
)


SLOWEST: Final = 5


HEADER: Final = FrozenList((
    "commit",
    "ran",
    "selectors",
    "keyed s",
    "full s",
    "rebuild s",
    "refresh s",
    "keying s",
    "fresh failures",
    "comparison",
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
class Comparison:
    stale: FrozenList[str] = field(default_factory=FrozenList[str])
    missing: FrozenList[str] = field(default_factory=FrozenList[str])
    unexpected: FrozenList[str] = field(default_factory=FrozenList[str])
    changed: FrozenList[str] = field(default_factory=FrozenList[str])
    flaky: FrozenList[str] = field(default_factory=FrozenList[str])
    incomparable: FrozenList[str] = field(default_factory=FrozenList[str])
    redundant: FrozenList[str] = field(default_factory=FrozenList[str])

    @property
    def agrees(self) -> bool:
        return self == Comparison()


def _inventory(
    cases: OrderedSequence[CaseResult],
) -> OrderedMapping[str, CaseResult]:
    return FrozenOrderedDict((case.node, case) for case in cases)


def _suite_problem(name: str, suite: Suite) -> str:
    if suite.problem:
        return f"{name}: {suite.problem}"
    return (
        f"{name}: duplicate case IDs"
        if len(_inventory(suite.cases)) != len(suite.cases)
        else ""
    )


def passed_cases(
    suite: Suite,
) -> OrderedMapping[str, FrozenList[CaseResult]]:
    if _suite_problem("execution", suite) or any(
        case.outcome is None for case in suite.cases
    ):
        return FrozenOrderedDict()
    return FrozenOrderedDict(
        (node, group)
        for node, group in grouped_cases(suite.cases)
        if all(case.outcome is Outcome.PASSED for case in group)
    )


def _problems(
    suites: OrderedSequence[tuple[str, Suite]],
    *,
    reused: OrderedSequence[CaseResult],
) -> FrozenList[str]:
    suite_problems = FrozenList(
        problem
        for name, suite in suites
        if (problem := _suite_problem(name, suite))
    )
    if len(_inventory(reused)) != len(reused):
        return FrozenList((
            *suite_problems,
            "incremental: duplicate reused case IDs",
        ))
    versions = FrozenOrderedSet(
        suite.version for _, suite in suites if suite.version
    )
    return suite_problems or (
        FrozenList(("pytest versions differ",))
        if len(versions) > 1
        else FrozenList()
    )


def _suites(
    full: Suite, *, repeated: Suite | None, inventory: Suite | None, ran: Suite
) -> Iterator[tuple[str, Suite]]:
    yield "fresh", full
    if repeated is not None:
        yield "fresh repeat", repeated
    if inventory is not None:
        yield "collection", inventory
    yield "incremental", ran


def _mismatched(
    fresh: OrderedMapping[str, CaseResult],
    *,
    other: OrderedMapping[str, CaseResult],
) -> Iterator[str]:
    yield from (
        node
        for node, case in fresh.items()
        if (seen := other.get(node)) is None or seen.function != case.function
    )
    yield from (node for node in other if node not in fresh)


def compare(
    full: Suite,
    *,
    ran: Suite,
    reused: OrderedSequence[CaseResult],
    repeated: Suite | None = None,
    inventory: Suite | None = None,
) -> Comparison:
    suites = FrozenList(
        _suites(full, repeated=repeated, inventory=inventory, ran=ran)
    )
    if problems := _problems(suites, reused=reused):
        return Comparison(incomparable=problems)
    fresh = _inventory(full.cases)
    repeat = _inventory(repeated.cases) if repeated is not None else fresh
    rerun = _inventory(ran.cases)
    proposed = FrozenOrderedSet((*(case.node for case in reused), *rerun))
    unstable = FrozenOrderedSet(
        node
        for node, case in fresh.items()
        if (other := repeat.get(node)) and case.reports != other.reports
    )
    incomparable = FrozenOrderedSet((
        *_mismatched(fresh, other=repeat),
        *(
            _mismatched(fresh, other=_inventory(inventory.cases))
            if inventory is not None
            else ()
        ),
        *(
            row.node
            for row in (*full.cases, *repeat.values(), *ran.cases, *reused)
            if row.outcome is None
        ),
    ))
    stable = FrozenOrderedDict(
        (node, case)
        for node, case in fresh.items()
        if node not in unstable and node not in incomparable
    )
    return Comparison(
        stale=FrozenList(
            case.node
            for case in reused
            if case.node in stable and stable.get(case.node) != case
        ),
        missing=FrozenList(node for node in stable if node not in proposed),
        unexpected=FrozenList(
            node
            for node in proposed
            if node not in fresh and node not in incomparable
        ),
        changed=FrozenList(
            node
            for node, case in rerun.items()
            if node in stable and stable.get(node) != case
        ),
        flaky=FrozenList(unstable - incomparable),
        incomparable=FrozenList(incomparable),
        redundant=FrozenList(
            case.node
            for case in reused
            if case.node in stable
            and stable.get(case.node) == case == rerun.get(case.node)
        ),
    )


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
    comparison: Comparison
    fresh: Suite
    executed: Suite
    reused: FrozenList[CaseResult]
    uncertain: FrozenOrderedDict[str, str]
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
    stopped: Stopped | None = None
    longest: float = 0.0

    @property
    def verified(self) -> bool:
        return (
            self.stopped is None
            and bool(self.steps)
            and all(
                isinstance(step, Replayed) and step.comparison.agrees
                for step in self.steps
            )
        )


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


def suite_files(
    tree: FileTree, *, collection: PytestDiscovery = DEFAULT_DISCOVERY
) -> OrderedSequence[File]:
    return FrozenList(
        node
        for node in tree.nodes.values()
        if isinstance(node, File) and collection.includes(node)
    )


def node_id(test: SymbolId) -> str:
    return NODE_SEPARATOR.join((str(test.path), *test.qualname.parts))


def within(node: str, *, entry: str) -> bool:
    return node == entry or node.startswith(f"{entry}{NODE_SEPARATOR}")


def findings(comparison: Comparison) -> Iterator[str]:
    for label, cases in (
        ("stale reuse", comparison.stale),
        ("missing", comparison.missing),
        ("unexpected", comparison.unexpected),
        ("different executed outcome", comparison.changed),
        ("flaky", comparison.flaky),
        ("incomparable", comparison.incomparable),
        ("redundant execution", comparison.redundant),
    ):
        if cases:
            yield f"{label} [{', '.join(cases)}]"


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
                "; ".join(findings(step.comparison)) or "agree",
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
        stopped = f", {replay.stopped.reason}" if replay.stopped else ""
        return f"replayed 0 commits, skipped {skipped}{stopped}\n"
    ran = FrozenList(len(step.ran) for step in replayed)
    tests = FrozenList(step.tests for step in replayed)
    keyed = sum(step.keyed_seconds for step in replayed)
    full = sum(step.full_seconds for step in replayed)
    rebuild = sum(step.timings.rebuild for step in replayed)
    refresh = sum(step.timings.refresh for step in replayed)
    keying = sum(step.timings.keying for step in replayed)
    saving = (
        f"saved {full - keyed - refresh - keying - rebuild:.0f}s including index and keying"
        if replay.verified
        else "time saving unverified"
    )
    differences = FrozenList(
        f"{step.commit[:7]} {finding}"
        for step in replayed
        for finding in findings(step.comparison)
    )
    uncertain = (
        f"{step.commit[:7]} {node} [{reason}]"
        for step in replayed
        for node, reason in step.uncertain.items()
    )
    stopped = replay.stopped.reason if replay.stopped else "ran to the end"
    return (
        f"replayed {len(replayed)} commits, skipped {skipped}, {stopped}\n"
        f"selectors run by keys: {sum(ran)} of {sum(tests)},"
        f" median {median(ran):g} of {median(tests):g} per commit\n"
        f"pytest time: keyed {keyed:.0f}s, full {full:.0f}s\n"
        f"index: rebuild {rebuild:.0f}s, refresh {refresh:.0f}s,"
        f" keying {keying:.0f}s\n"
        f"{saving}\n"
        f"execution due to uncertainty: {'; '.join(uncertain) or 'none'}\n"
        f"case comparison: {'; '.join(differences) or 'agree'}\n"
        "slowest keyed files:\n"
        f"{''.join(map(_slow_line, slowest(replayed)))}"
    )

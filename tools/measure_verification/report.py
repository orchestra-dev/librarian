from itertools import islice, starmap
from math import ceil
from statistics import median
from typing import Final, final, override
lazy from collections.abc import Iterator

from std.codec import Json, Tags
from std.collections import FrozenList, FrozenOrderedDict
from std.consumers import grouped
from std.record import record
lazy from std.collections import OrderedMapping, OrderedSequence

from librarian.core.sync import IndexRefresh
from tools.measure_verification.results import Decision, Unkeyable
from tools.measure_verification.scenarios import Scenario
from tools.replay_report import findings
lazy from librarian.core.keys import Key
lazy from tools.measure_verification.scenarios import DataDeclaration
lazy from tools.replay_report import Comparison
lazy from tools.replay_results import Suite

TAIL_SAMPLES: Final = 20
P95: Final = 0.95


@final
@record
class UnitRun:
    unit: str
    cases: FrozenList[str]
    decision: Decision
    key: Key | Unkeyable


@final
@record
class Timings:
    wall: float = 0.0
    open_checkout: float = 0.0
    inventory: float = 0.0
    index: float = 0.0
    refresh: float = 0.0
    snapshot: float = 0.0
    keying: float = 0.0
    retrieval: float = 0.0
    execution: float = 0.0
    publication: float = 0.0

    @property
    def phases(self) -> OrderedMapping[str, float]:
        return FrozenOrderedDict(
            ("open_checkout", self.open_checkout),
            ("inventory", self.inventory),
            ("index", self.index),
            ("refresh", self.refresh),
            ("snapshot", self.snapshot),
            ("keying", self.keying),
            ("retrieval", self.retrieval),
            ("execution", self.execution),
            ("publication", self.publication),
        )

    @property
    def unattributed(self) -> float:
        return self.wall - sum(self.phases.values())


@final
@record
class Sample:
    round: int
    scenario: Scenario
    commit: str
    index_refresh: IndexRefresh
    incremental: Timings
    full_seconds: float
    units: FrozenList[UnitRun]
    selected: Suite
    fresh: Suite
    comparison: Comparison


@final
@record
class Report:
    revision: str
    fixture: str
    fixture_digest: str
    runner: str
    indexers: FrozenList[str]
    key_format: str
    cache_state: str
    command: str
    check: str
    declaration: DataDeclaration
    samples: FrozenList[Sample]


REPORT: Final = Json(Report, tags=Tags.OMITTED)


@final
@record
class Distribution:
    count: int
    median: float
    p95: float | None

    @override
    def __str__(self) -> str:
        tail = f", p95 {self.p95:.3f}s" if self.p95 is not None else ""
        return f"{self.median:.3f}s{tail}"


def distribution(samples: OrderedSequence[float]) -> Distribution:
    count = len(samples)
    if count >= TAIL_SAMPLES:
        ordered = sorted(samples)
        p95 = next(islice(ordered, ceil(P95 * count) - 1, None))
    else:
        p95 = None
    return Distribution(count=count, median=median(samples), p95=p95)


@final
@record
class Summary:
    incremental: Distribution
    full: Distribution
    total: int
    eligible: int
    reused: int
    executed: int
    unkeyable: int
    invalid: int
    paired_saving: float | None
    stale_passes: int

    @property
    def reuse_rate(self) -> float:
        return self.reused / self.total if self.total else 0.0


def summarize(samples: OrderedSequence[Sample]) -> Summary:
    units = FrozenList.of(unit for sample in samples for unit in sample.units)
    executed = sum(
        any(case in outcomes for case in unit.cases)
        for sample in samples
        if (outcomes := sample.selected.by_node)
        for unit in sample.units
    )
    unkeyable = sum(unit.decision is Decision.UNKEYABLE for unit in units)
    reused = sum(unit.decision is Decision.REUSED for unit in units)
    invalid = sum(not sample.comparison.agrees for sample in samples)
    return Summary(
        incremental=distribution(
            FrozenList.of(sample.incremental.wall for sample in samples)
        ),
        full=distribution(
            FrozenList.of(sample.full_seconds for sample in samples)
        ),
        total=len(units),
        eligible=len(units) - unkeyable,
        reused=reused,
        executed=executed,
        unkeyable=unkeyable,
        invalid=invalid,
        stale_passes=sum(len(sample.comparison.stale) for sample in samples),
        paired_saving=None
        if invalid
        else median(
            sample.full_seconds - sample.incremental.wall for sample in samples
        ),
    )


def _slower(row: Summary, *, than: Summary) -> bool:
    return (
        row.paired_saving is not None
        and than.paired_saving is not None
        and row.reuse_rate > than.reuse_rate
        and row.incremental.median > than.incremental.median
    )


def slower_with_more_reuse(
    rows: OrderedMapping[Scenario, Summary],
) -> OrderedSequence[tuple[Scenario, Scenario]]:
    return FrozenList.of(
        (slower, faster)
        for slower, first in rows.items()
        for faster, second in rows.items()
        if _slower(first, than=second)
    )


def _line(scenario: Scenario, row: Summary) -> str:
    saving = (
        f"{row.paired_saving:+.3f}s"
        if row.paired_saving is not None
        else "invalid"
    )
    return (
        f"{scenario:18} {row.incremental.count:3} | {row.incremental} | {row.full}"
        f" | {row.eligible:3} {row.reused:3} {row.executed:3} {row.unkeyable:3}"
        f" | {row.invalid:3} {row.stale_passes:3} | {saving}"
    )


def _phase_name(pair: tuple[str, float]) -> str:
    name, _ = pair
    return name


def _phases(scenario: Scenario, samples: OrderedSequence[Sample]) -> str:
    phases = (
        pair for sample in samples for pair in sample.incremental.phases.items()
    ) ^ grouped(by=_phase_name)
    phase_times = (
        f"{phase} {median(seconds for _, seconds in times):.3f}s"
        for phase, times in phases.items()
    )
    unattributed = median(sample.incremental.unattributed for sample in samples)
    changed = sum(
        sample.index_refresh is IndexRefresh.PERFORMED for sample in samples
    )
    return f"{scenario} | {', '.join(phase_times)}, unattributed {unattributed:.3f}s | index changed {changed}/{len(samples)}"


def _findings(sample: Sample) -> Iterator[str]:
    comparison = sample.comparison
    label = f"{sample.scenario} round {sample.round}"
    for finding in findings(comparison):
        yield f"{label} {finding}"
    for unit in sample.units:
        match unit.key:
            case Unkeyable(reason=reason):
                yield f"{label} ran unkeyable {unit.unit}: {reason}"
            case _:
                if unit.decision is Decision.INVENTORY_CHANGED:
                    yield f"{label} ran {unit.unit} because the recorded cases did not match"


def _slower_than_full(row: Summary) -> bool:
    return (
        row.reused > 0
        and row.paired_saving is not None
        and row.paired_saving < 0
    )


def table(report: Report) -> str:
    by_scenario = FrozenOrderedDict.of_pairs(
        (
            scenario,
            FrozenList.of(
                sample
                for sample in report.samples
                if sample.scenario is scenario
            ),
        )
        for scenario in Scenario
    )
    summaries = FrozenOrderedDict.of_pairs(
        (scenario, summarize(samples))
        for scenario, samples in by_scenario.items()
    )
    inversions = FrozenList.of(
        f"{slower} had higher reuse and took longer than {faster}."
        for slower, faster in slower_with_more_reuse(summaries)
    )
    return "\n".join((
        f"{report.check} function keys and wall time",
        f"{report.fixture} fixture {report.fixture_digest}",
        f"Librarian {report.revision}, key format {report.key_format}",
        f"{report.runner}, {', '.join(report.indexers)}",
        "scenario              n | incremental | full | eligible reused executed unkeyable | invalid stale | paired saving",
        *starmap(_line, summaries.items()),
        "",
        "Median incremental phases",
        *starmap(_phases, by_scenario.items()),
        "",
        *(
            f"{scenario} reused {row.reused} units and took longer than full pytest."
            for scenario, row in summaries.items()
            if _slower_than_full(row)
        ),
        *inversions,
        *(
            finding
            for sample in report.samples
            for finding in _findings(sample)
        ),
        "",
        report.cache_state,
        "",
        f"Rerun with {report.command}",
    ))

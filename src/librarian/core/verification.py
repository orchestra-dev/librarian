from enum import Enum, auto
from itertools import chain
from json import dumps
from typing import Final, NewType, assert_never
lazy from collections.abc import Iterator

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
)
from std.consumers import duplicated
from std.record import amend, field, record, to
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet

from librarian.core.declarations import AlwaysRuns
from librarian.core.digests import content_digest
from librarian.core.holds import unit_key
from librarian.core.keys import Key
from librarian.core.outcomes import (
    Evidence,
    NonDeterministic,
    Observed,
    Passed,
)
from librarian.core.reaches import execution_required
from librarian.core.receipts import Coverage
from librarian.core.tree import NotADirectory, Untracked
from librarian.core.units import (
    Included,
    InFile,
    InPart,
    Local,
    Mutant,
    NamedTest,
    RuleGroup,
    RuleTool,
    TestCase,
    Unit,
)
lazy from librarian.core.hermetic import RunnerProfile
lazy from librarian.core.keys import Part, Pins
lazy from librarian.core.outcomes import Noted, Outcome
lazy from librarian.core.reaches import UnitKey
lazy from librarian.core.tree import File, FileTree, RepoPath
lazy from librarian.core.units import Check, RuleEntry, RuleId

ScopeName = NewType("ScopeName", str)
LocalCheck = NewType("LocalCheck", str)
LocalBinding = NewType("LocalBinding", str)
NO_LOCAL_BINDINGS: Final = FrozenOrderedDict[str, LocalBinding]()


@record
class Target:
    scope: ScopeName
    unit: Unit
    tests: FrozenOrderedSet[Unit] = FrozenOrderedSet[Unit]()


@record
class RuleSelection:
    definition: RuleEntry
    arguments: FrozenList[str] = field(default_factory=FrozenList)


class ScanUnits(Enum):
    RULE_ON_FILE = auto()
    FILE = auto()


@record
class FileScan:
    check: Check
    files: FrozenOrderedSet[File]
    rules: FrozenOrderedDict[RuleId, RuleSelection]
    units: ScanUnits = ScanUnits.RULE_ON_FILE


type Request = FileScan | FrozenList[Target]
type Targets = FrozenOrderedDict[str, FrozenList[Target]]


def _entries(rule: RuleId, *, item: RuleSelection) -> Iterator[RuleEntry]:
    yield RuleTool(id=rule, arguments=item.arguments)
    yield item.definition


def _scan_check(
    scan: FileScan,
    *,
    rules: OrderedMapping[RuleId, RuleSelection],
) -> Check:
    check = scan.check
    match check.rule:
        case RuleGroup(rules=adapters):
            base = adapters
        case single:
            base = FrozenList(single)
    members = FrozenList.of(
        entry
        for name, item in rules.items()
        for entry in _entries(name, item=item)
    )
    return amend(check, to(Check, rule=RuleGroup(rules=base + members)))


def rule_scope(rule: str, *, path: RepoPath) -> ScopeName:
    return ScopeName(f"{rule} {path}")


def _grouped(scan: FileScan, *, part: Part) -> Target:
    paths = FrozenOrderedSet.of(file.path for file in scan.files)
    check = _scan_check(scan, rules=scan.rules)
    return Target(
        scope=ScopeName(str(part.path) or "."),
        unit=Unit(
            check=amend(
                check, to(Check, reach=Local(inputs=Included(paths=paths)))
            ),
            subject=InPart(part=part),
        ),
    )


def _scan(
    scan: FileScan,
    *,
    part: Part,
    enforced: OrderedSet[RunnerProfile],
) -> Iterator[Target]:
    if not scan.files or not scan.rules:
        return
    if (
        scan.check.reach == Local()
        and execution_required(scan.check, enforced=enforced) is not None
    ):
        yield _grouped(scan, part=part)
        return
    if scan.units is ScanUnits.FILE:
        together = _scan_check(scan, rules=scan.rules)
        yield from (
            Target(
                scope=ScopeName(str(file.path)),
                unit=Unit(check=together, subject=InFile(file=file)),
            )
            for file in scan.files
        )
        return
    for name, rule in scan.rules.items():
        check = _scan_check(scan, rules=FrozenOrderedDict((name, rule)))
        yield from (
            Target(
                scope=rule_scope(name, path=file.path),
                unit=Unit(check=check, subject=InFile(file=file)),
            )
            for file in scan.files
        )


def targets(
    requests: OrderedMapping[str, Request],
    *,
    part: Part,
    enforced: OrderedSet[RunnerProfile],
) -> Targets:
    return FrozenOrderedDict.of_pairs(
        (
            name,
            FrozenList.of(_scan(request, part=part, enforced=enforced))
            if isinstance(request, FileScan)
            else request,
        )
        for name, request in requests.items()
    )


def required(work: Targets) -> Iterator[Unit]:
    yield from (
        unit
        for target in chain.from_iterable(work.values())
        for unit in (target.unit, *target.tests)
    )


class Requirement(Enum):
    TEST_AUDIT = auto()
    MUTATION_WITNESS = auto()
    FRESH_SCAN = auto()


@record
class Planned:
    scope: ScopeName
    unit: Unit
    fingerprint: Key
    required: AlwaysRuns | Requirement | None

    @property
    def key(self) -> Key | None:
        return None if self.required is not None else self.fingerprint

    @property
    def needs_run(self) -> bool:
        return self.required is not None or isinstance(
            self.unit.subject, TestCase
        )


@record
class Refusal:
    check: str
    scope: ScopeName
    reason: str


@record
class Plan:
    part: Part
    checks: FrozenOrderedDict[str, FrozenList[Planned]]
    refusals: FrozenList[Refusal] = field(default_factory=FrozenList)

    def keys(self) -> Iterator[Key]:
        if self.refusals:
            return
        yield from (
            key
            for work in self.checks.values()
            for item in work
            if (key := item.key) is not None
        )

    def audited_keys(self) -> Iterator[Key]:
        if self.refusals:
            return
        yield from (
            item.key
            for work in self.checks.values()
            for item in work
            if item.key is not None and isinstance(item.unit.subject, TestCase)
        )

    def demoted(self, rejected: OrderedSet[Key]) -> Plan:
        if not rejected or self.refusals:
            return self
        checks = FrozenOrderedDict.of_pairs(
            (name, FrozenList.of(_demoted(item, rejected) for item in work))
            for name, work in self.checks.items()
        )
        return amend(self, to(Plan, checks=checks))

    def expected(
        self,
        *,
        local: OrderedMapping[str, LocalBinding] = NO_LOCAL_BINDINGS,
    ) -> Iterator[str]:
        if self.refusals:
            return
        yield from (
            stamp
            for name, work in self.checks.items()
            if (
                stamp := _execution(
                    self.part, name=name, work=work, local=local.get(name)
                )
            )
            is not None
        )

    def coverage(
        self,
        *,
        local: OrderedMapping[str, LocalBinding] = NO_LOCAL_BINDINGS,
    ) -> Coverage:
        if self.refusals:
            return Coverage()
        shared = (
            _binding(self.part, name=name, work=work)
            for name, work in self.checks.items()
            if any(
                item.key is not None or isinstance(item.unit.subject, TestCase)
                for item in work
            )
        )
        return Coverage(
            executions=FrozenList.of(self.expected(local=local)),
            bindings=FrozenList.of(shared),
        )


def _demoted(item: Planned, rejected: OrderedSet[Key]) -> Planned:
    match item.unit.subject:
        case TestCase() if item.key in rejected:
            return amend(item, to(Planned, required=Requirement.TEST_AUDIT))
        case _:
            return item


def _binding(part: Part, *, name: str, work: OrderedSequence[Planned]) -> str:
    covered = FrozenList.of(
        (item.scope, item.fingerprint, item.needs_run) for item in work
    )
    document = dumps(
        ("execution", str(part.path), name, covered), separators=(",", ":")
    )
    return content_digest(document.encode())


def _execution(
    part: Part,
    *,
    name: str,
    work: OrderedSequence[Planned],
    local: LocalBinding | None,
) -> str | None:
    if not any(item.needs_run for item in work):
        return None
    stamp = _binding(part, name=name, work=work)
    if local is None:
        return stamp
    document = dumps(("checkout", stamp, local), separators=(",", ":"))
    return content_digest(document.encode())


def _required(unit: Unit) -> Requirement | None:
    match unit.subject:
        case Mutant():
            return Requirement.MUTATION_WITNESS
        case TestCase(case=None) if unit.check.tool.name == "pytest":
            return None
        case TestCase() | NamedTest():
            return Requirement.TEST_AUDIT
        case _:
            return None


def _reason(found: UnitKey | None) -> str | None:
    match found:
        case str():
            return None
        case None:
            return "librarian returned no key"
        case Untracked(path=path):
            return f"the snapshot has no file contents for {path}"
        case NotADirectory(path=path):
            return f"{path} is not a directory"
        case _:
            return str(found)


def _fingerprint(unit: Unit, *, key: Key) -> Key:
    match unit.subject:
        case TestCase(case=str() as case):
            return Key(
                content_digest(
                    dumps((key, case), separators=(",", ":")).encode()
                )
            )
        case _:
            return key


def _invalid(target: Target) -> str | None:
    match target.unit.subject:
        case Mutant():
            pass
        case _:
            if target.tests:
                return "only a mutation can declare additional covering tests"
    if any(
        not isinstance(test.subject, TestCase | NamedTest)
        for test in target.tests
    ):
        return "a mutation's covering units must be tests"
    return None


@record
class Resolution:
    part: Part
    pins: Pins
    tree: FileTree
    fingerprints: FrozenOrderedDict[Unit, UnitKey]
    blocked: FrozenOrderedDict[Unit, AlwaysRuns]

    def _item(self, target: Target, *, name: str) -> Planned | Refusal:
        unit = target.unit
        if reason := _invalid(target):
            return Refusal(check=name, scope=target.scope, reason=reason)
        selected = (unit, *target.tests)
        for each in selected:
            if reason := _reason(self.fingerprints.get(each)):
                return Refusal(check=name, scope=target.scope, reason=reason)
        match reads := FrozenList.of(
            _fingerprint(each, key=found)
            for each in selected
            if isinstance(found := self.fingerprints.get(each), str)
        ):
            case [fingerprint]:
                pass
            case _:
                fingerprint = unit_key(unit, reads=reads, pins=self.pins)
        return Planned(
            unit=unit,
            scope=target.scope,
            fingerprint=fingerprint,
            required=self.blocked.get(unit) or _required(unit),
        )

    def _scan_error(self, request: FileScan, *, name: str) -> Refusal | None:
        if not request.rules and (first := next(iter(request.files), None)):
            return Refusal(
                check=name,
                scope=ScopeName(str(first.path)),
                reason="no rules were supplied for the selected files",
            )
        if missing := next(
            (
                file
                for file in request.files
                if self.tree.file(file.path) != file
            ),
            None,
        ):
            return Refusal(
                check=name,
                scope=ScopeName(str(missing.path)),
                reason=f"the snapshot no longer has the selected file {missing.path}",
            )
        return None

    def _planned(
        self,
        request: Request | None,
        *,
        group: OrderedSequence[Planned | Refusal],
    ) -> FrozenList[Planned]:
        planned = FrozenList.of(
            item for item in group if isinstance(item, Planned)
        )
        match request:
            case FileScan() if (
                (request.check.reach == Local())
                and (len(planned) > 1)
                and (all(item.required is not None for item in planned))
            ):
                target = _grouped(request, part=self.part)
                fingerprint = unit_key(
                    target.unit,
                    reads=FrozenList.of(item.fingerprint for item in planned),
                    pins=self.pins,
                )
                return FrozenList(
                    Planned(
                        unit=target.unit,
                        scope=target.scope,
                        fingerprint=fingerprint,
                        required=Requirement.FRESH_SCAN,
                    )
                )
            case _:
                pass
        return planned

    def plan(
        self,
        work: Targets,
        *,
        requests: OrderedMapping[str, Request],
    ) -> Plan:
        found = FrozenOrderedDict.of_pairs(
            (
                name,
                FrozenList.of(
                    self._item(target, name=name) for target in group
                ),
            )
            for name, group in work.items()
        )
        return Plan(
            part=self.part,
            checks=FrozenOrderedDict.of_pairs(
                (
                    name,
                    self._planned(requests.get(name), group=group),
                )
                for name, group in found.items()
            ),
            refusals=FrozenList(
                *(
                    error
                    for name, request in requests.items()
                    if isinstance(request, FileScan)
                    if (error := self._scan_error(request, name=name))
                ),
                *(
                    item
                    for group in found.values()
                    for item in group
                    if isinstance(item, Refusal)
                ),
                *(
                    Refusal(
                        check=name,
                        scope=ScopeName("."),
                        reason="duplicate subject name",
                    )
                    for name, group in work.items()
                    if ((item.scope for item in group) ^ duplicated(at_most=1))
                ),
            ),
        )


@record
class Execute: ...


@record
class Verify:
    executions: FrozenOrderedSet[str] = FrozenOrderedSet[str]()
    local: FrozenOrderedDict[str, LocalBinding] = NO_LOCAL_BINDINGS


type Purpose = Execute | Verify


@record
class Unproven: ...


@record
class Decision:
    item: Planned
    result: Outcome | Execute | Unproven
    evidence: Noted | None = None


def audited(note: Noted | None) -> Observed | None:
    match note:
        case Observed(outcome=Passed(), evidence=Evidence.PYTEST_READS):
            return note
        case _:
            return None


def _decide(
    item: Planned,
    *,
    purpose: Purpose,
    noted: OrderedMapping[Key, Noted | None],
    stamp: str | None,
) -> Decision:
    match purpose:
        case Verify() if (
            item.required is not None and stamp in purpose.executions
        ):
            return Decision(item=item, result=Passed())
        case _:
            pass
    found = noted.get(item.fingerprint) if item.key is not None else None
    match found:
        case Observed() if (
            not isinstance(item.unit.subject, TestCase)
            or not isinstance(found.outcome, Passed)
            or audited(found) is not None
        ):
            return Decision(item=item, result=found.outcome, evidence=found)
        case _:
            pass
    match purpose:
        case Execute():
            return Decision(item=item, result=purpose, evidence=found)
        case Verify():
            ran = item.needs_run and stamp in purpose.executions
            result = (
                Passed()
                if ran and not isinstance(found, NonDeterministic)
                else Unproven()
            )
            return Decision(item=item, result=result, evidence=found)
        case _:
            assert_never(purpose)


def confirmed(
    item: Planned,
    *,
    noted: OrderedMapping[Key, Noted | None],
) -> bool:
    decision = _decide(item, purpose=Verify(), noted=noted, stamp=None)
    return isinstance(decision.result, Passed)


def decisions(
    plan: Plan,
    *,
    purpose: Purpose,
    noted: OrderedMapping[Key, Noted | None],
) -> OrderedMapping[str, FrozenList[Decision]]:
    if plan.refusals:
        return FrozenOrderedDict()
    return FrozenOrderedDict.of_pairs(
        (
            name,
            FrozenList.of(
                _decide(item, purpose=purpose, noted=noted, stamp=stamp)
                for item in work
            ),
        )
        for name, work in plan.checks.items()
        for stamp in (
            _execution(
                plan.part, name=name, work=work, local=purpose.local.get(name)
            )
            if isinstance(purpose, Verify)
            else None,
        )
    )

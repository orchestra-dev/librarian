import std.files
from hashlib import sha256
from itertools import zip_longest
from math import isfinite
from pathlib import Path, PurePosixPath
from string import hexdigits
from typing import Final, Literal, assert_never, final

from std.codec import Json, Tags
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
    OrderedSet,
)
from std.files import read
from std.record import record
from std.result import Ok, raised

from librarian.core.receipts import Checkout
from librarian.shell.runtime import run
from tools.measure.paired_results import Diagnostic, diagnostic_order


@final
@record
class File:
    path: PurePosixPath
    sha256: str


@final
@record
class Begin:
    record: Literal["begin"]
    head: str
    tree: str
    runner_revision: str
    inventory: FrozenList[File]


@final
@record
class Dependency:
    key: str
    answer: str


@final
@record
class Proof:
    context_sha256: str
    sha256: str
    role: str
    dependencies: FrozenList[Dependency]

    def valid(self) -> bool:
        return (
            digest(self.context_sha256)
            and digest(self.sha256)
            and bool(self.role)
            and len(FrozenOrderedSet.of(dep.key for dep in self.dependencies))
            == len(self.dependencies)
            and all(dep.key and digest(dep.answer) for dep in self.dependencies)
        )


@final
@record
class Visit:
    record: Literal["visit"]
    path: PurePosixPath
    reason: str
    findings: FrozenList[Diagnostic]
    proof: Proof | None
    parse: Literal["parsed", "unparsed"]


@final
@record
class Reuse:
    record: Literal["reuse"]
    path: PurePosixPath
    reason: str
    findings: FrozenList[Diagnostic]
    proof: Proof | None


@final
@record
class End:
    record: Literal["end"]
    validation_seconds: float


@final
@record
class Observation:
    begin: Begin
    files: FrozenOrderedDict[PurePosixPath, Visit | Reuse]
    validation_seconds: float


SHA256_LENGTH: Final = 64
TRACE: Final = Json(Begin | Visit | Reuse | End, tags=Tags.OMITTED)


def digest(value: str) -> bool:
    return len(value) == SHA256_LENGTH and all(
        char in hexdigits for char in value
    )


def valid_file(file: File) -> bool:
    return (
        not file.path.is_absolute()
        and ".." not in file.path.parts
        and file.path != PurePosixPath()
        and digest(file.sha256)
    )


def valid_decision(row: Visit | Reuse) -> bool:
    if not row.reason or any(
        finding.path != row.path for finding in row.findings
    ):
        return False
    match row:
        case Reuse(reason="proven", proof=Proof() as proof, findings=findings):
            return not findings and proof.valid()
        case Visit(proof=proof):
            return proof is None or proof.valid()
        case _:
            return False


def observation(path: Path) -> Observation | None:
    text = raised((path >> read >> std.files.text).on(FileNotFoundError) | Ok("") > run)
    rows = FrozenList.of(TRACE.parse(line) for line in text.splitlines())
    match FrozenList.of(
        row.value if isinstance(row, Ok) else None for row in rows
    ):
        case (Begin() as begin, *decisions, End() as end):
            return collect(begin, FrozenList.of(decisions), end=end)
        case _:
            return None


def collect(
    begin: Begin,
    decisions: OrderedSequence[Begin | Visit | Reuse | End | None],
    *,
    end: End,
) -> Observation | None:
    paths = FrozenOrderedSet.of(file.path for file in begin.inventory)
    files = FrozenOrderedDict.of_pairs(
        (row.path, row)
        for row in decisions
        if isinstance(row, (Visit, Reuse)) and valid_decision(row)
    )
    complete = (
        bool(paths)
        and len(paths) == len(begin.inventory) == len(files) == len(decisions)
        and all(path in files for path in paths)
    )
    seconds = end.validation_seconds
    valid_header = (
        all(map(valid_file, begin.inventory))
        and isfinite(seconds)
        and seconds >= 0
    )
    if (
        not complete
        or not valid_header
        or not proofs_match_inventory(begin, files)
    ):
        return None
    return Observation(
        begin=begin, files=files, validation_seconds=end.validation_seconds
    )


def proofs_match_inventory(
    begin: Begin,
    files: OrderedMapping[PurePosixPath, Visit | Reuse],
) -> bool:
    return all(
        proof.sha256 == file.sha256
        for file in begin.inventory
        if (row := files.get(file.path)) is not None
        if (proof := row.proof) is not None
    )


def bind(
    trace: Observation,
    *,
    checkout: Checkout,
    root: Path,
    revision: str,
    tracked: OrderedSet[PurePosixPath],
) -> str | None:
    begin = trace.begin
    if (begin.head, begin.tree, begin.runner_revision) != (
        checkout.commit,
        checkout.tree,
        revision,
    ):
        return "observer checkout or runner revision"
    for file in begin.inventory:
        contents = (
            (root / file.path) >> read > run
            if file.path in tracked
            else None
        )
        match contents:
            case Ok(data) if sha256(data).hexdigest() == file.sha256:
                pass
            case _:
                return f"observer file content: {file.path}"
    return None


def file_path(file: File) -> PurePosixPath:
    return file.path


def compare_observations(
    baseline: Observation,
    candidate: Observation,
    *,
    warm: Observation,
) -> str | None:
    baseline_files = sorted(baseline.begin.inventory, key=file_path)
    candidate_files = sorted(candidate.begin.inventory, key=file_path)
    for first, second in zip_longest(baseline_files, candidate_files):
        if first != second:
            return f"Boolean file inventory: {first!r} != {second!r}"
    for path in sorted(baseline.files):
        fresh = baseline.files.get(path)
        other = candidate.files.get(path)
        match fresh, other:
            case ((Visit() | Reuse()), (Visit() | Reuse())):
                if difference := file_difference(
                    fresh, other, prior=warm.files.get(path)
                ):
                    return difference
            case _:
                return f"missing Boolean decision: {path}"
    return None


def file_difference(
    fresh: Visit | Reuse,
    other: Visit | Reuse,
    *,
    prior: Visit | Reuse | None,
) -> str | None:
    match fresh:
        case Visit(proof=None):
            return visited_difference(fresh, other, prior=prior)
        case _:
            return f"missing baseline visit: {fresh.path}"


def visited_difference(
    fresh: Visit,
    other: Visit | Reuse,
    *,
    prior: Visit | Reuse | None,
) -> str | None:
    match other:
        case Reuse():
            if not proven_reuse(prior, decision=other, fresh=fresh):
                return f"unproven reuse: {other.path}"
        case Visit():
            if fresh.parse != other.parse:
                return f"different parse outcome: {other.path}"
        case _:
            assert_never(other)
    left = sorted(fresh.findings, key=diagnostic_order)
    right = sorted(other.findings, key=diagnostic_order)
    return next(
        (
            f"raw Boolean findings for {other.path}: {first!r} != {second!r}"
            for first, second in zip_longest(left, right)
            if first != second
        ),
        None,
    )


def proven_reuse(
    prior: Visit | Reuse | None,
    *,
    decision: Reuse,
    fresh: Visit,
) -> bool:
    return (
        fresh.parse == "parsed"
        and isinstance(prior, Visit)
        and prior.parse == "parsed"
        and not prior.findings
        and decision.proof is not None
        and prior.proof == decision.proof
    )

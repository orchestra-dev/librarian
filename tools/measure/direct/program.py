from os import environ, getloadavg, sched_getaffinity
from pathlib import Path
from sys import argv, stderr
from time import monotonic
from typing import Final, Literal, final

from std.codec import Codec, Json
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    OrderedSequence,
    tally,
)
from std.command import ToFile, executed
from std.files import ensured_directory, read, resolved_path
from std.record import record
from std.result import Ok, raised

from librarian.core.receipts import Checkout
from librarian.shell.infrastructure.shared.files import waiting
from librarian.shell.runtime import run
from tools.measure.paired.program import (
    RECEIPT,
    Arm,
    Execution,
    Project,
    Runner,
    Sample,
    checkout,
    edit_checkout,
    environment,
    executable,
    git,
    install_project,
    make_directory,
    reserve,
    save_report,
    save_text,
)
from tools.measure.paired_results import Check, Results, check_results
from tools.measure.paired_workload import (
    BASELINE_REVISION,
    EDITS,
    PROJECT_REVISION,
    Edit,
)

RETAINED_COSTS: Final = FrozenList((
    "Process startup, pinned tool preflight, initial graph/index preparation and discovery",
    "Standards stage scheduling, worker allocation, rule and command execution, pytest audit, logs and local duration records",
))
OMITTED_COSTS: Final = FrozenList((
    "Outcome lookup, post-run graph refresh and validation",
    "Outcome storage and synchronization, shared publication and receipt handling",
    "Raw Boolean observation runs separately after the timed process",
))


@final
@record
class Report:
    edit: str
    command: FrozenList[str]
    execution: Execution
    results: Results
    checkout: Checkout
    boolean_observer_status: int | None
    comparison: Literal["comparable", "incomparable"]
    gaps: FrozenList[str]
    candidate_seconds_saved: float | None
    project_revision: str = PROJECT_REVISION
    runner_revision: str = BASELINE_REVISION
    retained_costs: FrozenList[str] = RETAINED_COSTS
    omitted_costs: FrozenList[str] = OMITTED_COSTS
    differing_costs: FrozenList[str] = FrozenList((
        "Direct invocation tracing and a separately primed local cache",
    ))


def check_label(row: Check) -> str:
    return f"{row.language} {row.kind} {row.check} {row.scope}"


def coverage_gaps(expected: Results, direct: Results) -> FrozenList[str]:
    wanted = tally(map(check_label, expected.checks))
    actual = tally(map(check_label, direct.checks))
    return FrozenList((
        *(
            f"Missing direct result for {key}"
            for key, count in wanted.items()
            for _ in range(count - actual.get(key, 0))
        ),
        *(
            f"Extra direct result for {key}"
            for key, count in actual.items()
            for _ in range(count - wanted.get(key, 0))
        ),
    ))


def loaded[T](path: Path, *, codec: Codec[str, T]) -> T | None:
    payload = raised((path >> read(str)).on(FileNotFoundError) | Ok("") > run)
    parsed = codec.parse(payload)
    return parsed.value if isinstance(parsed, Ok) else None


def file_matches(reference: Path, actual: Path) -> bool:
    inputs = (reference >> read(bytes)) & (actual >> read(bytes))
    match inputs > run:
        case Ok(value=(left, right)):
            return left == right
        case _:
            return False


def result_gaps(
    baseline: Sample,
    candidate: Sample,
    *,
    results: Results,
    execution: Execution,
) -> FrozenList[str]:
    inventory = coverage_gaps(baseline.results, results)
    missing = FrozenList(
        f"{arm} evidence missing: {item}"
        for arm, sample in (("Baseline", baseline), ("Candidate", candidate))
        for item in sample.missing
        if item != "receipt coverage"
    )
    verdict = (
        FrozenList((
            "Direct and paired check findings, stage results or verdicts differ",
        ))
        if baseline.results != results
        or candidate.results != baseline.results
        or execution.status != baseline.status
        or execution.status != candidate.status
        else FrozenList()
    )
    return inventory + missing + verdict


@final
@record
class Paired:
    baseline: Sample | None
    candidate: Sample | None


def paired_samples(folder: Path) -> Paired:
    codec = Json(Sample, preserve_type=False)
    return Paired(
        baseline=loaded(folder / "baseline" / "sample.json", codec=codec),
        candidate=loaded(folder / "candidate" / "sample.json", codec=codec),
    )


def metadata_gaps(arm: Arm, paired: Path) -> FrozenList[str]:
    state = raised(
        ((paired / "state") >> read(str)).on(FileNotFoundError) | Ok("") > run
    )
    completion = (
        FrozenList()
        if state.strip() == "completed"
        else FrozenList(("Paired evaluation did not complete",))
    )
    return completion + FrozenList(
        f"{scope} {name} is missing or differs"
        for scope, folder, names in (
            (
                "Baseline",
                paired / "baseline",
                (
                    "tree",
                    "files",
                    "edit.patch",
                    "warmup.status",
                    "workers",
                    "installed.txt",
                    "toolchain.txt",
                    "launcher.sha256",
                ),
            ),
            (
                "Candidate",
                paired / "candidate",
                (
                    "tree",
                    "files",
                    "edit.patch",
                    "workers",
                    "warmup.status",
                    "toolchain.txt",
                ),
            ),
        )
        for name in names
        if not file_matches(folder / name, arm.folder / name)
    )


def comparison_gaps(
    pair: Paired,
    *,
    results: Results,
    execution: Execution,
) -> FrozenList[str]:
    match pair:
        case Paired(
            baseline=Sample() as baseline, candidate=Sample() as candidate
        ):
            pass
        case _:
            return FrozenList(("Incomplete paired check evidence",))
    if (
        execution.status not in {0, 1}
        or not results.stages
        or not results.checks
        or results.unrecognized_rows
    ):
        return FrozenList(("Incomplete direct check evidence",))
    return result_gaps(
        baseline, candidate, results=results, execution=execution
    )


def direct_command(python: Path) -> FrozenList[str]:
    return FrozenList((
        str(python),
        "-I",
        str(Path(__file__).with_name("pinned_runner")),
    ))


def invoke(arm: Arm, *, command: OrderedSequence[str], name: str) -> Execution:
    commit = git(arm.root, arm.env, "rev-parse", "HEAD").strip()
    env = arm.env | FrozenOrderedDict.of({"LIBRARIAN_OUTCOME_REVISION": commit})
    invocation = executed(
        FrozenList(command),
        cwd=arm.root,
        env=env,
        group=True,
        stdout=ToFile(path=arm.folder / f"{name}.jsonl", mode="truncate"),
        stderr=ToFile(path=arm.folder / f"{name}.stderr", mode="truncate"),
    )
    load, _, _ = getloadavg()
    start = monotonic()
    result = raised(invocation > run)
    execution = Execution(
        status=result.status, seconds=monotonic() - start, load=load
    )
    save_report(
        arm.folder / f"{name}.execution.json",
        execution,
        codec=Json(Execution, preserve_type=False),
    )
    return execution


def prepare(source: Project, folder: Path, *, runner: Runner) -> Arm:
    reserve(folder)
    make_directory(folder / "tmp")
    env = environment(folder) | FrozenOrderedDict.of({
        "GIT_AUTHOR_DATE": "2000-01-01T00:00:00Z",
        "GIT_COMMITTER_DATE": "2000-01-01T00:00:00Z",
        "LIBRARIAN_PAIRED_RUNNER_REVISION": runner.revision,
    })
    command = executable(runner, folder, env=env)
    root = checkout(source, folder, env=env)
    install_project(root, env)
    return Arm(command=command, root=root, folder=folder, env=env)


def observe(arm: Arm) -> int | None:
    observer = environ.get("LIBRARIAN_BASELINE_OBSERVER")
    if observer is None or not Path(observer).is_absolute():
        return None
    make_directory(arm.folder / "evidence")
    result = raised(
        executed(
            FrozenList((str(arm.command.with_name("python")), "-I", observer)),
            cwd=arm.root,
            env=arm.env,
            stdout=ToFile(path=arm.folder / "observer.stdout", mode="truncate"),
            stderr=ToFile(path=arm.folder / "observer.stderr", mode="truncate"),
        )
        > run
    )
    return result.status


def observer_gaps(
    arm: Arm,
    paired: Path,
    *,
    status: int | None,
) -> FrozenList[str]:
    if status != 0:
        return FrozenList((
            "Direct raw Boolean observation is missing or failed",
        ))
    name = Path("evidence/boolean.jsonl")
    if not file_matches(paired / "baseline" / name, arm.folder / name):
        return FrozenList((
            "Direct raw Boolean observation differs from the pinned baseline",
        ))
    return FrozenList()


def outcome_refs(arm: Arm) -> str:
    return git(
        arm.root,
        arm.env,
        "for-each-ref",
        "refs/notes",
        "refs/librarian",
        "refs/worktree/librarian",
    )


def input_gaps(arm: Arm, *, refs: str, before: Checkout) -> FrozenList[str]:
    changed = git(arm.root, arm.env, "status", "--porcelain")
    evidence = FrozenList(
        (arm.root / name) >> read(bytes) > run
        for name in (RECEIPT, ".git/standards-run")
    )
    return FrozenList((
        *(
            ("Direct QA changed the edited checkout",)
            if changed or identity(arm) != before
            else ()
        ),
        *(
            ("Direct QA produced a receipt or outcome refs",)
            if any(isinstance(item, Ok) for item in evidence)
            or outcome_refs(arm) != refs
            else ()
        ),
    ))


def identity(arm: Arm) -> Checkout:
    return Checkout(
        commit=git(arm.root, arm.env, "rev-parse", "HEAD").strip(),
        tree=git(arm.root, arm.env, "rev-parse", "HEAD^{tree}").strip(),
        index=git(arm.root, arm.env, "write-tree").strip(),
    )


def replay(
    arm: Arm,
    *,
    edit: Edit,
    lock: Path,
    command: OrderedSequence[str],
) -> Checkout:
    with waiting(lock):
        warmup = invoke(arm, command=command, name="warmup")
    if (
        warmup.status not in {0, 1}
        or not check_results(arm.folder / "warmup.jsonl").checks
    ):
        message = f"Direct warm-up failed, see {arm.folder / 'warmup.stderr'}"
        raise RuntimeError(message)
    save_text(arm.folder / "warmup.status", str(warmup.status))
    save_text(
        arm.folder / "edit.patch", edit_checkout(arm.root, edit, env=arm.env)
    )
    save_text(
        arm.folder / "tree", git(arm.root, arm.env, "rev-parse", "HEAD^{tree}")
    )
    save_text(arm.folder / "files", git(arm.root, arm.env, "ls-files"))
    assigned = sched_getaffinity(0)
    workers = str(sorted(assigned))
    save_text(arm.folder / "workers", workers)
    return identity(arm)


def measure(arm: Arm, *, paired: Path, edit: Edit) -> Report:
    command = direct_command(arm.command.with_name("python"))
    refs = outcome_refs(arm)
    lock = arm.folder.parent.parent / "full-checks.lock"
    before = replay(arm, edit=edit, lock=lock, command=command)
    with waiting(lock):
        execution = invoke(arm, command=command, name="run")
    results = check_results(arm.folder / "run.jsonl")
    status = observe(arm)
    pair = paired_samples(paired)
    gaps = (
        metadata_gaps(arm, paired)
        + comparison_gaps(pair, results=results, execution=execution)
        + observer_gaps(arm, paired, status=status)
        + input_gaps(arm, refs=refs, before=before)
    )
    candidate = pair.candidate
    return Report(
        edit=edit.name,
        command=command,
        execution=execution,
        results=results,
        checkout=before,
        boolean_observer_status=status,
        comparison="incomparable" if gaps else "comparable",
        gaps=gaps,
        candidate_seconds_saved=execution.seconds - candidate.seconds
        if not gaps and candidate is not None
        else None,
    )


def summary(report: Report) -> str:
    observer = report.boolean_observer_status
    saved = report.candidate_seconds_saved
    observer_line = (
        f"Boolean observer exited {observer}."
        if observer is not None
        else "Boolean observer status was unavailable."
    )
    saving_line = (
        f"Candidate net savings were {saved:+.2f} s."
        if saved is not None
        else "Candidate net savings were unavailable."
    )
    lines = FrozenList((
        f"{report.edit} direct QA was {report.comparison} ({report.execution.seconds:.2f} s)",
        f"Project {report.project_revision} ran under Standards {report.runner_revision}.",
        observer_line,
        saving_line,
        f"Retained costs include {', '.join(report.retained_costs)}.",
        f"Omitted costs include {', '.join(report.omitted_costs)}.",
        f"Differing costs include {', '.join(report.differing_costs)}.",
        *(f"- {gap}" for gap in report.gaps),
    ))
    return "\n".join(lines) + "\n"


def main() -> int:
    match argv[1:]:
        case [source, destination, baseline, paired, name]:
            edit = next((item for item in EDITS if item.name == name), None)
        case _:
            _ = stderr.write(
                "usage: python -m tools.measure.direct SOURCE OUTPUT BASELINE PAIRED_OUTPUT EDIT\n"
            )
            return 2
    if edit is None:
        _ = stderr.write(f"Unknown edit {name}\n")
        return 2
    output = raised(Path(destination) >> resolved_path > run)
    paired_output = raised(Path(paired) >> resolved_path > run)
    if output.is_relative_to(paired_output):
        _ = stderr.write("Direct QA output must be outside paired output\n")
        return 2
    raised(output >> ensured_directory > run)
    project = Project(
        folder=raised(Path(source) >> resolved_path > run),
        revision=PROJECT_REVISION,
    )
    arm = prepare(
        project,
        output / edit.name,
        runner=Runner(checkout=Path(baseline), revision=BASELINE_REVISION),
    )
    report = measure(arm, paired=paired_output / edit.name, edit=edit)
    save_report(
        arm.folder / "direct.json",
        report,
        codec=Json(Report, preserve_type=False),
    )
    save_text(
        arm.folder / "state",
        f"{report.comparison}\n",
    )
    _ = stderr.write(summary(report))
    return report.execution.status

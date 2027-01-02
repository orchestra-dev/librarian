from enum import StrEnum, auto
from functools import partial
from hashlib import sha256
from math import isfinite
from os import environ, getloadavg, sched_getaffinity
from pathlib import Path, PurePosixPath
from sys import argv, stderr, stdout
from time import monotonic
from typing import Final, Literal, assert_never, final

import std.files
from std import blocking
from std.codec import Codec, Json, Tags, decode
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
)
from std.command import Argv, Stops, ToFile, executed
from std.files import (
    File,
    New,
    ensured_directory,
    read,
    renamed,
    resolved_path,
    unlinked,
)
from std.record import amend, record, to
from std.result import Err, Ok, catching, raised

from librarian.core.receipts import Checkout, Receipt
from librarian.shell.infrastructure.shared.files import waiting
from librarian.shell.runtime import run
from tools.measure.paired_observations import (
    Observation,
    Reuse,
    Visit,
    bind,
    compare_observations,
    observation,
)
from tools.measure.paired_results import Results, check_results
from tools.measure.paired_scoring import Savings, savings
from tools.measure.paired_workload import (
    BASELINE_REVISION,
    CANDIDATE_REVISION,
    EDITS,
    PROJECT_REVISION,
    Edit,
    Order,
)

RECEIPT: Final = ".git/standards-receipt.json"
MISSING_STREAM: Final = FrozenList("check and test inventories", "diagnostics")
OBSERVER: Final = "boolean.jsonl"
CURRENT: Final = ".git/standards-run"


@final
@record
class Project:
    folder: Path
    revision: str


@final
@record
class Runner:
    checkout: Path
    revision: str


@final
@record
class Execution:
    status: int
    seconds: float
    load: float


@final
@record
class Sample:
    status: int
    seconds: float
    load: float
    receipt: Receipt | None
    results: Results
    missing: FrozenList[str]


class Agreement(StrEnum):
    MATCH = auto()
    DIFFER = auto()
    MISSING = auto()


@final
@record
class Comparison:
    baseline_status: int
    candidate_status: int
    check_results: Agreement
    difference: str | None = None


@final
@record
class Plan:
    project_revision: str
    baseline_revision: str
    candidate_revision: str
    edits: FrozenList[Edit]
    independent_pairs: int
    repetitions: int
    incomplete: str
    cache_state: str
    purpose: str


@final
@record
class Pair:
    edit: Edit
    baseline: Execution | None
    candidate: Execution | None
    difference: str | None
    validation_seconds: float | None
    baseline_visits: int | None = None
    candidate_visits: int | None = None
    candidate_reuses: int | None = None


@final
@record
class Score:
    pairs: FrozenList[Pair]
    timing: Savings
    baseline_seconds: float
    candidate_seconds: float
    validation_seconds: float
    decision: Literal["release", "block"]
    workload_issue: str | None


def make_directory(path: Path) -> None:
    raised(blocking.call(path.mkdir, catching=OSError) > run)


def save_text(path: Path, text: str) -> None:
    _ = raised(text >> File(path) > run)


def save_bytes(path: Path, data: bytes) -> None:
    _ = raised(data >> File(path) > run)


def save_report[T](path: Path, report: T, *, codec: Codec[str, T]) -> None:
    rendered = raised(codec.render(report))
    save_text(path, rendered)


def reserve(slot: Path) -> None:
    make_directory(slot)
    save_text(slot / "state", "started\n")


def environment(folder: Path, *, revision: str) -> FrozenOrderedDict[str, str]:
    return FrozenOrderedDict(
        ("PATH", environ.get("PATH", "")),
        ("HOME", str(Path.home())),
        ("LANG", "C.UTF-8"),
        ("XDG_CACHE_HOME", str(folder / "cache")),
        ("XDG_STATE_HOME", str(folder / "state-home")),
        ("XDG_CONFIG_HOME", str(folder / "config")),
        ("UV_CACHE_DIR", str(Path.home() / ".cache/uv")),
        ("TMPDIR", str(folder / "tmp")),
        ("LIBRARIAN_PAIRED_EVIDENCE", str(folder / "evidence")),
        ("LIBRARIAN_OUTCOME_SCOPE", "main"),
        ("LIBRARIAN_PAIRED_RUNNER_REVISION", revision),
        ("GIT_AUTHOR_DATE", "2000-01-01T00:00:00Z"),
        ("GIT_COMMITTER_DATE", "2000-01-01T00:00:00Z"),
        ("GIT_CONFIG_GLOBAL", "/dev/null"),
        ("GIT_CONFIG_NOSYSTEM", "1"),
        ("GIT_ALLOW_PROTOCOL", "file"),
        ("GIT_TERMINAL_PROMPT", "0"),
    )


def checked_command(
    folder: Path,
    env: OrderedMapping[str, str],
    *args: str,
) -> bytes:
    result = raised(Argv(*args) >> executed(cwd=folder, env=env) > run)
    if result.status:
        message = f"{next(iter(args))} exited {result.status}: {result.stderr.decode()}"
        raise RuntimeError(message)
    return result.stdout


def git(folder: Path, env: OrderedMapping[str, str], *args: str) -> str:
    return checked_command(
        folder, env, "git", "-c", "core.hooksPath=/dev/null", *args
    ).decode()


def checked_runner(path: Path, *, revision: str, output: Path) -> Runner:
    source = raised(
        blocking.call(partial(path.resolve, strict=True), catching=OSError)
        > run
    )
    env = environment(output, revision=revision)
    if git(source, env, "rev-parse", "HEAD").strip() != revision or git(
        source, env, "status", "--porcelain"
    ):
        message = f"Expected a clean tool checkout at {revision} in {source}"
        raise ValueError(message)
    return Runner(checkout=source, revision=revision)


def executable(
    runner: Runner,
    folder: Path,
    *,
    env: OrderedMapping[str, str],
) -> Path:
    source = runner.checkout
    command = source / ".venv/bin/checks"
    python = command.with_name("python")
    inventory = checked_command(source, env, str(python), "-VV")
    installed = checked_command(
        source, env, "uv", "pip", "freeze", "--python", str(python)
    )
    save_bytes(folder / "installed.txt", inventory + installed)
    save_bytes(
        folder / "toolchain.txt",
        inventory
        + b"".join(
            checked_command(source, env, tool, "--version")
            for tool in ("uv", "node", "npm", "git")
        ),
    )
    launcher = raised(command >> read > run)
    save_text(folder / "launcher.sha256", sha256(launcher).hexdigest())
    return command


def checkout(
    source: Project,
    folder: Path,
    *,
    env: OrderedMapping[str, str],
) -> Path:
    remote = folder / "publication.git"
    root = folder / "checkout"
    _ = git(
        folder,
        env,
        "init",
        "--bare",
        "--initial-branch=main",
        str(remote),
    )
    _ = git(
        remote,
        env,
        "fetch",
        str(source.folder),
        f"{source.revision}:refs/heads/main",
    )
    _ = git(folder, env, "clone", "--no-local", str(remote), str(root))
    _ = git(root, env, "config", "user.email", "measurement@localhost")
    _ = git(root, env, "config", "user.name", "Measurement")
    return root


def invoke(
    command: Path,
    cwd: Path,
    *,
    env: OrderedMapping[str, str],
    prefix: Path,
    mode: Literal["run", "verify"] = "run",
) -> Execution:
    return timed(
        FrozenList(str(command), mode), cwd=cwd, env=env, prefix=prefix
    )


def timed(
    command: OrderedSequence[str],
    *,
    cwd: Path,
    env: OrderedMapping[str, str],
    prefix: Path,
) -> Execution:
    invocation = Argv(*command) >> executed(
        cwd=cwd,
        env=env,
        stops=Stops.GROUP,
        stdout=ToFile(path=prefix.with_suffix(".jsonl"), mode="truncate"),
        stderr=ToFile(path=prefix.with_suffix(".stderr"), mode="truncate"),
    )
    load, _, _ = getloadavg()
    start = monotonic()
    result = raised(invocation > run)
    execution = Execution(
        status=result.status, seconds=monotonic() - start, load=load
    )
    save_report(
        prefix.with_suffix(".execution.json"),
        execution,
        codec=Json(Execution, tags=Tags.OMITTED),
    )
    return execution


def edit_checkout(
    root: Path,
    edit: Edit,
    *,
    env: OrderedMapping[str, str],
) -> str:
    target = root / edit.path
    contents = raised(target >> read >> std.files.text > run)
    if contents.count(edit.before) != 1:
        message = f"Expected one edit site in {edit.path}"
        raise ValueError(message)
    save_text(target, contents.replace(edit.before, edit.after))
    path_text = edit.path.as_posix()
    patch = git(root, env, "diff", "--no-ext-diff", "--", path_text)
    _ = git(root, env, "add", "--", path_text)
    _ = git(root, env, "commit", "-m", edit.name)
    _ = git(root, env, "push", "origin", "main")
    return patch


@final
@record
class Arm:
    command: Path
    root: Path
    folder: Path
    env: FrozenOrderedDict[str, str]
    checkout: Checkout


def install_project(root: Path, env: OrderedMapping[str, str]) -> None:
    _ = checked_command(root, env, "uv", "sync", "--offline", "--frozen")
    _ = checked_command(
        root / "viewer",
        env,
        "npm",
        "ci",
        "--prefer-offline",
        "--no-audit",
        "--no-fund",
    )


def clear_warmup(root: Path, folder: Path) -> None:
    raised(
        ((root / RECEIPT) >> unlinked).on(FileNotFoundError) | Ok(None) > run
    )
    raised(renamed(folder / "evidence", to=folder / "warmup-evidence") > run)
    make_directory(folder / "evidence")


def provision(source: Project, folder: Path, *, runner: Runner) -> Arm:
    make_directory(folder)
    make_directory(folder / "tmp")
    make_directory(folder / "evidence")
    env = environment(folder, revision=runner.revision)
    command = executable(runner, folder, env=env)
    root = checkout(source, folder, env=env)
    install_project(root, env)
    return Arm(
        command=command,
        root=root,
        folder=folder,
        env=env,
        checkout=checkout_identity(root, env),
    )


def edited(arm: Arm, *, edit: Edit) -> Arm:
    root, env, folder = arm.root, arm.env, arm.folder
    save_text(folder / "edit.patch", edit_checkout(root, edit, env=env))
    save_text(folder / "tree", git(root, env, "rev-parse", "HEAD^{tree}"))
    save_text(folder / "files", git(root, env, "ls-files"))
    workers = sorted(sched_getaffinity(0))
    save_text(folder / "workers", str(workers))
    identity = checkout_identity(root, env)
    save_report(
        folder / "checkout.json",
        identity,
        codec=Json(Checkout, tags=Tags.OMITTED),
    )
    save_text(folder / "launcher", str(arm.command))
    return amend(arm, to(Arm, checkout=identity))


def prepare(
    source: Project,
    folder: Path,
    *,
    runner: Runner,
    edit: Edit,
    lock: Path,
) -> Arm:
    arm = provision(source, folder, runner=runner)
    with waiting(lock):
        warmup = invoke(
            arm.command, arm.root, env=arm.env, prefix=folder / "warmup"
        )
    save_text(folder / "warmup.status", str(warmup.status))
    if warmup.status not in {0, 1}:
        message = f"Warm-up failed, see {folder / 'warmup.jsonl'}"
        raise RuntimeError(message)
    warm_run = raised((arm.root / CURRENT) >> read >> std.files.text > run)
    save_text(folder / "warmup.run", warm_run)
    clear_warmup(arm.root, folder)
    return edited(arm, edit=edit)


def missing_evidence(
    stream: Path,
    *,
    receipt: Receipt | None,
    results: Results,
) -> FrozenList[str]:
    stream_fields = (
        FrozenList()
        if results.checks and results.stages and not results.unrecognized_rows
        else MISSING_STREAM
    )
    receipt_fields = (
        FrozenList() if receipt is not None else FrozenList("receipt coverage")
    )
    observed = observation(stream.parent / "evidence" / OBSERVER)
    observer_fields = (
        FrozenList() if observed is not None else FrozenList("Boolean observer")
    )
    return FrozenList(*stream_fields, *receipt_fields, *observer_fields)


def checkout_identity(root: Path, env: OrderedMapping[str, str]) -> Checkout:
    return Checkout(
        commit=git(root, env, "rev-parse", "HEAD").strip(),
        tree=git(root, env, "rev-parse", "HEAD^{tree}").strip(),
        index=git(root, env, "write-tree").strip(),
    )


def receipt_issue(
    receipt: Receipt | None,
    *,
    checkout: Checkout,
    run_name: str,
    status: int,
) -> str | None:
    if receipt is None:
        return "missing receipt" if status == 0 else None
    if (
        status != 0
        or receipt.run != run_name
        or not receipt.valid(checkout)
        or not receipt.coverage.executions
    ):
        return "stale receipt checkout, run or coverage"
    return None


def capture_receipt(arm: Arm) -> None:
    receipt = arm.root / RECEIPT
    content = raised((receipt >> read).on(FileNotFoundError) | Ok(None) > run)
    if content is not None:
        save_bytes(arm.folder / "receipt.json", content)


def save_sample(arm: Arm, execution: Execution) -> Sample:
    sample = read_sample(arm, execution)
    save_report(
        arm.folder / "sample.json",
        sample,
        codec=Json(Sample, tags=Tags.OMITTED),
    )
    return sample


def read_sample(arm: Arm, execution: Execution) -> Sample:
    receipt = optional_report(arm.folder / "receipt.json", codec=Json(Receipt))
    stream = arm.folder / "run.jsonl"
    results = check_results(stream)
    return Sample(
        status=execution.status,
        seconds=execution.seconds,
        load=execution.load,
        receipt=receipt,
        results=results,
        missing=missing_evidence(stream, receipt=receipt, results=results),
    )


def compare(baseline: Sample, candidate: Sample) -> Comparison:
    complete = all(
        sample.status in {0, 1}
        and sample.results.checks
        and sample.results.stages
        and not sample.results.unrecognized_rows
        and sample.results.valid(sample.status)
        for sample in (baseline, candidate)
    )
    checks = (
        Agreement.MATCH
        if baseline.results == candidate.results
        else Agreement.DIFFER
    )
    return Comparison(
        baseline_status=baseline.status,
        candidate_status=candidate.status,
        check_results=checks if complete else Agreement.MISSING,
        difference=baseline.results.difference(candidate.results),
    )


def input_difference(fresh: Arm, other: Arm) -> str | None:
    if fresh.checkout != other.checkout:
        return "paired checkout"
    if fresh.checkout.tree != fresh.checkout.index:
        return "edited index differs from tree"
    for name in (
        "edit.patch",
        "tree",
        "files",
        "workers",
        "toolchain.txt",
        "warmup.status",
    ):
        left = raised((fresh.folder / name) >> read > run)
        right = raised((other.folder / name) >> read > run)
        if left != right:
            return f"paired inputs: {name}"
    return None


def baseline_observer(arm: Arm) -> str | None:
    script = str(Path(__file__).with_name("pinned_observer"))
    python = str(arm.command.with_name("python"))
    result = raised(
        Argv(python, "-I", script)
        >> executed(
            cwd=arm.root,
            env=arm.env,
            stdout=ToFile(path=arm.folder / "observer.stdout", mode="truncate"),
            stderr=ToFile(path=arm.folder / "observer.stderr", mode="truncate"),
        )
        > run
    )
    save_text(arm.folder / "observer.status", str(result.status))
    return (
        f"baseline observer exited {result.status}" if result.status else None
    )


def arm_issue(arm: Arm, sample: Sample) -> str | None:
    if arm.checkout != checkout_identity(arm.root, arm.env) or git(
        arm.root, arm.env, "status", "--porcelain"
    ):
        return "checkout changed during execution"
    run_name = raised(
        ((arm.root / CURRENT) >> read >> std.files.text).on(FileNotFoundError)
        | Ok("")
        > run
    )
    warm_run = raised(
        (arm.folder / "warmup.run") >> read >> std.files.text > run
    )
    if not run_name or warm_run == run_name:
        return "missing or unchanged run marker"
    live = optional_report(arm.root / RECEIPT, codec=Json(Receipt))
    if sample.receipt != live:
        return "receipt differs from checkout receipt"
    if sample.receipt is None:
        return absent_receipt_issue(arm, status=sample.status)
    return receipt_issue(
        sample.receipt,
        checkout=arm.checkout,
        run_name=run_name,
        status=sample.status,
    )


def absent_receipt_issue(arm: Arm, *, status: int) -> str | None:
    paths = (arm.folder / "receipt.json", arm.root / RECEIPT)
    if any(isinstance(path >> read > run, Ok) for path in paths):
        return "malformed receipt"
    return "missing receipt" if status == 0 else None


@final
@record
class Observations:
    baseline: Observation | None
    candidate: Observation | None
    warm: Observation | None

    def difference(self, fresh: Arm, other: Arm, *, edit: Edit) -> str | None:
        match self:
            case Observations(
                baseline=Observation() as baseline,
                candidate=Observation() as candidate,
                warm=Observation() as warm,
            ):
                return bind_observer(fresh, baseline) or audit_observations(
                    other,
                    edit=edit,
                    baseline=baseline,
                    candidate=candidate,
                    warm=warm,
                )
            case _:
                return "missing or malformed Boolean observations"


def audit_observations(
    other: Arm,
    *,
    edit: Edit,
    baseline: Observation,
    candidate: Observation,
    warm: Observation,
) -> str | None:
    if issue := bind_observer(other, candidate):
        return issue
    warm_tree = git(
        other.root, other.env, "rev-parse", f"{PROJECT_REVISION}^{{tree}}"
    ).strip()
    if (warm.begin.head, warm.begin.tree, warm.begin.runner_revision) != (
        PROJECT_REVISION,
        warm_tree,
        candidate.begin.runner_revision,
    ):
        return "warm observer checkout or runner revision"
    match candidate.files.get(edit.path):
        case Reuse():
            return f"reused changed file: {edit.path}"
        case _:
            return compare_observations(baseline, candidate, warm=warm)


def visits(trace: Observation | None) -> int | None:
    return (
        sum(isinstance(row, Visit) for row in trace.files.values())
        if trace is not None
        else None
    )


def reuses(trace: Observation | None) -> int | None:
    return (
        sum(isinstance(row, Reuse) for row in trace.files.values())
        if trace is not None
        else None
    )


def bind_observer(arm: Arm, trace: Observation) -> str | None:
    files = git(arm.root, arm.env, "ls-files", "-z")
    tracked = FrozenOrderedSet.of(
        PurePosixPath(path) for path in files.split("\0") if path
    )
    return bind(
        trace,
        checkout=arm.checkout,
        root=arm.root,
        revision=arm.env.get("LIBRARIAN_PAIRED_RUNNER_REVISION", ""),
        tracked=tracked,
    )


def paired(
    source: Project,
    output: Path,
    *,
    baseline: Runner,
    candidate: Runner,
    edit: Edit,
) -> int:
    lock = output.parent / "full-checks.lock"
    slot = output / edit.name
    reserve(slot)
    fresh = prepare(
        source, slot / "baseline", runner=baseline, edit=edit, lock=lock
    )
    other = prepare(
        source, slot / "candidate", runner=candidate, edit=edit, lock=lock
    )
    completed = execute_pair(fresh, other, order=edit.order, lock=lock)
    baseline_sample = save_sample(fresh, completed.baseline)
    candidate_sample = save_sample(other, completed.candidate)
    pair = audited_pair(
        fresh,
        other,
        edit=edit,
        baseline=baseline_sample,
        candidate=candidate_sample,
    )
    reported = amend(
        pair, to(Pair, difference=pair.difference or completed.observer_issue)
    )
    save_report(
        slot / "comparison.json",
        reported,
        codec=Json(Pair, tags=Tags.OMITTED),
    )
    save_text(
        slot / "state",
        "invalid\n" if reported.difference is not None else "completed\n",
    )
    return completed.baseline.status


@final
@record
class Completed:
    baseline: Execution
    candidate: Execution
    observer_issue: str | None


def execute_pair(
    fresh: Arm,
    other: Arm,
    *,
    order: Order,
    lock: Path,
) -> Completed:
    baseline_first = order is Order.BASELINE_FIRST
    first, second = (fresh, other) if baseline_first else (other, fresh)
    with waiting(lock):
        first_execution = invoke(
            first.command,
            first.root,
            env=first.env,
            prefix=first.folder / "run",
        )
        second_execution = invoke(
            second.command,
            second.root,
            env=second.env,
            prefix=second.folder / "run",
        )
        capture_receipt(fresh)
        capture_receipt(other)
        verify_success(first, first_execution)
        verify_success(second, second_execution)
        observer_issue = baseline_observer(fresh)
    baseline, candidate = (
        (first_execution, second_execution)
        if baseline_first
        else (second_execution, first_execution)
    )
    return Completed(
        baseline=baseline, candidate=candidate, observer_issue=observer_issue
    )


def audited_pair(
    fresh: Arm,
    other: Arm,
    *,
    edit: Edit,
    baseline: Sample,
    candidate: Sample,
) -> Pair:
    comparison = compare(baseline, candidate)
    observed = Observations(
        baseline=observation(fresh.folder / "evidence" / OBSERVER),
        candidate=observation(other.folder / "evidence" / OBSERVER),
        warm=observation(other.folder / "warmup-evidence" / OBSERVER),
    )
    reused = reuses(observed.candidate)
    validation = (
        observed.candidate.validation_seconds
        if observed.candidate is not None
        else None
    )
    difference = (
        input_difference(fresh, other)
        or edit_issue(fresh, edit)
        or arm_issue(fresh, baseline)
        or arm_issue(other, candidate)
        or comparison.difference
        or verdict_issue(comparison)
        or coverage_issue(
            fresh, other, baseline=baseline.receipt, candidate=candidate.receipt
        )
        or observed.difference(fresh, other, edit=edit)
    )
    return Pair(
        edit=edit,
        baseline=Execution(
            status=baseline.status, seconds=baseline.seconds, load=baseline.load
        ),
        candidate=Execution(
            status=candidate.status,
            seconds=candidate.seconds,
            load=candidate.load,
        ),
        difference=difference,
        validation_seconds=validation,
        baseline_visits=visits(observed.baseline),
        candidate_visits=visits(observed.candidate),
        candidate_reuses=reused,
    )


def verdict_issue(comparison: Comparison) -> str | None:
    if comparison.check_results is Agreement.MISSING:
        return "incomplete check stream"
    if comparison.baseline_status != comparison.candidate_status:
        return "different command verdicts"
    return None


def verify_success(arm: Arm, execution: Execution) -> None:
    if execution.status != 0:
        return
    receipt = arm.folder / "receipt.json"
    match receipt >> read > run:
        case Ok(content):
            verdict = invoke(
                arm.command,
                arm.root,
                env=arm.env,
                prefix=arm.folder / "verify",
                mode="verify",
            )
            live = (arm.root / RECEIPT) >> read > run
            if verdict.status == 0 and live == Ok(content):
                save_text(
                    arm.folder / "verify.receipt.sha256",
                    sha256(content).hexdigest(),
                )
        case _:
            return


def confirmed_receipt(log: Path, receipt: Receipt) -> bool:
    text = raised(
        (log >> read >> std.files.text).on(FileNotFoundError) | Ok("") > run
    )
    marker = f"checks verify: confirming fresh results from {receipt.run} for tree {receipt.checkout.tree}"
    return marker in text.splitlines()


def verified_results(arm: Arm, receipt: Receipt) -> Results | None:
    execution = optional_report(
        arm.folder / "verify.execution.json",
        codec=Json(Execution, tags=Tags.OMITTED),
    )
    if execution is None or execution.status != 0:
        return None
    expected = raised(
        ((arm.folder / "verify.receipt.sha256") >> read >> std.files.text).on(
            FileNotFoundError
        )
        | Ok("")
        > run
    )
    content = raised((arm.folder / "receipt.json") >> read > run)
    if expected != sha256(content).hexdigest() or not confirmed_receipt(
        arm.folder / "verify.stderr", receipt
    ):
        return None
    results = check_results(arm.folder / "verify.jsonl")
    return results if results.verified() else None


def coverage_issue(
    fresh: Arm,
    other: Arm,
    *,
    baseline: Receipt | None,
    candidate: Receipt | None,
) -> str | None:
    match baseline, candidate:
        case Receipt(), Receipt():
            return verified_difference(
                fresh, other, baseline=baseline, candidate=candidate
            )
        case None, None:
            return None
        case _:
            return "different receipt availability"


def verified_difference(
    fresh: Arm,
    other: Arm,
    *,
    baseline: Receipt,
    candidate: Receipt,
) -> str | None:
    match verified_results(fresh, baseline), verified_results(other, candidate):
        case Results() as first, Results() as second:
            if difference := first.difference(second):
                return f"verified receipt coverage: {difference}"
            return None
        case _:
            return "missing verification of the current receipt"


def edit_issue(arm: Arm, edit: Edit) -> str | None:
    changed = git(
        arm.root, arm.env, "diff", "--name-only", PROJECT_REVISION, "HEAD"
    ).splitlines()
    if (
        FrozenList.of(changed) != (edit.path.as_posix(),)
        or git(arm.root, arm.env, "rev-parse", "HEAD^").strip()
        != PROJECT_REVISION
    ):
        return "changed file or starting checkout"
    before = git(arm.root, arm.env, "show", f"{PROJECT_REVISION}:{edit.path}")
    after = git(arm.root, arm.env, "show", f"HEAD:{edit.path}")
    if before.count(edit.before) != 1 or after != before.replace(
        edit.before, edit.after
    ):
        return f"unexpected edit content: {edit.path}"
    return None


def saved_execution(folder: Path) -> Execution | None:
    execution = optional_report(
        folder / "run.execution.json",
        codec=Json(Execution, tags=Tags.OMITTED),
    )
    if (
        execution is None
        or not isfinite(execution.seconds)
        or execution.seconds < 0
    ):
        return None
    return execution


def optional_report[T](path: Path, *, codec: Codec[str, T]) -> T | None:
    match path >> read >> std.files.text >> decode(codec) > run:
        case Ok(report):
            return report
        case _:
            return None


def score(output: Path) -> Score:
    plan = optional_report(
        output / "workload.json", codec=Json(Plan, tags=Tags.OMITTED)
    )
    declared = plan == planned()
    pairs = FrozenList.of(
        scored_pair(output / edit.name, edit=edit, plan=plan) for edit in EDITS
    )
    timing_data = pairs if declared else FrozenList[Pair]()
    timing = savings(
        FrozenList.of(
            delta
            for pair in timing_data
            if (delta := pair_difference(pair)) is not None
        )
    )
    return Score(
        pairs=pairs,
        timing=timing,
        baseline_seconds=sum(
            pair.baseline.seconds for pair in pairs if pair.baseline is not None
        ),
        candidate_seconds=sum(
            pair.candidate.seconds
            for pair in pairs
            if pair.candidate is not None
        ),
        validation_seconds=sum(
            pair.validation_seconds
            for pair in pairs
            if pair.validation_seconds is not None
        ),
        decision="release"
        if declared
        and timing.decision == "pass"
        and all(pair.difference is None for pair in pairs)
        else "block",
        workload_issue=None
        if declared
        else "missing or invalid small-edit workload declaration",
    )


def score_summary(report: Score) -> str:
    timing = report.timing
    losses = "loss" if timing.losses == 1 else "losses"
    totals = f"Total time {report.baseline_seconds:.3f}s baseline, {report.candidate_seconds:.3f}s candidate, {report.validation_seconds:.3f}s validation"
    result = f"{report.decision.upper()} with {timing.wins} wins, {timing.ties} ties, {timing.losses} {losses}, {timing.total:+.3f}s saved and p={timing.probability:.6g}"
    workload = (
        FrozenList(report.workload_issue)
        if report.workload_issue is not None
        else FrozenList()
    )
    return "\n".join((
        totals,
        result,
        *workload,
        *(pair_summary(pair) for pair in report.pairs),
    ))


def pair_summary(pair: Pair) -> str:
    baseline = (
        f"{pair.baseline.seconds:.3f}s"
        if pair.baseline is not None
        else "missing"
    )
    candidate = (
        f"{pair.candidate.seconds:.3f}s"
        if pair.candidate is not None
        else "missing"
    )
    counts = visit_summary(pair)
    issue = f" ({pair.difference})" if pair.difference else ""
    return f"{pair.edit.name}  baseline {baseline}, candidate {candidate}{counts}{issue}"


def visit_summary(pair: Pair) -> str:
    match pair.baseline_visits, pair.candidate_visits, pair.candidate_reuses:
        case int() as baseline, int() as candidate, int() as reused:
            return f", baseline visited {baseline}, candidate visited {candidate} and reused {reused}"
        case _:
            return ""


def pair_difference(pair: Pair) -> float | None:
    match pair:
        case Pair(
            baseline=Execution(seconds=first),
            candidate=Execution(seconds=second),
        ):
            return first - second
        case _:
            return None


def saved_arm(folder: Path, *, revision: str) -> Arm | None:
    identity = optional_report(
        folder / "checkout.json", codec=Json(Checkout, tags=Tags.OMITTED)
    )
    launcher = raised(
        ((folder / "launcher") >> read >> std.files.text).on(FileNotFoundError)
        | Ok("")
        > run
    )
    if identity is None or not launcher:
        return None
    return Arm(
        command=Path(launcher),
        root=folder / "checkout",
        folder=folder,
        env=environment(folder, revision=revision),
        checkout=identity,
    )


def scored_pair(folder: Path, *, edit: Edit, plan: Plan | None) -> Pair:
    baseline = saved_execution(folder / "baseline")
    candidate = saved_execution(folder / "candidate")
    pending = Pair(
        edit=edit,
        baseline=baseline,
        candidate=candidate,
        difference="incomplete pair",
        validation_seconds=None,
    )
    match baseline, candidate, plan:
        case Execution(), Execution(), Plan():
            match result := audited_slot(
                folder,
                edit=edit,
                baseline=baseline,
                candidate=candidate,
                plan=plan,
            ):
                case Ok(pair):
                    return qualify(pair) if pair is not None else pending
                case Err(issue):
                    return amend(pending, to(Pair, difference=str(issue)))
                case _:
                    assert_never(result)
        case _:
            return pending


def qualify(pair: Pair) -> Pair:
    if pair.candidate_reuses == 0 and pair.difference is None:
        return amend(
            pair,
            to(
                Pair,
                difference="no proven Boolean reuse in the small-edit pair",
            ),
        )
    return pair


@catching(OSError, RuntimeError, ValueError)
def audited_slot(
    folder: Path,
    *,
    edit: Edit,
    baseline: Execution,
    candidate: Execution,
    plan: Plan,
) -> Pair | None:
    match (
        saved_arm(folder / "baseline", revision=plan.baseline_revision),
        saved_arm(folder / "candidate", revision=plan.candidate_revision),
    ):
        case Arm() as fresh, Arm() as other:
            pair = audited_pair(
                fresh,
                other,
                edit=edit,
                baseline=read_sample(fresh, baseline),
                candidate=read_sample(other, candidate),
            )
            observer_status = raised(
                (
                    (fresh.folder / "observer.status") >> read >> std.files.text
                ).on(FileNotFoundError)
                | Ok("")
                > run
            )
            return (
                pair
                if observer_status == "0"
                else amend(
                    pair,
                    to(
                        Pair,
                        difference=pair.difference
                        or "baseline observer did not complete",
                    ),
                )
            )
        case _:
            return None


def planned() -> Plan:
    return Plan(
        project_revision=PROJECT_REVISION,
        baseline_revision=BASELINE_REVISION,
        candidate_revision=CANDIDATE_REVISION,
        edits=EDITS,
        independent_pairs=len(EDITS),
        repetitions=0,
        purpose="small-edit evaluation",
        incomplete="Retain started slots and raw artifacts. Never replace a slot.",
        cache_state="Separate caches, each primed by one full starting-tree run. Shared dependency download cache.",
    )


def main() -> int:
    match argv[1:]:
        case ["score", destination]:
            report = score(Path(destination))
            payload = raised(Json(Score, tags=Tags.OMITTED).render(report))
            _ = stdout.write(f"{payload}\n")
            _ = stderr.write(f"{score_summary(report)}\n")
            return 0 if report.decision == "release" else 1
        case [source, destination, baseline, candidate, name]:
            chosen = next((edit for edit in EDITS if edit.name == name), None)
        case _:
            _ = stderr.write(
                "usage: python -m tools.measure.paired SOURCE OUTPUT BASELINE CANDIDATE EDIT\n       python -m tools.measure.paired score OUTPUT\n"
            )
            return 2
    if chosen is None:
        _ = stderr.write(f"Unknown edit {name}\n")
        return 2
    output = raised(Path(destination) >> resolved_path > run)
    raised(output >> ensured_directory > run)
    plan = planned()
    fresh = checked_runner(
        Path(baseline), revision=plan.baseline_revision, output=output
    )
    other = checked_runner(
        Path(candidate), revision=plan.candidate_revision, output=output
    )
    declare(output, plan=plan)
    project = Project(
        folder=raised(Path(source) >> resolved_path > run),
        revision=plan.project_revision,
    )
    return paired(
        project,
        output,
        baseline=fresh,
        candidate=other,
        edit=chosen,
    )


def declare(output: Path, *, plan: Plan) -> None:
    manifest = output / "workload.json"
    rendered = raised(Json(Plan, tags=Tags.OMITTED).render(plan))
    with waiting(output / "workload.lock"):
        created = (rendered >> New(manifest)).on(FileExistsError) | Ok(manifest)
        _ = raised(created > run)
        saved = raised(
            manifest >> read >> decode(Json(Plan, tags=Tags.OMITTED)) > run
        )
    if (
        saved != plan
        or saved.independent_pairs != len(saved.edits)
        or saved.repetitions != 0
    ):
        message = "The existing workload differs"
        raise ValueError(message)

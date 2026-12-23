from enum import StrEnum, auto
from functools import partial
from hashlib import sha256
from os import environ, getloadavg, sched_getaffinity
from pathlib import Path
from sys import argv, stderr
from time import monotonic
from typing import Final, final

from std import blocking
from std.codec import Codec, Json
from std.collections import FrozenList, FrozenOrderedDict, OrderedMapping
from std.command import ToFile, executed
from std.files import (
    FileKind,
    ensured_directory,
    file_kind,
    read,
    renamed,
    resolved_path,
    unlinked,
    write,
)
from std.record import record
from std.result import Ok, raised

from librarian.core.receipts import Receipt
from librarian.shell.infrastructure.shared.files import waiting
from librarian.shell.runtime import run
from tools.measure.paired_results import Results, check_results
from tools.measure.paired_workload import (
    BASELINE_REVISION,
    EDITS,
    PROJECT_REVISION,
    Edit,
    Order,
)

RECEIPT: Final = ".git/standards-receipt.json"
MISSING_STREAM: Final = FrozenList((
    "check and test inventories",
    "diagnostics",
))
UNAVAILABLE: Final = FrozenList((
    ("file decisions", "file-decisions.jsonl"),
    ("scanner visits", "scanner-visits.jsonl"),
    ("raw Boolean findings", "raw-findings.jsonl"),
    ("validation cost", "validation.jsonl"),
))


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
    receipt_coverage: Agreement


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


def make_directory(path: Path) -> None:
    raised(blocking.call(path.mkdir, catching=OSError) > run)


def save_text(path: Path, text: str) -> None:
    raised(text >> write(str, mode="replace") >> path > run)


def save_bytes(path: Path, data: bytes) -> None:
    raised(data >> write(bytes, mode="replace") >> path > run)


def save_report[T](path: Path, report: T, *, codec: Codec[str, T]) -> None:
    rendered = raised(codec.render(report))
    save_text(path, rendered)


def reserve(slot: Path) -> None:
    make_directory(slot)
    save_text(slot / "state", "started\n")


def environment(folder: Path) -> FrozenOrderedDict[str, str]:
    return FrozenOrderedDict((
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
        ("GIT_CONFIG_GLOBAL", "/dev/null"),
        ("GIT_CONFIG_NOSYSTEM", "1"),
        ("GIT_ALLOW_PROTOCOL", "file"),
        ("GIT_TERMINAL_PROMPT", "0"),
    ))


def checked_command(
    folder: Path,
    env: OrderedMapping[str, str],
    *args: str,
) -> bytes:
    result = raised(executed(FrozenList(args), cwd=folder, env=env) > run)
    if result.status:
        message = f"{next(iter(args))} exited {result.status}: {result.stderr.decode()}"
        raise RuntimeError(message)
    return result.stdout


def git(folder: Path, env: OrderedMapping[str, str], *args: str) -> str:
    return checked_command(
        folder, env, "git", "-c", "core.hooksPath=/dev/null", *args
    ).decode()


def executable(
    runner: Runner,
    folder: Path,
    *,
    env: OrderedMapping[str, str],
) -> Path:
    source = raised(
        blocking.call(
            partial(runner.checkout.resolve, strict=True), catching=OSError
        )
        > run
    )
    if git(source, env, "rev-parse", "HEAD").strip() != runner.revision or git(
        source, env, "status", "--porcelain"
    ):
        message = f"Expected a clean tool checkout at {runner.revision}"
        raise ValueError(message)
    command = source / ".venv/bin/checks"
    python = command.with_name("python")
    inventory = checked_command(source, env, str(python), "-VV")
    installed = checked_command(
        source, env, "uv", "pip", "freeze", "--python", str(python)
    )
    save_bytes(folder / "installed.txt", inventory + installed)
    save_bytes(
        folder / "toolchain.txt",
        b"".join(
            checked_command(source, env, tool, "--version")
            for tool in ("uv", "node", "npm", "git")
        ),
    )
    launcher = raised(command >> read(bytes) > run)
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
) -> Execution:
    invocation = executed(
        FrozenList((str(command), "run")),
        cwd=cwd,
        env=env,
        group=True,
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
        codec=Json(Execution, preserve_type=False),
    )
    return execution


def edit_checkout(
    root: Path,
    edit: Edit,
    *,
    env: OrderedMapping[str, str],
) -> str:
    target = root / edit.path
    contents = raised(target >> read(str) > run)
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


def prepare(
    source: Project,
    folder: Path,
    *,
    runner: Runner,
    edit: Edit,
    lock: Path,
) -> Arm:
    make_directory(folder)
    make_directory(folder / "tmp")
    make_directory(folder / "evidence")
    env = environment(folder)
    command = executable(runner, folder, env=env)
    root = checkout(source, folder, env=env)
    install_project(root, env)
    with waiting(lock):
        warmup = invoke(command, root, env=env, prefix=folder / "warmup")
    save_text(folder / "warmup.status", str(warmup.status))
    if warmup.status not in {0, 1}:
        message = f"Warm-up failed, see {folder / 'warmup.jsonl'}"
        raise RuntimeError(message)
    save_text(folder / "edit.patch", edit_checkout(root, edit, env=env))
    save_text(folder / "tree", git(root, env, "rev-parse", "HEAD^{tree}"))
    save_text(folder / "files", git(root, env, "ls-files"))
    workers = sorted(sched_getaffinity(0))
    save_text(folder / "workers", str(workers))
    clear_warmup(root, folder)
    return Arm(command=command, root=root, folder=folder, env=env)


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
        FrozenList()
        if receipt is not None
        else FrozenList(("receipt coverage",))
    )
    evidence = stream.parent / "evidence"
    unavailable = (
        label
        for label, name in UNAVAILABLE
        if ((evidence / name) >> file_kind > run) != Ok(FileKind.REGULAR)
    )
    return FrozenList((*stream_fields, *receipt_fields, *unavailable))


def capture_receipt(arm: Arm) -> Receipt | None:
    receipt = arm.root / RECEIPT
    content = raised(
        (receipt >> read(bytes)).on(FileNotFoundError) | Ok(None) > run
    )
    if content is None:
        return None
    save_bytes(arm.folder / "receipt.json", content)
    match Json(Receipt).parse(content.decode()):
        case Ok(proof):
            return proof
        case _:
            return None


def save_sample(arm: Arm, execution: Execution) -> Sample:
    receipt = capture_receipt(arm)
    stream = arm.folder / "run.jsonl"
    results = check_results(stream)
    sample = Sample(
        status=execution.status,
        seconds=execution.seconds,
        load=execution.load,
        receipt=receipt,
        results=results,
        missing=missing_evidence(stream, receipt=receipt, results=results),
    )
    save_report(
        arm.folder / "sample.json",
        sample,
        codec=Json(Sample, preserve_type=False),
    )
    return sample


def receipt_agreement(
    baseline: Receipt | None,
    candidate: Receipt | None,
) -> Agreement:
    match baseline, candidate:
        case Receipt() as left, Receipt() as right:
            return (
                Agreement.MATCH
                if left.coverage == right.coverage
                else Agreement.DIFFER
            )
        case _:
            return Agreement.MISSING


def compare(baseline: Sample, candidate: Sample) -> Comparison:
    complete = all(
        sample.status in {0, 1}
        and sample.results.checks
        and sample.results.stages
        and not sample.results.unrecognized_rows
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
        receipt_coverage=receipt_agreement(baseline.receipt, candidate.receipt),
    )


def assert_same_inputs(fresh: Arm, other: Arm) -> None:
    for name in (
        "edit.patch",
        "tree",
        "files",
        "workers",
        "toolchain.txt",
        "warmup.status",
    ):
        left = raised((fresh.folder / name) >> read(bytes) > run)
        right = raised((other.folder / name) >> read(bytes) > run)
        if left != right:
            message = f"Paired inputs differ: {name}"
            raise ValueError(message)


def pair_state(comparison: Comparison) -> str:
    absent_receipt = (
        comparison.baseline_status == comparison.candidate_status == 0
        and comparison.receipt_coverage is Agreement.MISSING
    )
    incomplete = comparison.check_results is Agreement.MISSING or absent_receipt
    return "incomplete\n" if incomplete else "completed\n"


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
    assert_same_inputs(fresh, other)
    first, second = (
        (fresh, other) if edit.order is Order.BASELINE_FIRST else (other, fresh)
    )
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
    first_sample = save_sample(first, first_execution)
    second_sample = save_sample(second, second_execution)
    baseline_sample, candidate_sample = (
        (first_sample, second_sample)
        if edit.order is Order.BASELINE_FIRST
        else (second_sample, first_sample)
    )
    comparison = compare(baseline_sample, candidate_sample)
    save_report(
        slot / "comparison.json",
        comparison,
        codec=Json(Comparison, preserve_type=False),
    )
    state = pair_state(comparison)
    save_text(slot / "state", state)
    return comparison.baseline_status


def planned(candidate_revision: str) -> Plan:
    return Plan(
        project_revision=PROJECT_REVISION,
        baseline_revision=BASELINE_REVISION,
        candidate_revision=candidate_revision,
        edits=EDITS,
        independent_pairs=len(EDITS),
        repetitions=0,
        purpose="baseline demonstration"
        if candidate_revision == BASELINE_REVISION
        else "small-edit evaluation",
        incomplete="Retain started slots and raw artifacts. Never replace a slot.",
        cache_state="Separate caches, each primed by one full starting-tree run. Shared dependency download cache.",
    )


def main() -> int:
    match argv[1:]:
        case [
            source,
            destination,
            baseline,
            candidate,
            candidate_revision,
            name,
        ]:
            chosen = next((edit for edit in EDITS if edit.name == name), None)
        case _:
            _ = stderr.write(
                "usage: python -m tools.measure.paired SOURCE OUTPUT BASELINE CANDIDATE CANDIDATE_REVISION EDIT\n"
            )
            return 2
    if chosen is None:
        _ = stderr.write(f"Unknown edit {name}\n")
        return 2
    output = raised(Path(destination) >> resolved_path > run)
    raised(output >> ensured_directory > run)
    plan = declare(output, plan=planned(candidate_revision))
    project = Project(
        folder=raised(Path(source) >> resolved_path > run),
        revision=plan.project_revision,
    )
    return paired(
        project,
        output,
        baseline=Runner(
            checkout=Path(baseline), revision=plan.baseline_revision
        ),
        candidate=Runner(
            checkout=Path(candidate), revision=plan.candidate_revision
        ),
        edit=chosen,
    )


def declare(output: Path, *, plan: Plan) -> Plan:
    manifest = output / "workload.json"
    rendered = raised(Json(Plan, preserve_type=False).render(plan))
    with waiting(output / "workload.lock"):
        created = (rendered >> write(str, mode="exclusive") >> manifest).on(
            FileExistsError
        ) | Ok(manifest)
        _ = raised(created > run)
        saved = raised(manifest >> read(Json(Plan, preserve_type=False)) > run)
    if (
        saved != plan
        or saved.independent_pairs != len(saved.edits)
        or saved.repetitions != 0
    ):
        message = "The existing workload differs"
        raise ValueError(message)
    return saved

from io import DEFAULT_BUFFER_SIZE
from os import mkfifo
from pathlib import Path, PurePosixPath
from typing import Final
lazy from collections.abc import Iterator

import pytest
from pygit2 import init_repository
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import amend, to
from std.result import Err, raised
from std.runtime import run

from librarian.core.digests import Digest, Mode, blob_id, content_digest
from librarian.core.file_queries import FileQueries
from librarian.core.hermetic import (
    InputEffect,
    Isolation,
    ProcessProfile,
    process_limitation,
)
from librarian.core.process_inputs import (
    CallOutcome,
    Evaluated,
    ExternalResult,
    FileCalls,
)
from librarian.core.verification import LocalCheck
from librarian.shell.process_inputs import (
    ExecutablePath,
    InputTree,
    PreparedInputs,
    ProcessInputs,
    input_snapshot,
    prior_evaluations,
    process_group,
    process_inputs,
    process_store,
)
lazy from librarian.core.hermetic import ProcessEvidence

PROGRAM: Final = PurePosixPath("/tools/check")
LIBRARY: Final = PurePosixPath("/lib/native.so")
WORK: Final = PurePosixPath("/work")
DEPENDENCIES: Final = PurePosixPath("/packages")
SUBJECT: Final = PurePosixPath("src/main.ts")
SOURCE: Final = b"source"
CHECK: Final = LocalCheck("typescript rules")


@pytest.fixture
def process(tmp_path: Path) -> ProcessInputs:
    program = tmp_path / "check"
    _ = program.write_bytes(b"tool")
    program.chmod(0o755)
    library = tmp_path / "native.so"
    _ = library.write_bytes(b"loader")
    source = tmp_path / SUBJECT
    source.parent.mkdir()
    _ = source.write_bytes(SOURCE)
    packages = tmp_path / "packages"
    (packages / "first").mkdir(parents=True)
    (packages / "second").mkdir()
    _ = (packages / "second/library.d.ts").write_bytes(b"number")
    selected = InputTree(
        root=tmp_path, files=FrozenOrderedDict(((SUBJECT, blob_id(SOURCE)),))
    )
    visible = InputTree(
        root=packages, trees=FrozenOrderedSet((PurePosixPath(),))
    )
    return ProcessInputs(
        directory=WORK,
        program=PROGRAM,
        arguments=FrozenList(("-I", "first", "-I", "second", str(SUBJECT))),
        environment=FrozenOrderedDict((("HOME", "/scratch/home"),)),
        readonly=FrozenOrderedDict((
            (PROGRAM, program),
            (LIBRARY, library),
            (WORK, selected),
            (DEPENDENCIES, visible),
        )),
    )


def evidence(process: ProcessInputs) -> ProcessEvidence:
    result = raised(process_inputs(process) > run)
    assert result is not None
    assert result.namespace is None
    return result.evidence


def projected(staged: PreparedInputs, name: PurePosixPath) -> Path:
    assert staged.namespace is not None
    return next(
        Path(target) / name.relative_to(guest)
        for guest, target in staged.namespace.readonly.items()
        if name.is_relative_to(guest)
    )


def test_a_snapshot_names_the_same_inputs_as_the_staged_program(
    tmp_path: Path,
    process: ProcessInputs,
) -> None:
    before = evidence(process)
    for path, source in process.readonly.items():
        snapshot = raised(input_snapshot(source))
        assert snapshot is not None
        assert str(tmp_path) not in repr(snapshot)
        for name, file in snapshot.files.items():
            relative = name.relative_to(snapshot.source)
            assert before.files.get(path / relative) == file
        for folder in snapshot.directories:
            assert path / folder in before.directories
    selected = process.readonly.get(WORK)
    assert isinstance(selected, InputTree)
    _ = (tmp_path / SUBJECT).write_bytes(b"changed")
    assert raised(input_snapshot(selected)) is None
    assert isinstance(input_snapshot(tmp_path / "missing"), Err)


def test_an_omitted_directory_is_absent_from_both_views(
    tmp_path: Path,
    process: ProcessInputs,
) -> None:
    packages = process.readonly.get(DEPENDENCIES)
    assert isinstance(packages, InputTree)
    selection = amend(
        packages, to(InputTree, omit_directories=FrozenOrderedSet(("cache",)))
    )
    before = raised(input_snapshot(selection))
    assert before is not None
    assert PurePosixPath("first") in before.directories
    cache = packages.root / "second/cache"
    cache.mkdir()
    _ = (cache / "item").write_bytes(b"compiled")
    assert raised(input_snapshot(selection)) == before
    assert raised(input_snapshot(packages)) != before
    mounts = process.readonly | FrozenOrderedDict(((DEPENDENCIES, selection),))
    chosen = amend(process, to(ProcessInputs, readonly=mounts))
    staged = raised(process_inputs(chosen, folder=tmp_path / "private") > run)
    assert staged is not None
    assert staged.evidence == evidence(chosen)
    assert not projected(staged, DEPENDENCIES / "second/cache").exists()


def test_omissions_never_hide_files_or_links(process: ProcessInputs) -> None:
    packages = process.readonly.get(DEPENDENCIES)
    assert isinstance(packages, InputTree)
    selection = amend(
        packages, to(InputTree, omit_directories=FrozenOrderedSet(("cache",)))
    )
    before = raised(input_snapshot(selection))
    assert before is not None
    cache = packages.root / "second/cache"
    _ = cache.write_bytes(b"regular")
    assert raised(input_snapshot(selection)) != before
    cache.unlink()
    cache.symlink_to(packages.root / "first", target_is_directory=True)
    assert raised(input_snapshot(selection)) is None


def test_snapshot_and_recheck_name_the_same_inputs_without_host_paths(
    tmp_path: Path,
    process: ProcessInputs,
) -> None:
    before = evidence(process)
    folder = tmp_path / "private"
    staged = raised(process_inputs(process, folder=folder) > run)
    assert staged is not None
    assert staged.evidence == before
    assert staged.namespace is not None
    assert staged.namespace.prefix() is not None
    assert str(tmp_path) not in repr(before)
    assert DEPENDENCIES / "first" in before.directories
    assert len(before.files) == 4
    assert staged.namespace.readonly.keys() == process.readonly.keys()
    for name, file in before.files.items():
        copy = projected(staged, name)
        assert content_digest(copy.read_bytes()) == file.content
        assert bool(copy.stat().st_mode & 0o111) == (
            file.mode is Mode.EXECUTABLE
        )


def test_staging_covers_empty_files_and_partial_final_blocks(
    tmp_path: Path,
    process: ProcessInputs,
) -> None:
    program = b"abcd" * DEFAULT_BUFFER_SIZE + b"tail"
    _ = (tmp_path / "check").write_bytes(program)
    _ = (tmp_path / "native.so").write_bytes(b"")
    staged = raised(process_inputs(process, folder=tmp_path / "private") > run)
    assert staged is not None
    assert staged.evidence == evidence(process)
    assert projected(staged, PROGRAM).read_bytes() == program
    assert projected(staged, LIBRARY).read_bytes() == b""
    assert raised(staged.intact() > run)
    changed = projected(staged, PROGRAM)
    changed.chmod(0o700)
    _ = changed.write_bytes(program[:-1] + b"!")
    assert not raised(staged.intact() > run)


def test_the_child_sees_private_bytes_after_the_originals_change(
    tmp_path: Path,
    process: ProcessInputs,
) -> None:
    folder = tmp_path / "private"
    snapshot = raised(process_inputs(process, folder=folder) > run)
    assert snapshot is not None
    _ = (tmp_path / "check").write_bytes(b"changed")
    _ = (tmp_path / "native.so").write_bytes(b"replaced")
    _ = (tmp_path / SUBJECT).write_bytes(b"editing")
    assert projected(snapshot, WORK / SUBJECT).read_bytes() == SOURCE
    assert projected(snapshot, PROGRAM).read_bytes() == b"tool"
    assert projected(snapshot, LIBRARY).read_bytes() == b"loader"
    assert not projected(snapshot, WORK / "packages").exists()
    assert raised(process_inputs(process) > run) is None


def test_memory_and_disk_views_require_the_same_declared_inputs(
    tmp_path: Path,
    process: ProcessInputs,
) -> None:
    selected = process.readonly.get(WORK)
    packages = process.readonly.get(DEPENDENCIES)
    assert isinstance(selected, InputTree)
    assert isinstance(packages, InputTree)
    before = raised(selected.contents())
    expected = FrozenOrderedDict(((SUBJECT, SOURCE),))
    assert before == expected
    library = PurePosixPath("second/library.d.ts")
    assert raised(packages.contents()) == FrozenOrderedDict((
        (library, b"number"),
    ))
    source = tmp_path / SUBJECT
    _ = source.write_bytes(b"edited")
    assert before == expected
    assert raised(selected.contents()) is None
    (packages.root / "first/linked.ts").symlink_to(source)
    assert raised(packages.contents()) is None
    assert raised(process_inputs(process) > run) is None


def test_the_program_can_locate_its_own_library_without_a_process_filesystem(
    tmp_path: Path,
    process: ProcessInputs,
) -> None:
    hidden = evidence(process)
    visible = amend(
        process, to(ProcessInputs, executable_path=ExecutablePath.DECLARED)
    )
    prepared = process_inputs(visible, folder=tmp_path / "private")
    snapshot = raised(prepared > run)
    assert snapshot is not None
    assert snapshot.evidence.invocation != hidden.invocation
    assert snapshot.evidence == evidence(visible)
    assert raised(snapshot.intact() > run)
    command = snapshot.command()
    assert command is not None
    assert "--proc" not in command
    assert command.count("/proc/self/exe") == 1
    assert f"--symlink {PROGRAM} /proc/self/exe" in " ".join(command)


def test_staging_is_exclusive_and_rechecks_even_undeclared_files(
    tmp_path: Path,
    process: ProcessInputs,
) -> None:
    folder = tmp_path / "private"
    found = raised(process_inputs(process, folder=folder) > run)
    assert found is not None
    assert found.command() is not None
    assert raised(found.intact() > run)
    assert isinstance(process_inputs(process, folder=folder) > run, Err)
    extra = projected(found, WORK / "new.ts")
    _ = extra.write_text("injected")
    assert not raised(found.intact() > run)
    extra.unlink()
    assert raised(found.intact() > run)
    binary = projected(found, PROGRAM)
    binary.chmod(0o700)
    _ = binary.write_bytes(b"edit")
    assert not raised(found.intact() > run)


def test_a_group_shares_the_tool_but_keeps_distinct_selections_private(
    tmp_path: Path,
    process: ProcessInputs,
) -> None:
    root = InputTree(root=tmp_path)
    empty = amend(
        process,
        to(
            ProcessInputs,
            readonly=process.readonly | FrozenOrderedDict(((WORK, root),)),
        ),
    )
    commands = FrozenOrderedDict[str, ProcessInputs]((
        ("scan", process),
        ("items", empty),
    ))
    group = raised(process_group(commands, folder=tmp_path / "private") > run)
    assert group is not None
    scan, items = group.members.values()
    assert projected(scan, PROGRAM) == projected(items, PROGRAM)
    assert projected(scan, LIBRARY) == projected(items, LIBRARY)
    assert projected(scan, WORK / SUBJECT).is_file()
    assert not projected(items, WORK / SUBJECT).exists()
    assert scan.evidence == evidence(process)
    assert items.evidence == evidence(empty)
    assert raised(group.intact() > run)
    _ = (tmp_path / "check").write_bytes(b"edit")
    fresh = raised(process_group(commands) > run)
    assert fresh is not None
    assert FrozenList(fresh.evidence()) != FrozenList(group.evidence())
    assert raised(group.intact() > run)
    projected(items, PROGRAM).unlink()
    assert not raised(group.intact() > run)


def test_staging_cannot_become_a_dependency_of_its_own_scan(
    tmp_path: Path,
    process: ProcessInputs,
) -> None:
    folder = tmp_path / "packages/first/private"
    before = evidence(process)
    assert raised(process_inputs(process, folder=folder) > run) is None
    assert not folder.exists()
    assert evidence(process) == before


def test_no_process_in_a_group_can_see_an_invalid_mount(
    tmp_path: Path,
    process: ProcessInputs,
) -> None:
    outside = amend(
        process, to(ProcessInputs, directory=PurePosixPath("/../escape"))
    )
    commands = FrozenOrderedDict[str, ProcessInputs]((
        ("good", process),
        ("bad", outside),
    ))
    folder = tmp_path / "private"
    assert raised(process_group(commands, folder=folder) > run) is None
    assert not folder.exists()


def test_special_files_and_dangling_links_prevent_a_proof(
    tmp_path: Path,
    process: ProcessInputs,
) -> None:
    dependency = tmp_path / "packages/first/incomplete"
    mkfifo(dependency)
    assert raised(process_inputs(process) > run) is None
    dependency.unlink()
    dependency.symlink_to(tmp_path / "absent")
    assert raised(process_inputs(process) > run) is None
    dependency.unlink()
    duplicate = InputTree(
        root=tmp_path / "packages",
        trees=FrozenOrderedSet(map(PurePosixPath, (".", "second"))),
    )
    mounts = process.readonly | FrozenOrderedDict(((DEPENDENCIES, duplicate),))
    assert (
        raised(
            process_inputs(amend(process, to(ProcessInputs, readonly=mounts)))
            > run
        )
        is None
    )


@pytest.mark.parametrize(
    "name", FrozenList(("check", "native.so", "packages/second/library.d.ts"))
)
def test_same_name_and_size_do_not_prove_identity(
    tmp_path: Path,
    process: ProcessInputs,
    name: str,
) -> None:
    before = evidence(process)
    dependency = tmp_path / name
    initial = dependency.read_bytes()
    _ = dependency.write_bytes(b"x" * len(initial))
    assert evidence(process).fingerprint() != before.fingerprint()
    _ = dependency.write_bytes(initial)
    assert evidence(process) == before
    dependency.chmod(0o755 if name != "check" else 0o644)
    match raised(process_inputs(process) > run):
        case None:
            assert name == "check"
        case after:
            assert after.evidence != before


def test_absence_directory_membership_and_search_order_are_inputs(
    tmp_path: Path,
    process: ProcessInputs,
) -> None:
    before = evidence(process)
    _ = (tmp_path / "src/other.ts").write_text("outside")
    assert evidence(process) == before
    first = tmp_path / "packages/first"
    first.rmdir()
    assert evidence(process).fingerprint() != before.fingerprint()
    first.mkdir()
    shadow = first / "library.d.ts"
    _ = shadow.write_bytes(b"number")
    assert evidence(process).fingerprint() != before.fingerprint()
    shadow.unlink()
    assert evidence(process) == before
    arguments = FrozenList(("-I", "second", "-I", "first", str(SUBJECT)))
    assert (
        evidence(amend(process, to(ProcessInputs, arguments=arguments)))
        != before
    )
    env = FrozenOrderedDict[str, str]((("HOME", "/work"),))
    assert (
        evidence(amend(process, to(ProcessInputs, environment=env))) != before
    )
    assert (
        evidence(amend(process, to(ProcessInputs, directory=DEPENDENCIES)))
        != before
    )


def invalid(process: ProcessInputs, *, root: Path) -> Iterator[ProcessInputs]:
    for path in ("../outside", "/absolute", "src/.."):
        selection = FrozenOrderedDict[PurePosixPath, str]((
            (PurePosixPath(path), blob_id(SOURCE)),
        ))
        tree = InputTree(root=root, files=selection)
        yield amend(
            process,
            to(
                ProcessInputs,
                readonly=process.readonly | FrozenOrderedDict(((WORK, tree),)),
            ),
        )
    for destination in (
        "/work/overlay",
        "/proc",
        "/scratch",
        "/dev/null",
        "/a/../b",
    ):
        item = FrozenOrderedDict((
            (PurePosixPath(destination), root / "check"),
        ))
        yield amend(
            process, to(ProcessInputs, readonly=process.readonly | item)
        )
    yield amend(process, to(ProcessInputs, directory=WORK / "missing"))
    yield amend(process, to(ProcessInputs, program=WORK / SUBJECT))


def test_unknown_inputs_do_not_get_partial_proofs(
    tmp_path: Path,
    process: ProcessInputs,
) -> None:
    for candidate in invalid(process, root=tmp_path):
        assert raised(process_inputs(candidate) > run) is None
    shadow = tmp_path / "packages/first/shadow"
    shadow.symlink_to(tmp_path / SUBJECT)
    assert raised(process_inputs(process) > run) is None
    shadow.unlink()
    moved = (tmp_path / "src").rename(tmp_path / "moved")
    (tmp_path / "src").symlink_to(moved, target_is_directory=True)
    assert raised(process_inputs(process) > run) is None
    (tmp_path / "src").unlink()
    _ = moved.rename(tmp_path / "src")
    (tmp_path / "native.so").unlink()
    assert isinstance(process_inputs(process) > run, Err)


def test_only_a_complete_ordered_group_binds_in_this_worktree(
    tmp_path: Path,
    process: ProcessInputs,
) -> None:
    _ = init_repository(tmp_path)
    store = process_store(tmp_path, check=CHECK)
    assert store is not None
    first = evidence(process)
    items = amend(
        process, to(ProcessInputs, arguments=FrozenList(("--items",)))
    )
    second = evidence(items)
    both = FrozenList((first, second))
    assert store.confirmed(both) is None
    binding = raised(store.save(both))
    assert binding is not None
    assert store.confirmed(both) == binding
    assert store.confirmed(FrozenList((first,))) is None
    assert store.confirmed(FrozenList((second, first))) is None
    assert store.confirmed(FrozenList((first, None))) is None
    incomplete = FrozenList((first, None))
    assert raised(store.save(incomplete)) is None
    assert store.confirmed(both) is None


def test_foreign_and_damaged_process_evidence_never_bind(
    tmp_path: Path,
    process: ProcessInputs,
) -> None:
    _ = init_repository(tmp_path)
    store = process_store(tmp_path, check=CHECK)
    assert store is not None
    both = FrozenList((evidence(process),))
    binding = raised(store.save(both))
    assert binding is not None
    outside = tmp_path / "other"
    _ = init_repository(outside)
    other = process_store(outside, check=CHECK)
    assert other is not None
    other.location.path.parent.mkdir(parents=True)
    _ = other.location.path.write_bytes(store.location.path.read_bytes())
    assert other.confirmed(both) is None
    _ = store.location.path.write_text("broken")
    assert store.confirmed(both) is None
    assert raised(store.save(both)) == binding


def test_proving_visible_files_leaves_other_effects_uncontrolled(
    process: ProcessInputs,
) -> None:
    profile = ProcessProfile(isolation=Isolation.NAMESPACES)
    found = evidence(process)
    for isolation in (Isolation.HOST, Isolation.TRACKED_TREE):
        reason = process_limitation(
            profile, isolation=isolation, dependencies=found
        )
        assert InputEffect.NATIVE_INPUTS in reason.inputs
    proof = process_limitation(
        profile, isolation=Isolation.NAMESPACES, dependencies=found
    )
    assert proof.inputs == FrozenOrderedSet((
        InputEffect.CLOCK,
        InputEffect.RANDOMNESS,
        InputEffect.SUBPROCESSES,
        InputEffect.GENERATED_FILES,
    ))


@pytest.fixture
def evaluated() -> Evaluated:
    outcomes = FrozenOrderedDict((
        (SUBJECT, CallOutcome.CLEAN),
        (PurePosixPath("reported.ts"), CallOutcome.FINDINGS),
        (PurePosixPath("partial.ts"), CallOutcome.INCOMPLETE),
    ))
    return Evaluated(
        calls=FileCalls(
            context=content_digest(b"module and engine"),
            operations=FrozenOrderedDict((
                ("first", content_digest(b"one")),
                ("second", content_digest(b"two")),
            )),
            arguments=FrozenOrderedDict(
                (path, content_digest(SOURCE)) for path in outcomes
            ),
        ),
        outcomes=outcomes,
    )


def test_reordering_changes_the_receipt_but_keeps_clean_calls(
    tmp_path: Path,
    evaluated: Evaluated,
    process: ProcessInputs,
) -> None:
    _ = init_repository(tmp_path)
    store = process_store(tmp_path, check=CHECK)
    assert store is not None
    native = evidence(process)
    both = FrozenList((native, evaluated))
    binding = raised(store.save(both))
    calls = evaluated.calls
    assert binding is not None
    assert store.confirmed(FrozenList((native, calls))) == binding
    assert store.confirmed(FrozenList((calls, native))) is None
    previous = prior_evaluations(tmp_path, check=CHECK)
    assert previous == FrozenList((evaluated,))
    assert calls.remaining(previous).get(SUBJECT) == FrozenOrderedSet()
    files = FrozenList(calls.arguments.items())
    reordered = FrozenOrderedDict(reversed(files))
    moved = amend(calls, to(FileCalls, arguments=reordered))
    assert store.confirmed(FrozenList((native, moved))) is None
    assert moved.remaining(previous).get(SUBJECT) == FrozenOrderedSet()


def test_file_bytes_and_the_program_are_independent_inputs(
    tmp_path: Path,
    evaluated: Evaluated,
) -> None:
    _ = init_repository(tmp_path)
    store = process_store(tmp_path, check=CHECK)
    assert store is not None
    complete = FrozenList((evaluated,))
    assert raised(store.save(complete)) is not None
    calls = evaluated.calls
    previous = prior_evaluations(tmp_path, check=CHECK)
    for path in calls.arguments:
        edits = FrozenOrderedDict(((path, content_digest(b"changed")),))
        after = amend(calls, to(FileCalls, arguments=calls.arguments | edits))
        assert store.confirmed(FrozenList((after,))) is None
        remaining = after.remaining(previous)
        assert remaining.get(path) == FrozenOrderedSet(calls.operations)
        if path != SUBJECT:
            assert remaining.get(SUBJECT) == FrozenOrderedSet()
    tool = amend(calls, to(FileCalls, context=content_digest(b"other engine")))
    assert all(tool.remaining(previous).values())
    assert store.confirmed(FrozenList((tool,))) is None


def test_only_changed_operations_remain_on_a_previously_clean_file(
    tmp_path: Path,
    evaluated: Evaluated,
) -> None:
    _ = init_repository(tmp_path)
    store = process_store(tmp_path, check=CHECK)
    assert store is not None
    complete = FrozenList((evaluated,))
    assert raised(store.save(complete)) is not None
    previous = prior_evaluations(tmp_path, check=CHECK)
    calls = evaluated.calls
    for name in ("first", "extra"):
        edits = FrozenOrderedDict(((name, content_digest(b"changed")),))
        after = amend(calls, to(FileCalls, operations=calls.operations | edits))
        assert store.confirmed(FrozenList((after,))) is None
        remaining = after.remaining(previous)
        for path, outcome in evaluated.outcomes.items():
            expected = (
                FrozenOrderedSet(edits)
                if outcome.reusable()
                else FrozenOrderedSet(after.operations)
            )
            assert remaining.get(path) == expected
    fewer = FrozenOrderedDict[str, Digest]((
        ("second", content_digest(b"two")),
    ))
    removed = amend(calls, to(FileCalls, operations=fewer))
    assert store.confirmed(FrozenList((removed,))) is None
    assert removed.remaining(previous).get(SUBJECT) == FrozenOrderedSet()


def test_conflicting_or_partial_proofs_cannot_justify_a_subset(
    evaluated: Evaluated,
) -> None:
    calls = evaluated.calls
    states = FrozenOrderedDict(((SUBJECT, CallOutcome.FINDINGS),))
    conflict = amend(
        evaluated, to(Evaluated, outcomes=evaluated.outcomes | states)
    )
    missing = amend(evaluated, to(Evaluated, outcomes=states))
    empty = amend(calls, to(FileCalls, operations=FrozenOrderedDict()))
    assert not amend(evaluated, to(Evaluated, calls=empty)).covered()
    for previous in ((evaluated, conflict), (missing,), ()):
        remaining = calls.remaining(FrozenList(previous))
        assert all(
            group == FrozenOrderedSet(calls.operations)
            for group in remaining.values()
        )


def test_missing_or_conflicting_outcomes_invalidate_the_entire_group(
    tmp_path: Path,
    evaluated: Evaluated,
) -> None:
    _ = init_repository(tmp_path)
    store = process_store(tmp_path, check=CHECK)
    assert store is not None
    changed = FrozenOrderedDict(((SUBJECT, CallOutcome.FINDINGS),))
    conflict = amend(
        evaluated, to(Evaluated, outcomes=evaluated.outcomes | changed)
    )
    missing = amend(evaluated, to(Evaluated, outcomes=changed))
    complete = FrozenList((evaluated,))
    for extra in (missing, conflict, None):
        combined = FrozenList((evaluated, extra))
        assert raised(store.save(complete)) is not None
        assert raised(store.save(combined)) is None
        assert not prior_evaluations(tmp_path, check=CHECK)
        assert store.confirmed(FrozenList((evaluated.calls,))) is None


def test_clean_evidence_is_bound_to_the_checkout_and_the_original_outcomes(
    tmp_path: Path,
    evaluated: Evaluated,
) -> None:
    _ = init_repository(tmp_path)
    store = process_store(tmp_path, check=CHECK)
    assert store is not None
    complete = FrozenList((evaluated,))
    assert raised(store.save(complete)) is not None
    data = store.location.path.read_bytes()
    outside = tmp_path / "other"
    _ = init_repository(outside)
    other = process_store(outside, check=CHECK)
    assert other is not None
    other.location.path.parent.mkdir(parents=True)
    _ = other.location.path.write_bytes(data)
    assert not prior_evaluations(outside, check=CHECK)
    damaged = data.replace(b'"findings"', b'"clean"')
    assert data != damaged
    _ = store.location.path.write_bytes(damaged)
    assert not prior_evaluations(tmp_path, check=CHECK)
    assert store.confirmed(FrozenList((evaluated.calls,))) is None


def test_only_an_unstaged_runtime_can_consult_command_observations(
    tmp_path: Path,
    process: ProcessInputs,
) -> None:
    def recorded(path: Path, stamp: str) -> bytes:
        assert stamp
        assert path != tmp_path / SUBJECT
        return content_digest(b"earlier").encode()

    before = raised(process_inputs(process, binary=recorded) > run)
    assert before is not None
    runtime = before.evidence.files.get(PROGRAM)
    source = before.evidence.files.get(WORK / SUBJECT)
    assert runtime is not None
    assert source is not None
    assert runtime.content == content_digest(b"earlier")
    assert source.content == content_digest(SOURCE)
    staging = process_inputs(process, folder=tmp_path / "work", binary=recorded)
    private = raised(staging > run)
    assert private is not None
    assert private.evidence == evidence(process)
    assert private.evidence != before.evidence
    assert projected(private, PROGRAM).read_bytes() == b"tool"


@pytest.fixture
def clean(tmp_path: Path) -> ExternalResult:
    _ = init_repository(tmp_path)
    queries = FileQueries(
        files=FrozenOrderedDict(((WORK / SUBJECT, content_digest(SOURCE)),)),
        directories=FrozenOrderedDict(),
        missing=FrozenList(),
    )
    return ExternalResult(
        invocation=content_digest(b"adapter"),
        queries=queries,
        outcome=CallOutcome.CLEAN,
        output="advisory",
    )


def test_a_process_or_unsuccessful_result_cannot_authorize_reuse(
    tmp_path: Path,
    clean: ExternalResult,
    process: ProcessInputs,
) -> None:
    store = process_store(tmp_path, check=CHECK)
    assert store is not None
    for outcome in (CallOutcome.FINDINGS, CallOutcome.INCOMPLETE):
        failed = amend(clean, to(ExternalResult, outcome=outcome))
        rejected = FrozenList((failed,))
        assert raised(store.save(rejected)) is None
        assert store.external() is None
    raw = FrozenList((evidence(process),))
    assert raised(store.save(raw)) is not None
    assert store.external() is None


def test_the_local_binding_covers_the_tool_output_and_checkout(
    tmp_path: Path,
    clean: ExternalResult,
) -> None:
    store = process_store(tmp_path, check=CHECK)
    assert store is not None
    records = FrozenList((clean,))
    binding = raised(store.save(records))
    assert binding is not None
    assert store.external() == (clean, binding)
    path = store.location.path
    text = path.read_text(encoding="utf-8")
    second = tmp_path / "other"
    _ = init_repository(second)
    other = process_store(second, check=CHECK)
    assert other is not None
    other.location.path.parent.mkdir(parents=True)
    _ = other.location.path.write_text(text, encoding="utf-8")
    assert other.external() is None
    _ = path.write_text(text.replace("advisory", "altered"), encoding="utf-8")
    assert store.external() is None

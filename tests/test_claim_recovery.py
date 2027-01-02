from asyncio import TaskGroup
from contextvars import copy_context
from functools import partial
from pathlib import Path, PurePosixPath
from typing import Final
lazy from asyncio import Task

import pytest
from anyio import from_thread
from std import blocking
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
)
from std.effect import effect
from std.record import amend, to
from std.result import Ok, raised, value
from std.runtime import run

from librarian.core.agents import AgentName
from librarian.core.holds import Aspect
from librarian.core.index_request import Analysis, IndexTrigger
from librarian.core.index_view import (
    IndexFailure,
    IndexPending,
    IndexStage,
    PreparedGraph,
)
from librarian.core.indexers import (
    Detect,
    IndexPlan,
)
from librarian.core.keys import IndexerMissing, NoIndex
from librarian.core.resync import IndexPolicy
from librarian.shell.application import (
    ClaimPolicy,
    Librarian,
)
from librarian.shell.index_progress import IndexProgress, observing
from librarian.shell.index_worker import ClaimWorker, GraphPreparation
from librarian.shell.interfaces.rebuild.command import main
from tests import program, settings_inputs
from tests.billing_workspace import (
    BODY_EDIT,
    TOTAL,
    P,
)
from tests.calls import CallLog, call
from tests.claiming import claim
from tests.fakes import FakeTree
from tests.indexer import RecordedIndex
from tests.scip_fixtures import RUST_RUN, doc, index
from tests.support import (
    BILLING,
    add_worktree,
    commit,
    init,
    stage,
    symbol,
    write_file,
)
lazy from librarian.core.claims import ClaimResult
lazy from librarian.shell.index_worker import Preparation, PreparationReader

INDEX: Final = FrozenList("index")


AGENT_A: Final = AgentName("a")


AGENT_B: Final = AgentName("b")


TARGET: Final = symbol("src/lib.rs::run")


CONTENT: Final = "pub fn run() -> usize { 1 }\n"


RECORDED: Final = RecordedIndex(data=index(doc("src/lib.rs", RUST_RUN)))


BROKEN: Final = RecordedIndex(data=b"\xff")


DONE: Final = PreparedGraph(stamp="generated")


INTERRUPTED: Final = IndexFailure(stage=IndexStage.WORKER)


def _checkout(root: Path) -> Librarian:
    init(root)
    write_file(
        root, "Cargo.toml", '[package]\nname = "sample"\nversion = "0.1.0"\n'
    )
    write_file(root, "src/lib.rs", CONTENT)
    stage(root)
    commit(root, "sample")
    return amend(
        program.librarian_at(root),
        to(Librarian, indexers=Detect(), indexer=BROKEN),
    )


def _prepared(root: Path) -> PreparedGraph:
    worker = amend(
        program.librarian_at(root),
        to(Librarian, indexers=Detect(), indexer=RECORDED),
    )
    existing = worker.held(AGENT_A)
    result = worker.prepare_claim_graph()
    assert isinstance(result, PreparedGraph)
    assert TARGET in worker.graph.symbols_by_id((TARGET,))
    assert worker.held(AGENT_A) == existing
    return result


def test_linked_claims_reuse_resolution_only_after_their_own_build(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _ = _checkout(repo)
    first = tmp_path / "first"
    second = tmp_path / "second"
    add_worktree(repo, "first", first)
    add_worktree(repo, "second", second)
    earlier = _prepared(first)
    cache = repo / ".git/librarian/claim-resolution.zst"
    previous = cache.stat()
    assert (
        raised(
            program.librarian_at(second).index_status() > run
        ).last_generation
        is None
    )
    later = _prepared(second)
    assert earlier.stamp != later.stamp
    assert cache.stat().st_ino == previous.st_ino
    assert cache.stat().st_mtime_ns == previous.st_mtime_ns


def test_a_dirty_linked_claim_keeps_its_graph_private(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _ = _checkout(repo)
    linked = tmp_path / "linked"
    add_worktree(repo, "linked", linked)
    write_file(linked, "src/lib.rs", CONTENT.replace("1", "2"))
    _ = _prepared(linked)
    assert not (repo / ".git/librarian/claim-resolution.zst").exists()
    staged = tmp_path / "staged"
    add_worktree(repo, "staged", staged)
    write_file(staged, "src/lib.rs", CONTENT.replace("1", "3"))
    stage(staged)
    _ = _prepared(staged)
    assert not (repo / ".git/librarian/claim-resolution.zst").exists()


def _automatic(request: Analysis, compiler_lock: Path | None) -> Path:
    assert compiler_lock is None
    assert request.trigger is IndexTrigger.AUTOMATIC
    return request.root


def test_only_claims_needing_a_build_use_a_worker(tmp_path: Path) -> None:
    log = CallLog()

    def prepare(
        request: Analysis,
        *,
        compiler_lock: Path | None,
    ) -> PreparedGraph:
        root = _automatic(request, compiler_lock)
        log.add("prepare", root)
        return _prepared(root)

    found = amend(_checkout(tmp_path), to(Librarian, claim_worker=prepare))
    assert claim(found, "a", Aspect.BODY, TARGET).ok
    updated = found.refresh()
    assert not updated.reindexed
    assert updated.files.parsed == 0
    assert claim(found, "b", Aspect.SIGNATURE, TARGET).conflicts
    assert log.calls == FrozenList(call("prepare", tmp_path))
    write_file(tmp_path, "src/lib.rs", CONTENT.replace("1", "2"))
    assert claim(found, "b", Aspect.SIGNATURE, TARGET).conflicts
    assert log.calls == FrozenList(
        call("prepare", tmp_path), call("prepare", tmp_path)
    )


def test_a_pending_claim_is_neither_a_grant_nor_an_index_failure(
    tmp_path: Path,
) -> None:
    waiting = IndexPending(activity="Waiting for rust-analyzer")

    def busy(
        request: Analysis,
        *,
        compiler_lock: Path | None,
    ) -> IndexPending:
        assert _automatic(request, compiler_lock) == tmp_path
        return waiting

    found = amend(
        _checkout(tmp_path),
        to(
            Librarian,
            claim_worker=busy,
            claim_policy=ClaimPolicy.WARN_ON_FIRST_FAILURE,
        ),
    )
    pending = claim(found, "a", Aspect.BODY, TARGET)
    assert not pending.ok
    assert pending.pending == waiting
    assert pending.error == str(waiting)
    assert not pending.warning
    assert not found.held(AGENT_A)
    assert not raised(found.index_status() > run).last_error
    _ = _prepared(tmp_path)
    assert not found.held(AGENT_A)
    assert claim(found, "b", Aspect.SIGNATURE, TARGET).ok
    retry = claim(found, "a", Aspect.BODY, TARGET)
    assert retry.conflicts
    assert retry.pending is None
    assert not found.held(AGENT_A)


def test_a_worker_result_requires_an_index_in_this_checkout(
    tmp_path: Path,
) -> None:
    def absent(
        request: Analysis,
        *,
        compiler_lock: Path | None,
    ) -> PreparedGraph:
        assert _automatic(request, compiler_lock) == tmp_path
        return DONE

    found = amend(_checkout(tmp_path), to(Librarian, claim_worker=absent))
    result = claim(found, "a", Aspect.BODY, TARGET)
    assert result.error == str(IndexFailure(stage=IndexStage.PUBLICATION))
    assert not raised(found.index_status() > run).last_error
    assert not found.held(AgentName("a"))


def test_a_different_generation_cannot_authorize_a_claim(
    tmp_path: Path,
) -> None:
    def changed(
        request: Analysis,
        *,
        compiler_lock: Path | None,
    ) -> PreparedGraph:
        root = _automatic(request, compiler_lock)
        _ = _prepared(root)
        return DONE

    found = amend(_checkout(tmp_path), to(Librarian, claim_worker=changed))
    result = claim(found, "a", Aspect.BODY, TARGET)
    assert result.error == str(IndexFailure(stage=IndexStage.PUBLICATION))
    assert not found.held(AgentName("a"))


def test_the_parent_rechecks_files_changed_since_publication(
    tmp_path: Path,
) -> None:
    def edit(
        request: Analysis,
        *,
        compiler_lock: Path | None,
    ) -> PreparedGraph:
        root = _automatic(request, compiler_lock)
        prepared = _prepared(root)
        write_file(root, "src/lib.rs", CONTENT.replace("1", "2"))
        return prepared

    found = amend(_checkout(tmp_path), to(Librarian, claim_worker=edit))
    result = claim(found, "a", Aspect.BODY, TARGET)
    assert result.error == str(IndexFailure(stage=IndexStage.INPUTS))
    assert not found.held(AgentName("a"))


def test_a_worker_failure_is_returned_without_a_second_build(
    tmp_path: Path,
) -> None:
    def failed(
        request: Analysis,
        *,
        compiler_lock: Path | None,
    ) -> IndexFailure:
        assert _automatic(request, compiler_lock) == tmp_path
        return INTERRUPTED

    found = amend(
        _checkout(tmp_path),
        to(
            Librarian,
            claim_worker=failed,
            claim_policy=ClaimPolicy.WARN_ON_FIRST_FAILURE,
        ),
    )
    assert claim(found, "a", Aspect.BODY, TARGET).error == str(INTERRUPTED)
    assert not raised(found.index_status() > run).last_error
    assert not found.held(AgentName("a"))


def test_a_failed_first_index_allows_only_warned_coordination(
    tmp_path: Path,
) -> None:
    strict = _checkout(tmp_path)

    def worker(
        request: Analysis,
        *,
        compiler_lock: Path | None,
    ) -> IndexFailure:
        assert _automatic(request, compiler_lock) == tmp_path
        result = strict.prepare_claim_graph()
        assert isinstance(result, IndexFailure)
        return result

    server = amend(
        strict,
        to(
            Librarian,
            claim_worker=worker,
            claim_policy=ClaimPolicy.WARN_ON_FIRST_FAILURE,
        ),
    )
    result = claim(server, "a", Aspect.BODY, TARGET)
    assert result.ok
    assert result.warning
    assert "Name matching" in result.warning
    [held] = strict.held(AGENT_A)
    assert held.warning == result.warning
    assert result.granted == FrozenList(held)
    conflict = claim(server, "b", Aspect.BODY, TARGET)
    assert conflict.conflicts
    assert conflict.warning == result.warning
    assert not claim(strict, "b", Aspect.BODY, TARGET).ok
    assert isinstance(server.keys(), IndexerMissing)
    assert server.renew(AGENT_A) == 1
    assert strict.release(AGENT_A) == 1


def test_a_failed_claim_retries_with_the_requesting_workers_inputs(
    tmp_path: Path,
) -> None:
    initial = _checkout(tmp_path)
    assert isinstance(initial.prepare_claim_graph(), IndexFailure)

    def recover(
        request: Analysis,
        *,
        compiler_lock: Path | None,
    ) -> PreparedGraph:
        assert compiler_lock is None
        assert request == Analysis(
            root=tmp_path, trigger=IndexTrigger.RETRY_FAILED
        )
        working = amend(initial, to(Librarian, indexer=RECORDED))
        result = working.prepare_claim_graph(IndexTrigger.RETRY_FAILED)
        assert isinstance(result, PreparedGraph)
        return result

    server = amend(initial, to(Librarian, claim_worker=recover))
    assert isinstance(server.retry_index(), IndexPlan)
    assert claim(server, "a", Aspect.BODY, TARGET).ok


@effect
async def _hosted(server: Librarian, stages: CallLog) -> Ok[ClaimResult]:
    def prepared(reader: PreparationReader) -> PreparedGraph:
        answer = _prepared(server.checkout.root)
        assert reader.progress is not None
        from_thread.run_sync(reader.progress, "Publishing")
        return answer

    async def launch(
        request: Analysis,
        reader: PreparationReader,
    ) -> Preparation:
        assert request.root == server.checkout.root
        return value(await blocking.call(partial(prepared, reader)))

    def send(stage: str) -> None:
        from_thread.run_sync(stages.add, stage)

    progress = IndexProgress(send=send, check=from_thread.check_cancelled)
    session = copy_context()

    async with TaskGroup() as group:

        def schedule(job: GraphPreparation) -> Task[None]:
            return group.create_task(job.execute(), context=session.copy())

        worker = ClaimWorker(launch=launch, schedule=schedule)
        hosted = amend(server, to(Librarian, claim_worker=worker))

        def asked() -> ClaimResult:
            with observing(progress):
                return claim(hosted, "a", Aspect.BODY, TARGET)

        return Ok(value(await blocking.call(asked)))


def test_a_claim_waits_for_the_index_its_host_prepares(tmp_path: Path) -> None:
    stages = CallLog()
    result = value(_hosted(_checkout(tmp_path), stages) > run)
    assert result.ok
    assert call("Publishing") in stages.calls


def test_a_recovered_index_ends_source_only_claims(repo: Path) -> None:
    launcher = program.InProcessLaunch(indexer=BROKEN, commands=INDEX)
    found = launcher.wired(program.librarian_at(repo))
    server = amend(
        found, to(Librarian, claim_policy=ClaimPolicy.WARN_ON_FIRST_FAILURE)
    )
    first = claim(server, "a", Aspect.BODY, TOTAL)
    assert first.ok
    assert first.warning
    assert claim(server, "b", Aspect.SIGNATURE, TOTAL).conflicts
    assert server.release(AGENT_A) == 1
    data = index(doc(P))
    working = amend(server, to(Librarian, indexer=RecordedIndex(data=data)))
    assert isinstance(working.retry_index(), IndexPlan)
    granted = claim(working, "b", Aspect.BODY, TOTAL)
    assert granted.ok
    assert granted.warning is None
    [hold] = granted.granted
    assert hold.warning is None
    assert not raised(working.index_status() > run).last_error


def test_a_failed_rebuild_cannot_replace_a_prior_index_with_names(
    tmp_path: Path,
) -> None:
    found = _checkout(tmp_path)
    _ = _prepared(tmp_path)
    write_file(tmp_path, "src/lib.rs", CONTENT.replace("1", "2"))
    server = amend(
        found, to(Librarian, claim_policy=ClaimPolicy.WARN_ON_FIRST_FAILURE)
    )
    result = claim(server, "a", Aspect.BODY, TARGET)
    assert result.error
    assert not result.granted
    assert result.warning is None
    assert raised(server.index_status() > run).last_generation
    assert not found.held(AGENT_A)


def test_the_failed_attempt_must_still_describe_the_checkout(
    tmp_path: Path,
) -> None:
    found = _checkout(tmp_path)

    def changed(
        request: Analysis,
        *,
        compiler_lock: Path | None,
    ) -> IndexFailure:
        root = _automatic(request, compiler_lock)
        failure = found.prepare_claim_graph()
        assert isinstance(failure, IndexFailure)
        write_file(root, "src/lib.rs", CONTENT.replace("1", "2"))
        return failure

    server = amend(
        found,
        to(
            Librarian,
            claim_worker=changed,
            claim_policy=ClaimPolicy.WARN_ON_FIRST_FAILURE,
        ),
    )
    result = claim(server, "a", Aspect.BODY, TARGET)
    assert result.error == str(IndexFailure(stage=IndexStage.INPUTS))
    assert not found.held(AGENT_A)


def test_a_bad_installation_cannot_authorize_source_only_claims(
    tmp_path: Path,
) -> None:
    found = _checkout(tmp_path)
    write_file(tmp_path, "billing.py", BILLING)
    stage(tmp_path, "billing.py")
    commit(tmp_path, "include a Python package")
    assert isinstance(found.prepare_claim_graph(), IndexFailure)
    info = settings_inputs.installed(tmp_path, "six", top_level="six\n")
    (info / "RECORD").unlink()
    server = amend(
        found, to(Librarian, claim_policy=ClaimPolicy.WARN_ON_FIRST_FAILURE)
    )
    result = claim(server, "a", Aspect.BODY, TARGET)
    assert result.error == "could not validate the installed package metadata"
    assert not found.held(AGENT_A)


def test_a_claim_can_retry_a_failed_index_on_the_same_checkout(
    repo: Path,
) -> None:
    first = program.InProcessLaunch(
        indexer=RecordedIndex(data=b"\xff"), commands=INDEX
    ).wired(program.librarian_at(repo))
    assert isinstance(first.retry_index(), NoIndex)
    assert not claim(first, "a", Aspect.BODY, TOTAL).ok
    assert not first.held(AGENT_A)
    data = index(doc(P))
    working = amend(first, to(Librarian, indexer=RecordedIndex(data=data)))
    assert not claim(working, "a", Aspect.BODY, TOTAL).ok
    recovered = working.retry_index()
    assert isinstance(recovered, IndexPlan)
    assert not working.held(AGENT_A)
    granted = claim(working, "a", Aspect.BODY, TOTAL)
    assert granted.ok
    assert working.held(AGENT_A) == granted.granted
    assert first.retry_index() == recovered
    other = claim(first, "b", Aspect.BODY, TOTAL)
    assert other.conflicts
    assert not other.error
    assert not first.held(AGENT_B)


def test_a_queued_retry_observes_a_concurrent_failure_without_rebuilding(
    repo: Path,
) -> None:
    launcher = program.InProcessLaunch(
        indexer=RecordedIndex(data=b"\xff"), commands=INDEX
    )
    first = launcher.wired(program.librarian_at(repo))
    queued = launcher.wired(program.librarian_at(repo))
    failed = IndexFailure(stage=IndexStage.OUTPUT)
    assert first.build_index() == failed

    def retry() -> None:
        assert first.retry_index() == failed

    tree = FakeTree(root=PurePosixPath(repo), on_indexing=retry)
    waiting = amend(queued, to(Librarian, tree=tree))
    assert waiting.retry_index() == failed
    assert not tree.preparations.calls
    assert claim(queued, "a", Aspect.BODY, TOTAL).error == str(failed)
    assert not queued.held(AGENT_A)


def _planned(librarian: Librarian) -> IndexPlan:
    built = librarian.build_index()
    assert isinstance(built, IndexPlan)
    return built


def test_a_background_build_prepares_the_claim_index_once_without_a_hold(
    repo: Path,
) -> None:
    launcher = program.InProcessLaunch(
        indexer=RecordedIndex(data=index(doc(P))), commands=INDEX
    )
    tree = FakeTree(root=PurePosixPath(repo))
    opened = launcher.wired(program.librarian_at(repo))
    found = amend(opened, to(Librarian, tree=tree))
    prepared = found.build_index(policy=IndexPolicy.CLAIM)
    assert isinstance(prepared, IndexPlan)
    assert not found.held(AGENT_A)
    assert claim(found, "a", Aspect.BODY, TOTAL).ok
    assert tree.preparations.calls == (call("prepare", IndexPolicy.CLAIM),)


@pytest.mark.parametrize("edit", FrozenList(None, BODY_EDIT))
def test_a_queued_build_validates_the_published_index_before_copying(
    repo: Path,
    edit: bytes | None,
) -> None:
    launcher = program.InProcessLaunch(
        indexer=RecordedIndex(data=index(doc(P))), commands=INDEX
    )
    first = launcher.wired(program.librarian_at(repo))
    queued = launcher.wired(program.librarian_at(repo))

    def publish() -> None:
        _ = _planned(first)
        if edit is not None:
            _ = (repo / P).write_bytes(edit)

    tree = FakeTree(root=PurePosixPath(repo), on_indexing=publish)
    waiting = amend(queued, to(Librarian, tree=tree))
    assert _planned(waiting).commands == INDEX
    assert tree.preparations.calls == (
        (call("prepare", IndexPolicy.BUILD_IF_NEEDED),)
        if edit is not None
        else ()
    )
    assert _planned(queued).commands == INDEX


def test_rebuild_reports_undecodable_output_without_repeating_the_build(
    repo: Path,
) -> None:
    launcher = program.InProcessLaunch(
        indexer=RecordedIndex(data=b"\xff"), commands=FrozenList("index")
    )

    def refusal() -> str:
        with pytest.raises(SystemExit) as stopped:
            _ = main(
                FrozenList("rebuild", str(repo)),
                environment=FrozenOrderedDict[str, str](),
                open_application=launcher.opened,
            )
        return str(stopped.value.code)

    failure = refusal()
    assert (
        failure
        == "librarian: compiler indexing failed during index output decoding"
    )
    assert refusal() == failure

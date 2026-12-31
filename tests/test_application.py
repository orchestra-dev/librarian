from dataclasses import replace
from enum import Enum
from functools import partial
from pathlib import Path, PurePosixPath
from typing import Final
lazy from collections.abc import Iterable

import pytest
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedSequence,
)

from librarian.core.agents import AgentName, Named, Session, SessionId, Subagent
from librarian.core.claims import ClaimResult, describe
from librarian.core.codemap import CodeMap
from librarian.core.diff import SignatureChanged, change_line
from librarian.core.digests import Digest
from librarian.core.edges import EdgeKind
from librarian.core.hermetic import EnvironmentFailed
from librarian.core.holds import Aspect
from librarian.core.index_request import Analysis, IndexTrigger
from librarian.core.index_view import (
    IndexFailure,
    IndexPending,
    IndexStage,
    PreparedGraph,
)
from librarian.core.indexers import (
    RUST_ANALYZER,
    RUST_SCIP,
    BuildSources,
    Detect,
    FailedBuild,
    IndexPlan,
)
from librarian.core.keys import GraphChanged, IndexerMissing, NoIndex
from librarian.core.measures import BUILT_IN
from librarian.core.recordings import UnknownModule, UnparsableTest
from librarian.core.resync import IndexPolicy
from librarian.core.scip import (
    NO_CONTENTS,
    IndexContents,
    IndexMeta,
    index_meta,
)
from librarian.core.session_runs import CaseRun, Code, ModuleRun, SessionRuns
from librarian.core.symbols import body_of, extract
from librarian.core.units import UnknownTest
from librarian.core.writes import (
    WRITE,
    HookPath,
    Notification,
    ToolInput,
    WriteRequest,
)
from librarian.shell.application import (
    ClaimPolicy,
    Librarian,
    RunRecordings,
    recorded,
)
from tests import billing_workspace, program, settings_inputs
from tests.billing_workspace import (
    AMOUNT,
    BODY_EDIT,
    FILES,
    PYPROJECT,
    REPORT,
    ROOT,
    TEST_AMOUNT,
    TOTAL,
    P,
)
from tests.calls import CallLog, call
from tests.fakes import TREE_ROOT, FakeTree
from tests.indexer import RecordedIndex
from tests.scip_fixtures import CALLER, RUST_RUN, doc, index
from tests.stores import (
    FakeGraph,
    FakeHolds,
    FakeIndex,
    FakeWorktree,
    IndexPresence,
)
from tests.support import (
    BILLING,
    add_worktree,
    commit,
    entry,
    init,
    repo_path,
    stage,
    symbol,
    symbols,
    write_file,
)
lazy from librarian.core.agents import Identity
lazy from librarian.core.check import Decision
lazy from librarian.core.recordings import CaseRecording
lazy from librarian.core.symbols import SymbolId

INDEX: Final = FrozenList(("index",))


VAT: Final = symbol("billing.py::Invoice.vat")


INVOICE: Final = symbol("billing.py::Invoice")


TOPLEVEL: Final = symbol("caller.py::<toplevel>")


MODULE: Final = symbol("billing.py::")


AGENT_A: Final = AgentName("a")


AGENT_B: Final = AgentName("b")


SRC: Final = BILLING.encode()


SIG_EDIT: Final = BILLING.replace(
    "def total(items):", "def total(items, discount=0):"
).encode()


RS: Final = """struct Item {
    price: f64,
}

pub struct Invoice {
    items: Vec<Item>,
}

fn total(items: &[Item]) -> f64 {
    items.iter().map(|i| i.price).sum()
}

impl Invoice {
    pub fn amount(&self) -> f64 {
        total(&self.items)
    }
}
"""


CALC: Final = """RATE = 2


def double(value):
    return value * RATE


def unused():
    return 0
"""


TEST_CALC: Final = """from calc import double


def test_double():
    assert double(3) == 6
"""


UNCALLED: Final = """def test_nothing():
    assert True
"""


TEST_FILE: Final = repo_path("test_calc.py")


MODULE_CODE: Final = "<module>"


def _identity(agent: Identity | str) -> Identity:
    match agent:
        case str():
            return Named(name=AgentName(agent))
        case _:
            return agent


def _read(
    found: Librarian,
    agent: Identity | str,
    *symbol_ids: SymbolId,
    aspect: Aspect = Aspect.SIGNATURE,
) -> ClaimResult:
    return program.claim(
        found, agent, Aspect.BODY, reads=symbol_ids, read_as=aspect
    )


def _edit(
    worktree: FakeWorktree,
    found: Librarian,
    agent: Identity | str,
    path_text: str,
    change: tuple[bytes, bytes],
) -> Decision:
    old, new = change
    worktree.write(path_text, old)
    target = worktree.root / path_text
    decision = found.check_write(
        WriteRequest(
            tool=WRITE,
            target=target,
            agent=_identity(agent),
            tool_input=ToolInput(
                file_path=HookPath(str(target)), content=new.decode()
            ),
        )
    )
    assert decision is not None
    return decision


def _conflicts(result: ClaimResult) -> FrozenList[str]:
    return FrozenList(map(describe, result.conflicts))


@pytest.mark.parametrize(
    ("path_text", "before", "after"),
    FrozenList((
        (".python-version", "3.15\n", "3.14\n"),
        (
            "uv.lock",
            "version = 1\n",
            'version = 1\n[[package]]\nname = "sample"\nversion = "1.0"\n',
        ),
    )),
)
def test_verification_refuses_pin_bytes_that_disagree_with_the_snapshot(
    path_text: str,
    before: str,
    after: str,
) -> None:
    worktree = FakeWorktree(
        ROOT, FrozenOrderedDict((*FILES.items(), (path_text, before)))
    )
    found = billing_workspace.librarian(worktree)
    worktree.after_digests = partial(worktree.write, path_text, after.encode())
    assert found.keys() == GraphChanged()


def test_free_symbol_is_auto_claimed() -> None:
    worktree, found = billing_workspace.billing()
    assert _edit(worktree, found, "a", P, (SRC, BODY_EDIT)).allowed
    owners = found.who_owns(TOTAL)
    assert isinstance(owners, FrozenList)
    assert [
        (held.agent, [edit.aspect for edit in held.terms.edits])
        for held in owners
    ] == [("a", [Aspect.BODY])]


def test_the_hook_and_a_claim_record_the_same_signature_reads() -> None:
    worktree, found = billing_workspace.billing()
    before = CALLER.encode()
    after = before.replace(b"return t(", b"return 2 * t(")
    assert _edit(worktree, found, "a", "caller.py", (before, after)).allowed
    (held,) = found.held(AGENT_A)
    assert found.release(AGENT_A) == 1
    (claimed,) = program.claim(found, "a", Aspect.BODY, REPORT).granted
    assert held.fingerprint == claimed.fingerprint
    decision = _edit(worktree, found, "b", P, (SRC, SIG_EDIT))
    assert not decision.allowed
    assert "you change its signature, which a reads" in decision.message


def test_who_owns_a_file_finds_holds_on_its_symbols() -> None:
    _, found = billing_workspace.billing()
    assert program.claim(found, "a", Aspect.BODY, AMOUNT).ok
    owners = found.who_owns(repo_path(P))
    assert isinstance(owners, FrozenList)
    assert [held.agent for held in owners] == ["a"]
    assert not found.who_owns(repo_path("caller.py"))


def test_an_incomplete_installation_preserves_holds_until_repaired(
    tmp_path: Path,
) -> None:
    info = settings_inputs.installed(tmp_path, "six", top_level="six\n")
    worktree = FakeWorktree(tmp_path, FILES)
    found = billing_workspace.librarian(worktree)
    (original,) = program.claim(found, "a", Aspect.BODY, TOTAL).granted
    path = info / "RECORD"
    content = path.read_bytes()
    path.unlink()
    refused = program.claim(found, "b", Aspect.BODY, TOTAL)
    assert refused.error == "could not validate the installed package metadata"
    assert not found.held(AGENT_B)
    assert found.release(AGENT_A, symbols=(TOTAL,)) == 0
    assert found.held(AGENT_A) == FrozenList((original,))
    billing_workspace.staged(worktree, BODY_EDIT)
    assert not found.gate(_identity("a"), notify=Notification.SKIP).allowed
    _ = path.write_bytes(content)
    assert found.who_owns(TOTAL) == FrozenList((original,))
    assert found.gate(_identity("a"), notify=Notification.SKIP).allowed


def test_an_incomplete_installation_limits_the_map_to_source_symbols(
    tmp_path: Path,
) -> None:
    info = settings_inputs.installed(tmp_path, "six", top_level="six\n")
    (info / "RECORD").unlink()
    found = billing_workspace.librarian(FakeWorktree(tmp_path, FILES))
    failed = found.build_index()
    assert isinstance(failed, EnvironmentFailed)
    assert program.claim(found, "a", Aspect.BODY, TOTAL).error == str(failed)
    assert found.who_owns(TOTAL) == failed
    codemap = found.codemap()
    assert isinstance(codemap, CodeMap)
    assert TOTAL in FrozenOrderedSet(symbol.id for symbol in codemap.symbols)
    assert codemap.limitations == FrozenList((str(failed),))
    assert not codemap.relationships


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
    return replace(
        program.librarian_at(root), indexers=Detect(), indexer=BROKEN
    )


def _prepared(root: Path) -> PreparedGraph:
    worker = replace(
        program.librarian_at(root), indexers=Detect(), indexer=RECORDED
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
    assert program.librarian_at(second).index_status().last_generation is None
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
        /,
        *,
        compiler_lock: Path | None,
    ) -> PreparedGraph:
        root = _automatic(request, compiler_lock)
        log.add("prepare", root)
        return _prepared(root)

    found = replace(_checkout(tmp_path), claim_worker=prepare)
    assert program.claim(found, "a", Aspect.BODY, TARGET).ok
    updated = found.refresh()
    assert not updated.reindexed
    assert updated.files.parsed == 0
    assert program.claim(found, "b", Aspect.SIGNATURE, TARGET).conflicts
    assert log.calls == FrozenList((call("prepare", tmp_path),))
    write_file(tmp_path, "src/lib.rs", CONTENT.replace("1", "2"))
    assert program.claim(found, "b", Aspect.SIGNATURE, TARGET).conflicts
    assert log.calls == FrozenList((
        call("prepare", tmp_path),
        call("prepare", tmp_path),
    ))


def test_a_pending_claim_is_neither_a_grant_nor_an_index_failure(
    tmp_path: Path,
) -> None:
    waiting = IndexPending(activity="Waiting for rust-analyzer")

    def busy(
        request: Analysis,
        /,
        *,
        compiler_lock: Path | None,
    ) -> IndexPending:
        assert _automatic(request, compiler_lock) == tmp_path
        return waiting

    found = replace(
        _checkout(tmp_path),
        claim_worker=busy,
        claim_policy=ClaimPolicy.WARN_ON_FIRST_FAILURE,
    )
    pending = program.claim(found, "a", Aspect.BODY, TARGET)
    assert not pending.ok
    assert pending.pending == waiting
    assert pending.error == str(waiting)
    assert not pending.warning
    assert not found.held(AGENT_A)
    assert not found.index_status().last_error
    _ = _prepared(tmp_path)
    assert not found.held(AGENT_A)
    assert program.claim(found, "b", Aspect.SIGNATURE, TARGET).ok
    retry = program.claim(found, "a", Aspect.BODY, TARGET)
    assert retry.conflicts
    assert retry.pending is None
    assert not found.held(AGENT_A)


def test_a_worker_result_requires_an_index_in_this_checkout(
    tmp_path: Path,
) -> None:
    def absent(
        request: Analysis,
        /,
        *,
        compiler_lock: Path | None,
    ) -> PreparedGraph:
        assert _automatic(request, compiler_lock) == tmp_path
        return DONE

    found = replace(_checkout(tmp_path), claim_worker=absent)
    result = program.claim(found, "a", Aspect.BODY, TARGET)
    assert result.error == str(IndexFailure(stage=IndexStage.PUBLICATION))
    assert not found.index_status().last_error
    assert not found.held(AgentName("a"))


def test_a_different_generation_cannot_authorize_a_claim(
    tmp_path: Path,
) -> None:
    def changed(
        request: Analysis,
        /,
        *,
        compiler_lock: Path | None,
    ) -> PreparedGraph:
        root = _automatic(request, compiler_lock)
        _ = _prepared(root)
        return DONE

    found = replace(_checkout(tmp_path), claim_worker=changed)
    result = program.claim(found, "a", Aspect.BODY, TARGET)
    assert result.error == str(IndexFailure(stage=IndexStage.PUBLICATION))
    assert not found.held(AgentName("a"))


def test_the_parent_rechecks_files_changed_since_publication(
    tmp_path: Path,
) -> None:
    def edit(
        request: Analysis,
        /,
        *,
        compiler_lock: Path | None,
    ) -> PreparedGraph:
        root = _automatic(request, compiler_lock)
        prepared = _prepared(root)
        write_file(root, "src/lib.rs", CONTENT.replace("1", "2"))
        return prepared

    found = replace(_checkout(tmp_path), claim_worker=edit)
    result = program.claim(found, "a", Aspect.BODY, TARGET)
    assert result.error == str(IndexFailure(stage=IndexStage.INPUTS))
    assert not found.held(AgentName("a"))


def test_a_worker_failure_is_returned_without_a_second_build(
    tmp_path: Path,
) -> None:
    def failed(
        request: Analysis,
        /,
        *,
        compiler_lock: Path | None,
    ) -> IndexFailure:
        assert _automatic(request, compiler_lock) == tmp_path
        return INTERRUPTED

    found = replace(
        _checkout(tmp_path),
        claim_worker=failed,
        claim_policy=ClaimPolicy.WARN_ON_FIRST_FAILURE,
    )
    assert program.claim(found, "a", Aspect.BODY, TARGET).error == str(
        INTERRUPTED
    )
    assert not found.index_status().last_error
    assert not found.held(AgentName("a"))


def test_a_failed_first_index_allows_only_warned_coordination(
    tmp_path: Path,
) -> None:
    strict = _checkout(tmp_path)

    def worker(
        request: Analysis,
        /,
        *,
        compiler_lock: Path | None,
    ) -> IndexFailure:
        assert _automatic(request, compiler_lock) == tmp_path
        result = strict.prepare_claim_graph()
        assert isinstance(result, IndexFailure)
        return result

    server = replace(
        strict,
        claim_worker=worker,
        claim_policy=ClaimPolicy.WARN_ON_FIRST_FAILURE,
    )
    result = program.claim(server, "a", Aspect.BODY, TARGET)
    assert result.ok
    assert result.warning
    assert "Name matching" in result.warning
    (held,) = strict.held(AGENT_A)
    assert held.warning == result.warning
    assert result.granted == FrozenList((held,))
    conflict = program.claim(server, "b", Aspect.BODY, TARGET)
    assert conflict.conflicts
    assert conflict.warning == result.warning
    assert not program.claim(strict, "b", Aspect.BODY, TARGET).ok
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
        /,
        *,
        compiler_lock: Path | None,
    ) -> PreparedGraph:
        assert compiler_lock is None
        assert request == Analysis(
            root=tmp_path, trigger=IndexTrigger.RETRY_FAILED
        )
        working = replace(initial, indexer=RECORDED)
        result = working.prepare_claim_graph(IndexTrigger.RETRY_FAILED)
        assert isinstance(result, PreparedGraph)
        return result

    server = replace(initial, claim_worker=recover)
    assert isinstance(server.retry_index(), IndexPlan)
    assert program.claim(server, "a", Aspect.BODY, TARGET).ok


def test_a_recovered_index_ends_source_only_claims(repo: Path) -> None:
    launcher = program.InProcessLaunch(indexer=BROKEN, commands=INDEX)
    found = launcher.wired(program.librarian_at(repo))
    server = replace(found, claim_policy=ClaimPolicy.WARN_ON_FIRST_FAILURE)
    first = program.claim(server, "a", Aspect.BODY, TOTAL)
    assert first.ok
    assert first.warning
    assert program.claim(server, "b", Aspect.SIGNATURE, TOTAL).conflicts
    assert server.release(AGENT_A) == 1
    data = index(doc(P))
    working = replace(server, indexer=RecordedIndex(data=data))
    assert isinstance(working.retry_index(), IndexPlan)
    granted = program.claim(working, "b", Aspect.BODY, TOTAL)
    assert granted.ok
    assert granted.warning is None
    (hold,) = granted.granted
    assert hold.warning is None
    assert not working.index_status().last_error


def test_a_failed_rebuild_cannot_replace_a_prior_index_with_names(
    tmp_path: Path,
) -> None:
    found = _checkout(tmp_path)
    _ = _prepared(tmp_path)
    write_file(tmp_path, "src/lib.rs", CONTENT.replace("1", "2"))
    server = replace(found, claim_policy=ClaimPolicy.WARN_ON_FIRST_FAILURE)
    result = program.claim(server, "a", Aspect.BODY, TARGET)
    assert result.error
    assert not result.granted
    assert result.warning is None
    assert server.index_status().last_generation
    assert not found.held(AGENT_A)


def test_the_failed_attempt_must_still_describe_the_checkout(
    tmp_path: Path,
) -> None:
    found = _checkout(tmp_path)

    def changed(
        request: Analysis,
        /,
        *,
        compiler_lock: Path | None,
    ) -> IndexFailure:
        root = _automatic(request, compiler_lock)
        failure = found.prepare_claim_graph()
        assert isinstance(failure, IndexFailure)
        write_file(root, "src/lib.rs", CONTENT.replace("1", "2"))
        return failure

    server = replace(
        found,
        claim_worker=changed,
        claim_policy=ClaimPolicy.WARN_ON_FIRST_FAILURE,
    )
    result = program.claim(server, "a", Aspect.BODY, TARGET)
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
    server = replace(found, claim_policy=ClaimPolicy.WARN_ON_FIRST_FAILURE)
    result = program.claim(server, "a", Aspect.BODY, TARGET)
    assert result.error == "could not validate the installed package metadata"
    assert not found.held(AGENT_A)


def test_a_claim_refuses_an_index_that_still_predates_the_edit() -> None:
    worktree = FakeWorktree(ROOT, FILES)
    stored = billing_workspace.billing_contents()
    old = replace(stored, meta=replace(stored.meta, commands=INDEX))
    index = FakeIndex(
        stored=old, failed=FailedBuild(commit="0", commands=INDEX)
    )
    found = billing_workspace.librarian(worktree, index, INDEX)
    worktree.write(P, BODY_EDIT)
    result = program.claim(found, "a", Aspect.SIGNATURE, TOTAL)
    assert result.error == "the index is behind the checkout at billing.py"
    assert not result.granted
    assert not found.held(AGENT_A)


def test_an_unavailable_index_cannot_grant_a_claim() -> None:
    index = FakeIndex(
        stored=NO_CONTENTS,
        presence=IndexPresence.MISSING,
        failed=FailedBuild(commit="0", commands=INDEX),
    )
    found = billing_workspace.librarian(FakeWorktree(ROOT, FILES), index, INDEX)
    result = program.claim(found, "a", Aspect.BODY, TOTAL)
    assert (
        result.error == "the pinned indexers did not index this checkout: index"
    )
    assert isinstance(found.graph, FakeGraph)
    assert not found.graph.views.calls
    assert not index.log.calls
    assert not found.held(AGENT_A)


def test_a_claim_can_retry_a_failed_index_on_the_same_checkout(
    repo: Path,
) -> None:
    first = program.InProcessLaunch(
        indexer=RecordedIndex(data=b"\xff"), commands=INDEX
    ).wired(program.librarian_at(repo))
    assert isinstance(first.retry_index(), NoIndex)
    assert not program.claim(first, "a", Aspect.BODY, TOTAL).ok
    assert not first.held(AGENT_A)
    data = index(doc(P))
    working = replace(first, indexer=RecordedIndex(data=data))
    assert not program.claim(working, "a", Aspect.BODY, TOTAL).ok
    recovered = working.retry_index()
    assert isinstance(recovered, IndexPlan)
    assert not working.held(AGENT_A)
    granted = program.claim(working, "a", Aspect.BODY, TOTAL)
    assert granted.ok
    assert working.held(AGENT_A) == granted.granted
    assert first.retry_index() == recovered
    other = program.claim(first, "b", Aspect.BODY, TOTAL)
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
    waiting = replace(queued, tree=tree)
    assert waiting.retry_index() == failed
    assert not tree.preparations.calls
    assert program.claim(queued, "a", Aspect.BODY, TOTAL).error == str(failed)
    assert not queued.held(AGENT_A)


def test_an_edit_the_writer_holds_claims_nothing_more() -> None:
    worktree, found = billing_workspace.billing()
    assert program.claim(found, "a", Aspect.SIGNATURE, TOTAL).ok
    billing_workspace.staged(worktree, BODY_EDIT)
    assert found.gate(Named(name=AGENT_A), notify=Notification.SKIP).allowed
    assert len(found.held(AGENT_A)) == 1


def test_held_symbol_blocks_other_agent() -> None:
    worktree, found = billing_workspace.billing()
    assert _edit(worktree, found, "a", P, (SRC, BODY_EDIT)).allowed
    decision = _edit(worktree, found, "b", P, (SRC, BODY_EDIT))
    assert not decision.allowed
    assert "billing.py::total: you write its body, a writes its body" in (
        decision.message
    )


def test_a_held_file_blocks_another_agents_edit_of_its_function() -> None:
    worktree, found = billing_workspace.billing()
    assert program.claim(found, "a", Aspect.BODY, MODULE).ok
    decision = _edit(worktree, found, "b", P, (SRC, BODY_EDIT))
    assert not decision.allowed
    assert "billing.py::total: you write its body, a writes its body" in (
        decision.message
    )


def test_parallel_adds_do_not_conflict() -> None:
    worktree, found = billing_workspace.billing()
    add_a = BILLING + "\n\ndef refund(x):\n    return -x\n"
    add_b = BILLING + "\n\ndef credit(x):\n    return x\n"
    assert _edit(worktree, found, "a", P, (SRC, add_a.encode())).allowed
    assert _edit(worktree, found, "b", P, (SRC, add_b.encode())).allowed


def test_same_new_name_conflicts() -> None:
    worktree, found = billing_workspace.billing()
    add = (BILLING + "\n\ndef refund(x):\n    return -x\n").encode()
    assert _edit(worktree, found, "a", P, (SRC, add)).allowed
    assert not _edit(worktree, found, "b", P, (SRC, add)).allowed


def test_a_commit_notifies_holds_whose_reads_drifted() -> None:
    worktree, found = billing_workspace.billing()
    assert _read(found, "b", MODULE, aspect=Aspect.BODY).ok
    billing_workspace.staged(worktree, BODY_EDIT)
    snapshots = CallLog()
    worktree.after_digests = partial(snapshots.add, "snapshot")
    assert found.gate(Named(name=AGENT_A), notify=Notification.SEND).allowed
    assert snapshots.calls == (call("snapshot"),)
    (notice,) = found.notices(AGENT_B)
    assert notice.message.startswith(
        f"a changed the body of {TOTAL}. Your hold "
    )
    assert not found.notices(AGENT_B)
    assert snapshots.calls == (call("snapshot"),)


def test_notice_checks_only_open_a_snapshot_for_local_holds_on_an_older_base() -> (
    None
):
    holds = FakeHolds()
    worktree, found = _lane(ROOT, holds=holds)
    _, other = _lane(Path("/lane"), holds=holds)
    snapshots = CallLog()
    worktree.after_digests = partial(snapshots.add, "snapshot")
    assert not found.notices(AGENT_A)
    assert _read(other, "b", TOTAL).ok
    worktree.commit()
    assert not found.notices(AGENT_B)
    assert not snapshots.calls
    assert _read(found, "a", MODULE).ok
    first = snapshots.calls
    assert not found.notices(AGENT_A)
    assert snapshots.calls == first
    worktree.commit()
    assert not found.notices(AGENT_B)
    assert snapshots.calls == first
    assert not found.notices(AGENT_A)
    assert not found.notices(AGENT_A)
    assert snapshots.calls == (*first, call("snapshot"))


def test_a_moving_head_keeps_the_prior_hold_base_for_a_stable_read() -> None:
    worktree, found = billing_workspace.billing()
    assert _read(found, "b", TOTAL).ok
    (prior,) = found.held(AGENT_B)
    billing_workspace.staged(worktree, SIG_EDIT)
    worktree.commit()
    worktree.after_digests = worktree.commit
    assert not found.notices(AGENT_B)
    assert found.held(AGENT_B) == (prior,)
    worktree.after_digests = None
    (notice,) = found.notices(AGENT_B)
    assert notice.message.startswith(
        f"HEAD moved to {worktree.head_commit()}. "
    )
    assert not found.notices(AGENT_B)


def test_head_moving_notifies_holds_whose_reads_drifted() -> None:
    worktree, found = billing_workspace.billing()
    assert program.claim(found, "b", Aspect.BODY, AMOUNT).ok
    assert not found.notices(AGENT_B)
    billing_workspace.staged(worktree, SIG_EDIT)
    worktree.commit()
    head = worktree.head_commit()
    (notice,) = found.notices(AGENT_B)
    assert notice.message.startswith(f"HEAD moved to {head}. Your hold ")
    assert not found.notices(AGENT_B)


def _notified_after(change: bytes, *, read: Aspect) -> bool:
    worktree, found = billing_workspace.billing()
    assert _read(found, "b", TOTAL, aspect=read).ok
    billing_workspace.staged(worktree, change)
    worktree.commit()
    return bool(found.notices(AGENT_B))


def test_a_signature_read_is_notified_by_a_signature_change_only() -> None:
    assert not _notified_after(BODY_EDIT, read=Aspect.SIGNATURE)
    assert _notified_after(SIG_EDIT, read=Aspect.SIGNATURE)


def test_a_body_read_is_notified_by_a_body_change() -> None:
    assert _notified_after(BODY_EDIT, read=Aspect.BODY)


def test_gate_cannot_publish_notices_for_a_moving_head() -> None:
    worktree, found = billing_workspace.billing()
    assert _read(found, "b", MODULE, aspect=Aspect.BODY).ok
    billing_workspace.staged(worktree, BODY_EDIT)
    worktree.after_digests = worktree.commit
    decision = found.gate(Named(name=AGENT_A), notify=Notification.SEND)
    assert not decision.allowed
    assert "HEAD moved" in decision.message
    assert not found.holds.notices(AGENT_B)


def test_gate_checks_staged_changes() -> None:
    worktree, found = billing_workspace.billing()
    billing_workspace.staged(worktree, SIG_EDIT)
    assert _read(found, "reader", TOTAL).ok
    decision = found.gate(Named(name=AGENT_A), notify=Notification.SEND)
    assert not decision.allowed
    assert "you change its signature, which reader reads" in decision.message


def test_gate_leaves_index_preparation_to_the_graph_reader() -> None:
    worktree = FakeWorktree(ROOT, FILES)
    holds = FakeHolds()
    reader = billing_workspace.librarian(worktree, holds=holds)
    assert _read(reader, "reader", TOTAL).ok
    index = FakeIndex(
        stored=billing_workspace.billing_contents(),
        presence=IndexPresence.MISSING,
    )
    found = billing_workspace.librarian(worktree, index, INDEX, holds=holds)
    author = Named(name=AGENT_A)
    billing_workspace.staged(worktree, SIG_EDIT)
    assert not found.gate(author, notify=Notification.SEND).allowed
    assert not index.log.calls
    billing_workspace.staged(worktree, BODY_EDIT)
    assert found.gate(author, notify=Notification.SEND).allowed
    assert not index.log.calls
    _ = found.impact(())
    assert index.log.calls == FrozenList((call("rebuild", ROOT),))


def test_a_passed_commit_leaves_no_hold_on_what_it_changed() -> None:
    worktree, found = billing_workspace.billing()
    billing_workspace.staged(worktree, BODY_EDIT)
    assert found.gate(Named(name=AGENT_B), notify=Notification.SEND).allowed
    assert not found.who_owns(TOTAL)
    assert _edit(worktree, found, "a", P, (SRC, BODY_EDIT)).allowed


def test_gate_admits_a_commit_over_the_hold_cap() -> None:
    worktree, found = billing_workspace.billing()
    functions = (f"def f{n}():\n    return {n}\n\n" for n in range(210))
    worktree.write("many.py", "".join(functions).encode())
    worktree.stage()
    assert found.gate(Named(name=AGENT_A), notify=Notification.SKIP).allowed


def test_renew_leaves_the_write_hooks_holds_to_expire() -> None:
    worktree, found = billing_workspace.billing()
    assert _edit(worktree, found, "a", P, (SRC, BODY_EDIT)).allowed
    assert program.claim(found, "a", Aspect.BODY, VAT).ok
    assert found.renew(AGENT_A) == 1


def test_gate_without_notify_posts_nothing() -> None:
    worktree, found = billing_workspace.billing()
    assert _read(found, "b", MODULE).ok
    billing_workspace.staged(worktree, SIG_EDIT)
    assert found.gate(Named(name=AGENT_A), notify=Notification.SKIP).allowed
    assert not found.notices(AGENT_B)


def test_bodies_of_a_caller_and_its_callee_do_not_conflict() -> None:
    _, found = billing_workspace.billing()
    assert program.claim(found, "a", Aspect.BODY, REPORT).ok
    assert program.claim(found, "b", Aspect.BODY, TOTAL).ok


def test_two_body_writes_conflict() -> None:
    _, found = billing_workspace.billing()
    assert program.claim(found, "a", Aspect.BODY, TOTAL).ok
    assert _conflicts(
        program.claim(found, "b", Aspect.BODY, TOTAL)
    ) == FrozenList((f"{TOTAL}: you write its body, a writes its body",))


def test_members_clash_with_a_signature_but_not_a_body() -> None:
    _, found = billing_workspace.billing()
    assert program.claim(found, "a", Aspect.BODY, INVOICE).ok
    assert program.claim(found, "b", Aspect.MEMBERS, INVOICE).ok
    assert _conflicts(program.claim(found, "c", Aspect.SIGNATURE, INVOICE)) == (
        FrozenList((
            f"{INVOICE}: you write its signature, a writes its body",
            f"{INVOICE}: you write its signature, b writes its members",
        ))
    )


def test_a_signature_change_conflicts_with_a_hold_that_uses_it() -> None:
    _, found = billing_workspace.billing()
    assert program.claim(found, "a", Aspect.BODY, REPORT).ok
    assert _conflicts(program.claim(found, "b", Aspect.SIGNATURE, TOTAL)) == (
        FrozenList((f"{TOTAL}: you change its signature, which a reads",))
    )
    assert program.claim(found, "c", Aspect.BODY, AMOUNT).ok
    assert _conflicts(
        program.claim(found, "d", Aspect.BODY, REPORT)
    ) == FrozenList((f"{REPORT}: you write its body, a writes its body",))


def test_widened_reads_conflict_with_signature_writes() -> None:
    _, found = billing_workspace.billing()
    assert _read(found, "a", VAT).ok
    assert _conflicts(program.claim(found, "b", Aspect.SIGNATURE, VAT)) == (
        FrozenList((f"{VAT}: you change its signature, which a reads",))
    )
    assert program.claim(found, "b", Aspect.SIGNATURE, TOTAL).ok
    assert _conflicts(program.claim(found, "a", Aspect.BODY, VAT, AMOUNT)) == (
        FrozenList((f"{TOTAL}: b changes its signature, which you read",))
    )


def test_an_aspect_the_kind_lacks_is_refused() -> None:
    _, found = billing_workspace.billing()
    assert program.claim(found, "a", Aspect.MEMBERS, TOTAL).error == (
        f"{TOTAL} is a function and has no members to write"
    )
    assert program.claim(found, "a", Aspect.SIGNATURE, TOPLEVEL).error == (
        f"{TOPLEVEL} is a toplevel and has no signature to write"
    )
    assert not found.held(AGENT_A)


def test_claim_resolves_reads_and_writes_in_the_grant_snapshot() -> None:
    _, found = billing_workspace.billing()
    graph, index = found.graph, found.index
    assert isinstance(graph, FakeGraph)
    assert isinstance(index, FakeIndex)
    result = program.claim(found, "a", Aspect.BODY, TOTAL, reads=(REPORT,))
    assert result.ok
    assert graph.views.calls == (call("pinned"),)
    assert index.views.calls == (call("view"),)
    (hold,) = result.granted
    assert hold.terms.size == 2
    conflict = program.claim(found, "b", Aspect.SIGNATURE, REPORT)
    assert conflict.conflicts
    assert graph.views.calls == (call("pinned"), call("pinned"))
    assert index.views.calls == (call("view"), call("view"))
    assert not found.held(AGENT_B)


def test_a_read_renamed_during_index_validation_refuses_the_entire_claim() -> (
    None
):
    worktree, found = billing_workspace.billing()
    worktree.after_digests = partial(
        worktree.write,
        "caller.py",
        CALLER.replace("def report(", "def renamed(").encode(),
    )
    refused = program.claim(found, "a", Aspect.BODY, TOTAL, reads=(REPORT,))
    assert refused.error == (
        f"{REPORT} is not a symbol; to add it, claim the members of its scope"
    )
    assert not refused.granted
    assert not found.held(AGENT_A)


def test_a_claim_on_a_module_reaches_its_tests_and_holds_its_definitions() -> (
    None
):
    _, found = billing_workspace.billing()
    result = program.claim(found, "a", Aspect.BODY, MODULE)
    assert result.ok
    assert result.tests == FrozenList((TEST_AMOUNT.path,))
    assert program.claim(found, "b", Aspect.BODY, AMOUNT).conflicts


def test_a_member_read_fingerprints_members_outside_the_direct_calls() -> None:
    worktree, found = billing_workspace.billing()
    before = program.claim(
        found,
        "a",
        Aspect.BODY,
        REPORT,
        reads=(INVOICE,),
        read_as=Aspect.MEMBERS,
    )
    (original,) = before.granted
    assert found.release(AGENT_A) == 1
    worktree.write(P, SRC.replace(b"def vat(", b"def tax("))
    after = program.claim(
        found,
        "a",
        Aspect.BODY,
        REPORT,
        reads=(INVOICE,),
        read_as=Aspect.MEMBERS,
    )
    (changed,) = after.granted
    assert changed.fingerprint != original.fingerprint


def test_unknown_symbols_are_refused_before_granting_any_writes() -> None:
    missing = symbol("billing.py::missing")
    _, found = billing_workspace.billing()
    refused = program.claim(found, "a", Aspect.BODY, TOTAL, reads=(missing,))
    assert refused.error == (
        f"{missing} is not a symbol; to add it, claim the members of its scope"
    )
    assert not found.held(AGENT_A)


def test_edge_kinds_filter_the_graph() -> None:
    _, found = billing_workspace.billing()
    assert [
        (edge.src, edge.dst, edge.kind)
        for edge in found.dependencies(REPORT, kinds=[EdgeKind.CALL])
    ] == [(REPORT, TOTAL, EdgeKind.CALL)]
    assert found.dependents(TOTAL)
    assert not found.dependents(TOTAL, kinds=FrozenList((EdgeKind.TYPE,)))


def test_impact_honours_depth() -> None:
    _, found = billing_workspace.billing()
    impact = found.impact(FrozenList((TOTAL,)), depth=1)
    assert impact.reach == FrozenOrderedDict(((AMOUNT, 1), (REPORT, 1)))
    assert not impact.tests


def test_a_diff_lists_the_changed_symbols() -> None:
    worktree, found = billing_workspace.billing()
    worktree.write(P, BODY_EDIT)
    assert [change_line(change) for change in found.diff(P)] == [
        f"body      {TOTAL}"
    ]


def test_the_map_marks_committed_changes_and_their_tests() -> None:
    worktree, found = billing_workspace.billing()
    base = worktree.head_commit()
    assert base is not None
    billing_workspace.staged(worktree, SIG_EDIT)
    worktree.commit()
    codemap = found.codemap(base)
    assert isinstance(codemap, CodeMap)
    assert not codemap.unmapped
    assert (
        FrozenList(
            (change.symbol_id, type(change)) for change in codemap.changes
        ),
        codemap.impact.candidates,
        AMOUNT in codemap.impact.reach,
        FrozenOrderedSet(target.id for target in codemap.symbols)
        >= FrozenOrderedSet((TOTAL, REPORT)),
    ) == (
        FrozenList(((TOTAL, SignatureChanged),)),
        FrozenList((TEST_AMOUNT,)),
        True,
        True,
    )


def test_the_map_reports_a_data_change_even_when_no_symbol_changed() -> None:
    worktree, found = billing_workspace.billing()
    base = worktree.head_commit()
    assert base is not None
    worktree.write("rates.json", b'{"vat": 1.5}')
    worktree.stage()
    worktree.commit()
    worktree.write("uncommitted.toml", b"")
    codemap = found.codemap(base)
    assert isinstance(codemap, CodeMap)
    assert codemap.unmapped == ("rates.json",)
    assert not codemap.changes
    assert not codemap.impact.tests


def test_the_map_without_a_base_has_no_changes() -> None:
    _, found = billing_workspace.billing()
    codemap = found.codemap()
    assert isinstance(codemap, CodeMap)
    assert (codemap.base, codemap.changes, codemap.impact.reach) == (
        None,
        FrozenList(),
        FrozenOrderedDict(),
    )


def test_the_map_counts_sources_only_for_the_measures_it_is_given() -> None:
    _, found = billing_workspace.billing()
    plain, measured = found.codemap(), found.codemap(measures=BUILT_IN)
    assert isinstance(plain, CodeMap)
    assert isinstance(measured, CodeMap)
    assert not plain.counts
    names = FrozenOrderedSet(str(symbol.id) for symbol in measured.symbols)
    assert str(TOTAL) in measured.counts
    assert all(name in names for name in measured.counts)
    assert replace(measured, counts=plain.counts) == plain


def test_opening_a_map_with_no_index_keeps_the_symbols_without_running_a_build() -> (
    None
):
    index = FakeIndex(stored=NO_CONTENTS, presence=IndexPresence.MISSING)
    found = billing_workspace.librarian(FakeWorktree(ROOT, FILES), index, INDEX)
    codemap = found.codemap()
    assert isinstance(codemap, CodeMap)
    assert TOTAL in FrozenOrderedSet(symbol.id for symbol in codemap.symbols)
    assert not index.log.calls


def test_reading_a_stale_graph_rebuilds_the_index_in_the_background() -> None:
    index = FakeIndex(
        stored=billing_workspace.billing_contents(),
        presence=IndexPresence.MISSING,
    )
    found = billing_workspace.librarian(FakeWorktree(ROOT, FILES), index, INDEX)
    _ = found.impact(())
    assert index.log.calls == FrozenList((call("rebuild", ROOT),))


def test_reading_the_graph_waits_on_a_failed_build_until_its_sources_change() -> (
    None
):
    failed = FailedBuild(commit="0", commands=FrozenList(("index",)))
    index = FakeIndex(
        stored=billing_workspace.billing_contents(),
        presence=IndexPresence.MISSING,
        failed=failed,
    )
    worktree = FakeWorktree(ROOT, FILES)
    found = billing_workspace.librarian(worktree, index, INDEX)
    _ = found.impact(())
    assert index.log.calls == FrozenList()
    worktree.write(P, f"{BILLING}\nLATE = 1\n".encode())
    worktree.stage()
    worktree.commit()
    _ = found.impact(())
    assert index.log.calls == FrozenList((call("rebuild", ROOT),))


def test_an_index_build_runs_in_the_tracked_tree_on_the_sources_at_head() -> (
    None
):
    index = FakeIndex(stored=NO_CONTENTS, presence=IndexPresence.MISSING)
    worktree = FakeWorktree(
        ROOT, FrozenOrderedDict((*FILES.items(), ("README.md", "# billing\n")))
    )
    _ = billing_workspace.librarian(worktree, index, INDEX).build_index()
    sources = BuildSources(
        commit="0",
        tracked=FrozenOrderedSet((*FILES, "README.md")),
        sources=FrozenOrderedDict(
            (path, text.encode()) for path, text in FILES.items()
        ),
    )
    assert index.log.calls == FrozenList((
        call("build", Path(TREE_ROOT), sources),
    ))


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
    found = replace(opened, tree=tree)
    prepared = found.build_index(policy=IndexPolicy.CLAIM)
    assert isinstance(prepared, IndexPlan)
    assert not found.held(AGENT_A)
    assert program.claim(found, "a", Aspect.BODY, TOTAL).ok
    assert tree.preparations.calls == (call("prepare", IndexPolicy.CLAIM),)


@pytest.mark.parametrize("edit", FrozenList((None, BODY_EDIT)))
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
    waiting = replace(queued, tree=tree)
    assert _planned(waiting).commands == INDEX
    assert tree.preparations.calls == (
        (call("prepare", IndexPolicy.BUILD_IF_NEEDED),)
        if edit is not None
        else ()
    )
    assert _planned(queued).commands == INDEX


def test_an_untracked_manifest_or_lock_cannot_switch_the_index_plan() -> None:
    worktree = FakeWorktree(ROOT, FILES)
    detected = replace(billing_workspace.librarian(worktree), indexers=Detect())
    before = _planned(detected)
    worktree.write(PYPROJECT, b'[project]\nname = "ignored"\n')
    worktree.write("uv.lock", b"version = 1\n")
    assert _planned(detected) == before
    worktree.stage()
    staged = _planned(detected)
    assert staged.project == "ignored"
    assert staged.commands != before.commands


def test_the_index_uses_the_active_pytest_paths_in_declaration_order() -> None:
    worktree = FakeWorktree(
        ROOT,
        FrozenOrderedDict((
            *FILES.items(),
            ("lib one/app.py", ""),
            ("lib2/other.py", ""),
            (PYPROJECT, '[tool.pytest]\npythonpath = ["lib2", "lib one"]\n'),
        )),
    )
    librarian = replace(
        billing_workspace.librarian(worktree), indexers=Detect()
    )
    declared = FrozenList((repo_path("lib2"), repo_path("lib one")))
    assert _planned(librarian).python_roots == declared
    worktree.write("pytest.ini", b'[pytest]\npythonpath = "lib one" ./lib2/\n')
    assert _planned(librarian).python_roots == declared
    worktree.stage()
    assert _planned(librarian).python_roots == FrozenList(reversed(declared))


def test_the_index_names_the_project_from_its_pyproject() -> None:
    named = FakeWorktree(
        ROOT,
        FrozenOrderedDict((
            *FILES.items(),
            ("pyproject.toml", '[project]\nname = "billing"\n'),
        )),
    )
    project = billing_workspace.librarian(named, commands=INDEX)
    assert _planned(project).project == "billing"
    unnamed = FakeWorktree(ROOT, FILES)
    default = billing_workspace.librarian(unnamed, commands=INDEX)
    assert _planned(default).project == "project"


def test_an_index_build_leaves_a_current_index_alone() -> None:
    current = index_meta(
        "0",
        commands=FrozenList(("index",)),
        sources=FrozenOrderedDict(
            (path, text.encode()) for path, text in FILES.items()
        ),
    )
    index = FakeIndex(stored=IndexContents(edges=FrozenList(), meta=current))
    _ = billing_workspace.librarian(
        FakeWorktree(ROOT, FILES), index, INDEX
    ).build_index()
    assert index.log.calls == FrozenList()


def test_an_index_build_rebuilds_an_index_behind_an_uncommitted_edit() -> None:
    current = index_meta(
        "0",
        commands=FrozenList(("index",)),
        sources=FrozenOrderedDict(
            (path, text.encode()) for path, text in FILES.items()
        ),
    )
    index = FakeIndex(stored=IndexContents(edges=FrozenList(), meta=current))
    worktree = FakeWorktree(ROOT, FILES)
    worktree.write(P, b"RATE = 2\n")
    _ = billing_workspace.librarian(worktree, index, INDEX).build_index()
    assert FrozenList(call.method for call in index.log.calls) == ("build",)


def test_keying_refuses_a_rust_index_built_with_another_analyzer() -> None:
    commands = FrozenList((RUST_SCIP,))
    built: IndexMeta = IndexMeta(
        commit="0",
        files=FrozenList(),
        commands=commands,
        indexers=FrozenList((replace(RUST_ANALYZER, version="other"),)),
    )
    index = FakeIndex(
        stored=replace(NO_CONTENTS, meta=built),
        failed=FailedBuild(commit="0", commands=commands),
    )
    fake_worktree = FakeWorktree(ROOT, FrozenOrderedDict())
    found = billing_workspace.librarian(fake_worktree, index, commands)
    assert found.keys() == IndexerMissing(commands=commands)


def test_reading_the_graph_rebuilds_an_index_built_by_other_indexers() -> None:
    built: IndexMeta = IndexMeta(
        commit=None, files=FrozenList(), commands=FrozenList(("other",))
    )
    index = FakeIndex(stored=IndexContents(edges=FrozenList(), meta=built))
    found = billing_workspace.librarian(
        FakeWorktree(ROOT, FILES), index, ("mine",)
    )
    _ = found.impact(())
    assert index.log.calls == FrozenList((call("rebuild", ROOT),))


def test_rust_holds_across_agents() -> None:
    worktree = FakeWorktree(ROOT, FrozenOrderedDict((("lib.rs", RS),)))
    found = billing_workspace.librarian(worktree, FakeIndex(stored=NO_CONTENTS))
    body = RS.replace("total(&self.items)", "total(&self.items) * 1.0").encode()
    field = RS.replace(
        "    items: Vec<Item>,\n", "    items: Vec<Item>,\n    paid: bool,\n"
    ).encode()
    assert _edit(worktree, found, "a", "lib.rs", (RS.encode(), body)).allowed
    assert _edit(worktree, found, "b", "lib.rs", (RS.encode(), field)).allowed
    assert not _edit(
        worktree, found, "b", "lib.rs", (RS.encode(), body)
    ).allowed


def _codes(
    path_text: str,
    *codes: tuple[str, int],
) -> OrderedSequence[Code]:
    return FrozenList(
        Code(
            co_filename=str(ROOT / path_text), co_name=name, co_firstlineno=line
        )
        for name, line in codes
    )


def _calc() -> tuple[FakeWorktree, Librarian]:
    worktree = FakeWorktree(
        ROOT,
        FrozenOrderedDict((
            ("calc.py", CALC),
            ("test_calc.py", TEST_CALC),
            ("data.json", "{}"),
            ("__pycache__/calc.cpython-315.pyc", ""),
        )),
    )
    return worktree, billing_workspace.librarian(
        worktree, FakeIndex(stored=NO_CONTENTS)
    )


class ModuleRunState(Enum):
    INCLUDED = "included"
    OMITTED = "omitted"


def _runs(
    codes: Iterable[Code],
    *,
    test: str,
    opened: Iterable[Path] = (),
    module: ModuleRunState = ModuleRunState.INCLUDED,
) -> SessionRuns:
    path = ROOT / "test_calc.py"
    imported = _codes("test_calc.py", (MODULE_CODE, 1))
    return SessionRuns(
        modules=FrozenList(
            (
                ModuleRun(
                    path=path,
                    codes=FrozenList(imported),
                    opened=FrozenOrderedSet(),
                ),
            )
            if module is ModuleRunState.INCLUDED
            else ()
        ),
        cases=FrozenList((
            CaseRun(
                path=path,
                test=test,
                case=None,
                codes=FrozenList(codes),
                opened=FrozenOrderedSet(opened),
            ),
        )),
    )


def _recorded(
    found: Librarian,
    codes: Iterable[Code],
    *,
    test: str,
    opened: Iterable[Path] = (),
) -> CaseRecording:
    ran = recorded(found, runs=_runs(codes, test=test, opened=opened))
    assert ran.unrecorded == FrozenList()
    found.graph.record("run", recordings=ran.recordings)
    (recording,) = found.graph.shared_of("run")
    assert recording.module.symbols == FrozenOrderedSet(
        symbols("test_calc.py::<toplevel>")
    )
    (case,) = (
        each
        for each in recording.cases
        if each.test == symbol(f"{TEST_FILE}::{test}")
    )
    return case


def test_a_run_reports_each_test_it_could_not_record() -> None:
    _, found = _calc()
    ran = _codes("test_calc.py", ("test_double", 4))
    missing = recorded(found, runs=_runs(ran, test="test_missing"))
    unparsable = recorded(found, runs=_runs(ran, test="a..b"))
    unimported = recorded(
        found,
        runs=_runs(ran, test="test_double", module=ModuleRunState.OMITTED),
    )
    assert missing.unrecorded == FrozenList((
        UnknownTest(test=symbol(f"{TEST_FILE}::test_missing")),
    ))
    assert unparsable.unrecorded == FrozenList((
        UnparsableTest(path=TEST_FILE, test="a..b"),
    ))
    assert unimported == RunRecordings(
        recordings=FrozenList(),
        unrecorded=FrozenList((UnknownModule(path=TEST_FILE),)),
    )


def _body(source: str, test: str) -> Digest:
    found = extract(TEST_FILE, source=source.encode())
    item_found = entry(found, symbol(f"{TEST_FILE}::{test}"))
    return body_of(item_found)


def test_a_run_records_what_each_test_function_ran_and_opened() -> None:
    worktree, found = _calc()
    ran = (
        *_codes("calc.py", (MODULE_CODE, 1), ("double", 4)),
        *_codes("test_calc.py", (MODULE_CODE, 1), ("test_double", 4)),
        Code(co_filename="/elsewhere.py", co_name="outside", co_firstlineno=1),
    )
    opened = (
        ROOT / "data.json",
        ROOT / "calc.py",
        ROOT / "__pycache__" / "calc.cpython-315.pyc",
        ROOT / "x",
    )
    first = _recorded(found, ran, test="test_double", opened=opened)
    assert first.symbols == FrozenOrderedSet(
        symbols(
            "calc.py::<toplevel>",
            "calc.py::RATE",
            "calc.py::double",
            "test_calc.py::<toplevel>",
            "test_calc.py::test_double",
        )
    )
    assert first.opened == FrozenOrderedSet((repo_path("data.json"),))
    assert first.body == _body(TEST_CALC, "test_double")
    worktree.write("test_calc.py", UNCALLED.encode())
    worktree.stage()
    worktree.commit()
    rerun = _codes("test_calc.py", (MODULE_CODE, 1), ("test_nothing", 1))
    second = _recorded(found, rerun, test="test_nothing")
    assert second.symbols == FrozenOrderedSet(
        symbols("test_calc.py::<toplevel>", "test_calc.py::test_nothing")
    )
    assert second.body == _body(UNCALLED, "test_nothing")


def test_a_config_edit_claims_only_the_settings_it_changes() -> None:
    worktree, found = billing_workspace.billing()
    config = b'[tool.ruff]\nline-length = 80\n\n[tool.importlinter]\nroot_package = "billing"\n'
    worktree.write(PYPROJECT, config)
    assert program.claim(
        found, "a", Aspect.BODY, symbol("pyproject.toml::tool.ruff")
    ).ok
    ruff = config.replace(b"80", b"90")
    linter = config.replace(b'"billing"', b'"other"')
    assert not _edit(worktree, found, "b", PYPROJECT, (config, ruff)).allowed
    assert _edit(worktree, found, "b", PYPROJECT, (config, linter)).allowed


def test_a_duplicate_package_name_still_grants_claims_and_says_so() -> None:
    manifest = '{"name": "@fixture/core"}'
    worktree = FakeWorktree(
        ROOT,
        FrozenOrderedDict((
            ("package.json", '{"workspaces": ["packages/*"]}'),
            ("packages/core/package.json", manifest),
            ("packages/copy/package.json", manifest),
            (P, BILLING),
        )),
    )
    result = program.claim(
        billing_workspace.librarian(worktree), "a", Aspect.BODY, TOTAL
    )
    assert result.ok
    assert str(result.unlinked) == (
        "package @fixture/core is declared by packages/copy/package.json,"
        " packages/core/package.json"
    )


SESSION_S: Final = SessionId("s")


LANE_X: Final = Subagent(session=SESSION_S, agent="x")


LANE_Y: Final = Subagent(session=SESSION_S, agent="y")


def _lane(root: Path, *, holds: FakeHolds) -> tuple[FakeWorktree, Librarian]:
    worktree = FakeWorktree(root, FILES)
    return worktree, billing_workspace.librarian(worktree, holds=holds)


def test_two_subagents_of_one_session_conflict_across_worktrees() -> None:
    holds = FakeHolds()
    first, x = _lane(ROOT, holds=holds)
    second, y = _lane(Path("/lane"), holds=holds)
    assert _edit(first, x, LANE_X, P, (SRC, BODY_EDIT)).allowed
    decision = _edit(second, y, LANE_Y, P, (SRC, BODY_EDIT))
    assert not decision.allowed
    assert "s/x writes its body" in decision.message


def test_a_subagents_claim_is_its_own_and_its_edits_pass() -> None:
    worktree, found = billing_workspace.billing()
    assert program.claim(found, LANE_X, Aspect.BODY, TOTAL).ok
    owners = found.who_owns(TOTAL)
    assert isinstance(owners, FrozenList)
    assert [(held.agent, held.holder) for held in owners] == [("s/x", LANE_X)]
    assert _edit(worktree, found, LANE_X, P, (SRC, BODY_EDIT)).allowed
    assert not _edit(worktree, found, LANE_Y, P, (SRC, BODY_EDIT)).allowed


def test_a_claim_named_by_the_committing_session_admits_its_commit() -> None:
    worktree, found = billing_workspace.billing()
    named = Named(name=AgentName("issue-263"), session=SESSION_S)
    assert program.claim(found, named, Aspect.BODY, TOTAL).ok
    billing_workspace.staged(worktree, BODY_EDIT)
    assert found.gate(Session(id=SESSION_S), notify=Notification.SKIP).allowed
    assert not found.gate(
        Session(id=SessionId("t")), notify=Notification.SKIP
    ).allowed


def test_a_sessions_commit_is_blocked_only_by_holds_outside_its_worktree() -> (
    None
):
    holds = FakeHolds()
    first, x = _lane(ROOT, holds=holds)
    _, y = _lane(Path("/lane"), holds=holds)
    assert _read(x, LANE_X, TOTAL).ok
    assert _read(y, LANE_Y, TOTAL).ok
    billing_workspace.staged(first, SIG_EDIT)
    decision = x.gate(Session(id=SESSION_S), notify=Notification.SEND)
    assert not decision.allowed
    assert "which s/y reads" in decision.message
    assert "s/x" not in decision.message

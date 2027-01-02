from functools import partial
from os import utime
from pathlib import Path
from typing import Final

import pytest
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import amend, to

from librarian.core import units, verification
from librarian.core.declarations import AlwaysRuns
from librarian.core.digests import blob_id, chunks_digest
from librarian.core.edges import Edge
from librarian.core.keys import AnalysisScope, GraphChanged, Key, Snapshot
from librarian.core.resync import IndexPolicy, Since, resync_paths
from librarian.core.scip import IndexContents
from librarian.core.selection import tree_files
from librarian.core.units import Check, Unit
from librarian.shell.application import Librarian, affected
from librarian.shell.history import Advance, History, RevisionInfo
from librarian.shell.infrastructure.graph import GraphStore
from librarian.shell.interfaces.library import CommandGraph, Keys
from librarian.shell.interfaces.verification import ParserEnvironment
from tests import billing_workspace, index_builds, unit_plans
from tests.billing_workspace import (
    AMOUNT,
    BODY_EDIT,
    FILES,
    PYPROJECT,
    REPORT,
    ROOT,
    TEST_AMOUNT,
    TOTAL,
)
from tests.examples import billing_files
from tests.fakes import FakeOutcomes
from tests.recorded import recorded_repo
from tests.scip_fixtures import billing_index
from tests.stores import FakeIndex, FakeWorktree
from tests.support import (
    PYTEST,
    entry,
    repo_path,
    symbol,
    unit_keys,
    write_file,
)

MANDATORY: Final = f'[tool.librarian]\nalways = ["{TEST_AMOUNT}"]\n'


OPTIONAL: Final = "[tool.librarian]\nalways = []\n"


def test_only_a_local_command_can_share_directory_observations(
    tmp_path: Path,
) -> None:
    assert CommandGraph(marker=tmp_path).directories is None
    assert CommandGraph(policy=IndexPolicy.LOCAL).directories is None
    first = CommandGraph(policy=IndexPolicy.LOCAL, marker=tmp_path)
    second = CommandGraph(policy=IndexPolicy.LOCAL, marker=tmp_path)
    assert first.directories is not None
    assert first.directories is not second.directories


def test_parser_inputs_require_the_same_files_within_a_command(
    tmp_path: Path,
) -> None:
    binary = tmp_path / "interpreter"
    _ = binary.write_bytes(b"first")
    version = binary.stat()
    marker = tmp_path / "command"
    marker.mkdir()
    shared = CommandGraph(policy=IndexPolicy.LOCAL, marker=marker).directories
    assert shared is not None
    parser = ParserEnvironment(
        settings="strict", files=FrozenOrderedSet((binary,))
    )
    original = chunks_digest(parser.chunks(reads=shared))
    assert original == chunks_digest(parser.chunks(reads=None))
    _ = binary.write_bytes(b"other")
    utime(binary, ns=(version.st_atime_ns, version.st_mtime_ns))
    edited = chunks_digest(parser.chunks(reads=shared))
    assert edited != original
    assert edited == chunks_digest(parser.chunks(reads=None))
    replacement = tmp_path / "replacement"
    _ = replacement.write_bytes(b"third")
    _ = replacement.replace(binary)
    assert chunks_digest(parser.chunks(reads=shared)) != edited


def _workspace_plan(keys: Keys, *, check: units.Check) -> verification.Plan:
    target = verification.Target(
        unit=Unit(subject=units.Whole(), check=check),
        scope=verification.ScopeName("."),
    )
    requests = FrozenOrderedDict[str, verification.Request]((
        ("scan", FrozenList((target,))),
    ))
    return keys.plan(requests, part=unit_plans.CHECK_PART)


def _configured() -> FakeWorktree:
    return FakeWorktree(
        ROOT,
        FILES
        | FrozenOrderedDict.of({PYPROJECT: "[tool.ruff]\nline-length = 80\n"}),
    )


def _scan(projected: Keys) -> units.Check:
    return unit_plans.check(
        projected,
        units.RuleTool(id=units.RuleId("scan")),
        reach=units.Local(inputs=units.Projection(digest=Key("source"))),
    )


def test_a_projected_check_has_the_same_plan_and_no_reusable_key() -> None:
    worktree = _configured()
    repo = billing_workspace.librarian(worktree)
    command = CommandGraph(policy=IndexPolicy.LOCAL)
    projected = Keys.opened(repo, command=command, view=AnalysisScope.PROJECTED)
    assert isinstance(projected, Keys)
    assert projected.session.scope is AnalysisScope.PROJECTED
    assert not projected.session.graph.symbols
    assert projected.index_plan is None
    check = _scan(projected)
    plan = _workspace_plan(projected, check=check)
    assert not plan.refusals
    assert not FrozenList(plan.keys())
    expected = FrozenList(plan.expected())
    assert len(expected) == 1
    complete = Keys.opened(repo, command=command)
    assert isinstance(complete, Keys)
    assert complete.session.graph.symbols
    assert plan == _workspace_plan(complete, check=check)


def test_projected_snapshots_recheck_tracked_contents() -> None:
    worktree = _configured()
    repo = billing_workspace.librarian(worktree)
    command = CommandGraph(policy=IndexPolicy.LOCAL)
    projected = Keys.opened(repo, command=command, view=AnalysisScope.PROJECTED)
    assert isinstance(projected, Keys)
    check = _scan(projected)
    plan = _workspace_plan(projected, check=check)
    current = projected.refreshed()
    assert isinstance(current, Keys)
    assert _workspace_plan(current, check=check) == plan
    billing_workspace.staged(worktree, BODY_EDIT)
    assert projected.refreshed() == GraphChanged()


def test_projected_snapshots_refuse_semantic_and_reusable_units() -> None:
    worktree = _configured()
    repo = billing_workspace.librarian(worktree)
    command = CommandGraph(policy=IndexPolicy.LOCAL)
    projected = Keys.opened(repo, command=command, view=AnalysisScope.PROJECTED)
    assert isinstance(projected, Keys)
    check = _scan(projected)
    plan = _workspace_plan(projected, check=check)
    profile = unit_plans.runner_profile()
    assert _workspace_plan(
        projected, check=amend(check, to(Check, reach=units.Interface()))
    ).refusals
    assert _workspace_plan(
        projected, check=amend(check, to(Check, execution=profile))
    ).refusals
    assert _workspace_plan(
        projected, check=amend(check, to(Check, reach=units.Local()))
    ).refusals
    assert (
        _workspace_plan(
            projected,
            check=amend(
                check,
                to(
                    Check,
                    reach=units.Local(
                        inputs=units.Projection(digest=Key("other"))
                    ),
                ),
            ),
        )
        != plan
    )


def test_mandatory_checks_and_nonlocal_runs_require_symbols() -> None:
    _, repo = billing_workspace.billing()
    actual = Keys.opened(
        repo, view=AnalysisScope.PROJECTED, command=CommandGraph()
    )
    assert isinstance(actual, Keys)
    assert actual.session.scope is AnalysisScope.SEMANTIC
    worktree = FakeWorktree(
        ROOT, FILES | FrozenOrderedDict.of({PYPROJECT: MANDATORY})
    )
    declared = Keys.opened(
        billing_workspace.librarian(worktree),
        command=CommandGraph(policy=IndexPolicy.LOCAL),
        view=AnalysisScope.PROJECTED,
    )
    assert isinstance(declared, Keys)
    assert declared.session.scope is AnalysisScope.SEMANTIC
    assert declared.session.declarations.always


def test_a_command_shares_the_graph_but_rechecks_inputs_and_rebinds_outcomes(
    tmp_path: Path,
) -> None:
    worktree, application = billing_workspace.billing()
    path = tmp_path / "graph.db"
    first = amend(application, to(Librarian, graph=GraphStore.open(path)))
    command = CommandGraph()
    before = Keys.opened(first, command=command)
    assert isinstance(before, Keys)
    second = amend(
        first,
        to(Librarian, graph=GraphStore.open(path), outcomes=FakeOutcomes()),
    )
    repeated = Keys.opened(second, command=command)
    assert isinstance(repeated, Keys)
    assert repeated.session.graph is before.session.graph
    assert repeated.application.outcomes is second.outcomes
    assert repeated.keying is not before.keying
    billing_workspace.staged(worktree, BODY_EDIT)
    edited = Keys.opened(second, command=command)
    fresh = Keys.opened(second)
    assert isinstance(edited, Keys)
    assert isinstance(fresh, Keys)
    assert edited.session == fresh.session
    assert edited.session.files != before.session.files
    assert edited.session.graph is not before.session.graph


def _indexed_workspace(tmp_path: Path) -> Librarian:
    _, application = billing_workspace.billing()
    files = index_builds.files(tmp_path)
    first = index_builds.publication(files, billing_index())
    files.store.select(first.entry, commit="0")
    return amend(
        application,
        to(
            Librarian,
            index=files,
            graph=GraphStore.open(tmp_path / "graph.db"),
        ),
    )


def test_local_stages_share_only_the_same_indexes_and_bind_the_latest_outcomes(
    tmp_path: Path,
) -> None:
    first = _indexed_workspace(tmp_path)
    command = CommandGraph(policy=IndexPolicy.LOCAL)
    before = Keys.opened(first, command=command)
    assert isinstance(before, Keys)
    other = amend(
        first,
        to(
            Librarian,
            index=index_builds.files(tmp_path),
            outcomes=FakeOutcomes(),
        ),
    )
    repeated = Keys.opened(other, command=command)
    assert isinstance(repeated, Keys)
    assert isinstance(repeated.application, Librarian)
    assert repeated.application.index is first.index
    assert repeated.application.outcomes is other.outcomes
    assert repeated.session == before.session
    assert CommandGraph(policy=IndexPolicy.LOCAL).reopened(other) is other
    another = amend(
        other, to(Librarian, checkout=FakeWorktree(tmp_path, FILES))
    )
    assert command.reopened(another) is another
    separate = amend(
        other, to(Librarian, graph=GraphStore.open(tmp_path / "second.db"))
    )
    assert command.reopened(separate) is separate
    different = amend(
        other, to(Librarian, index=index_builds.files(tmp_path / "out"))
    )
    assert command.reopened(different) is different


def test_a_command_does_not_share_graphs_between_roots_or_stores(
    tmp_path: Path,
) -> None:
    _, application = billing_workspace.billing()
    first = amend(
        application, to(Librarian, graph=GraphStore.open(tmp_path / "first.db"))
    )
    command = CommandGraph()
    before = Keys.opened(first, command=command)
    assert isinstance(before, Keys)
    other = amend(first, to(Librarian, checkout=FakeWorktree(tmp_path, FILES)))
    opened = Keys.opened(other, command=command)
    assert isinstance(opened, Keys)
    assert opened.session.graph is not before.session.graph
    separate = amend(
        other, to(Librarian, graph=GraphStore.open(tmp_path / "second.db"))
    )
    after = Keys.opened(separate, command=command)
    assert isinstance(after, Keys)
    assert after.session.graph is not opened.session.graph


def test_full_and_incremental_keys_read_the_same_root_across_a_revert(
    tmp_path: Path,
) -> None:
    _, application = billing_workspace.billing()
    original = amend(
        application, to(Librarian, graph=GraphStore.open(tmp_path / "graph.db"))
    )
    before = Keys.opened(original)
    assert isinstance(before, Keys)
    contents = billing_workspace.billing_contents()
    redirected = amend(
        contents,
        to(
            IndexContents,
            edges=FrozenList(
                amend(edge, to(Edge, dst=AMOUNT))
                if edge.src == REPORT and edge.dst == TOTAL
                else edge
                for edge in contents.edges
            ),
        ),
    )
    edited = amend(
        original,
        to(Librarian, index=FakeIndex(stored=redirected, stamped="edited")),
    )
    with edited.verification() as current:
        changed = resync_paths(before.synced, after=current.synced)
        assert changed == FrozenOrderedSet((REPORT.path,))
        assert isinstance(changed, FrozenOrderedSet)
        _ = original.refresh()
        assert original.graph.synced() == before.synced
        full = current.snapshot(None)
        incremental = current.snapshot(
            Since(session=before.session, changed=changed)
        )
    assert isinstance(full, Snapshot)
    assert full == incremental
    assert full.graph.uses.get(REPORT) != before.session.graph.uses.get(REPORT)
    assert original.keys() == before.session
    assert edited.keys() == GraphChanged()


def test_an_edit_between_graph_refresh_and_keying_cannot_mix_file_versions(
    tmp_path: Path,
) -> None:
    worktree, application = billing_workspace.billing()
    found = amend(
        application, to(Librarian, graph=GraphStore.open(tmp_path / "graph.db"))
    )
    with found.verification() as current:
        billing_workspace.staged(worktree, BODY_EDIT)
        assert current.snapshot(None) == GraphChanged()
    refreshed = Keys.opened(found)
    assert isinstance(refreshed, Keys)
    assert refreshed.synced == found.graph.synced()


def _project_keys(text: str) -> Keys:
    fake_worktree = FakeWorktree(
        ROOT, FrozenOrderedDict((*FILES.items(), (PYPROJECT, text)))
    )
    librarian = billing_workspace.librarian(fake_worktree)
    clean = Keys.opened(librarian)
    assert isinstance(clean, Keys)
    return clean


@pytest.mark.parametrize(
    ("before", "after"),
    FrozenList(((MANDATORY, OPTIONAL), (OPTIONAL, MANDATORY))),
)
def test_verification_keeps_the_declared_reuse_of_the_digested_project(
    before: str,
    after: str,
) -> None:
    worktree = FakeWorktree(
        ROOT, FrozenOrderedDict((*FILES.items(), (PYPROJECT, before)))
    )
    found = billing_workspace.librarian(worktree)
    baseline = Keys.opened(found)
    assert isinstance(baseline, Keys)
    worktree.after_digests = partial(worktree.write, PYPROJECT, after.encode())
    with found.verification() as current:
        snapshot = current.snapshot(None)
    assert isinstance(snapshot, Snapshot)
    assert snapshot.content(repo_path(PYPROJECT)) == blob_id(before.encode())
    unit = Unit(
        check=PYTEST,
        subject=units.TestCase(
            test=entry(snapshot.graph.by_id, TEST_AMOUNT), case=None
        ),
    )
    item_unit_keys = entry(unit_keys((unit,), snapshot=snapshot), unit)
    assert isinstance(item_unit_keys, AlwaysRuns) == (before == MANDATORY)
    held = amend(baseline, to(Keys, session=snapshot))
    assert held.analysis.explain((unit,)) == baseline.analysis.explain((unit,))
    clean = _project_keys(after)
    worktree.after_digests = None
    refreshed = baseline.refreshed()
    assert isinstance(refreshed, Keys)
    assert refreshed.session == clean.session


def test_refresh_drops_the_settings_and_manifest_of_a_missing_project() -> None:
    worktree = FakeWorktree(
        ROOT,
        FrozenOrderedDict((
            *FILES.items(),
            (PYPROJECT, '[project]\nname = "billing"\n'),
        )),
    )
    baseline = Keys.opened(billing_workspace.librarian(worktree))
    assert isinstance(baseline, Keys)
    worktree.write(PYPROJECT, None)
    refreshed = baseline.refreshed()
    clean_tree = FakeWorktree(
        ROOT, FrozenOrderedDict((*FILES.items(), (PYPROJECT, MANDATORY)))
    )
    clean_tree.write(PYPROJECT, None)
    clean = Keys.opened(billing_workspace.librarian(clean_tree))
    assert isinstance(refreshed, Keys)
    assert isinstance(clean, Keys)
    assert refreshed.session == clean.session


def test_an_untracked_pytest_config_cannot_change_verification_discovery() -> (
    None
):
    worktree, found = billing_workspace.billing()
    clean = Keys.opened(found)
    assert isinstance(clean, Keys)
    worktree.write("pytest.ini", b"[pytest]\npython_files = different_*.py\n")
    refreshed = clean.refreshed()
    assert isinstance(refreshed, Keys)
    assert refreshed.session == clean.session


def test_verification_uses_the_pytest_settings_of_the_digested_config() -> None:
    config = "pytest.ini"
    before = "[pytest]\npython_files = other_*.py\n"
    worktree = FakeWorktree(
        ROOT, FrozenOrderedDict((*FILES.items(), (config, before)))
    )
    found = billing_workspace.librarian(worktree)
    worktree.after_digests = partial(worktree.write, config, b"[pytest]\n")
    with found.verification() as current:
        snapshot = current.snapshot(None)
    assert isinstance(snapshot, Snapshot)
    assert snapshot.content(repo_path(config)) == blob_id(before.encode())
    test = next(
        file
        for file in tree_files(snapshot.tree)
        if file.path == TEST_AMOUNT.path
    )
    assert not snapshot.collection.includes(test)
    worktree.after_digests = None
    assert found.keys() == GraphChanged()
    refreshed = Keys.opened(found)
    assert isinstance(refreshed, Keys)
    assert refreshed.session.collection.includes(test)


def test_revision_records_the_declarations_of_its_source(
    tmp_path: Path,
) -> None:
    sources = FrozenOrderedDict((*FILES.items(), (PYPROJECT, MANDATORY)))
    for path, source in sources.items():
        write_file(tmp_path, path, source)
    checkout = FakeWorktree(tmp_path, sources)
    application = billing_workspace.librarian(checkout)
    with application.verification() as current:
        checkout.after_digests = partial(
            checkout.write, PYPROJECT, OPTIONAL.encode()
        )
        snapshot = current.snapshot(None)
    assert isinstance(snapshot, Snapshot)
    opened = Keys(
        session=snapshot,
        synced=current.synced,
        application=application,
    )
    with History.sqlite(tmp_path / "revisions.sqlite3") as history:
        recorded = opened.record_revision(
            history,
            root=tmp_path,
            advance=Advance(branch="main", expected=None),
            info=RevisionInfo(author="Ada", message="first"),
            context="python",
        )
        view = history.view(recorded, context="python")
    assert view is not None
    assert view.session.declarations.always == FrozenOrderedSet((TEST_AMOUNT,))


TWO_HOPS: Final = 2


def test_an_impact_of_depth_zero_reaches_nothing(tmp_path: Path) -> None:
    indexed = recorded_repo(billing_files(), tmp_path / "graph.db").graph
    assert (
        affected(
            (TOTAL,),
            users=indexed.edges_to,
            depth=0,
        ).reach
        == FrozenOrderedDict()
    )


def test_impact_is_transitive_and_finds_tests(tmp_path: Path) -> None:
    graph = recorded_repo(billing_files(), tmp_path / "graph.db").graph
    reach = affected((TOTAL,), users=graph.edges_to).reach
    assert entry(reach, AMOUNT) == 1
    assert entry(reach, symbol("billing.py::Invoice.vat")) == TWO_HOPS
    assert entry(reach, TEST_AMOUNT) == TWO_HOPS
    assert FrozenOrderedSet(
        affected((TOTAL,), users=graph.edges_to, depth=1).reach
    ) == (FrozenOrderedSet((AMOUNT, REPORT)))

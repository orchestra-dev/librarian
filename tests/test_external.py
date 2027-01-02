from os import utime
from pathlib import Path, PurePosixPath
from typing import Final

import pytest
from pygit2 import init_repository
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import amend, to
from std.result import raised

from librarian.core.digests import Digest, FileDigest, Mode, content_digest
from librarian.core.file_queries import FileQueries
from librarian.core.hermetic import ProcessEvidence
from librarian.core.process_inputs import (
    CallOutcome,
    ExternalResult,
    FileAnalysis,
    Recheck,
)
from librarian.core.verification import LocalCheck
from librarian.shell.external import (
    ExternalAdapter,
    ExternalCall,
    LocalExternal,
)

TOOL: Final = PurePosixPath("/compiler")
PROGRAM: Final = ProcessEvidence(
    invocation=content_digest(b"check"),
    files=FrozenOrderedDict((
        (
            TOOL,
            FileDigest(
                mode=Mode.EXECUTABLE, content=content_digest(b"program")
            ),
        ),
    )),
    directories=FrozenOrderedSet((TOOL.parent,)),
)


def prepared(root: Path, *, policy: str = "strict") -> ExternalCall:
    adapter = ExternalAdapter(
        command=FrozenList(("check", str(root))),
        environment=FrozenOrderedDict.of({"TZ": "UTC"}),
        policy=policy,
        sources=FrozenList((root / "adapter",)),
        roots=FrozenOrderedSet((root,)),
        required=FrozenOrderedSet((root / "config",)),
    )
    call = raised(adapter.call(PROGRAM))
    assert call is not None
    return call


@pytest.fixture
def clean(tmp_path: Path) -> ExternalResult:
    _ = (tmp_path / "adapter").write_bytes(b"v1")
    _ = (tmp_path / "config").write_bytes(b"settings")
    source = tmp_path / "src"
    source.mkdir()
    _ = (source / "entry").write_bytes(b"entry")
    root = PurePosixPath(tmp_path)
    files = FrozenOrderedDict[PurePosixPath, Digest]((
        (root / "config", content_digest(b"settings")),
        (root / "src/entry", content_digest(b"entry")),
    ))
    queries = FileQueries(
        files=files,
        directories=FrozenOrderedDict((
            (root, None),
            (root / "src", content_digest(b'[["entry","file"]]')),
        )),
        missing=FrozenList((root / "preferred/module",)),
    )
    return ExternalResult(
        invocation=prepared(tmp_path).invocation,
        queries=queries,
        outcome=CallOutcome.CLEAN,
        output="advisory\n",
    )


def test_client_and_policy_changes_require_execution(
    tmp_path: Path,
    clean: ExternalResult,
) -> None:
    assert not prepared(tmp_path, policy="relaxed").matches(clean)
    _ = (tmp_path / "adapter").write_bytes(b"v2")
    assert not prepared(tmp_path).matches(clean)


def test_a_checkout_only_records_complete_matching_proofs(
    tmp_path: Path,
    clean: ExternalResult,
) -> None:
    check = LocalCheck("types")
    _ = init_repository(tmp_path)
    call = prepared(tmp_path)
    assert call.local(tmp_path, check=None) is None
    local = call.local(tmp_path, check=check)
    assert local is not None
    assert local.prior() is None
    saved = local.record(clean)
    assert saved is not None
    assert local.prior() == saved
    assert (
        local.record(
            amend(clean, to(ExternalResult, outcome=CallOutcome.FINDINGS))
        )
        is None
    )
    assert local.prior() == saved
    _ = (tmp_path / "config").write_bytes(b"different")
    assert local.record(clean) is None
    assert local.prior() is None


def test_a_clean_result_only_depends_on_the_answers_the_tool_observed(
    tmp_path: Path,
    clean: ExternalResult,
) -> None:
    operation = prepared(tmp_path)
    _ = (tmp_path / "unrelated").write_bytes(b"unrelated")
    assert operation.matches(clean)
    earlier = tmp_path / "preferred"
    earlier.mkdir()
    _ = (earlier / "module").write_bytes(b"shadowed")
    assert not operation.matches(clean)
    (earlier / "module").unlink()
    assert operation.matches(clean)
    _ = (tmp_path / "src/added").write_bytes(b"extra")
    assert not operation.matches(clean)
    (tmp_path / "src/added").unlink()
    _ = (tmp_path / "src/entry").write_bytes(b"other")
    assert not operation.matches(clean)


def test_links_and_incomplete_answers_never_authorize_a_skip(
    tmp_path: Path,
    clean: ExternalResult,
) -> None:
    call = prepared(tmp_path)
    missing = amend(clean.queries, to(FileQueries, files=FrozenOrderedDict()))
    assert not call.matches(amend(clean, to(ExternalResult, queries=missing)))
    other = amend(
        clean.queries,
        to(
            FileQueries,
            missing=FrozenList((PurePosixPath(tmp_path.parent) / "out",)),
        ),
    )
    assert not call.matches(amend(clean, to(ExternalResult, queries=other)))
    original = tmp_path / "config"
    _ = original.rename(tmp_path / "real")
    original.symlink_to(tmp_path / "real")
    assert not call.matches(clean)
    original.unlink()
    _ = (tmp_path / "real").rename(original)
    (tmp_path / "preferred").symlink_to(tmp_path / "absent")
    assert not call.matches(clean)


def test_every_listed_directory_can_change_resolution(
    tmp_path: Path,
    clean: ExternalResult,
) -> None:
    operation = prepared(tmp_path)
    other = tmp_path / "stubs"
    other.mkdir()
    queries = clean.queries
    folders = queries.directories | FrozenOrderedDict((
        (PurePosixPath(other), content_digest(b"[]")),
    ))
    observed = amend(queries, to(FileQueries, directories=folders))
    assert operation.confirmed(observed)
    _ = (other / "entry.pyi").write_bytes(b"entry: int")
    assert not operation.confirmed(observed)
    assert operation.confirmed(queries)


@pytest.fixture
def modules(tmp_path: Path, clean: ExternalResult) -> LocalExternal:
    _ = init_repository(tmp_path)
    root = PurePosixPath(tmp_path)
    provider, alias, consumer, other = (
        root / "provider",
        root / "alias",
        root / "consumer",
        root / "other",
    )
    files = FrozenList((consumer, alias, provider, other))
    for name in files:
        _ = Path(name).write_bytes(b"original")
    analysis = FileAnalysis(
        checked=files,
        imports=FrozenOrderedDict((
            (provider, FrozenList()),
            (alias, FrozenList((provider, consumer))),
            (consumer, FrozenList((alias,))),
            (other, FrozenList()),
        )),
        shared=FrozenList(),
        ambient=FrozenList(),
        interfaces=FrozenOrderedDict(),
    )
    adapter = ExternalAdapter(
        command=FrozenList(("compiler", str(root))),
        environment=FrozenOrderedDict(),
        policy="strict",
        sources=FrozenList((tmp_path / "adapter",)),
        roots=FrozenOrderedSet((tmp_path,)),
        required=FrozenOrderedSet((tmp_path / "config", *map(Path, files))),
        subjects=FrozenOrderedSet(files),
    )
    call = raised(adapter.call(PROGRAM))
    assert call is not None
    local = call.local(tmp_path, check=LocalCheck("types"))
    assert local is not None
    sources = FrozenOrderedDict(
        (name, content_digest(b"original")) for name in files
    )
    queries = amend(
        clean.queries, to(FileQueries, files=clean.queries.files | sources)
    )
    result = ExternalResult(
        invocation=call.invocation,
        queries=queries,
        outcome=CallOutcome.CLEAN,
        output="",
        analysis=analysis,
    )
    assert local.record(result) is not None
    return local


def edited(local: LocalExternal, path: Path) -> Recheck:
    stamp = path.stat()
    _ = path.write_bytes(b"modified")
    utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    prior = local.prior()
    assert isinstance(prior, Recheck)
    return prior


def response(plan: Recheck) -> ExternalResult:
    inputs = FrozenOrderedDict(
        (name, content_digest(Path(name).read_bytes()))
        for name in plan.selected
    )
    analysis = FileAnalysis(
        checked=plan.selected,
        imports=FrozenOrderedDict(
            (name, providers)
            for name, providers in plan.analysis.imports.items()
            if name in plan.selected
        ),
        shared=FrozenList(),
        ambient=plan.analysis.ambient,
        interfaces=FrozenOrderedDict(),
    )
    queries = FileQueries(
        files=inputs, directories=FrozenOrderedDict(), missing=FrozenList()
    )
    return ExternalResult(
        invocation=plan.invocation,
        queries=queries,
        analysis=analysis,
        outcome=CallOutcome.CLEAN,
        output="",
    )


def interfaces(
    local: LocalExternal,
    *names: Path,
) -> FileAnalysis:
    prior = local.prior()
    assert isinstance(prior, tuple)
    result, original = prior
    assert result.analysis is not None
    evidence = FrozenOrderedDict(
        (PurePosixPath(name), content_digest(name.name.encode()))
        for name in names
    )
    updated = amend(result.analysis, to(FileAnalysis, interfaces=evidence))
    saved = local.record(amend(result, to(ExternalResult, analysis=updated)))
    assert saved is not None
    _, binding = saved
    assert binding != original
    return updated


def limited(plan: Recheck) -> ExternalResult:
    assert plan.limited is not None
    fresh = response(amend(plan, to(Recheck, selected=plan.limited.checked)))
    assert fresh.analysis is not None
    report = amend(
        fresh.analysis, to(FileAnalysis, interfaces=plan.limited.interfaces)
    )
    return amend(fresh, to(ExternalResult, analysis=report))


def test_a_stable_provider_lets_its_consumers_keep_their_pass(
    tmp_path: Path,
    modules: LocalExternal,
) -> None:
    provider = tmp_path / "provider"
    initial = interfaces(modules, provider, tmp_path / "other")
    plan = edited(modules, provider)
    assert plan.selected == initial.checked[:-1]
    assert plan.limited is not None
    assert plan.limited.checked == (provider,)
    clean = limited(plan)
    saved = modules.record(clean, recheck=plan)
    assert saved is not None
    result, binding = saved
    assert binding != plan.baseline
    assert result.analysis == amend(
        initial, to(FileAnalysis, checked=plan.limited.checked)
    )
    assert modules.prior() == saved
    _ = provider.write_bytes(b"changed again")
    assert modules.record(clean, recheck=plan) is None


def test_a_provider_must_confirm_its_interface_and_resolved_imports(
    tmp_path: Path,
    modules: LocalExternal,
) -> None:
    provider = tmp_path / "provider"
    _ = interfaces(modules, provider)
    plan = edited(modules, provider)
    clean = limited(plan)
    report = clean.analysis
    assert report is not None
    name = PurePosixPath(provider)
    other = PurePosixPath(tmp_path / "other")
    foreign = FrozenOrderedDict(((other, content_digest(b"other")),))
    mismatch = FrozenOrderedDict(((name, content_digest(b"different")),))
    added = FrozenOrderedDict(((name, FrozenList((other,))),))
    rejected = FrozenList((
        amend(report, to(FileAnalysis, interfaces=FrozenOrderedDict())),
        amend(report, to(FileAnalysis, interfaces=mismatch)),
        amend(report, to(FileAnalysis, interfaces=report.interfaces | foreign)),
        amend(report, to(FileAnalysis, imports=added)),
        amend(report, to(FileAnalysis, shared=report.checked)),
    ))
    for invalid in rejected:
        failed = amend(clean, to(ExternalResult, analysis=invalid))
        assert modules.record(failed, recheck=plan) is None
    altered = amend(plan, to(Recheck, selected=report.checked, limited=None))
    assert modules.record(clean, recheck=altered) is None
    assert modules.prior() == plan


def test_a_changed_or_unavailable_interface_replaces_the_previous_one(
    tmp_path: Path,
    modules: LocalExternal,
) -> None:
    provider = tmp_path / "provider"
    other = tmp_path / "other"
    _ = interfaces(modules, provider, other)
    plan = edited(modules, provider)
    assert plan.limited is not None
    fresh = response(plan)
    saved = modules.record(fresh, recheck=plan)
    assert saved is not None
    result, _ = saved
    assert result.analysis is not None
    assert FrozenList(result.analysis.interfaces) == (other,)
    _ = provider.write_bytes(b"updated")
    again = modules.prior()
    assert isinstance(again, Recheck)
    assert again.limited is None


def test_an_interface_cannot_hide_a_change_reaching_it_through_a_cycle(
    tmp_path: Path,
    modules: LocalExternal,
) -> None:
    alias = tmp_path / "alias"
    provider = tmp_path / "provider"
    _ = interfaces(modules, alias)
    cyclic = edited(modules, alias)
    assert cyclic.limited is None
    upstream = edited(modules, provider)
    assert upstream.limited is None
    assert upstream.selected == (tmp_path / "consumer", alias, provider)


def test_a_separate_edit_is_checked_even_when_every_file_is_reachable(
    tmp_path: Path,
    modules: LocalExternal,
) -> None:
    provider = tmp_path / "provider"
    other = tmp_path / "other"
    analysis = interfaces(modules, provider)
    _ = other.write_bytes(b"independent")
    plan = edited(modules, provider)
    assert plan.selected == analysis.checked
    assert plan.limited is not None
    assert plan.limited.checked == (provider, other)
    fresh = limited(plan)
    _ = other.write_bytes(b"drift")
    assert modules.record(fresh, recheck=plan) is None
    _ = other.write_bytes(b"independent")
    assert modules.record(fresh, recheck=plan) is not None


def test_an_invalid_interface_cannot_be_attached_to_a_proof(
    tmp_path: Path,
    modules: LocalExternal,
) -> None:
    prior = modules.prior()
    assert isinstance(prior, tuple)
    result, _ = prior
    assert result.analysis is not None
    invalid = FrozenList((
        (PurePosixPath(tmp_path / "config"), content_digest(b"config")),
        (PurePosixPath(tmp_path / "provider"), Digest("unavailable")),
    ))
    for item in invalid:
        evidence = FrozenOrderedDict((item,))
        broken = amend(result.analysis, to(FileAnalysis, interfaces=evidence))
        assert (
            modules.record(amend(result, to(ExternalResult, analysis=broken)))
            is None
        )
    assert modules.prior() == prior


def with_library(modules: LocalExternal, library: PurePosixPath) -> None:
    prior = modules.prior()
    assert isinstance(prior, tuple)
    result, original = prior
    assert result.analysis is not None
    project = amend(
        result.analysis, to(FileAnalysis, ambient=FrozenList((library,)))
    )
    stored = modules.record(amend(result, to(ExternalResult, analysis=project)))
    assert stored is not None
    _, current = stored
    assert current != original


def test_a_recheck_needs_the_same_observed_global_declarations(
    tmp_path: Path,
    modules: LocalExternal,
) -> None:
    module = tmp_path / "src/entry"
    library = PurePosixPath(module)
    with_library(modules, library)
    plan = edited(modules, tmp_path / "other")
    fresh = response(plan)
    assert modules.record(fresh, recheck=plan) is None
    inputs = fresh.queries.files | FrozenOrderedDict((
        (library, content_digest(b"entry")),
    ))
    reads = amend(fresh.queries, to(FileQueries, files=inputs))
    complete = amend(fresh, to(ExternalResult, queries=reads))
    assert complete.analysis is not None
    missing = amend(complete.analysis, to(FileAnalysis, ambient=FrozenList()))
    invalid = amend(complete, to(ExternalResult, analysis=missing))
    assert modules.record(invalid, recheck=plan) is None
    assert modules.record(complete, recheck=plan) is not None
    _ = module.write_bytes(b"new declarations")
    assert modules.prior() is None


def test_rechecks_follow_reexports_and_cycles_in_plan_order(
    tmp_path: Path,
    modules: LocalExternal,
) -> None:
    plan = edited(modules, tmp_path / "provider")
    assert plan.selected == FrozenList((
        tmp_path / "consumer",
        tmp_path / "alias",
        tmp_path / "provider",
    ))
    result = response(plan)
    assert modules.record(result) is None
    saved = modules.record(result, recheck=plan)
    assert saved is not None
    complete, binding = saved
    assert binding != plan.baseline
    assert modules.prior() == saved
    assert complete.queries == plan.queries
    assert modules.record(result, recheck=plan) is None
    _ = (tmp_path / "other").write_bytes(b"modified")
    _ = (tmp_path / "preferred").mkdir()
    _ = (tmp_path / "preferred/module").write_bytes(b"stub")
    assert modules.prior() is None


def test_new_imports_and_observations_survive_a_partial_check(
    tmp_path: Path,
    modules: LocalExternal,
) -> None:
    plan = edited(modules, tmp_path / "other")
    other = PurePosixPath(tmp_path / "other")
    provider = PurePosixPath(tmp_path / "provider")
    assert plan.selected == FrozenList((other,))
    result = response(plan)
    assert result.analysis is not None
    analysis = amend(
        result.analysis,
        to(
            FileAnalysis,
            imports=FrozenOrderedDict(((other, FrozenList((provider,))),)),
        ),
    )
    absent = PurePosixPath(tmp_path / "new-stub")
    queries = amend(
        result.queries, to(FileQueries, missing=FrozenList((absent,)))
    )
    update = amend(
        result, to(ExternalResult, analysis=analysis, queries=queries)
    )
    saved = modules.record(update, recheck=plan)
    assert saved is not None
    assert modules.prior() == saved
    _ = (tmp_path / "new-stub").write_bytes(b"stub")
    assert modules.prior() is None
    (tmp_path / "new-stub").unlink()
    assert modules.prior() == saved
    _ = (tmp_path / "provider").write_bytes(b"changed")
    assert modules.prior() is None


def test_incomplete_or_conflicting_reports_cannot_refresh_a_proof(
    tmp_path: Path,
    modules: LocalExternal,
) -> None:
    plan = edited(modules, tmp_path / "provider")
    result = response(plan)
    analysis = result.analysis
    assert analysis is not None
    first, *rest = plan.selected
    assert rest
    queries = result.queries
    foreign = PurePosixPath(tmp_path / "nonmember")
    altered = FrozenOrderedDict(((first, content_digest(b"changed again")),))
    omitted = amend(analysis, to(FileAnalysis, checked=FrozenList(rest)))
    unknown = amend(analysis, to(FileAnalysis, imports=FrozenOrderedDict()))
    shared = amend(analysis, to(FileAnalysis, shared=FrozenList((first,))))
    outside = amend(analysis, to(FileAnalysis, shared=FrozenList((foreign,))))
    absent = amend(
        queries,
        to(
            FileQueries,
            missing=FrozenList((PurePosixPath(tmp_path / "config"),)),
        ),
    )
    invalid = FrozenList((
        amend(result, to(ExternalResult, invocation=content_digest(b"other"))),
        amend(result, to(ExternalResult, analysis=None)),
        amend(result, to(ExternalResult, outcome=CallOutcome.FINDINGS)),
        amend(result, to(ExternalResult, outcome=CallOutcome.INCOMPLETE)),
        amend(result, to(ExternalResult, analysis=omitted)),
        amend(result, to(ExternalResult, analysis=unknown)),
        amend(result, to(ExternalResult, analysis=shared)),
        amend(result, to(ExternalResult, analysis=outside)),
        amend(
            result,
            to(
                ExternalResult,
                queries=amend(queries, to(FileQueries, files=altered)),
            ),
        ),
        amend(
            result,
            to(
                ExternalResult,
                queries=amend(
                    queries, to(FileQueries, files=queries.files | altered)
                ),
            ),
        ),
        amend(result, to(ExternalResult, queries=absent)),
    ))
    for update in invalid:
        assert modules.record(update, recheck=plan) is None
    assert modules.prior() == plan


@pytest.mark.parametrize(
    "name", FrozenList(("provider", "other", "config", "src/entry"))
)
def test_drift_in_checked_skipped_or_external_inputs_blocks_publication(
    tmp_path: Path,
    modules: LocalExternal,
    name: str,
) -> None:
    plan = edited(modules, tmp_path / "provider")
    result = response(plan)
    _ = (tmp_path / name).write_bytes(b"drift")
    assert modules.record(result, recheck=plan) is None


def test_shared_dependencies_and_unobserved_consumers_need_the_whole_check(
    tmp_path: Path,
    modules: LocalExternal,
) -> None:
    _ = interfaces(modules, tmp_path / "provider")
    prior = modules.prior()
    assert prior is not None
    assert not isinstance(prior, Recheck)
    result, binding = prior
    analysis = result.analysis
    assert analysis is not None
    alias = PurePosixPath(tmp_path / "alias")
    broken = amend(
        analysis,
        to(FileAnalysis, imports=FrozenOrderedDict(((alias, FrozenList()),))),
    )
    assert (
        modules.record(amend(result, to(ExternalResult, analysis=broken)))
        is None
    )
    shared = amend(analysis, to(FileAnalysis, shared=FrozenList((alias,))))
    saved = modules.record(amend(result, to(ExternalResult, analysis=shared)))
    assert saved is not None
    _, fresh = saved
    assert binding != fresh
    _ = (tmp_path / "provider").write_bytes(b"modified")
    assert modules.prior() is None


def test_partial_observations_can_only_strengthen_directory_evidence(
    tmp_path: Path,
    clean: ExternalResult,
) -> None:
    root = PurePosixPath(tmp_path)
    old = clean.queries
    stronger = content_digest(b"listing")
    additional = FrozenOrderedDict[PurePosixPath, Digest | None]((
        (root, stronger),
        (root / "src", None),
    ))
    result = old.merged(amend(old, to(FileQueries, directories=additional)))
    assert result is not None
    assert result.directories.get(root) == stronger
    assert result.directories.get(root / "src") == old.directories.get(
        root / "src"
    )
    mismatch = FrozenOrderedDict(((root / "src", stronger),))
    assert old.merged(amend(old, to(FileQueries, directories=mismatch))) is None


def test_clean_inputs_do_not_transfer_between_projects_or_checks(
    tmp_path: Path,
    clean: ExternalResult,
) -> None:
    _ = init_repository(tmp_path)
    check = LocalCheck("lint")
    call = prepared(tmp_path)
    local = call.local(tmp_path, check=check)
    assert local is not None
    saved = local.record(clean)
    assert saved is not None
    sibling = tmp_path / "sibling"
    sibling.mkdir()
    _ = (sibling / "unrelated").write_bytes(b"other")
    assert local.prior() == saved
    for part, name in ((tmp_path, LocalCheck("types")), (sibling, check)):
        other = call.local(part, check=name)
        assert other is not None
        assert other.prior() is None


def test_only_reviewed_file_contents_can_authorize_an_execution(
    tmp_path: Path,
    clean: ExternalResult,
) -> None:
    source = tmp_path / "config"
    call = prepared(tmp_path)
    accepted = FrozenOrderedDict(((source, content_digest(b"settings")),))
    rejected = FrozenOrderedDict(((source, content_digest(b"other")),))
    assert amend(call, to(ExternalCall, reviewed=accepted)).matches(clean)
    assert not amend(call, to(ExternalCall, reviewed=rejected)).matches(clean)

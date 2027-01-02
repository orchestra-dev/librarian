from asyncio import CancelledError
from contextlib import ExitStack, closing, contextmanager
from fcntl import LOCK_EX, LOCK_NB, LOCK_UN, flock
from functools import partial
from pathlib import Path
from shlex import split
from sqlite3 import connect
from subprocess import SubprocessError
from typing import Final
lazy from collections.abc import Generator

import pytest
from std import blocking
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.command import Exited
from std.effect import settled
from std.record import amend, record, to
from std.result import Ok, raised
from std.runtime import run
lazy from std.collections import OrderedSequence
lazy from std.effect import Effect

from librarian.core.agents import AgentName
from librarian.core.digests import Digest, blob_id, content_digest
from librarian.core.edges import Evidence
from librarian.core.holds import Aspect
from librarian.core.index_request import Analysis
from librarian.core.index_view import (
    IndexFailure,
    IndexPending,
    IndexStage,
    IndexStatus,
    PreparedGraph,
)
from librarian.core.indexers import (
    NO_ENVIRONMENT,
    PYTHON_ENVIRONMENT,
    RUST_ANALYZER,
    RUST_COMPONENTS,
    RUST_SCIP,
    SCIP_PYTHON_PATCH,
    SCIP_PYTHON_TAG,
    SCIP_TYPESCRIPT,
    FailedBuild,
    IndexPlan,
    Package,
    PythonEnvironment,
    PythonSearchPath,
    PythonSourcePath,
    TsconfigPresence,
    UvLockPresence,
    detected,
    plan,
)
from librarian.core.lockfiles import DistributionFile
from librarian.core.resync import IndexPolicy
from librarian.core.scip import (
    NO_CONTENTS,
    Decoded,
    Document,
    IndexContext,
    IndexerPin,
    IndexMeta,
    IndexRevision,
    Snapshot,
    document,
    index_meta,
)
from librarian.core.sync import WorktreeStatus, read_files
from librarian.shell import version
from librarian.shell.application import ClaimPolicy, Librarian
from librarian.shell.claim_graph.pending import project_graphs
from librarian.shell.claim_graph.sources import ClaimSources
from librarian.shell.file_reads import DirectoryReads
from librarian.shell.graph_nodes import project_parses
from librarian.shell.index_inputs import IndexDocuments
from librarian.shell.index_progress import IndexProgress, observing
from librarian.shell.index_wire import EncodedMeta
from librarian.shell.infrastructure.graph import (
    GraphStore,
    GraphUpdate,
    updating,
)
from librarian.shell.infrastructure.index.catalog import RETAINED
from librarian.shell.infrastructure.index.commands import (
    CONFIG,
    ENVIRONMENT,
    NPM_BIN,
    PACKAGES,
    TSCONFIG_FILE,
    ProcessIndexer,
    PyrightFile,
    SharedInstalls,
    TsconfigFile,
    TsconfigOptions,
)
from librarian.shell.infrastructure.index.payload import InvalidAnalysisError
from librarian.shell.infrastructure.index.proofs import PROOF_SUFFIX
from librarian.shell.infrastructure.index.runtime import Packages
from librarian.shell.infrastructure.index.store import (
    SNAPSHOTS,
    AnalysisStore,
    BuildRequest,
    DependencyIndexes,
    IndexFiles,
    IndexView,
    busy,
)
from librarian.shell.infrastructure.shared.processes import Process
from tests import billing_workspace, index_builds, projections, settings_inputs
from tests.activity import recording, tracking
from tests.calls import CallLog, call
from tests.claiming import claim
from tests.commands import Command, Invocation
from tests.examples import package_files
from tests.index_builds import (
    IN_VENV,
    ONE,
    OUTPUT,
    REBUILT,
    SHOP,
    TWO,
    VENV,
    VERSION,
    FakeStarter,
    Reply,
    ShopIndex,
)
from tests.indexer import fixture_environment
from tests.recorded import present, stored
from tests.scip_fixtures import (
    RUST_RUN,
    OccurrenceRole,
    Range,
    billing_index,
    doc,
    field_bytes,
    field_int,
    index,
    occ,
)
from tests.stores import FakeWorktree
from tests.support import (
    BILLING,
    add_worktree,
    commit,
    init,
    repo_path,
    stage,
    symbol,
    write_file,
)
from tools.recordings import recorded
lazy from librarian.shell.index_worker import Preparation

TYPESCRIPT: Final = index(doc("app.ts"))


def _tool(tmp_path: Path, name: str, version: str) -> str:
    return str(tmp_path / "shared" / name / version / NPM_BIN / name)


def test_files_sit_beside_the_database(tmp_path: Path) -> None:
    database = tmp_path / "db" / "graph.db"
    cache = tmp_path / "deps"
    shared = DependencyIndexes(path=cache)
    default = raised(
        IndexFiles.beside(database, override=None, cache=cache) > run
    )
    documents = database.with_suffix(".scip-documents.db")
    assert default == IndexFiles(
        store=AnalysisStore(path=tmp_path / "db" / "index.scip"),
        cache=shared,
        documents_db=documents,
    )
    assert (
        raised(IndexFiles.beside(database, override="", cache=cache) > run)
        == default
    )
    chosen = raised(
        IndexFiles.beside(
            database, override=str(tmp_path / "x.scip"), cache=cache
        )
        > run
    )
    assert chosen == IndexFiles(
        store=AnalysisStore(path=tmp_path / "x.scip"),
        supplied=tmp_path / "x.scip",
        cache=shared,
        documents_db=documents,
    )
    assert ProcessIndexer.beside(
        database, installs=cache, venv=Path(VENV)
    ) == ProcessIndexer(
        installs=SharedInstalls(path=cache),
        workdir=tmp_path / "db" / "scip-python",
        version=version.VERSION,
        environment=IN_VENV,
    )


def test_reopening_keeps_only_snapshot_references_until_resolution(
    tmp_path: Path,
) -> None:
    files = index_builds.files(tmp_path)
    published = index_builds.publish(files, billing_index())
    graph = GraphStore.open(tmp_path / "graph.db")
    first = files.view()
    with updating(graph) as writer:
        assert writer.load_index(first.state.stamp, contents=first.load)
    reopened = index_builds.files(tmp_path)
    view = reopened.view()
    assert reopened.built() == reopened.last_build() == published
    assert view.state.stamp == first.state.stamp
    with updating(graph) as writer:
        assert not writer.load_index(view.state.stamp, contents=view.load)
    assert FrozenList.of(str(ref.path) for ref in published.files) == (
        "billing.py",
        "caller.py",
    )
    for ref in published.files:
        node = files.store.directory / SNAPSHOTS / ref.digest
        assert content_digest(node.read_bytes()) == ref.digest
    assert view.contents() == first.contents()


def test_contents_decode_the_index_with_its_meta(tmp_path: Path) -> None:
    files = index_builds.files(tmp_path)
    assert files.view().contents() == NO_CONTENTS
    meta = index_builds.publish(files, billing_index())
    contents = files.view().contents()
    assert EncodedMeta.of(contents.meta).manifest == meta
    assert contents.edges


def _damage_document(database: Path, *, payload: bytes) -> None:
    with closing(connect(database, isolation_level=None)) as cache:
        _ = cache.execute(
            "UPDATE scip_documents_v5 SET (payload, proof) = (SELECT payload, proof FROM scip_documents_v5 WHERE digest != ? LIMIT 1) WHERE digest = ?",
            (bytes.fromhex(content_digest(payload)),) * 2,
        )


def test_an_edit_skips_cached_payloads_and_keeps_them_for_later_reads(
    tmp_path: Path,
) -> None:
    database = tmp_path / "documents.db"
    files = amend(
        index_builds.files(tmp_path), to(IndexFiles, documents_db=database)
    )
    graph = GraphStore.open(tmp_path / "graph.db")
    _ = index_builds.publish(files, ONE + TWO)
    first = files.view()
    with updating(graph) as writer:
        assert writer.load_index(first.state.stamp, contents=first.load)
    skipped = field_bytes(1, b"two.py")
    _damage_document(database, payload=skipped)
    log = CallLog()

    def decode(raw: bytes) -> Decoded[Document]:
        log.add("decode", raw)
        return document(raw)

    _ = index_builds.publish(files, ONE + TWO + doc("added.py"))
    edited = files.view(decode=decode)
    with updating(graph) as writer:
        assert writer.load_index(edited.state.stamp, contents=edited.load)
    added = call("decode", field_bytes(1, b"added.py"))
    assert log.calls == FrozenList(added)
    assert (
        edited.contents()
        == amend(files, to(IndexFiles, documents_db=None)).view().contents()
    )
    assert log.calls == FrozenList(added, call("decode", skipped))


@record
class EditingIndex:
    source: Path

    @staticmethod
    def prepare(root: Path, /, *, plan: IndexPlan) -> Effect[PythonEnvironment]:
        return fixture_environment(root, plan=plan)

    def index(
        self,
        _root: Path,
        /,
        **_options: object,
    ) -> Effect[FrozenList[bytes]]:
        _ = self.source.write_text(f"{BILLING}\nLATE = 1\n", encoding="utf-8")
        return settled(Ok(FrozenList(billing_index())))

    def index_dependency(
        self,
        _root: Path,
        /,
        *,
        output: Path,
        **_options: object,
    ) -> Effect[None]:
        _ = output.write_bytes(self.source.read_bytes())
        return settled(Ok(None))


def test_a_build_records_the_sources_taken_before_it_ran(
    tmp_path: Path,
) -> None:
    files = index_builds.files(tmp_path)
    root = index_builds.project(tmp_path)
    _ = (root / "billing.py").write_text(BILLING, encoding="utf-8")
    _ = (root / "unindexed.py").write_text("x = 1\n", encoding="utf-8")
    _ = (root / "Cargo.toml").write_bytes(b"[workspace]")
    view = index_builds.build(
        files,
        BuildRequest(
            root=root,
            plan=index_builds.plan("index"),
            indexer=EditingIndex(source=root / "billing.py"),
        ),
        snapshot=partial(
            index_builds.taken, root, "billing.py", "unindexed.py", "Cargo.toml"
        ),
    )
    meta = index_builds.outcome(view)
    assert isinstance(meta, IndexMeta)
    expected = index_meta(
        "abc",
        commands=FrozenList("index"),
        data=billing_index(),
        sources=FrozenOrderedDict(
            ("billing.py", BILLING.encode()), ("Cargo.toml", b"[workspace]")
        ),
    )
    assert (
        amend(meta, to(IndexMeta, revision=None))
        == EncodedMeta.of(expected).manifest
    )
    assert meta == files.built()


def test_an_open_view_survives_reselection_and_eviction(tmp_path: Path) -> None:
    root = index_builds.project(tmp_path)
    index_builds.shop(root)
    files = index_builds.files(tmp_path)
    indexer = ShopIndex()
    original = index_builds.shop_build(root, files=files, indexer=indexer)
    view = files.view()
    first = index_builds.published(files)
    commands = first.with_suffix(PROOF_SUFFIX)
    commands.touch()
    for number in range(RETAINED):
        _ = index_builds.shop_build(
            root,
            files=files,
            indexer=indexer,
            chosen=amend(SHOP, to(IndexPlan, project=f"shop-{number}")),
        )
    assert not first.exists()
    assert not first.with_suffix(".json").exists()
    assert not commands.exists()
    assert len(files.store.catalog().recent) == RETAINED
    assert EncodedMeta.of(view.contents().meta).manifest == original
    assert view.state.stamp != files.view().state.stamp
    assert (
        index_builds.shop_build(root, files=files, indexer=indexer) == original
    )
    assert len(indexer.log.calls) == RETAINED + REBUILT


def test_a_warm_view_reads_its_own_generation_after_replacement(
    tmp_path: Path,
) -> None:
    files = index_builds.files(tmp_path)
    payload = billing_index()
    _ = index_builds.publish(files, payload)
    assert files.built() is not None
    view = files.view()
    path = index_builds.published(files)
    replacement = tmp_path / "other.scip"
    _ = replacement.write_bytes(TWO)
    _ = replacement.replace(path)
    assert files.built() is None
    assert view.contents().edges


def test_a_warm_view_refuses_damaged_bytes_on_first_use(
    tmp_path: Path,
) -> None:
    files = index_builds.files(tmp_path)
    _ = index_builds.publish(files, ONE)
    assert files.built() is not None
    view = files.view()
    path = index_builds.published(files)
    damaged = bytes(len(ONE))
    _ = path.write_bytes(damaged)
    with pytest.raises(InvalidAnalysisError):
        _ = view.load()
    assert files.built() is None
    _ = path.write_bytes(ONE)
    assert files.built() is not None
    link = tmp_path / "saved.scip"
    _ = path.rename(link)
    path.symlink_to(link)
    assert files.built() is None


def _built(
    tmp_path: Path,
    root: Path,
    chosen: IndexPlan,
    starter: FakeStarter,
) -> bytes:
    files = index_builds.files(tmp_path)
    _ = index_builds.build(
        files,
        BuildRequest(
            root=root, plan=chosen, indexer=_indexer(tmp_path, starter)
        ),
        snapshot=index_builds.no_sources,
    )
    assert index_builds.all_started(starter)
    return index_builds.published(files).read_bytes()


def test_scip_python_runs_in_the_synced_environment_named_by_the_project(
    tmp_path: Path,
) -> None:
    root = index_builds.project(tmp_path)
    work = str((tmp_path / "work").resolve())
    chosen = plan(
        ("pkg/mod.py",),
        project="app",
        has_tsconfig=TsconfigPresence.ABSENT,
        has_uv_lock=UvLockPresence.PRESENT,
    )
    package = recorded(package_files()).index
    uv = ("uv", "run", "--frozen", "--all-packages")
    environment = PythonEnvironment(
        paths=FrozenList(PythonSearchPath(f"{root.resolve()}/src")),
        packages=FrozenList(),
    )
    output = raised(ENVIRONMENT.render(environment))
    starter = index_builds.starter(
        tmp_path,
        FrozenOrderedDict(
            (
                index_builds.process(
                    root,
                    "uv",
                    "sync",
                    "--frozen",
                    "--all-packages",
                    "--all-groups",
                    "--quiet",
                    inherit="TOOLCHAIN",
                ),
                Reply(),
            ),
            (
                index_builds.process(
                    root,
                    *uv,
                    *split(PYTHON_ENVIRONMENT),
                    output="CAPTURE",
                    inherit="TOOLCHAIN",
                ),
                Reply(stdout=output),
            ),
            (
                index_builds.process(
                    root,
                    *uv,
                    _tool(
                        tmp_path,
                        "scip-python",
                        f"{SCIP_PYTHON_TAG}-{SCIP_PYTHON_PATCH}",
                    ),
                    "index",
                    "--cwd",
                    work,
                    "--target-only",
                    f"{work}/checkout",
                    "--project-name",
                    "app",
                    "--project-version",
                    "1.2.3",
                    OUTPUT,
                    index_builds.part(0),
                    "--quiet",
                    "--environment",
                    f"{work}/environment.json",
                    inherit="TOOLCHAIN",
                ),
                Reply(output=package),
            ),
        ),
    )
    assert _built(tmp_path, root, chosen, starter) == package


def test_the_typescript_launcher_is_resolved_again_between_stages(
    tmp_path: Path,
) -> None:
    modules = tmp_path / "node_modules"
    package = modules / "package"
    package.mkdir(parents=True)
    first = package / "first.js"
    second = package / "second.js"
    first.touch()
    second.touch()
    entry = modules / ".bin/tool"
    entry.parent.mkdir()
    entry.symlink_to(first)
    marker = tmp_path / "command"
    marker.mkdir()
    reads = DirectoryReads(marker)
    installed = Packages.installed(entry, reads=reads)
    assert installed.intact(reads=reads)
    entry.unlink()
    entry.symlink_to(second)
    assert not installed.intact(reads=reads)
    assert Packages.installed(entry, reads=reads) == Packages.installed(entry)


def test_scip_typescript_reads_an_inferred_tsconfig_from_the_workdir(
    tmp_path: Path,
) -> None:
    root = index_builds.project(tmp_path)
    work = (tmp_path / "work").resolve()
    chosen = plan(
        ("web/app.ts",),
        project="app",
        has_tsconfig=TsconfigPresence.ABSENT,
        has_uv_lock=UvLockPresence.ABSENT,
    )
    starter = index_builds.starter(
        tmp_path,
        FrozenOrderedDict((
            index_builds.process(
                root,
                _tool(tmp_path, "scip-typescript", "0.6.2"),
                "index",
                OUTPUT,
                index_builds.part(0),
                f"{work}/tsconfig.json",
            ),
            Reply(output=TYPESCRIPT),
        )),
    )
    assert _built(tmp_path, root, chosen, starter) == TYPESCRIPT
    config = (work / "tsconfig.json").read_text()
    assert raised(TSCONFIG_FILE.parse(config)) == TsconfigFile(
        compiler_options=TsconfigOptions(
            allow_js=False,
            type_roots=FrozenList(f"{root.resolve()}/node_modules/@types"),
        ),
        include=FrozenList(f"{root.resolve()}/**/*"),
    )
    assert not (root / "tsconfig.json").exists()


def _rust_probe(root: Path) -> Invocation:
    query = index_builds.process(
        root,
        "rustup",
        "component",
        "list",
        "--toolchain",
        "1.100.0",
        "--installed",
        "--quiet",
        output="CAPTURE",
    )
    settings = FrozenOrderedDict(("RUSTUP_AUTO_INSTALL", "0"))
    return amend(query, to(Invocation, environment=IN_VENV | settings))


@pytest.mark.parametrize(("status", "expected"), FrozenList((1, 23), (-9, -9)))
def test_installation_follows_a_missing_toolchain_and_stops_on_a_signal(
    tmp_path: Path,
    status: int,
    expected: int,
) -> None:
    root = index_builds.project(tmp_path)
    chosen = detected(FrozenList("Cargo.toml"), project="app")
    probe = _rust_probe(root)
    [setup] = chosen.setup
    install = FrozenList.of(split(setup))

    @blocking.step(catching=(OSError, SubprocessError, UnicodeError))
    def unavailable(process: Process) -> str:
        if Invocation.capture(process) == probe:
            code = status
        else:
            assert process.arguments == install
            code = 23
        stopped = Exited(
            argv=process.arguments, status=code, stdout=b"\xff", stderr=b""
        )
        return process.checked_output(stopped)

    indexer = amend(_indexer(tmp_path), to(ProcessIndexer, start=unavailable))
    files = index_builds.files(tmp_path)
    view = index_builds.build(
        files,
        BuildRequest(root=root, plan=chosen, indexer=indexer),
        snapshot=index_builds.no_sources,
    )
    assert view is not None
    assert view.state.failure == IndexFailure(
        stage=IndexStage.PREPARATION, status=expected
    )
    reopened = index_builds.files(tmp_path)
    assert reopened.view().state.failure == view.state.failure
    assert files.built() is None


@pytest.mark.parametrize(
    "components",
    FrozenList(
        "",
        "rustc-host\ncargo-host\nrust-std-host\nrust-analyzer-host",
        "rustc-host\ncargo-host\nrust-std-host\nrust-src",
        "rustc-host\ncargo-host\nrust-std-other\nrust-analyzer-host\nrust-src",
    ),
)
def test_incomplete_rust_components_require_the_pinned_install(
    tmp_path: Path,
    components: str,
) -> None:
    root = index_builds.project(tmp_path)
    chosen = detected(FrozenList("Cargo.toml"), project="app")
    install = index_builds.process(
        root,
        "rustup",
        "toolchain",
        "install",
        "1.100.0",
        "--profile",
        "minimal",
        "--component",
        "rust-analyzer",
        "--component",
        "rust-src",
        "--no-self-update",
    )
    starter = index_builds.starter(
        tmp_path,
        FrozenOrderedDict(
            (_rust_probe(root), Reply(stdout=components)), (install, Reply())
        ),
    )
    indexer = _indexer(tmp_path, starter)
    assert (indexer.prepare(root, plan=chosen) > run) == Ok(NO_ENVIRONMENT)
    assert index_builds.all_started(starter)


@pytest.mark.parametrize(
    "version",
    FrozenList("1.100.0 (0ef1bc3 2026-11-09)", "1.100.0 (unrecognized)"),
)
def test_rust_analyzer_indexes_only_with_the_pinned_release(
    tmp_path: Path,
    version: str,
) -> None:
    root = index_builds.project(tmp_path)
    rust = index(doc("src/lib.rs"))
    chosen = detected(FrozenList("Cargo.toml"), project="app")
    installed = (
        "rustc-host\ncargo-host\nrust-std-host\nrust-analyzer-host\nrust-src\n"
    )
    starter = index_builds.starter(
        tmp_path,
        FrozenOrderedDict(
            (_rust_probe(root), Reply(stdout=installed)),
            (
                index_builds.process(
                    root,
                    "rustup",
                    "run",
                    "1.100.0",
                    "rust-analyzer",
                    "--version",
                    output="CAPTURE",
                ),
                Reply(stdout=f"rust-analyzer {version}\n"),
            ),
            (
                index_builds.process(
                    root,
                    "rustup",
                    "run",
                    "1.100.0",
                    "rust-analyzer",
                    "scip",
                    ".",
                    OUTPUT,
                    index_builds.part(0),
                ),
                Reply(output=rust),
            ),
        ),
    )
    if version == "1.100.0 (0ef1bc3 2026-11-09)":
        assert _built(tmp_path, root, chosen, starter) == rust
        return
    files = index_builds.files(tmp_path)
    view = index_builds.build(
        files,
        BuildRequest(
            root=root, plan=chosen, indexer=_indexer(tmp_path, starter)
        ),
        snapshot=index_builds.no_sources,
    )
    build = index_builds.outcome(view)
    assert isinstance(
        build,
        FailedBuild,
    )
    assert view is not None
    assert view.state.failure == IndexFailure(
        stage=IndexStage.VERSION, indexer=RUST_ANALYZER
    )
    assert files.built() is None


def _indexer(
    tmp_path: Path,
    start: FakeStarter | None = None,
) -> ProcessIndexer:
    return ProcessIndexer(
        installs=SharedInstalls(path=tmp_path / "shared", install=_installed),
        workdir=tmp_path / "work",
        version=VERSION,
        environment=IN_VENV,
        start=start or index_builds.starter(tmp_path),
    )


def _installed(spec: IndexerPin, into: Path) -> Effect[None]:
    _ = (spec, into)
    return settled(Ok(None))


def test_a_build_joins_each_command_part_into_the_index(tmp_path: Path) -> None:
    files = index_builds.files(tmp_path)
    root = index_builds.project(tmp_path)
    starter = index_builds.starter(
        tmp_path,
        FrozenOrderedDict(
            (index_builds.process(root, "setup", "--fast"), Reply()),
            (
                index_builds.process(
                    root, "first", "app", OUTPUT, index_builds.part(0)
                ),
                Reply(output=ONE),
            ),
            (
                index_builds.process(
                    root, "second", OUTPUT, index_builds.part(1)
                ),
                Reply(output=TWO),
            ),
        ),
    )
    view = index_builds.build(
        files,
        BuildRequest(
            root=root,
            plan=index_builds.plan(
                "first {project} --output {output}",
                "second --output {output}",
                setup=("setup --fast",),
            ),
            indexer=_indexer(tmp_path, starter),
        ),
        snapshot=index_builds.no_sources,
    )
    meta = index_builds.outcome(view)
    assert meta is not None
    assert files.built() == meta
    assert index_builds.published(files).read_bytes() == ONE + TWO
    assert index_builds.all_started(starter)
    assert sorted(path.name for path in files.store.path.parent.iterdir()) == [
        "index.scip.analyses-v5",
        "index.scip.lock",
    ]
    assert not busy(files)


def test_a_build_links_the_checkout_beside_its_python_environment(
    tmp_path: Path,
) -> None:
    files = index_builds.files(tmp_path)
    root = index_builds.project(tmp_path)
    work = (tmp_path / "work").resolve()
    environment = PythonEnvironment(
        paths=FrozenList(
            PythonSearchPath(f"{root.resolve()}/src"),
            PythonSearchPath("/elsewhere"),
        ),
        packages=FrozenList(
            Package(
                name="dep",
                version="1.0",
                files=FrozenList(DistributionFile("dep.py")),
            )
        ),
    )
    starter = index_builds.starter(
        tmp_path,
        FrozenOrderedDict(
            (
                index_builds.process(root, "environment", output="CAPTURE"),
                Reply(stdout=raised(ENVIRONMENT.render(environment))),
            ),
            (
                index_builds.process(
                    root, "index", str(work), OUTPUT, index_builds.part(0)
                ),
                Reply(output=b"index"),
            ),
        ),
    )
    chosen = IndexPlan(
        project="app",
        setup=FrozenList(),
        commands=FrozenList("index {workdir} --output {output}"),
        environment="environment",
        python_roots=FrozenList(repo_path("custom"), repo_path("custom")),
        python_files=FrozenList(
            PythonSourcePath("src/a.py"),
            PythonSourcePath(".github/tools/bootstrap.py"),
        ),
        tsconfig=None,
    )
    _ = index_builds.build(
        files,
        BuildRequest(
            root=root, plan=chosen, indexer=_indexer(tmp_path, starter)
        ),
        snapshot=index_builds.no_sources,
    )
    assert index_builds.all_started(starter)
    assert (work / "checkout").resolve() == root.resolve()
    config = (work / "pyrightconfig.json").read_text()
    assert raised(CONFIG.parse(config)) == PyrightFile(
        python_version="3.12",
        include=FrozenList(
            "checkout/src/a.py", "checkout/.github/tools/bootstrap.py"
        ),
        exclude=FrozenList("**/__pycache__", "**/node_modules"),
        extra_paths=FrozenList(
            PythonSearchPath("checkout/custom"),
            PythonSearchPath("checkout"),
            PythonSearchPath("checkout/src"),
        ),
    )
    packages = (work / "environment.json").read_text()
    assert raised(PACKAGES.parse(packages)) == environment.packages


def test_search_path_changes_rebuild_even_without_mounted_dependencies(
    tmp_path: Path,
) -> None:
    files = index_builds.files(tmp_path)
    root = index_builds.project(tmp_path)
    chosen = amend(
        index_builds.plan("index --output {output}"),
        to(IndexPlan, environment="environment"),
    )
    for directory, data in (("first", ONE), ("second", TWO)):
        environment = PythonEnvironment(
            paths=FrozenList(PythonSearchPath(str(root / directory))),
            packages=FrozenList(),
        )
        starter = index_builds.starter(
            tmp_path,
            FrozenOrderedDict(
                (
                    index_builds.process(root, "environment", output="CAPTURE"),
                    Reply(stdout=raised(ENVIRONMENT.render(environment))),
                ),
                (
                    index_builds.process(
                        root, "index", OUTPUT, index_builds.part(0)
                    ),
                    Reply(output=data),
                ),
            ),
        )
        _ = index_builds.build(
            files,
            BuildRequest(
                root=root, plan=chosen, indexer=_indexer(tmp_path, starter)
            ),
            snapshot=index_builds.no_sources,
        )
        assert index_builds.published(files).read_bytes() == data


def test_an_empty_index_plan_records_an_empty_index_without_starting_a_tool(
    tmp_path: Path,
) -> None:
    files = index_builds.files(tmp_path)
    starter = index_builds.starter(tmp_path)
    view = index_builds.build(
        files,
        BuildRequest(
            root=index_builds.project(tmp_path),
            plan=index_builds.plan(setup=("setup",)),
            indexer=_indexer(tmp_path, starter),
        ),
        snapshot=index_builds.no_sources,
    )
    built = index_builds.outcome(view)
    assert built == files.built()
    assert built is not None
    assert not starter.journal.exists()
    assert index_builds.published(files).read_bytes() == b""


@blocking.step(catching=OSError)
def _failing(process: Command) -> str:
    program, *_ = process.arguments
    if target := index_builds.output(process.arguments):
        _ = target.write_bytes(b"incomplete")
    raise ChildProcessError(program)


def _failing_indexer(tmp_path: Path) -> ProcessIndexer:
    return ProcessIndexer(
        installs=SharedInstalls(path=tmp_path / "shared", install=_installed),
        workdir=tmp_path / "work",
        version=VERSION,
        environment=IN_VENV,
        start=_failing,
    )


def test_a_failing_command_records_the_failed_build(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    files = index_builds.files(tmp_path)
    view = index_builds.build(
        files,
        BuildRequest(
            root=index_builds.project(tmp_path),
            plan=index_builds.plan("false"),
            indexer=_failing_indexer(tmp_path),
        ),
        snapshot=index_builds.no_sources,
    )
    failed = index_builds.outcome(view)
    assert failed == FailedBuild(commit="abc", commands=FrozenList("false"))
    assert view is not None
    assert view.state.failure == IndexFailure(stage=IndexStage.COMMAND)
    assert caplog.messages == [
        "compiler indexing failed during indexer execution"
    ]
    assert files.view().state.failure == view.state.failure
    assert files.last_build() == failed
    assert files.built() is None
    _ = files.store.failure_path.write_bytes(b"broken")
    damaged = files.view()
    assert damaged.state.failure is None
    assert damaged.state.last == failed
    assert damaged.state.built is None
    _ = files.store.inputs_path.write_bytes(b"broken")
    assert files.view().state.failed_inputs is None
    assert files.last_build() == failed


def test_a_mixed_build_reports_which_indexer_exited(tmp_path: Path) -> None:
    root = index_builds.project(tmp_path)
    chosen = detected(FrozenList("a.py", "app.ts", "src/lib.rs"), project="app")
    inputs = amend(chosen, to(IndexPlan, setup=FrozenList()))

    @blocking.step(catching=SubprocessError)
    def stop_after_python(process: Process) -> str:
        if "index" in process.arguments and "--cwd" in process.arguments:
            target = index_builds.output(process.arguments)
            assert target is not None
            _ = target.write_bytes(ONE)
            return ""
        command, *_ = process.arguments
        assert "scip-typescript" in command
        exited = Exited(
            argv=process.arguments, status=-9, stdout=b"", stderr=b""
        )
        return process.checked_output(exited)

    runner = amend(
        _indexer(tmp_path), to(ProcessIndexer, start=stop_after_python)
    )
    files = index_builds.files(tmp_path)
    view = index_builds.build(
        files,
        BuildRequest(root=root, plan=inputs, indexer=runner),
        snapshot=index_builds.no_sources,
    )
    assert view is not None
    problem = IndexFailure(
        stage=IndexStage.COMMAND, status=-9, indexer=SCIP_TYPESCRIPT
    )
    assert view.state.failure == problem
    assert files.view().state.failure == problem
    assert str(problem) == (
        "compiler indexing failed during indexer execution for "
        "@sourcegraph/scip-typescript@0.6.2 (signal 9)"
    )
    assert files.built() is None


def test_a_failure_report_is_bound_to_one_catalog_write(tmp_path: Path) -> None:
    files = index_builds.files(tmp_path)
    _ = index_builds.build(
        files,
        BuildRequest(
            root=index_builds.project(tmp_path),
            plan=index_builds.plan("false"),
            indexer=_failing_indexer(tmp_path),
        ),
        snapshot=index_builds.no_sources,
    )
    original = files.view()
    assert original.state.failure is not None
    assert files.status().last_error == str(original.state.failure)
    assert original.state.failed_inputs is not None
    path = files.store.catalog_path
    copy = path.with_suffix(".copy")
    _ = copy.write_bytes(path.read_bytes())
    _ = copy.replace(path)
    assert original.superseded()
    reopened = files.view()
    assert reopened.state.last == original.state.last
    assert reopened.state.failure is None
    assert files.status().last_error is None
    assert reopened.state.failed_inputs is None


def _active(files: IndexFiles) -> str:
    status = files.status()
    assert status.activity is not None
    assert status.activity.started_at > 0
    return status.activity.stage


@blocking.step
def _started_rust(
    process: Process,
    *,
    reader: IndexFiles,
    other: int,
) -> str:
    with pytest.raises(BlockingIOError):
        flock(other, LOCK_EX | LOCK_NB)
    assert _active(reader) == "Running rust-analyzer"
    if "--version" in process.arguments:
        return f"{RUST_ANALYZER.name} {RUST_ANALYZER.version}"
    target = index_builds.output(process.arguments)
    assert target is not None
    _ = target.write_bytes(ONE)
    return ""


def test_a_cold_claim_waits_only_for_the_shared_rust_invocation(
    tmp_path: Path,
) -> None:
    files = index_builds.files(tmp_path)
    reader = index_builds.files(tmp_path)
    assert reader.status() == IndexStatus()
    assert not files.store.monitor.path.exists()
    lock = tmp_path / "compiler.lock"
    with lock.open("ab") as other:
        flock(other, LOCK_EX)

        def progress(message: str) -> None:
            assert _active(reader) == message
            if message.startswith("Waiting"):
                flock(other, LOCK_UN)

        descriptor = other.fileno()
        runner = amend(
            _indexer(tmp_path),
            to(
                ProcessIndexer,
                policy=IndexPolicy.CLAIM,
                claim_lock=lock,
                start=partial(_started_rust, reader=reader, other=descriptor),
            ),
        )
        with observing(IndexProgress(send=progress, check=_continue)):
            view = index_builds.build(
                files,
                BuildRequest(
                    root=index_builds.project(tmp_path),
                    plan=index_builds.plan(RUST_SCIP),
                    indexer=runner,
                ),
                snapshot=index_builds.no_sources,
            )
        flock(other, LOCK_EX | LOCK_NB)
    assert view is not None
    assert view.state.failure is None
    assert reader.status().last_generation
    assert reader.status().activity is None


def _continue() -> None:
    return


def test_an_unwritable_status_file_cannot_break_an_index_build(
    tmp_path: Path,
) -> None:
    files = index_builds.files(tmp_path)
    files.store.monitor.path.mkdir()
    runner = amend(
        _indexer(tmp_path), to(ProcessIndexer, policy=IndexPolicy.CLAIM)
    )
    view = index_builds.build(
        files,
        BuildRequest(
            root=index_builds.project(tmp_path),
            plan=index_builds.plan(),
            indexer=runner,
        ),
        snapshot=index_builds.no_sources,
    )
    assert view is not None
    assert view.state.failure is None
    assert files.status().activity is None
    assert files.status().last_generation


def test_a_cancelled_waiter_cannot_run_or_record_an_index_failure(
    tmp_path: Path,
) -> None:
    files = index_builds.files(tmp_path)
    lock = tmp_path / "compiler.lock"
    runner = amend(
        _indexer(tmp_path),
        to(ProcessIndexer, policy=IndexPolicy.CLAIM, claim_lock=lock),
    )
    with lock.open("ab") as other:
        flock(other, LOCK_EX)
        cancelled_at = CallLog()

        def cancel(message: str) -> None:
            if message.startswith("Waiting"):
                cancelled_at.add("cancelled")

        def cancelled() -> None:
            if cancelled_at.calls:
                raise CancelledError

        progress = IndexProgress(send=cancel, check=cancelled)
        with observing(progress), pytest.raises(CancelledError):
            _ = index_builds.build(
                files,
                BuildRequest(
                    root=index_builds.project(tmp_path),
                    plan=index_builds.plan(RUST_SCIP),
                    indexer=runner,
                ),
                snapshot=index_builds.no_sources,
            )
        assert not busy(files)
    assert files.status() == IndexStatus()
    assert not files.store.catalog_path.exists()


def test_an_interrupted_build_discards_parts_and_keeps_the_published_index(
    tmp_path: Path,
) -> None:
    files = index_builds.files(tmp_path)
    _ = index_builds.publish(files, ONE)
    view = index_builds.build(
        files,
        BuildRequest(
            root=index_builds.project(tmp_path),
            plan=index_builds.plan("index --output {output}"),
            indexer=_failing_indexer(tmp_path),
        ),
        snapshot=index_builds.no_sources,
    )
    failed = index_builds.outcome(view)
    assert isinstance(failed, FailedBuild)
    assert view is not None
    assert view.state.built is not None
    assert view.state.failure is not None
    assert files.view().state.failure is None
    assert index_builds.published(files).read_bytes() == ONE
    assert sorted(files.store.path.parent.iterdir()) == sorted((
        files.store.directory,
        files.store.lock_path,
    ))


def test_a_build_after_a_failure_clears_it(tmp_path: Path) -> None:
    files = index_builds.files(tmp_path)
    root = index_builds.project(tmp_path)
    _ = index_builds.build(
        files,
        BuildRequest(
            root=root,
            plan=index_builds.plan("false"),
            indexer=_failing_indexer(tmp_path),
        ),
        snapshot=index_builds.no_sources,
    )
    starter = index_builds.starter(
        tmp_path,
        FrozenOrderedDict((
            index_builds.process(root, "index", OUTPUT, index_builds.part(0)),
            (Reply(output=ONE)),
        )),
    )
    view = index_builds.build(
        files,
        BuildRequest(
            root=root,
            plan=index_builds.plan("index --output {output}"),
            indexer=_indexer(tmp_path, starter),
        ),
        snapshot=index_builds.no_sources,
    )
    meta = index_builds.outcome(view)
    assert files.last_build() == meta == files.built()
    assert files.store.catalog().failed is None
    assert not files.store.failure_path.exists()
    assert not files.store.inputs_path.exists()
    assert view is not None
    assert view.state.failure is None


def test_an_incomplete_project_cannot_inherit_a_previous_runtime_proof(
    tmp_path: Path,
) -> None:
    previously = projections.both(tmp_path)
    taken = previously.inputs.captured
    names = FrozenList(*taken.sources, *taken.settings)
    plan = detected(names, project="sample")
    indexer = ProcessIndexer.beside(
        tmp_path / "graph.db",
        installs=tmp_path / "tools",
        venv=tmp_path / "venv",
    )
    reused = amend(
        indexer,
        to(ProcessIndexer, policy=IndexPolicy.LOCAL, projection=previously),
    )
    (previously.root / "extra.json").touch()
    scoping = reused.scoped(
        previously.root, plan=plan, taken=taken, environment=NO_ENVIRONMENT
    )
    current = raised(scoping > run)
    assert current.projection is None
    proving = current.projected_inputs(plan, environment=NO_ENVIRONMENT)
    assert not raised(proving > run)


MAIN: Final = "main.rs"
LIB: Final = "lib.rs"
ORIGINAL: Final = index(doc(MAIN), doc(LIB))


def _rust_reply(process: Process, *, data: bytes) -> str:
    if "--version" in process.arguments:
        return f"{RUST_ANALYZER.name} {RUST_ANALYZER.version}"
    output = index_builds.output(process.arguments)
    assert output is not None
    _ = output.write_bytes(data)
    return ""


_rust_output: Final = blocking.step(_rust_reply)
QUEUED: Final = "pub fn run() -> usize { 1 }\n"
EDITED: Final = QUEUED.replace("1", "2")


QUEUED_INDEX: Final = index(doc(LIB, RUST_RUN))


def _queued_worker(
    root: Path,
    *,
    observed: CallLog,
    data: bytes = QUEUED_INDEX,
) -> Librarian:
    init(root)
    write_file(
        root, "Cargo.toml", '[package]\nname = "sample"\nversion = "0.1.0"\n'
    )
    write_file(root, LIB, QUEUED)
    stage(root)
    commit(root, "sample")
    worker = Librarian.at(root, environment=FrozenOrderedDict[str, str]())
    assert worker is not None
    assert isinstance(worker.indexer, ProcessIndexer)

    @blocking.step
    def start(process: Process) -> str:
        if process.arguments == RUST_COMPONENTS:
            observed.add("prepare")
            return "rustc-host\ncargo-host\nrust-std-host\nrust-analyzer-host\nrust-src"
        if "scip" in process.arguments:
            observed.add("scip", (process.cwd / LIB).read_text())
        return _rust_reply(process, data=data)

    return amend(
        worker,
        to(
            Librarian,
            indexer=amend(worker.indexer, to(ProcessIndexer, start=start)),
        ),
    )


TARGET: Final = symbol("lib.rs::run")
AGENT_A: Final = AgentName("a")
AGENT_B: Final = AgentName("b")


def _index_files(server: Librarian) -> IndexFiles:
    assert isinstance(server.index, IndexFiles)
    return server.index


def _waiting(
    request: Analysis,
    *,
    compiler_lock: Path | None,
) -> IndexPending:
    _ = request
    assert compiler_lock is not None
    return IndexPending(activity="Waiting for rust-analyzer")


def _queued(root: Path) -> Librarian:
    worker = _queued_worker(root, observed=CallLog())
    return amend(
        worker,
        to(
            Librarian,
            claim_worker=_waiting,
            claim_policy=ClaimPolicy.WARN_ON_RUST_GAPS,
        ),
    )


def test_only_an_active_first_rust_index_allows_a_warned_hold(
    tmp_path: Path,
) -> None:
    server = _queued(tmp_path)
    idle = claim(server, "a", Aspect.BODY, TARGET)
    assert idle.pending
    assert not idle.granted
    assert not server.held(AGENT_A)


def _linked_queue(root: Path, name: str) -> Librarian:
    linked = root.parent / name
    add_worktree(root, name, linked)
    server = Librarian.at(linked, environment=FrozenOrderedDict[str, str]())
    assert server is not None
    return amend(
        server,
        to(
            Librarian,
            claim_worker=_waiting,
            claim_policy=ClaimPolicy.WARN_ON_RUST_GAPS,
        ),
    )


def _source_store(server: Librarian) -> GraphStore:
    assert isinstance(server.graph, GraphStore)
    return server.graph


@contextmanager
def _linked_queues(tmp_path: Path) -> Generator[tuple[Librarian, Librarian]]:
    root = tmp_path / "root"
    _ = _queued(root)
    one = _linked_queue(root, "one")
    two = _linked_queue(root, "two")
    with (
        project_graphs(),
        recording(_index_files(one).store.monitor),
        recording(_index_files(two).store.monitor),
    ):
        yield one, two


def test_linked_first_claims_can_read_one_graph_and_keep_separate_owners(
    tmp_path: Path,
) -> None:
    with _linked_queues(tmp_path) as (one, two):
        first = claim(one, "a", Aspect.BODY, TARGET)
        assert first.warning
        [mine] = first.granted
        conflict = claim(two, "b", Aspect.SIGNATURE, TARGET)
        assert conflict.conflicts
        assert not conflict.granted
        assert one.release(AGENT_A) == 1
        second = claim(two, "b", Aspect.BODY, TARGET)
        assert second.warning == first.warning
        [other] = second.granted
        assert other.terms == mine.terms
        assert other.worktree != mine.worktree
        assert second.tests == first.tests
        assert not _source_store(two).synced().files
        assert not _source_store(two).nodes.exists()
        assert raised(two.index_status() > run).last_generation is None
        assert two.release(AGENT_B) == 1


def test_a_refresh_that_fails_in_a_step_releases_the_graph(
    tmp_path: Path,
) -> None:
    worktree = FakeWorktree(tmp_path, billing_workspace.FILES)
    server = amend(
        billing_workspace.librarian(worktree),
        to(Librarian, graph=GraphStore.open(tmp_path / "graph.db")),
    )

    def broken(names: OrderedSequence[str]) -> None:
        if billing_workspace.P in names:
            raise RuntimeError

    worktree.before_contents = broken
    with pytest.raises(RuntimeError):
        _ = server.refresh()
    worktree.before_contents = None
    assert server.refresh().files.parsed


def test_linked_worktrees_share_parses_when_they_refresh(
    tmp_path: Path,
) -> None:
    with _linked_queues(tmp_path) as (one, two):
        assert one.refresh().files.parsed
        assert not two.refresh().files.parsed


def _opened_graph(one: Librarian) -> Path:
    assert claim(one, "a", Aspect.BODY, TARGET).ok
    assert one.release(AGENT_A) == 1
    return _source_store(one).path


def test_a_linked_first_claim_ignores_a_changed_graph_at_the_same_path(
    tmp_path: Path,
) -> None:
    with _linked_queues(tmp_path) as (one, two):
        path = _opened_graph(one)
        with closing(connect(path)) as db, db:
            _ = db.execute("DELETE FROM graph_symbols")
        assert claim(two, "b", Aspect.BODY, TARGET).ok
        assert _source_store(two).synced().files
        assert two.release(AGENT_B) == 1


def test_a_missing_linked_graph_is_left_alone_and_rebuilt_locally(
    tmp_path: Path,
) -> None:
    with _linked_queues(tmp_path) as (one, two):
        path = _opened_graph(one)
        path.unlink()
        assert claim(two, "b", Aspect.BODY, TARGET).ok
        assert _source_store(two).synced().files
        assert not path.exists()
        assert two.release(AGENT_B) == 1


@pytest.mark.parametrize("file_name", FrozenList(LIB, "untracked.rs"))
def test_an_edit_while_the_linked_graph_opens_blocks_the_hold(
    tmp_path: Path,
    file_name: str,
) -> None:
    with _linked_queues(tmp_path) as (one, two):
        _ = _opened_graph(one)

        def edit(message: str) -> None:
            if message.startswith("Using the matching source graph"):
                write_file(two.checkout.root, file_name, EDITED)

        with tracking(edit):
            stale = claim(two, "b", Aspect.BODY, TARGET)
        assert stale.error
        assert not two.held(AGENT_B)
        assert not _source_store(two).synced().files
        assert claim(two, "b", Aspect.BODY, TARGET).ok
        assert _source_store(two).synced().files
        assert two.release(AGENT_B) == 1


def test_a_linked_graph_does_not_hide_a_changed_local_index(
    tmp_path: Path,
) -> None:
    with _linked_queues(tmp_path) as (one, two):
        _ = _opened_graph(one)
        local = _source_store(two)

        def published(message: str) -> None:
            if message.startswith("Using the matching source graph"):
                with closing(connect(local.path)) as db, db:
                    _ = db.execute(
                        "INSERT INTO graph_meta VALUES ('stamp', 'new-index')"
                    )

        with tracking(published):
            result = claim(two, "b", Aspect.BODY, TARGET)
        assert not result.granted
        assert not two.held(AGENT_B)
        assert local.index_stamp() == "new-index"


def test_a_pending_hold_renews_and_protects_writes(tmp_path: Path) -> None:
    server = _queued(tmp_path)
    with recording(_index_files(server).store.monitor):
        first = claim(server, "a", Aspect.BODY, TARGET)
        assert first.ok
        assert first.pending is None
        assert first.warning
        assert "pending" in first.warning
        assert server.renew(AGENT_A) == 1
        [held] = server.held(AGENT_A)
        assert held.warning == first.warning
        conflict = claim(server, "b", Aspect.SIGNATURE, TARGET)
        assert conflict.conflicts
        assert not conflict.granted
        assert server.release(AGENT_A) == 1
        assert not claim(server, "b", Aspect.BODY, symbol("lib.rs::absent")).ok
        assert not server.held(AGENT_B)


def test_rust_macro_release_keeps_the_body_until_the_last_definition(
    tmp_path: Path,
) -> None:
    server = _queued(tmp_path)
    write_file(
        tmp_path,
        LIB,
        """\
mod local {
    macro_rules! one { () => { 1 }; }
    macro_rules! two { () => { 2 }; }
}
""",
    )
    one = symbol("lib.rs::local.one!")
    two = symbol("lib.rs::local.two!")
    scope = symbol("lib.rs::local")
    with recording(_index_files(server).store.monitor):
        result = claim(server, "a", Aspect.SIGNATURE, one, two)
        assert result.granted
        assert server.release(AGENT_A, symbols=(scope,)) == 0
        assert server.release(AGENT_A, symbols=(one,)) == 1
        assert claim(server, "b", Aspect.BODY, scope).conflicts
        assert server.release(AGENT_A, symbols=(two,)) == 1
        assert not server.held(AGENT_A)
        assert claim(server, "b", Aspect.BODY, scope).granted


def test_rust_macro_holds_survive_release_of_an_independent_body_hold(
    tmp_path: Path,
) -> None:
    server = _queued(tmp_path)
    write_file(tmp_path, LIB, "macro_rules! one { () => { 1 }; }\n")
    scope = symbol("lib.rs::<toplevel>")
    name = symbol("lib.rs::one!")
    with recording(_index_files(server).store.monitor):
        assert claim(server, "a", Aspect.BODY, scope).granted
        assert claim(server, "a", Aspect.SIGNATURE, name).granted
        assert server.release(AGENT_A, symbols=(scope,)) == 1
        assert claim(server, "b", Aspect.BODY, scope).conflicts
        assert server.release(AGENT_A, symbols=(name,)) == 1
        assert not server.held(AGENT_A)


def test_a_stale_graph_never_authorizes_a_pending_hold(tmp_path: Path) -> None:
    server = _queued(tmp_path)
    assert isinstance(server.prepare_claim_graph(), PreparedGraph)
    current = claim(server, "b", Aspect.BODY, TARGET)
    assert current.ok
    assert current.warning is None
    assert server.release(AGENT_B) == 1
    write_file(tmp_path, LIB, EDITED)
    with recording(_index_files(server).store.monitor):
        stale = claim(server, "a", Aspect.BODY, TARGET)
    assert stale.pending
    assert not stale.warning
    assert not server.held(AGENT_A)


def _partial_rust(tmp_path: Path, *, file_name: str) -> Librarian:
    worker = _queued_worker(tmp_path, observed=CallLog())
    inactive = (
        '#[cfg(feature = "optional")]\npub fn spare() -> usize { run() }\n'
    )
    write_file(
        tmp_path, file_name, QUEUED + inactive if file_name == LIB else inactive
    )
    stage(tmp_path)
    assert isinstance(worker.prepare_claim_graph(), PreparedGraph)
    spare = symbol(f"{file_name}::spare")
    denied = claim(worker, "a", Aspect.BODY, spare)
    assert denied.error
    assert str(spare) in denied.error
    assert not worker.held(AGENT_A)
    return amend(
        worker, to(Librarian, claim_policy=ClaimPolicy.WARN_ON_RUST_GAPS)
    )


@pytest.mark.parametrize("file_name", FrozenList(LIB, "orphan.rs"))
def test_uncovered_rust_calls_still_protect_both_claim_directions(
    tmp_path: Path,
    file_name: str,
) -> None:
    server = _partial_rust(tmp_path, file_name=file_name)
    spare = symbol(f"{file_name}::spare")
    first = claim(server, "a", Aspect.BODY, spare)
    assert first.warning
    assert str(spare) in first.warning
    [held] = server.held(AGENT_A)
    assert held.warning == first.warning
    [edge] = server.graph.edges_from(spare)
    assert edge.dst == TARGET
    assert edge.evidence is Evidence.NAME
    assert edge in server.graph.edges_to(TARGET)
    assert claim(server, "b", Aspect.SIGNATURE, TARGET).conflicts
    assert server.release(AGENT_A) == 1
    precise = claim(server, "b", Aspect.SIGNATURE, TARGET)
    assert precise.ok
    assert not precise.warning
    assert claim(server, "a", Aspect.BODY, spare).conflicts
    assert not server.held(AGENT_A)


def _macro_worker(tmp_path: Path) -> Librarian:
    namespace = "rust-analyzer cargo sample 0.1.0 "
    macro = namespace + "run!"
    sample = doc(
        LIB,
        RUST_RUN,
        occ(
            macro,
            Range(line=1, start=13, end=16),
            role=OccurrenceRole.DEFINITION,
        ),
        occ(
            namespace + "active().",
            Range(line=3, start=7, end=13),
            role=OccurrenceRole.DEFINITION,
        ),
        occ(macro, Range(line=3, start=27, end=32)),
        occ(namespace + "run().", Range(line=5, start=26, end=29)),
    )
    worker = _queued_worker(tmp_path, observed=CallLog(), data=index(sample))
    write_file(
        tmp_path,
        LIB,
        QUEUED
        + """\
macro_rules! run { () => { 2 }; }
use run as alias;
pub fn active() -> usize { alias!() }
#[cfg(any())]
pub fn spare() -> usize { run!() }
""",
    )
    assert isinstance(worker.prepare_claim_graph(), PreparedGraph)
    return worker


def test_rust_macro_targets_protect_aliases_without_certifying_expansion(
    tmp_path: Path,
) -> None:
    worker = _macro_worker(tmp_path)
    name = symbol("lib.rs::run!")
    active = symbol("lib.rs::active")
    spare = symbol("lib.rs::spare")
    [edge] = worker.graph.edges_from(active)
    assert edge.dst == name
    assert edge.evidence is Evidence.SCIP
    denied = claim(worker, "a", Aspect.SIGNATURE, name)
    assert denied.error
    assert "generated" in denied.error
    server = amend(
        worker, to(Librarian, claim_policy=ClaimPolicy.WARN_ON_RUST_GAPS)
    )
    hold = claim(server, "a", Aspect.SIGNATURE, name)
    assert hold.granted
    assert hold.warning
    assert "generated" in hold.warning
    assert claim(server, "b", Aspect.BODY, active).conflicts
    assert claim(server, "b", Aspect.BODY, spare).conflicts
    assert server.release(AGENT_A) == 1
    assert claim(server, "a", Aspect.SIGNATURE, TARGET).granted
    assert claim(server, "b", Aspect.BODY, spare).granted


def test_a_rust_diagnostic_preserves_positive_alias_conflicts(
    tmp_path: Path,
) -> None:
    diagnostic = field_bytes(6, field_int(1, 1))
    reference = occ(
        "rust-analyzer cargo sample 0.1.0 run().",
        Range(line=1, start=26, end=30),
    )
    data = index(doc(LIB, RUST_RUN, reference + diagnostic))
    worker = _queued_worker(tmp_path, observed=CallLog(), data=data)
    write_file(
        tmp_path,
        LIB,
        QUEUED + "pub fn spare() -> usize { call() }\nuse run as call;\n",
    )
    assert isinstance(worker.prepare_claim_graph(), PreparedGraph)
    server = amend(
        worker, to(Librarian, claim_policy=ClaimPolicy.WARN_ON_RUST_GAPS)
    )
    held = claim(server, "a", Aspect.SIGNATURE, TARGET)
    assert held.warning
    assert held.granted
    caller = symbol("lib.rs::spare")
    result = claim(server, "b", Aspect.BODY, caller)
    assert result.warning
    assert result.conflicts
    assert not result.granted


def _ambiguous_rust_alias(tmp_path: Path) -> Librarian:
    namespace = "rust-analyzer cargo sample 0.1.0 "
    caller = doc(
        "caller.rs",
        occ(
            namespace + "check().",
            Range(line=0, start=7, end=12),
            role=OccurrenceRole.DEFINITION,
        ),
        occ(namespace + "run().", Range(line=0, start=26, end=30)),
    )
    data = index(doc(LIB, RUST_RUN), doc("other.rs", RUST_RUN), caller)
    worker = _queued_worker(tmp_path, observed=CallLog(), data=data)
    write_file(tmp_path, "other.rs", QUEUED)
    write_file(
        tmp_path,
        "caller.rs",
        "pub fn check() -> usize { call() }\nuse run as call;\n",
    )
    stage(tmp_path)
    assert isinstance(worker.prepare_claim_graph(), PreparedGraph)
    return worker


def test_a_rust_alias_with_two_targets_protects_both_signatures(
    tmp_path: Path,
) -> None:
    worker = _ambiguous_rust_alias(tmp_path)
    check = symbol("caller.rs::check")
    assert claim(worker, "a", Aspect.BODY, check).error
    server = amend(
        worker, to(Librarian, claim_policy=ClaimPolicy.WARN_ON_RUST_GAPS)
    )
    for target in (TARGET, symbol("other.rs::run")):
        held = claim(server, "a", Aspect.SIGNATURE, target)
        assert held.granted
        assert not held.warning
        refused = claim(server, "b", Aspect.BODY, check)
        assert refused.warning
        assert refused.conflicts
        assert not refused.granted
        assert server.release(AGENT_A) == 1
    caller_hold = claim(server, "b", Aspect.BODY, check)
    assert caller_hold.granted
    assert caller_hold.warning
    for provider in (TARGET, symbol("other.rs::run")):
        assert claim(server, "a", Aspect.SIGNATURE, provider).conflicts
    assert not server.held(AGENT_A)
    assert server.release(AGENT_B) == 1


def test_a_damaged_catalog_is_not_a_pending_first_index(tmp_path: Path) -> None:
    server = _queued(tmp_path)
    with recording(_index_files(server).store.monitor):
        path = _index_files(server).store.catalog_path
        path.parent.mkdir(parents=True, exist_ok=True)
        _ = path.write_text("{")
        result = claim(server, "a", Aspect.BODY, TARGET)
    assert result.pending
    assert not result.granted
    assert not server.held(AGENT_A)


def test_a_missing_tracked_input_blocks_a_pending_claim(tmp_path: Path) -> None:
    server = _queued(tmp_path)
    write_file(tmp_path, "other.rs", QUEUED)
    stage(tmp_path)
    (tmp_path / "other.rs").unlink()
    with recording(_index_files(server).store.monitor):
        result = claim(server, "a", Aspect.BODY, TARGET)
    assert not result.granted
    assert result.error
    assert not server.held(AGENT_A)


def test_a_pending_index_cannot_hide_a_bad_installation(tmp_path: Path) -> None:
    server = _queued(tmp_path)
    write_file(tmp_path, "billing.py", BILLING)
    stage(tmp_path)
    info = settings_inputs.installed(tmp_path, "six", top_level="six\n")
    (info / "RECORD").unlink()
    with recording(_index_files(server).store.monitor):
        result = claim(server, "a", Aspect.BODY, TARGET)
    assert result.error == "could not validate the installed package metadata"
    assert not server.held(AGENT_A)


def test_publication_before_the_graph_write_reopens_the_compiler_result(
    tmp_path: Path,
) -> None:
    server = _queued(tmp_path)
    monitor = _index_files(server).store.monitor
    with ExitStack() as active:
        _ = active.enter_context(recording(monitor))

        def publish(message: str) -> None:
            if not message.startswith("Source-only claim"):
                return
            active.close()
            assert isinstance(server.prepare_claim_graph(), PreparedGraph)

        with tracking(publish):
            result = claim(server, "a", Aspect.BODY, TARGET)
    assert raised(server.index_status() > run).last_generation
    assert result.ok
    assert not result.warning
    assert server.held(AGENT_A) == result.granted


def test_a_host_shares_only_matching_tracked_parses_between_worktrees(
    tmp_path: Path,
) -> None:
    source = b"pub fn run() -> i32 { 1 }"
    path = "src/lib.rs"
    status = WorktreeStatus(
        tracked=FrozenOrderedSet(path),
        untracked=FrozenOrderedSet(),
        unchanged=FrozenOrderedDict((path, blob_id(source))),
    )

    def populate(
        name: str,
        *,
        data: bytes = source,
        state: WorktreeStatus = status,
        parser: Digest | None = None,
    ) -> int:
        graph = GraphStore.open(tmp_path / name)
        files = FrozenOrderedDict[str, bytes]((path, data))
        with updating(graph) as writer:
            current = (
                amend(writer, to(GraphUpdate, parser=parser))
                if parser
                else writer
            )
            result = current.store(
                present(files),
                read=partial(read_files, contents=files),
                status=state,
            )
        assert graph.index_stamp() is None
        assert not graph.is_exact(symbol("src/lib.rs::run"))
        return result.parsed

    with project_parses():
        assert populate("first.db") == 1
        assert populate("second.db") == 0
        assert populate("edited.db", data=source.replace(b"1", b"2")) == 1
        assert populate("parser.db", parser=Digest("replacement")) == 1
        private = WorktreeStatus(
            tracked=FrozenOrderedSet(),
            untracked=FrozenOrderedSet(path),
            unchanged=FrozenOrderedDict(),
        )
        assert populate("private.db", state=private) == 1
        assert populate("third.db") == 0

    assert populate("another-host.db") == 1


def _edit_while_waiting(
    worker: Librarian,
    edits: OrderedSequence[str],
) -> Preparation:
    assert isinstance(worker.indexer, ProcessIndexer)
    lock = worker.indexer.claim_lock
    assert lock is not None
    changes = iter(edits)
    with lock.open("ab") as other:
        flock(other, LOCK_EX)

        def progress(message: str) -> None:
            if (
                message.startswith("Refreshing compiler inputs")
                and len(edits) > 1
            ):
                flock(other, LOCK_EX | LOCK_NB)
            if not message.startswith("Waiting for rust-analyzer"):
                return
            write_file(worker.checkout.root, LIB, next(changes))
            flock(other, LOCK_UN)

        with observing(IndexProgress(send=progress, check=_continue)):
            prepared = worker.prepare_claim_graph()
        flock(other, LOCK_EX | LOCK_NB)
    assert next(changes, None) is None
    return prepared


@pytest.mark.parametrize(
    "edits", FrozenList((QUEUED,), (EDITED,), (EDITED, QUEUED))
)
def test_an_edit_while_queued_never_launches_rust_on_the_old_source(
    tmp_path: Path,
    edits: OrderedSequence[str],
) -> None:
    observed = CallLog()
    worker = _queued_worker(tmp_path, observed=observed)
    prepared = _edit_while_waiting(worker, edits)
    assert not worker.held(AgentName("a"))
    assert not raised(worker.index_status() > run).last_error
    if len(edits) > 1:
        assert prepared == IndexFailure(stage=IndexStage.INPUTS)
        assert raised(worker.index_status() > run) == IndexStatus()
        assert observed.calls == FrozenList(call("prepare"), call("prepare"))
        return
    assert isinstance(prepared, PreparedGraph)
    assert claim(worker, "a", Aspect.BODY, symbol("lib.rs::run")).ok
    [current] = edits
    preparations = (
        (call("prepare"),)
        if current == QUEUED
        else (call("prepare"), call("prepare"))
    )
    assert observed.calls == FrozenList(*preparations, call("scip", current))


def _rust_build(
    root: Path,
    *,
    edit: bytes,
    data: bytes = ORIGINAL,
    policy: IndexPolicy = IndexPolicy.CLAIM,
    shared: ClaimSources | None = None,
) -> IndexView:
    _ = (root / MAIN).write_bytes(edit)
    _ = (root / LIB).write_bytes(b"pub fn run() {}")
    runner = amend(
        _indexer(root),
        to(
            ProcessIndexer,
            start=partial(_rust_output, data=data),
            policy=policy,
        ),
    )
    files = amend(
        index_builds.files(root), to(IndexFiles, claim_sources=shared)
    )
    view = index_builds.build(
        files,
        BuildRequest(
            root=root, plan=index_builds.plan(RUST_SCIP), indexer=runner
        ),
        snapshot=partial(index_builds.taken, root, MAIN, LIB),
    )
    assert view is not None
    return view


def _decoded_paths(view: IndexView) -> OrderedSequence[str]:
    assert view.state.failure is None
    loaded = view.load()
    assert isinstance(loaded, IndexDocuments)
    return FrozenList.of(
        item.relative_path for item in loaded.parsed.documents.values()
    )


def _shared_sources(root: Path) -> ClaimSources:
    root.mkdir()
    graph = GraphStore.open(root / "graph.db")
    return ClaimSources(
        path=root.parent / "claim-sources.zst", nodes=graph.nodes, commit="abc"
    )


def _published_sources(root: Path) -> IndexView:
    shared = _shared_sources(root)
    view = _rust_build(root, edit=b"fn main() {}", shared=shared)
    assert _decoded_paths(view) == (MAIN, LIB)
    assert view.working
    graph = GraphStore.open(root / "graph.db")
    sources = index_builds.taken(root, MAIN, LIB).sources
    assert stored(graph, sources).parsed == len(sources)
    current = index_builds.files(root).store.current()
    assert current is not None
    raised(shared.save(current.stored))
    assert shared.path.is_file()
    return view


def _same_analysis(first: IndexView, second: IndexView) -> None:
    before = first.contents()
    after = second.contents()
    assert before.edges == after.edges
    prior = before.meta.revision
    current = after.meta.revision
    assert prior is not None
    assert current is not None
    assert prior.context.digest != current.context.digest
    context = amend(
        current.context, to(IndexContext, digest=prior.context.digest)
    )
    revision = amend(current, to(IndexRevision, context=context))
    assert before.meta == amend(
        after.meta, to(IndexMeta[Snapshot], revision=revision)
    )


def test_a_linked_claim_reuses_source_facts_after_its_own_index(
    tmp_path: Path,
) -> None:
    first = _published_sources(tmp_path / "first")
    root = tmp_path / "second"
    shared = _shared_sources(root)
    second = _rust_build(root, edit=b"fn main() {}", shared=shared)
    assert _decoded_paths(second) == (MAIN, LIB)
    assert first.state.stamp != second.state.stamp
    _same_analysis(first, second)
    assert not second.working
    graph = GraphStore.open(root / "graph.db")
    sources = index_builds.taken(root, MAIN, LIB).sources
    assert stored(graph, sources).parsed == 0
    original = GraphStore.open(tmp_path / "first" / "graph.db")
    assert graph.stored_symbols() == original.stored_symbols()


def test_shared_parses_cannot_supply_compiler_results(tmp_path: Path) -> None:
    _ = _published_sources(tmp_path / "first")
    root = tmp_path / "next"
    shared = _shared_sources(root)
    malformed = ORIGINAL + field_bytes(2, b"\xff")
    failed = _rust_build(
        root, edit=b"fn main() {}", data=malformed, shared=shared
    )
    assert failed.state.failure == IndexFailure(stage=IndexStage.OUTPUT)
    assert failed.state.built is None
    assert not shared.nodes.exists()


def test_shared_parses_require_clean_matching_claim_inputs(
    tmp_path: Path,
) -> None:
    _ = _published_sources(tmp_path / "first")
    root = tmp_path / "edit"
    changed = _rust_build(
        root, edit=b"fn main() { run(); }", shared=_shared_sources(root)
    )
    assert changed.working
    local = tmp_path / "local"
    regular = _rust_build(
        local,
        edit=b"fn main() {}",
        shared=_shared_sources(local),
        policy=IndexPolicy.LOCAL,
    )
    assert regular.working
    damaged = tmp_path / "damaged"
    cache = _shared_sources(damaged)
    _ = cache.path.write_bytes(cache.path.read_bytes()[:-1])
    rebuilt = _rust_build(damaged, edit=b"fn main() {}", shared=cache)
    assert _decoded_paths(rebuilt) == (MAIN, LIB)
    assert rebuilt.working
    assert not cache.nodes.exists()


def test_a_claim_rechecks_only_changed_documents_and_sources(
    tmp_path: Path,
) -> None:
    first = _rust_build(tmp_path, edit=b"fn main() {}")
    assert _decoded_paths(first) == (MAIN, LIB)
    edit = b"fn main() { run(); }"
    second = _rust_build(tmp_path, edit=edit)
    assert _decoded_paths(second) == (MAIN,)
    third = _rust_build(tmp_path, edit=edit + b"\n")
    assert _decoded_paths(third) == (MAIN,)
    symbol = field_bytes(2, b"new")
    changed = index(doc(MAIN), doc(LIB, symbol))
    fourth = _rust_build(tmp_path, edit=edit + b"\n\n", data=changed)
    assert _decoded_paths(fourth) == (MAIN, LIB)
    files = index_builds.files(tmp_path)
    _ = files.store.directory.rename(tmp_path / "prior")
    fresh = _rust_build(tmp_path, edit=edit, policy=IndexPolicy.LOCAL)
    assert _decoded_paths(fresh) == (MAIN, LIB)
    assert second.contents() == fresh.contents()


def test_retained_bytes_need_valid_positions_in_the_current_source(
    tmp_path: Path,
) -> None:
    first = _rust_build(tmp_path, edit=b"fn main() {}")
    assert _decoded_paths(first) == (MAIN, LIB)
    changed = _rust_build(tmp_path, edit="fn main() { let é = 0; }".encode())
    assert changed.state.failure == IndexFailure(stage=IndexStage.COLUMNS)
    assert changed.state.built == first.state.built


def test_an_unknown_or_damaged_document_proof_requires_fresh_validation(
    tmp_path: Path,
) -> None:
    first = _rust_build(tmp_path, edit=b"fn main() {}")
    assert _decoded_paths(first) == (MAIN, LIB)
    path = index_builds.published(index_builds.files(tmp_path))
    _ = path.with_suffix(PROOF_SUFFIX).write_bytes(b"{")
    assert _decoded_paths(
        _rust_build(tmp_path, edit=b"fn main() { run(); }")
    ) == (MAIN, LIB)
    local = _rust_build(
        tmp_path, edit=b"fn main() { run(); }\n", policy=IndexPolicy.LOCAL
    )
    assert _decoded_paths(local) == (MAIN, LIB)


def test_new_compiler_errors_cannot_inherit_a_clean_document(
    tmp_path: Path,
) -> None:
    first = _rust_build(tmp_path, edit=b"fn main() {}")
    assert _decoded_paths(first) == (MAIN, LIB)
    diagnostic = field_bytes(6, field_int(1, 1))
    data = index(doc(MAIN), doc(LIB, diagnostic))
    second = _rust_build(tmp_path, edit=b"fn main() { run(); }", data=data)
    assert _decoded_paths(second) == (MAIN, LIB)
    assert second.state.built is not None
    assert FrozenList.of(map(str, second.state.built.syntax_errors)) == (LIB,)
    third = _rust_build(tmp_path, edit=b"fn main() { run(); }\n", data=data)
    assert _decoded_paths(third) == (MAIN, LIB)


def test_a_duplicate_path_cannot_inherit_or_supply_document_proofs(
    tmp_path: Path,
) -> None:
    first = _rust_build(tmp_path, edit=b"fn main() {}")
    assert _decoded_paths(first) == (MAIN, LIB)
    symbol = field_bytes(2, b"new")
    duplicate = ORIGINAL + doc(LIB, symbol)
    second = _rust_build(tmp_path, edit=b"fn main() { run(); }", data=duplicate)
    assert _decoded_paths(second) == (MAIN, LIB, LIB)
    third = _rust_build(tmp_path, edit=b"fn main() { run(); }\n")
    assert _decoded_paths(third) == (MAIN, LIB)


def test_a_malformed_output_still_prevents_publication(tmp_path: Path) -> None:
    first = _rust_build(tmp_path, edit=b"fn main() {}")
    assert _decoded_paths(first) == (MAIN, LIB)
    broken = ORIGINAL + field_bytes(2, b"\xff")
    second = _rust_build(tmp_path, edit=b"fn main() { run(); }", data=broken)
    assert second.state.failure == IndexFailure(stage=IndexStage.OUTPUT)
    assert second.state.built == first.state.built

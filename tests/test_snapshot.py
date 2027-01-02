from typing import Final

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import amend, to
lazy from std.collections import OrderedMapping

from librarian.core.dependencies import (
    Dependency,
    DependencyBehind,
    DependencyUnindexed,
    Git,
    IndexedDependencies,
    Installed,
    Local,
    Locked,
    LockGraph,
    Registry,
    Reinstalled,
    Requires,
    dependency_refused,
    reinstalled,
)
from librarian.core.digests import FileDigest, Mode, blob_id
from librarian.core.indexers import FailedBuild
from librarian.core.keys import (
    KEY_FORMAT,
    NO_VERSIONS,
    IndexBehind,
    Indexed,
    IndexerMissing,
    Interpreter,
    InterpreterLags,
    NoIndex,
    Pins,
    Threading,
    Unlocked,
    Version,
    index_behind,
    interpreter_lags,
    interpreter_of,
    lock_of,
    python_pin,
    satisfies,
    unindexed,
    unlocked,
)
from librarian.core.lockfiles import DistributionFile
from librarian.core.packages import PackageName
from librarian.core.scip import (
    IndexContext,
    IndexMeta,
    IndexRevision,
    Snapshot,
    index_meta,
)
from librarian.core.tree import RepoPath, Segment
from librarian.shell.index_wire import EncodedMeta
from tests.support import regular, repo_path

SOURCES: Final = FrozenOrderedDict[str, bytes]((
    ("src/a.py", b"A = 1\n"),
    ("src/b.py", b"B = 1\n"),
    ("tests/test_a.py", b"def test_a():\n    pass\n"),
))
INDEXED: Final = ("scip-python index",)
APP: Final = PackageName("app")
NOTHING_REQUIRED: Final = LockGraph(
    roots=FrozenOrderedSet((APP,)), requires=FrozenList()
)


def _requires(
    package: str,
    needs: str,
    *,
    extra: str | None = None,
    extras: str = "",
) -> Requires:
    return Requires(
        package=PackageName(package),
        extra=extra,
        needs=PackageName(needs),
        extras=FrozenList(extras.split()),
        marker=None,
    )


STD: Final = PackageName("std")
PINNED: Final = "a" * 40
STD_FILES: Final = FrozenOrderedDict[str, bytes]((("std/a.py", b"A = 1\n"),))
STD_LOCK: Final = FrozenList((
    Locked(name=STD, version="0.1.0", source=Git(commit=PINNED)),
    Locked(name=PackageName("ruff"), version="0.9.1", source=Registry()),
))
LOCK: Final = lock_of(
    FrozenList((
        Locked(name=PackageName("ruff"), version="0.9.0", source=Registry()),
        Locked(name=PackageName("ruff"), version="0.9.1", source=Registry()),
        Locked(name=PackageName("app"), version=None, source=Local()),
    ))
)


def _files(
    sources: OrderedMapping[str, bytes],
) -> OrderedMapping[RepoPath, FileDigest]:
    return FrozenOrderedDict(
        (repo_path(path), regular(blob_id(data)))
        for path, data in sources.items()
    )


def _installed(name: str, version: str) -> Installed:
    return Installed(
        name=PackageName(name),
        version=version,
        location="/venv",
        files=FrozenList(),
        source=Registry(),
    )


def test_an_index_of_the_same_files_is_current() -> None:
    built = index_meta(None, commands=FrozenList(INDEXED), sources=SOURCES)
    assert index_behind(built, files=_files(SOURCES)) is None


def test_a_project_index_rechecks_the_full_inventory_between_commands() -> None:
    resource = "pkg/schema.json"
    current = SOURCES | FrozenOrderedDict(((resource, b"schema"),))
    revision = IndexRevision(
        sources=FrozenOrderedDict(),
        context=IndexContext(
            parser=None,
            digest=blob_id(b"config"),
            isolated=FrozenOrderedSet(INDEXED),
            scripts=FrozenList(),
        ),
        python=FrozenOrderedDict(),
        settings=FrozenOrderedDict(((resource, blob_id(b"schema")),)),
        outputs=FrozenList(),
    )
    base = index_meta(None, commands=FrozenList(INDEXED), sources=SOURCES)
    built = amend(base, to(IndexMeta[Snapshot], revision=revision))
    assert index_behind(built, files=_files(current)) is None
    path = repo_path(resource)
    behind = IndexBehind(paths=FrozenList((path,)))
    assert index_behind(built, files=_files(SOURCES)) == behind
    edited = current | FrozenOrderedDict(((resource, b"other"),))
    assert index_behind(built, files=_files(edited)) == behind
    link = FileDigest(content=blob_id(b"schema"), mode=Mode.SYMLINK)
    redirected = FrozenOrderedDict.of(_files(current)) | FrozenOrderedDict((
        (path, link),
    ))
    assert index_behind(built, files=redirected) == behind
    added = current | FrozenOrderedDict((("new.bin", b""),))
    assert index_behind(built, files=_files(added)) == IndexBehind(
        paths=FrozenList((repo_path("new.bin"),))
    )


def test_an_incremental_index_detects_edited_added_and_removed_settings() -> (
    None
):
    lock, manifest = "uv.lock", "pyproject.toml"
    revision = IndexRevision(
        sources=FrozenOrderedDict(),
        context=IndexContext(
            parser=None,
            digest=blob_id(b"config"),
            isolated=FrozenOrderedSet(),
            scripts=FrozenList(),
        ),
        python=FrozenOrderedDict(),
        settings=FrozenOrderedDict(((lock, blob_id(b"original")),)),
        outputs=FrozenList(),
    )
    input_index_meta = index_meta(
        None, commands=FrozenList(INDEXED), sources=SOURCES
    )
    built = amend(
        input_index_meta,
        to(
            IndexMeta[Snapshot],
            revision=revision,
        ),
    )
    paths = IndexBehind(paths=FrozenList((repo_path(lock),)))
    assert index_behind(built, files=_files(SOURCES)) == paths
    original = SOURCES | FrozenOrderedDict(((lock, b"original"),))
    assert index_behind(built, files=_files(original)) is None
    changed = SOURCES | FrozenOrderedDict(((lock, b"changed"),))
    assert index_behind(built, files=_files(changed)) == paths
    added = original | FrozenOrderedDict(((manifest, b"[project]"),))
    assert index_behind(built, files=_files(added)) == IndexBehind(
        paths=FrozenList((repo_path(manifest),))
    )


def test_an_index_of_an_older_file_is_behind_at_that_file() -> None:
    built = index_meta(None, commands=FrozenList(INDEXED), sources=SOURCES)
    edited = SOURCES | FrozenOrderedDict((("src/b.py", b"B = 2\n"),))
    assert index_behind(built, files=_files(edited)) == IndexBehind(
        paths=FrozenList((repo_path("src/b.py"),))
    )


def test_an_index_missing_a_file_or_holding_a_removed_one_is_behind() -> None:
    input_items_items = FrozenList(SOURCES.items())
    sources = FrozenOrderedDict(input_items_items[:2])
    built = index_meta(
        None,
        commands=FrozenList(INDEXED),
        sources=sources,
    )
    items_items = FrozenList(SOURCES.items())
    removed = FrozenOrderedDict(items_items[1:])
    assert index_behind(built, files=_files(removed)) == IndexBehind(
        paths=FrozenList((repo_path("tests/test_a.py"), repo_path("src/a.py")))
    )


def test_rust_freshness_checks_files_the_project_index_covers() -> None:
    main = "src/main.rs"
    fixture = "tests/data/orphan.rs"
    sources = FrozenOrderedDict[str, bytes](((main, b"fn main() {}\n"),))
    built = index_meta(
        None, commands=FrozenList(("rust-analyzer scip",)), sources=sources
    )
    with_fixture = sources | FrozenOrderedDict(((fixture, b"fn demo() {}\n"),))
    assert index_behind(built, files=_files(with_fixture)) is None
    edited = with_fixture | FrozenOrderedDict((
        (main, b"fn main() {demo();}\n"),
    ))
    assert index_behind(built, files=_files(edited)) == IndexBehind(
        paths=FrozenList((repo_path(main),))
    )


def test_an_index_no_indexer_built_is_never_behind() -> None:
    built = index_meta(None, commands=FrozenList(), sources=FrozenOrderedDict())
    assert index_behind(built, files=_files(SOURCES)) is None


def test_an_index_built_by_the_pinned_indexers_keys() -> None:
    built = Indexed.by(INDEXED)
    assert unindexed(built, planned=INDEXED, last=None) is None


def test_an_index_built_by_other_indexers_refuses_to_key() -> None:
    built = Indexed.by(("other index",))
    assert unindexed(built, planned=INDEXED, last=None) == IndexerMissing(
        commands=FrozenList(INDEXED)
    )


def test_a_failed_build_by_the_pinned_indexers_refuses_to_key() -> None:
    failed = FailedBuild(commit=None, commands=FrozenList(INDEXED))
    assert unindexed(NoIndex(), planned=INDEXED, last=failed) == (
        IndexerMissing(commands=FrozenList(INDEXED))
    )
    assert unindexed(NoIndex(), planned=("other",), last=failed) == NoIndex()


def test_mounted_dependency_files_are_outside_the_index_check() -> None:
    built = index_meta(None, commands=FrozenList(INDEXED), sources=SOURCES)
    mounted = SOURCES | FrozenOrderedDict((("@deps/std/std/base.py", b""),))
    assert index_behind(built, files=_files(mounted)) is None


def _std(files: OrderedMapping[str, bytes]) -> Dependency:
    return Dependency(
        name=STD,
        version="0.1.0",
        pin=PINNED,
        location="/venv",
        files=FrozenList(map(DistributionFile, files)),
        environment="env",
    )


def _std_index(files: OrderedMapping[str, bytes]) -> IndexedDependencies:
    mounted = FrozenOrderedDict(
        (f"@deps/std/{path}", data) for path, data in files.items()
    )
    input_index_meta = index_meta(
        None, commands=FrozenList(INDEXED), sources=mounted
    )
    return FrozenOrderedDict((
        (
            STD,
            EncodedMeta.of(input_index_meta).manifest,
        ),
    ))


def _mounted(
    files: OrderedMapping[str, bytes],
) -> FrozenOrderedDict[str, bytes]:
    return SOURCES | FrozenOrderedDict(
        (f"@deps/std/{path}", data) for path, data in files.items()
    )


def test_a_dependency_indexed_from_its_installed_files_is_current() -> None:
    files = _files(_mounted(STD_FILES))
    found = dependency_refused(
        FrozenList((_std(STD_FILES),)),
        indexes=_std_index(STD_FILES),
        files=files,
    )
    assert found is None


def test_a_locked_dependency_without_an_index_is_named() -> None:
    files = _files(_mounted(STD_FILES))
    found = dependency_refused(
        FrozenList((_std(STD_FILES),)),
        indexes=FrozenOrderedDict(),
        files=files,
    )
    assert found == DependencyUnindexed(package=STD, pin=PINNED)


def test_a_dependency_indexed_from_other_contents_is_behind() -> None:
    edited = FrozenOrderedDict[str, bytes]((("std/a.py", b"A = 2\n"),))
    files = _files(_mounted(edited))
    found = dependency_refused(
        FrozenList((_std(STD_FILES),)),
        indexes=_std_index(STD_FILES),
        files=files,
    )
    assert found == DependencyBehind(
        package=Segment("std"),
        paths=FrozenList((repo_path("@deps/std/std/a.py"),)),
    )
    assert str(found) == (
        "the index of std was built from other contents than @deps/std/std/a.py"
    )


def test_mounted_files_of_a_dependency_the_lock_dropped_are_behind() -> None:
    files = _files(_mounted(STD_FILES))
    found = dependency_refused(
        FrozenList(),
        indexes=FrozenOrderedDict(),
        files=files,
    )
    assert found == DependencyBehind(
        package=Segment("std"),
        paths=FrozenList((repo_path("@deps/std/std/a.py"),)),
    )


def test_a_package_installed_from_its_locked_source_is_kept() -> None:
    installed = amend(
        _installed("std", "0.1.0"), to(Installed, source=Git(commit=PINNED))
    )
    assert reinstalled(FrozenList((installed,)), locked=STD_LOCK) is None


def test_a_package_installed_from_another_source_is_named() -> None:
    elsewhere = amend(
        _installed("std", "0.1.0"), to(Installed, source=Git(commit="b" * 40))
    )
    found = reinstalled(
        FrozenList((elsewhere, _installed("ruff", "0.9.1"))), locked=STD_LOCK
    )
    assert found == Reinstalled(
        package=STD,
        version="0.1.0",
        source=Git(commit="b" * 40),
        locked=FrozenOrderedSet((Git(commit=PINNED),)),
    )
    from_index = reinstalled(
        FrozenList((_installed("std", "0.1.0"),)), locked=STD_LOCK
    )
    assert str(from_index) == (
        f"std 0.1.0 is installed from a package index but the lock pins it"
        f" from git {PINNED}"
    )


def test_a_lock_holds_every_version_of_a_package() -> None:
    expected = FrozenOrderedDict((
        (
            PackageName("ruff"),
            FrozenOrderedSet((Version("0.9.0"), Version("0.9.1"))),
        ),
        (PackageName("app"), FrozenOrderedSet[Version]()),
    ))
    assert expected == LOCK


def test_an_environment_the_lock_pins_is_locked() -> None:
    installed = FrozenList((
        _installed("ruff", "0.9.1"),
        _installed("app", "2.0"),
    ))
    assert unlocked(installed, lock=LOCK, applying=NOTHING_REQUIRED) is None


def test_a_package_the_lock_doesnt_list_is_named() -> None:
    found = unlocked(
        FrozenList((_installed("Extra_Pkg", "1.0"),)),
        lock=LOCK,
        applying=NOTHING_REQUIRED,
    )
    assert found == Unlocked(
        package=PackageName("extra-pkg"),
        version="1.0",
        locked=FrozenOrderedSet(),
    )
    assert "extra-pkg 1.0" in str(found)


def test_a_version_the_lock_doesnt_pin_is_named() -> None:
    found = unlocked(
        FrozenList((_installed("ruff", "1.0"),)),
        lock=LOCK,
        applying=NOTHING_REQUIRED,
    )
    assert str(found) == (
        "ruff 1.0 is installed but the lock pins 0.9.0, 0.9.1"
    )


def test_a_package_the_lock_requires_but_isnt_installed_is_named() -> None:
    applying = LockGraph(
        roots=FrozenOrderedSet((APP,)),
        requires=FrozenList((
            _requires("app", "ruff", extras="plugins"),
            _requires("ruff", "pytest-ruff", extra="plugins"),
            _requires("ruff", "unused", extra="other"),
        )),
    )
    found = unlocked(
        FrozenList((_installed("ruff", "0.9.1"),)), lock=LOCK, applying=applying
    )
    assert found == Unlocked(
        package=PackageName("pytest-ruff"), version=None, locked=NO_VERSIONS
    )
    assert str(found) == "the lock lists pytest-ruff but it isn't installed"


def test_the_python_pin_is_the_first_line_of_the_version_file() -> None:
    assert python_pin(b"\n3.15.2\n3.14\n") == Version("3.15.2")
    assert python_pin(None) is None


def test_an_interpreter_reads_its_five_probed_lines_or_none() -> None:
    printed = "cpython\n3.15.2\n3.15.2 (main) [Clang]\nx86_64\n0\n"
    assert interpreter_of(printed) == Interpreter(
        implementation="cpython",
        version=Version("3.15.2"),
        build="3.15.2 (main) [Clang]",
        machine="x86_64",
        threading=Threading.GIL,
    )
    assert interpreter_of("cpython\n3.15.2\n") is None


CPYTHON: Final = Interpreter(
    implementation="cpython",
    version=Version("3.15.2"),
    build="3.15.2 (main) [Clang]",
    machine="x86_64",
    threading=Threading.GIL,
)


def test_a_python_pin_matches_the_releases_it_names() -> None:
    matching = ("3", "3.15", "3.15.2", "cpython-3.15", "cpython@3.15.2")
    lagging = ("3.14", "3.15.1", "3.15.20", "pypy-3.15", "cpython-3.16")
    assert all(satisfies(Version(pin), CPYTHON) for pin in matching)
    assert not any(satisfies(Version(pin), CPYTHON) for pin in lagging)


def test_a_full_uv_key_matches_by_its_implementation_and_version() -> None:
    assert satisfies(Version("cpython-3.15.2-linux-x86_64-gnu"), CPYTHON)


def test_python_specifiers_match_the_resolved_version() -> None:
    matching = (
        ">=3.12",
        ">=3.12, <3.16",
        "cpython@>=3.14",
        "==3.15.*",
        "~=3.15.1",
    )
    lagging = (
        "<3.15",
        "!=3.15.2",
        "pypy@>=3.12",
        ">=3.12,broken",
        ">=bad",
        "",
        "cpython@",
    )
    assert all(satisfies(Version(pin), CPYTHON) for pin in matching)
    assert not any(satisfies(Version(pin), CPYTHON) for pin in lagging)


def test_a_free_threaded_request_requires_a_free_threaded_build() -> None:
    threaded = interpreter_of(
        "cpython\n3.15.2\n3.15.2 (main) [Clang]\nx86_64\n1\n"
    )
    assert threaded is not None
    requested = (
        ">=3.14t",
        "3.15t",
        "cpython@3.15.2t",
        "cpython-3.15.2+freethreaded-linux-x86_64-gnu",
    )
    assert all(satisfies(Version(pin), threaded) for pin in requested)
    assert not any(satisfies(Version(pin), CPYTHON) for pin in requested)
    assert not satisfies(Version("3.14t"), threaded)
    assert not satisfies(Version("3.15"), threaded)


def _pins(python: str | None, interpreter: Interpreter | None) -> Pins:
    return Pins(
        key_format=KEY_FORMAT,
        librarian=Version("1"),
        python=Version(python) if python is not None else None,
        interpreter=interpreter,
        indexers=FrozenList(),
        index=NoIndex(),
    )


def test_an_interpreter_that_lags_the_python_pin_refuses_keying() -> None:
    assert interpreter_lags(_pins("3.16", CPYTHON)) == InterpreterLags(
        requested=Version("3.16"), resolved=CPYTHON
    )
    assert interpreter_lags(_pins("3.15", CPYTHON)) is None


def test_without_a_pin_or_an_interpreter_keying_goes_on() -> None:
    assert interpreter_lags(_pins(None, CPYTHON)) is None
    assert interpreter_lags(_pins("3.16", None)) is None

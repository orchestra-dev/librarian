from pathlib import Path
from typing import Final
lazy from collections.abc import Iterator

import pytest
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import amend, to

from librarian.core import units
from librarian.core.collection import Miscollected
from librarian.core.declared_reads import Reach
from librarian.core.hermetic import EnvironmentFailed, PreparationFailure
from librarian.core.indexers import Commands, Disabled
from librarian.core.keys import (
    KEY_FORMAT,
    Indexed,
    Interpreter,
    InterpreterLags,
    Pins,
    Version,
)
from librarian.core.reaches import keying
from librarian.core.resync import IndexPolicy, Since
from librarian.core.scip import NO_CONTENTS, IndexContents, IndexMeta, Snapshot
from librarian.shell.application import Librarian
from librarian.shell.infrastructure.graph import GraphStore
from librarian.shell.interfaces.library import CommandGraph, Keys
from librarian.shell.version import VERSION
from tests import configured_snapshot, configured_workspace, settings_inputs
from tests.configured_workspace import (
    LOCKED,
    RESOLVED,
    TOML_CHECKS,
)
from tests.fakes import TREE_ROOT, FakeTree
from tests.settings_inputs import CONFIG, LINTER_EDITED, PYPROJECT
from tests.stores import FakeIndex, FakeWorktree
from tests.support import (
    PYTEST,
    commit,
    entry,
    init,
    repo_path,
    sample,
    stage,
    symbol,
    write_file,
)
lazy from librarian.core.lockfiles import Modules
lazy from librarian.core.reaches import UnitKey


def test_a_snapshot_pins_the_index_its_graph_holds_and_the_python() -> None:
    worktree = FakeWorktree(
        Path("/repo"),
        FrozenOrderedDict((
            (".python-version", "3.15.2\n"),
            ("uv.lock", ""),
            ("a.md", ""),
        )),
    )
    commands = FrozenList(("scip-python index",))
    built = amend(
        NO_CONTENTS,
        to(
            IndexContents,
            meta=amend(
                NO_CONTENTS.meta, to(IndexMeta[Snapshot], commands=commands)
            ),
        ),
    )
    indexed = amend(
        configured_workspace.librarian(worktree),
        to(
            Librarian,
            index=FakeIndex(stored=built),
            tree=FakeTree(root=TREE_ROOT, resolved=RESOLVED),
            indexers=Commands(steps=commands),
        ),
    )
    assert configured_workspace.opened(indexed).pins == Pins(
        key_format=KEY_FORMAT,
        librarian=VERSION,
        python=Version("3.15.2"),
        interpreter=RESOLVED,
        indexers=FrozenList(),
        index=Indexed.by(commands),
    )


def test_an_unchanged_lock_cannot_conceal_an_interpreter_change() -> None:
    worktree = FakeWorktree(
        Path("/repo"),
        FrozenOrderedDict(((".python-version", "3.15\n"), ("uv.lock", ""))),
    )
    app = configured_workspace.librarian(worktree)
    command = CommandGraph(policy=IndexPolicy.LOCAL)
    current = amend(
        app, to(Librarian, tree=FakeTree(root=TREE_ROOT, resolved=RESOLVED))
    )
    before = Keys.opened(current, command=command)
    assert isinstance(before, Keys)
    assert before.session.pins.interpreter == RESOLVED
    lagging = amend(RESOLVED, to(Interpreter, version=Version("3.14.1")))
    changed = amend(
        app, to(Librarian, tree=FakeTree(root=TREE_ROOT, resolved=lagging))
    )
    assert Keys.opened(changed, command=command) == InterpreterLags(
        requested=Version("3.15"), resolved=lagging
    )


def test_refreshed_keys_read_the_edited_config() -> None:
    worktree = FakeWorktree(
        Path("/repo"), FrozenOrderedDict(((PYPROJECT, CONFIG), ("a.py", "")))
    )
    librarian = configured_workspace.librarian(worktree)
    before = configured_workspace.opened(librarian)
    worktree.write(PYPROJECT, LINTER_EDITED.encode())
    worktree.stage()
    after = configured_workspace.opened(
        librarian,
        since=Since(
            session=before, changed=FrozenOrderedSet((repo_path(PYPROJECT),))
        ),
    )
    assert (
        after.graph.configs
        == configured_snapshot.snapshot(LINTER_EDITED).graph.configs
    )
    assert (
        before.graph.configs
        == configured_snapshot.snapshot(CONFIG).graph.configs
    )


def test_verification_reads_the_project_once_and_carries_other_configs() -> (
    None
):
    worktree = FakeWorktree(
        Path("/repo"),
        FrozenOrderedDict((
            (PYPROJECT, CONFIG),
            ("a.py", ""),
            ("b.json", "{}"),
            (".python-version", "3.15\n"),
            ("uv.lock", "version = 1\n"),
        )),
    )
    before = _keys(worktree)
    opened = worktree.read_paths
    unchanged = _refreshed(before)
    reread = worktree.read_paths
    worktree.write("a.py", b"x = 1\n")
    worktree.stage()
    after = _refreshed(before)
    pins = FrozenOrderedSet((PYPROJECT, "uv.lock", ".python-version"))
    configs = FrozenOrderedSet((*pins, "b.json"))
    assert sorted(path for path in opened if path in configs) == sorted(configs)
    assert sorted(
        path for path in reread[len(opened) :] if path in configs
    ) == sorted(pins)
    assert sorted(
        path for path in worktree.read_paths[len(reread) :] if path in configs
    ) == sorted(pins)
    assert unchanged.session == before.session
    assert after.session.manifests == before.session.manifests
    assert after.session.graph.packages == before.session.graph.packages


WORKSPACE: Final = FrozenOrderedDict[str, str]((
    ("web/package.json", '{"name": "app", "workspaces": []}'),
    ("web/ui/package.json", '{"name": "@w/ui"}'),
    ("web/ui/src/index.ts", sample("data/web/export-ui.ts")),
    ("web/main.ts", sample("data/web/import-ui.ts")),
))


def _keys(worktree: FakeWorktree) -> Keys:
    found = Keys.opened(configured_workspace.librarian(worktree))
    assert isinstance(found, Keys)
    return found


def _refreshed(keys: Keys) -> Keys:
    found = keys.refreshed()
    assert isinstance(found, Keys)
    return found


def test_a_workspace_edit_refreshes_to_the_keys_a_fresh_open_gives() -> None:
    worktree = FakeWorktree(Path("/repo"), WORKSPACE)
    keys = _keys(worktree)
    worktree.write("web/package.json", b'{"name": "app", "workspaces": ["ui"]}')
    worktree.stage()
    refreshed = _refreshed(keys)
    assert refreshed.session == _keys(worktree).session
    assert refreshed.session.graph.packages != keys.session.graph.packages


def _modules(keys: Keys) -> Modules:
    return keys.session.graph.configs.environment.modules


@pytest.mark.parametrize(
    "name",
    FrozenList((
        "METADATA",
        "RECORD",
        "direct_url.json",
        "entry_points.txt",
        "top_level.txt",
    )),
)
def test_unreadable_installation_evidence_cannot_authorize_a_snapshot(
    tmp_path: Path,
    name: str,
) -> None:
    info = settings_inputs.installed(tmp_path, "six", top_level="six\n")
    worktree = FakeWorktree(
        tmp_path,
        FrozenOrderedDict((("a.py", "import six\n"), ("uv.lock", LOCKED))),
    )
    app = configured_workspace.librarian(worktree)
    before = Keys.opened(app)
    assert isinstance(before, Keys)
    path = info / name
    original = path.read_bytes() if path.exists() else None
    if path.exists():
        path.unlink()
    path.mkdir()
    for observed in (before.refreshed(), Keys.opened(app), app.keys()):
        assert isinstance(observed, EnvironmentFailed)
        assert observed.reason is PreparationFailure.INVALID_INSTALLATION
    path.rmdir()
    if original is not None:
        _ = path.write_bytes(original)
    assert configured_workspace.opened(app) == before.session


@pytest.mark.parametrize(
    ("name", "text"),
    FrozenList((
        ("METADATA", "Version: 1.0\n"),
        ("METADATA", "Name: six\nName: other\nVersion: 1.0\n"),
        ("RECORD", "six.py,,size\n"),
        ("RECORD", ""),
        ("RECORD", '"six.py,,\n'),
        ("direct_url.json", "{"),
        ("direct_url.json", "{}"),
        (
            "direct_url.json",
            '{"url":"https://example.com","archive_info":{},"dir_info":{}}',
        ),
        ("direct_url.json", '{"url":"https://example.com","vcs_info":{}}'),
        (
            "direct_url.json",
            '{"url":"https://example.com","vcs_info":{"vcs":"hg","commit_id":"1"}}',
        ),
        ("entry_points.txt", "[pytest11]\nbroken\n"),
    )),
)
def test_malformed_package_inputs_refuse_the_previous_keys(
    tmp_path: Path,
    name: str,
    text: str,
) -> None:
    info = settings_inputs.installed(tmp_path, "six", top_level="six\n")
    worktree = FakeWorktree(
        tmp_path,
        FrozenOrderedDict((("a.py", "import six\n"), ("uv.lock", LOCKED))),
    )
    app = configured_workspace.librarian(worktree)
    before = Keys.opened(app, command=CommandGraph(policy=IndexPolicy.LOCAL))
    assert isinstance(before, Keys)
    _ = (info / name).write_text(text)
    assert isinstance(before.refreshed(), EnvironmentFailed)


@pytest.mark.parametrize(
    ("source", "python_input"),
    FrozenList((
        ("src/main.rs", "tasks.py"),
        ("src/index.ts", "support/stub.pyi"),
        ("src/index.js", "uv.lock"),
        ("src/lib.rs", "tools/pyproject.toml"),
        ("src/index.ts", "tests/pytest.ini"),
        ("src/lib.rs", "pyrightconfig.json"),
    )),
)
def test_only_tracked_python_inputs_require_the_checkout_installation(
    tmp_path: Path,
    source: str,
    python_input: str,
) -> None:
    worktree = FakeWorktree(tmp_path, FrozenOrderedDict(((source, ""),)))
    app = configured_workspace.librarian(worktree)
    command = CommandGraph(policy=IndexPolicy.LOCAL)
    before = Keys.opened(app, command=command)
    assert isinstance(before, Keys)
    info = settings_inputs.installed(tmp_path, "six", top_level="six\n")
    assert configured_workspace.opened(app) == before.session
    (info / "RECORD").unlink()
    worktree.write(python_input, b"")
    assert isinstance(before.refreshed(), Keys)
    worktree.stage()
    assert isinstance(before.refreshed(), EnvironmentFailed)
    assert isinstance(Keys.opened(app), EnvironmentFailed)
    worktree.write(python_input, None)
    worktree.stage()
    restored = before.refreshed()
    assert isinstance(restored, Keys)
    assert restored.session == before.session
    assert configured_workspace.opened(app) == restored.session


def test_duplicate_installations_cannot_choose_a_provider_by_directory_order(
    tmp_path: Path,
) -> None:
    _ = settings_inputs.installed(tmp_path, "six", top_level="shared\n")
    _ = settings_inputs.installed(tmp_path, "ruff", top_level="shared\n")
    worktree = FakeWorktree(
        tmp_path,
        FrozenOrderedDict((("a.py", "import shared\n"), ("uv.lock", LOCKED))),
    )
    app = configured_workspace.librarian(worktree)
    before = Keys.opened(app)
    assert isinstance(before, Keys)
    modules = before.session.graph.configs.environment.modules
    assert modules.get("shared") == FrozenOrderedSet(("six", "ruff"))
    duplicate = settings_inputs.installed(tmp_path, "SIX", top_level="other\n")
    for observed in (before.refreshed(), Keys.opened(app), app.keys()):
        assert isinstance(observed, EnvironmentFailed)
        assert observed.reason is PreparationFailure.INVALID_INSTALLATION
    _ = duplicate.rename(tmp_path / "unused")
    assert configured_workspace.opened(app) == before.session


def test_a_link_to_moved_metadata_cannot_confirm_ownership(
    tmp_path: Path,
) -> None:
    info = settings_inputs.installed(tmp_path, "six", top_level="six\n")
    worktree = FakeWorktree(
        tmp_path,
        FrozenOrderedDict((("a.py", "import six\n"), ("uv.lock", LOCKED))),
    )
    before = Keys.opened(configured_workspace.librarian(worktree))
    assert isinstance(before, Keys)
    moved = info.rename(tmp_path / "metadata")
    info.symlink_to(moved, target_is_directory=True)
    assert isinstance(before.refreshed(), EnvironmentFailed)


def test_an_unresolvable_record_entry_cannot_prove_a_file_absent(
    tmp_path: Path,
) -> None:
    info = settings_inputs.installed(tmp_path, "six", top_level="six\n")
    _ = (info / "RECORD").write_text("six.py,,\n")
    worktree = FakeWorktree(
        tmp_path,
        FrozenOrderedDict((("a.py", "import six\n"), ("uv.lock", LOCKED))),
    )
    app = configured_workspace.librarian(worktree)
    before = Keys.opened(app)
    assert isinstance(before, Keys)
    path = info.parent / "six.py"
    path.symlink_to(path)
    assert isinstance(before.refreshed(), EnvironmentFailed)
    path.unlink()
    path.mkdir()
    assert isinstance(before.refreshed(), EnvironmentFailed)


def _with_pytest_options(root: Path, *, source: str) -> Librarian:
    init(root)
    write_file(root, source, "")
    stage(root)
    commit(root, "Track the non-Python project")
    instance = Librarian.at(
        root,
        environment=FrozenOrderedDict[str, str]((
            ("PYTEST_ADDOPTS", "--ignore=spec"),
        )),
    )
    assert instance is not None
    return amend(instance, to(Librarian, indexers=Disabled()))


@pytest.mark.parametrize("source", FrozenList(("main.ts", "main.rs")))
def test_pytest_options_only_refuse_keys_while_python_inputs_are_tracked(
    tmp_path: Path,
    source: str,
) -> None:
    app = _with_pytest_options(tmp_path, source=source)
    before = Keys.opened(app, command=CommandGraph(policy=IndexPolicy.LOCAL))
    assert isinstance(before, Keys)
    path = "test_one.py"
    write_file(tmp_path, path, "")
    assert isinstance(before.refreshed(), Keys)
    stage(tmp_path, path)
    refused = before.refreshed()
    assert isinstance(refused, Miscollected)
    assert "PYTEST_ADDOPTS" in refused.reason
    assert app.keys() == refused
    (tmp_path / path).unlink()
    stage(tmp_path)
    restored = before.refreshed()
    assert isinstance(restored, Keys)
    assert restored.session == before.session


def _nested_providers(root: Path) -> Path:
    info = settings_inputs.installed(root, "six", top_level="")
    (info / "top_level.txt").unlink()
    record = info / "RECORD"
    _ = record.write_text("six/base.py,,\nother/name.py,,\n")
    first = info.parent / "six/base.py"
    second = info.parent / "other/name.py"
    first.parent.mkdir()
    second.parent.mkdir()
    first.touch()
    return info


def test_local_stages_recheck_nested_providers_and_their_record(
    tmp_path: Path,
) -> None:
    info = _nested_providers(tmp_path)
    worktree = FakeWorktree(
        tmp_path,
        FrozenOrderedDict((("a.py", "import six\n"), ("uv.lock", LOCKED))),
    )
    app = amend(
        configured_workspace.librarian(worktree),
        to(
            Librarian,
            graph=GraphStore.open(tmp_path / "graph.db"),
        ),
    )
    marker = tmp_path / "command"
    marker.mkdir()
    command = CommandGraph(policy=IndexPolicy.LOCAL, marker=marker)
    before = Keys.opened(app, command=command)
    assert isinstance(before, Keys)
    assert _refreshed(before).session == before.session
    first = info.parent / "six/base.py"
    second = first.rename(info.parent / "other/name.py")
    moved = Keys.opened(app, command=command)
    assert isinstance(moved, Keys)
    assert _modules(moved) == _modules(_keys(worktree))
    assert _modules(moved) != _modules(before)
    _ = (info / "RECORD").write_text("six/base.py,,\n")
    narrowed = _refreshed(moved)
    assert (
        _modules(narrowed) == _modules(_keys(worktree)) == FrozenOrderedDict()
    )
    _ = second.rename(first)
    assert _modules(_refreshed(narrowed)) == _modules(before)


def test_providers_follow_the_files_present_under_an_unchanged_record(
    tmp_path: Path,
) -> None:
    info = settings_inputs.installed(tmp_path, "six", top_level="")
    (info / "top_level.txt").unlink()
    _ = (info / "RECORD").write_text("six.py,,\nother.py,,\n")
    module = info.parent / "six.py"
    module.touch()
    worktree = FakeWorktree(
        tmp_path,
        FrozenOrderedDict((("a.py", "import six\n"), ("uv.lock", LOCKED))),
    )
    app = amend(
        configured_workspace.librarian(worktree),
        to(
            Librarian,
            graph=GraphStore.open(tmp_path / "graph.db"),
        ),
    )
    before = Keys.opened(app)
    assert isinstance(before, Keys)
    assert _modules(before) == FrozenOrderedDict((
        ("six", FrozenOrderedSet(("six",))),
    ))
    other = module.rename(info.parent / "other.py")
    changed = _refreshed(before)
    assert _modules(changed) == _modules(_keys(worktree))
    assert _modules(changed) == FrozenOrderedDict((
        ("other", FrozenOrderedSet(("six",))),
    ))
    _ = other.rename(module)
    assert _refreshed(changed).session == before.session


def test_environment_follows_metadata_edits_in_existing_distributions(
    tmp_path: Path,
) -> None:
    ruff = settings_inputs.installed(tmp_path, "ruff", top_level="ruff\n")
    worktree = FakeWorktree(
        tmp_path,
        FrozenOrderedDict((("a.py", "import ruff\n"), ("uv.lock", LOCKED))),
    )
    keys = _keys(worktree)
    _ = (ruff / "top_level.txt").write_text("other\n")
    worktree.write("a.py", b"import ruff\nimport os\n")
    worktree.stage()
    edited = _refreshed(keys)
    _ = settings_inputs.installed(tmp_path, "six", top_level="six\n")
    grown = _refreshed(edited)
    assert _modules(edited) == FrozenOrderedDict((
        ("other", FrozenOrderedSet(("ruff",))),
    ))
    assert _modules(grown) == FrozenOrderedDict((
        ("other", FrozenOrderedSet(("ruff",))),
        ("six", FrozenOrderedSet(("six",))),
    ))


def test_new_and_removed_plugins_match_a_fresh_open(tmp_path: Path) -> None:
    folder = settings_inputs.installed(tmp_path, "six", top_level="six\n")
    worktree = FakeWorktree(
        tmp_path,
        FrozenOrderedDict((("a.py", "import six\n"), ("uv.lock", LOCKED))),
    )
    before = _keys(worktree)
    entry = folder / "entry_points.txt"
    _ = entry.write_text("[pytest11]\nsix = six.plugin\n")
    after = _refreshed(before)
    assert after.session.graph.configs.environment.plugins == FrozenOrderedSet((
        "six",
    ))
    assert after.session == _keys(worktree).session
    entry.unlink()
    assert _refreshed(after).session == before.session


def test_pytest_plugins_are_the_packages_registering_pytest11(
    tmp_path: Path,
) -> None:
    six = settings_inputs.installed(tmp_path, "six", top_level="six\n")
    _ = settings_inputs.installed(tmp_path, "ruff", top_level="ruff\n")
    _ = (six / "entry_points.txt").write_text("[pytest11]\nsix = six.plugin\n")
    worktree = FakeWorktree(
        tmp_path,
        FrozenOrderedDict((("a.py", "import ruff\n"), ("uv.lock", LOCKED))),
    )
    plugins = _keys(worktree).session.graph.configs.environment.plugins
    assert plugins == FrozenOrderedSet(("six",))


def test_an_indented_plugin_group_still_belongs_to_its_distribution(
    tmp_path: Path,
) -> None:
    info = settings_inputs.installed(tmp_path, "six", top_level="six\n")
    entry = info / "entry_points.txt"
    _ = entry.write_text(
        "[console_scripts]\nrun = six:cli\n    [pytest11]\n    six = six.plugin\n"
    )
    worktree = FakeWorktree(
        tmp_path,
        FrozenOrderedDict((("a.py", "import six\n"), ("uv.lock", LOCKED))),
    )
    plugins = _keys(worktree).session.graph.configs.environment.plugins
    assert plugins == FrozenOrderedSet(("six",))


COLLECTED_CHECK: Final = "spec/check_a.py"


TEST_NAMES: Final = "def verify_a():\n    pass\n\n\ndef test_a():\n    pass\n"


INI_CHECKS: Final = "python_files = check_*.py\npython_functions = verify_*\n"


def _collected_names(*files: tuple[str, str]) -> Iterator[str]:
    worktree = FakeWorktree(
        Path("/repo"),
        FrozenOrderedDict((
            (COLLECTED_CHECK, TEST_NAMES),
            ("spec/test_a.py", TEST_NAMES),
            *files,
        )),
    )
    snapshot = _keys(worktree).session
    return (
        str(name)
        for found in keying(Reach(snapshot)).tests
        for name in found.cases or ()
    )


@pytest.mark.parametrize(
    ("file", "options"),
    FrozenList((
        ("pytest.ini", "[pytest]\n" + INI_CHECKS),
        (".pytest.ini", "[pytest]\n" + INI_CHECKS),
        ("tox.ini", "[pytest]\n" + INI_CHECKS),
        ("setup.cfg", "[tool:pytest]\n" + INI_CHECKS),
        ("pytest.toml", "[pytest]\n" + TOML_CHECKS),
        (".pytest.toml", "[pytest]\n" + TOML_CHECKS),
    )),
)
def test_collection_reads_the_pytest_config_files(
    file: str,
    options: str,
) -> None:
    assert FrozenOrderedSet(
        _collected_names((file, options))
    ) == FrozenOrderedSet((f"{COLLECTED_CHECK}::verify_a",))


def test_a_nearer_pyproject_collects_from_its_own_root() -> None:
    assert FrozenOrderedSet(
        _collected_names(
            (
                "spec/pyproject.toml",
                "[tool.pytest]\n" + TOML_CHECKS + 'testpaths = ["unit"]\n',
            ),
            ("spec/unit/check_b.py", TEST_NAMES),
            ("tests/test_root.py", TEST_NAMES),
        )
    ) == FrozenOrderedSet((
        "spec/unit/check_b.py::verify_a",
        "tests/test_root.py::test_a",
    ))


def test_empty_dedicated_settings_override_lower_priority_files() -> None:
    assert FrozenOrderedSet(
        _collected_names(
            ("pytest.toml", ""),
            ("pytest.ini", "[pytest]\n" + INI_CHECKS),
            (PYPROJECT, "[tool.pytest]\n" + TOML_CHECKS),
        )
    ) == FrozenOrderedSet(("spec/test_a.py::test_a",))


def test_generic_configs_without_pytest_do_not_shadow_the_next_config() -> None:
    assert FrozenOrderedSet(
        _collected_names(
            (PYPROJECT, '[project]\nname = "calc"\n'),
            ("tox.ini", "[tox]\n"),
            ("setup.cfg", "[tool:pytest]\n" + INI_CHECKS),
        )
    ) == FrozenOrderedSet((f"{COLLECTED_CHECK}::verify_a",))
    assert FrozenOrderedSet(
        _collected_names(
            (PYPROJECT, "[tool.pytest]\n"),
            ("tox.ini", "[pytest]\n" + INI_CHECKS),
        )
    ) == FrozenOrderedSet((f"{COLLECTED_CHECK}::verify_a",))


def test_conftest_ignores_stay_relative_to_their_own_directory() -> None:
    assert FrozenOrderedSet(
        _collected_names(
            (
                "spec/conftest.py",
                'collect_ignore = ["test_a.py", "helpers"]\ncollect_ignore_glob = ["test_skip*.py"]\n',
            ),
            ("spec/helpers/test_b.py", TEST_NAMES),
            ("spec/test_skipped.py", TEST_NAMES),
            ("other/test_a.py", TEST_NAMES),
        )
    ) == FrozenOrderedSet(("other/test_a.py::test_a",))


def test_norecursedirs_starts_below_explicit_testpaths() -> None:
    assert FrozenOrderedSet(
        _collected_names(
            (
                "pytest.ini",
                "[pytest]\ntestpaths = build/tests\nnorecursedirs = build tests\n",
            ),
            ("build/tests/test_b.py", TEST_NAMES),
            ("build/tests/build/test_c.py", TEST_NAMES),
        )
    ) == FrozenOrderedSet(("build/tests/test_b.py::test_a",))


def test_changing_just_pytest_ini_relinks_custom_fixture_requests(
    tmp_path: Path,
) -> None:
    worktree = FakeWorktree(
        tmp_path,
        FrozenOrderedDict((
            ("pytest.ini", "[pytest]\npython_files = check_*.py\n"),
            (
                "spec/conftest.py",
                "import pytest\n\n@pytest.fixture\ndef gate():\n    return True\n",
            ),
            (COLLECTED_CHECK, "def verify_gate(gate):\n    assert gate\n"),
        )),
    )
    graph = GraphStore.open(tmp_path / "graph.db")
    revised_librarian = amend(
        configured_workspace.librarian(worktree), to(Librarian, graph=graph)
    )
    before = Keys.opened(revised_librarian)
    assert isinstance(before, Keys)
    test = symbol(f"{COLLECTED_CHECK}::verify_gate")
    fixture = symbol("spec/conftest.py::gate")
    assert test not in before.session.graph.uses
    worktree.write("pytest.ini", ("[pytest]\n" + INI_CHECKS).encode())
    worktree.stage()
    after = _refreshed(before)
    assert FrozenList(
        edge.dst for edge in after.session.graph.uses.get(test, ())
    ) == FrozenList((fixture,))
    assert graph.edges_to(fixture)
    worktree.write("pytest.ini", b"[pytest]\npython_files = check_*.py\n")
    worktree.stage()
    restored = _refreshed(after)
    assert restored.session.graph.uses == before.session.graph.uses
    assert not graph.edges_to(fixture)


def _test_key(keys: Keys, name: str) -> UnitKey:
    test = entry(keys.session.graph.by_id, symbol(name))
    unit = units.Unit(
        check=PYTEST, subject=units.TestCase(test=test, case=None)
    )
    return entry(keys.analysis.static_unit_keys((unit,)), unit)


TEST_IMPORT: Final = "test_billing.py::test_bill"


TEST_OTHER: Final = "test_billing.py::test_other"


BILLING_TESTS: Final = """def test_bill():
    import billing
    assert billing.bill() == 4


def test_other():
    assert True
"""


BILLING_IMPORT: Final = (
    "from basket import rate\n\ndef bill():\n    return rate()\n"
)


@pytest.mark.parametrize(
    "other",
    FrozenList((
        "basket.py",
        "other/basket.py",
        "other/basket/__init__.py",
        "other/basket.pyi",
    )),
)
def test_only_tests_reaching_a_shadowed_import_require_execution(
    other: str,
) -> None:
    worktree = FakeWorktree(
        Path("/repo"),
        FrozenOrderedDict((
            ("pytest.ini", "[pytest]\npythonpath = lib other\n"),
            ("lib/basket.py", "def rate(): return 4\n"),
            ("other/item.py", ""),
            ("lib/billing.py", BILLING_IMPORT),
            ("test_billing.py", BILLING_TESTS),
        )),
    )
    before = _keys(worktree)
    clean = _test_key(before, TEST_OTHER)
    assert isinstance(clean, str)
    assert isinstance(_test_key(before, TEST_IMPORT), str)
    worktree.write(other, b"def rate(): return 9\n")
    worktree.stage()
    shadowed = _refreshed(before)
    refused = _test_key(shadowed, TEST_IMPORT)
    assert not isinstance(refused, str)
    assert "basket" in str(refused)
    assert _test_key(shadowed, TEST_OTHER) == clean
    assert _test_key(_keys(worktree), TEST_IMPORT) == refused
    worktree.write(other, None)
    worktree.stage()
    restored = _refreshed(shadowed)
    assert _test_key(restored, TEST_IMPORT) == _test_key(before, TEST_IMPORT)


@pytest.mark.parametrize(
    "setup", FrozenList(("import basket\n", 'pytest_plugins = "basket"\n'))
)
def test_a_conflict_in_shared_setup_only_affects_tests_below_it(
    tmp_path: Path,
    setup: str,
) -> None:
    worktree = FakeWorktree(
        tmp_path,
        FrozenOrderedDict((
            ("pytest.ini", "[pytest]\npythonpath = lib\n"),
            ("lib/basket.py", ""),
            ("spec/lib/basket.py", ""),
            ("spec/pytest.ini", "[pytest]\npythonpath = lib\n"),
            ("spec/conftest.py", setup),
            ("spec/test_one.py", "def test_one(): pass\n"),
            ("test_billing.py", BILLING_TESTS),
        )),
    )
    graph = GraphStore.open(tmp_path / "graph.db")
    application = amend(
        configured_workspace.librarian(worktree), to(Librarian, graph=graph)
    )
    before = Keys.opened(application)
    assert isinstance(before, Keys)
    affected = "spec/test_one.py::test_one"
    assert "basket" in str(_test_key(before, affected))
    unaffected = _test_key(before, TEST_OTHER)
    assert isinstance(unaffected, str)
    worktree.write("spec/pytest.ini", None)
    worktree.stage()
    refreshed = _refreshed(before)
    assert isinstance(_test_key(refreshed, affected), str)
    assert _test_key(refreshed, TEST_OTHER) == unaffected
    reopened = Keys.opened(application)
    assert isinstance(reopened, Keys)
    assert _test_key(refreshed, affected) == _test_key(reopened, affected)


def test_only_fixture_users_reach_its_import_even_if_another_test_names_the_file(
    tmp_path: Path,
) -> None:
    source = """import pytest

@pytest.fixture
def price():
    import basket
    return basket.rate()
"""
    worktree = FakeWorktree(
        tmp_path,
        FrozenOrderedDict((
            ("pytest.ini", "[pytest]\npythonpath = lib\n"),
            ("basket.py", "def rate(): return 9\n"),
            ("lib/basket.py", "def rate(): return 4\n"),
            ("conftest.py", source),
            (
                "test_billing.py",
                "def test_bill(price): assert price == 4\n\ndef test_other():\n    import lib.basket\n    assert lib.basket.rate() == 4\n",
            ),
        )),
    )
    application = amend(
        configured_workspace.librarian(worktree),
        to(
            Librarian,
            graph=GraphStore.open(tmp_path / "graph.db"),
        ),
    )
    before = Keys.opened(application)
    assert isinstance(before, Keys)
    assert "basket" in str(_test_key(before, TEST_IMPORT))
    clean = _test_key(before, TEST_OTHER)
    assert isinstance(clean, str)
    worktree.write(
        "conftest.py",
        source.replace(
            "    import basket", "    from lib import basket"
        ).encode(),
    )
    worktree.stage()
    after = _refreshed(before)
    assert isinstance(_test_key(after, TEST_IMPORT), str)
    assert _test_key(after, TEST_OTHER) == clean
    reopened = Keys.opened(application)
    assert isinstance(reopened, Keys)
    assert _test_key(reopened, TEST_IMPORT) == _test_key(after, TEST_IMPORT)


def test_a_provider_outside_the_tests_search_path_does_not_justify_reuse(
    tmp_path: Path,
) -> None:
    worktree = FakeWorktree(
        tmp_path,
        FrozenOrderedDict((
            ("pytest.ini", "[pytest]\npythonpath = lib\n"),
            ("lib/billing.py", "def bill(): return 4\n"),
            ("spec/pytest.ini", "[pytest]\n"),
            ("spec/test_billing.py", BILLING_TESTS),
            ("test_billing.py", BILLING_TESTS),
        )),
    )
    application = amend(
        configured_workspace.librarian(worktree),
        to(
            Librarian,
            graph=GraphStore.open(tmp_path / "graph.db"),
        ),
    )
    before = Keys.opened(application)
    assert isinstance(before, Keys)
    assert isinstance(_test_key(before, TEST_IMPORT), str)
    assert "outside" in str(_test_key(before, f"spec/{TEST_IMPORT}"))
    assert isinstance(_test_key(before, f"spec/{TEST_OTHER}"), str)
    worktree.write("pytest.ini", b"[pytest]\n")
    worktree.stage()
    after = _refreshed(before)
    reopened = Keys.opened(application)
    assert isinstance(reopened, Keys)
    assert after.session.graph.files == reopened.session.graph.files
    assert after.session.graph.files != before.session.graph.files
    assert after.session.uncertain_imports == reopened.session.uncertain_imports
    assert not after.session.uncertain_imports


@pytest.mark.parametrize(
    "imports",
    FrozenList((
        "lazy import basket as source",
        "import bridge as source",
    )),
)
def test_a_lazy_import_conflict_follows_reads_of_the_binding(
    imports: str,
) -> None:
    tests = f"""{imports}

def test_bill():
    assert source.rate() == 4

def test_other():
    assert True
"""
    worktree = FakeWorktree(
        Path("/repo"),
        FrozenOrderedDict((
            ("pytest.ini", "[pytest]\npythonpath = lib\n"),
            ("basket.py", "def rate(): return 9\n"),
            ("lib/basket.py", "def rate(): return 4\n"),
            ("bridge.py", "lazy from basket import rate\n"),
            ("test_billing.py", tests),
        )),
    )
    keys = _keys(worktree)
    assert "basket" in str(_test_key(keys, TEST_IMPORT))
    assert isinstance(_test_key(keys, TEST_OTHER), str)


@pytest.mark.parametrize(
    ("file", "source"),
    FrozenList((
        ("part/pytest.ini", "[pytest]\npythonpath = ../shared\n"),
        ("part/pytest.ini", "[pytest]\npythonpath = ../part/../shared\n"),
        ("part/pytest.toml", '[pytest]\npythonpath = ["../shared"]\n'),
        ("part/pyproject.toml", '[tool.pytest]\npythonpath = ["../shared"]\n'),
        (
            "part/pyproject.toml",
            '[tool.pytest.ini_options]\npythonpath = "../shared"\n',
        ),
    )),
)
def test_a_package_can_import_from_a_tracked_sibling(
    file: str,
    source: str,
) -> None:
    worktree = FakeWorktree(
        Path("/repo"),
        FrozenOrderedDict((
            (file, source),
            ("shared/basket.py", "def rate(): return 4\n"),
            ("shared/billing.py", BILLING_IMPORT),
            ("part/test_billing.py", BILLING_TESTS),
        )),
    )
    before = _keys(worktree)
    assert before.session.collection.python_roots == (repo_path("shared"),)
    billing = f"part/{TEST_IMPORT}"
    key = _test_key(before, billing)
    assert isinstance(key, str)
    worktree.write("billing.py", b"def bill(): return 9\n")
    worktree.stage()
    after = _refreshed(before)
    assert "billing" in str(_test_key(after, billing))
    assert _test_key(after, billing) == _test_key(_keys(worktree), billing)

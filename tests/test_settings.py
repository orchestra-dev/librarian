from dataclasses import replace
from pathlib import Path
from typing import Final
lazy from collections.abc import Iterable, Iterator

import pytest
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
lazy from std.collections import OrderedSequence

from librarian.core import units
from librarian.core.collection import Miscollected
from librarian.core.declared_reads import Reach
from librarian.core.digests import Digest
from librarian.core.holds import (
    Agent,
    AgentName,
    Aspect,
    Claim,
    Read,
    Stated,
    fingerprint,
)
from librarian.core.indexers import Commands, Disabled
from librarian.core.keys import (
    KEY_FORMAT,
    IndexBehind,
    Indexed,
    Interpreter,
    InterpreterLags,
    NoIndex,
    Pins,
    Snapshot,
    Threading,
    Unlocked,
    Version,
)
from librarian.core.lockfiles import Configs
from librarian.core.reaches import keying
from librarian.core.resync import Since
from librarian.core.scip import NO_CONTENTS, index_meta
from librarian.core.selection import (
    ByField,
    ByPath,
    Exactly,
    Graph,
    Selection,
    Settings,
    import_graph,
    select,
)
from librarian.core.settings import (
    ROOT_KEY,
    ConfigKey,
    Entry,
    InvalidKeyPath,
    Item,
    KeyPath,
    Named,
    Setting,
    config_settings,
    key_path,
)
from librarian.core.tree import RepoPath, file_tree
from librarian.shell.application import Librarian
from librarian.shell.infrastructure.graph import GraphStore
from librarian.shell.interfaces.library import Keys
from librarian.shell.manifests import read_config
from librarian.shell.version import VERSION
from tests.fakes import (
    EMPTY_INDEX,
    TREE_ROOT,
    FakeGraph,
    FakeHolds,
    FakeIndex,
    FakeNotes,
    FakeOutcomes,
    FakeTree,
    FakeWorktree,
    IndexPresence,
)
from tests.support import (
    PINS,
    entry,
    init,
    regular,
    repo_path,
    sample,
    symbol,
    tracked_file,
)
from tests.test_data_keys import PYTEST
lazy from librarian.core.keys import Key
lazy from librarian.core.lockfiles import Modules
lazy from librarian.core.reaches import UnitKey
lazy from librarian.core.settings import SettingDigests

PYPROJECT: Final = "pyproject.toml"
CONFIG: Final = """\
[project]
name = "demo"

[tool.ruff]
line-length = 80

[tool.importlinter]
root_package = "demo"
"""
LINTER_EDITED: Final = CONFIG.replace(
    'root_package = "demo"', 'root_package = "other"'
)
REFORMATTED: Final = """\
[tool.importlinter]
root_package    =    'demo'

[tool]
ruff = { line-length = 80 }

[project]
name = "demo"
"""
LOCK: Final = """\
[[package]]
name = "ruff"
version = "0.1"

[[package]]
name = "pydantic"
version = "2.0"
"""
TWICE: Final = LOCK + '\n[[package]]\nname = "ruff"\nversion = "0.2"\n'
RUN: Final = Agent(name=AgentName("lint"))
TREE: Final = file_tree(FrozenList((repo_path(PYPROJECT), repo_path("a.py"))))


def _path(text: str) -> KeyPath:
    found = key_path(text)
    assert isinstance(found, KeyPath)
    return found


def _named(*names: str) -> KeyPath:
    return KeyPath(
        parts=FrozenList(Named(name=ConfigKey(name)) for name in names)
    )


def _settings(text: str, path: str = PYPROJECT) -> SettingDigests:
    return config_settings(
        read_config(repo_path(path), text=text), content=Digest("whole")
    )


def _configs(settings: Iterable[tuple[RepoPath, SettingDigests]]) -> Configs:
    return Configs.of(FrozenOrderedDict(settings))


def _snapshot(text: str) -> Snapshot:
    return Snapshot(
        tree=TREE,
        graph=Graph.of(
            import_graph(FrozenList(), tree=TREE),
            symbols=FrozenList(),
            edges=FrozenList(),
            configs=_configs(((repo_path(PYPROJECT), _settings(text)),)),
        ),
        files=FrozenOrderedDict(((repo_path(PYPROJECT), regular(text)),)),
        pins=PINS,
    )


def _under(under: str) -> Settings:
    return Settings(
        of=Exactly(file=tracked_file(TREE, PYPROJECT)), under=_path(under)
    )


def _reading(under: str) -> Claim:
    selection = _under(under)
    return Claim(
        holder=RUN,
        writes=FrozenList(),
        reads=FrozenList((Read(selection=selection, aspect=Aspect.BODY),)),
        intent=Stated(text="check"),
    )


def _key(under: str, *, snapshot: Snapshot) -> Key:
    return fingerprint(_reading(under), snapshot=snapshot)


def test_a_key_path_names_tables_items_and_quoted_keys() -> None:
    assert _path('tool.ruff.lint.per-file-ignores."tests/**"') == _named(
        "tool", "ruff", "lint", "per-file-ignores", "tests/**"
    )
    assert _path("package[zope.interface].version") == KeyPath(
        parts=FrozenList((
            Named(name=ConfigKey("package")),
            Item(name=ConfigKey("zope.interface")),
            Named(name=ConfigKey("version")),
        ))
    )
    assert key_path("") == ROOT_KEY


@pytest.mark.parametrize(
    "text", FrozenList(("a..b", "a.", ".a", "a[", "a b", "a[]"))
)
def test_a_malformed_key_path_is_refused(text: str) -> None:
    assert key_path(text) == InvalidKeyPath(text=text)


@pytest.mark.parametrize(
    "text",
    FrozenList((
        "tool.ruff",
        'tool."tests/**"',
        "package[ruff].version",
        "[x]",
    )),
)
def test_a_key_path_renders_as_it_parses(text: str) -> None:
    assert str(_path(text)) == text


def test_reformatting_a_config_changes_no_setting() -> None:
    assert _settings(REFORMATTED) == _settings(CONFIG)


def test_a_json_config_digests_its_values_whatever_their_order() -> None:
    assert _settings('{"b": [1, 2], "a": {"c": null}}', "x.json") == (
        _settings('{\n  "a": {"c": null},\n  "b": [1, 2]\n}', "x.json")
    )


def test_named_array_entries_are_items() -> None:
    assert FrozenList(_settings(LOCK, "uv.lock")) == FrozenList((
        _path("package[ruff].name"),
        _path("package[ruff].version"),
        _path("package[pydantic].name"),
        _path("package[pydantic].version"),
    ))


def test_entries_sharing_a_name_are_one_setting() -> None:
    assert FrozenList(_settings(TWICE, "uv.lock")) == FrozenList((
        _path("package[ruff]"),
        _path("package[pydantic].name"),
        _path("package[pydantic].version"),
    ))


def test_an_unreadable_config_is_one_setting_of_its_content() -> None:
    assert _settings("[tool", PYPROJECT) == FrozenOrderedDict((
        (ROOT_KEY, Digest("whole")),
    ))


def test_settings_select_what_lies_at_or_below_the_path() -> None:
    snapshot = _snapshot(CONFIG)
    found = select(
        _under("tool.importlinter"), tree=snapshot.tree, graph=snapshot.graph
    )
    assert found == FrozenOrderedSet((
        Setting(
            file=tracked_file(TREE, PYPROJECT),
            path=_path("tool.importlinter.root_package"),
        ),
    ))


def test_a_path_inside_a_value_selects_the_value() -> None:
    snapshot = _snapshot(CONFIG)
    found = select(
        _under("project.name.deeper"), tree=snapshot.tree, graph=snapshot.graph
    )
    assert FrozenList(found) == FrozenList((
        Setting(file=tracked_file(TREE, PYPROJECT), path=_path("project.name")),
    ))


def test_an_edit_changes_only_keys_that_read_the_changed_setting() -> None:
    before, after = _snapshot(CONFIG), _snapshot(LINTER_EDITED)
    assert _key("tool.importlinter", snapshot=before) != _key(
        "tool.importlinter", snapshot=after
    )
    assert _key("tool.ruff", snapshot=before) == _key(
        "tool.ruff", snapshot=after
    )


def test_reformatting_changes_no_key() -> None:
    assert _key("tool", snapshot=_snapshot(CONFIG)) == _key(
        "tool", snapshot=_snapshot(REFORMATTED)
    )


def test_adding_a_setting_under_the_path_changes_the_key() -> None:
    grown = CONFIG + "\n[tool.importlinter.extra]\nkey = 1\n"
    assert _key("tool.importlinter", snapshot=_snapshot(CONFIG)) != _key(
        "tool.importlinter", snapshot=_snapshot(grown)
    )


def _librarian(worktree: FakeWorktree) -> Librarian:
    return Librarian(
        checkout=worktree,
        holds=FakeHolds(),
        graph=FakeGraph(),
        notes=FakeNotes(),
        outcomes=FakeOutcomes(),
        index=FakeIndex(stored=NO_CONTENTS),
        indexer=EMPTY_INDEX,
        tree=FakeTree(root=TREE_ROOT),
        indexers=Disabled(),
    )


def _opened(librarian: Librarian, *, since: Since | None = None) -> Snapshot:
    found = librarian.keys(since=since)
    assert isinstance(found, Snapshot)
    return found


def test_keying_ignores_untracked_librarian_settings_until_staged() -> None:
    worktree = FakeWorktree(
        Path("/repo"), FrozenOrderedDict((("a.py", "x = 1\n"),))
    )
    librarian = _librarian(worktree)
    before = _opened(librarian)
    worktree.write(PYPROJECT, b'[tool.librarian]\ndata = ["a.py"]\n')
    assert _opened(librarian).declarations == before.declarations
    worktree.stage()
    assert _opened(librarian).declarations != before.declarations


RESOLVED: Final = Interpreter(
    implementation="cpython",
    version=Version("3.15.2"),
    build="3.15.2 (main) [Clang]",
    machine="x86_64",
    threading=Threading.GIL,
)


def test_a_leftover_tree_interpreter_without_a_tracked_lock_cannot_change_keys() -> (
    None
):
    worktree = FakeWorktree(
        Path("/repo"),
        FrozenOrderedDict(((".python-version", "3.15.2\n"), ("a.md", ""))),
    )
    fresh = _librarian(worktree)
    before = _opened(fresh)
    warm = replace(fresh, tree=FakeTree(root=TREE_ROOT, resolved=RESOLVED))
    worktree.write("uv.lock", b"")
    assert _opened(warm).pins == before.pins
    worktree.stage()
    assert _opened(warm).pins.interpreter == RESOLVED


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
    built = replace(
        NO_CONTENTS, meta=replace(NO_CONTENTS.meta, commands=commands)
    )
    indexed = replace(
        _librarian(worktree),
        index=FakeIndex(stored=built),
        tree=FakeTree(root=TREE_ROOT, resolved=RESOLVED),
        indexers=Commands(steps=commands),
    )
    assert _opened(indexed).pins == Pins(
        key_format=KEY_FORMAT,
        librarian=VERSION,
        python=Version("3.15.2"),
        interpreter=RESOLVED,
        indexers=FrozenList(),
        index=Indexed.by(commands),
    )


def test_a_tree_whose_interpreter_lags_the_python_pin_refuses_to_key() -> None:
    worktree = FakeWorktree(
        Path("/repo"),
        FrozenOrderedDict((
            (".python-version", "3.15\n"),
            ("uv.lock", ""),
            ("a.md", ""),
        )),
    )
    commands = FrozenList(("scip-python index",))
    built = replace(
        NO_CONTENTS, meta=replace(NO_CONTENTS.meta, commands=commands)
    )
    resolved = Interpreter(
        implementation="cpython",
        version=Version("3.14.1"),
        build="3.14.1 (main) [Clang]",
        machine="x86_64",
        threading=Threading.GIL,
    )
    lagging = replace(
        _librarian(worktree),
        index=FakeIndex(stored=built),
        tree=FakeTree(root=TREE_ROOT, resolved=resolved),
        indexers=Commands(steps=commands),
    )
    assert lagging.keys() == InterpreterLags(
        requested=Version("3.15"), resolved=resolved
    )


def test_a_checkout_without_an_index_refuses_to_key() -> None:
    worktree = FakeWorktree(Path("/repo"), FrozenOrderedDict((("a.md", ""),)))
    unindexed = replace(
        _librarian(worktree),
        index=FakeIndex(stored=NO_CONTENTS, presence=IndexPresence.MISSING),
    )
    assert unindexed.keys() == NoIndex()


def test_refreshed_keys_read_the_edited_config() -> None:
    worktree = FakeWorktree(
        Path("/repo"), FrozenOrderedDict(((PYPROJECT, CONFIG), ("a.py", "")))
    )
    librarian = _librarian(worktree)
    before = _opened(librarian)
    worktree.write(PYPROJECT, LINTER_EDITED.encode())
    worktree.stage()
    after = _opened(
        librarian,
        since=Since(
            session=before, changed=FrozenOrderedSet((repo_path(PYPROJECT),))
        ),
    )
    assert after.graph.configs == _snapshot(LINTER_EDITED).graph.configs
    assert before.graph.configs == _snapshot(CONFIG).graph.configs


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
    found = Keys.opened(_librarian(worktree))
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


LOCKED: Final = """\
[[package]]
name = "ruff"
version = "1.0"

[[package]]
name = "six"
version = "1.0"
"""


def _installed(root: Path, name: str, *, top_level: str) -> Path:
    found = root / f".venv/lib/python3.15/site-packages/{name}-1.0.dist-info"
    found.mkdir(parents=True)
    _ = (found / "METADATA").write_text(f"Name: {name}\nVersion: 1.0\n")
    _ = (found / "top_level.txt").write_text(top_level)
    return found


def _modules(keys: Keys) -> Modules:
    return keys.session.graph.configs.environment.modules


def test_environment_follows_metadata_edits_in_existing_distributions(
    tmp_path: Path,
) -> None:
    ruff = _installed(tmp_path, "ruff", top_level="ruff\n")
    worktree = FakeWorktree(
        tmp_path,
        FrozenOrderedDict((("a.py", "import ruff\n"), ("uv.lock", LOCKED))),
    )
    keys = _keys(worktree)
    _ = (ruff / "top_level.txt").write_text("other\n")
    worktree.write("a.py", b"import ruff\nimport os\n")
    worktree.stage()
    edited = _refreshed(keys)
    _ = _installed(tmp_path, "six", top_level="six\n")
    grown = _refreshed(edited)
    assert _modules(edited) == FrozenOrderedDict((
        ("other", FrozenOrderedSet(("ruff",))),
    ))
    assert _modules(grown) == FrozenOrderedDict((
        ("other", FrozenOrderedSet(("ruff",))),
        ("six", FrozenOrderedSet(("six",))),
    ))


def test_new_and_removed_plugins_match_a_fresh_open(tmp_path: Path) -> None:
    folder = _installed(tmp_path, "six", top_level="six\n")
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
    six = _installed(tmp_path, "six", top_level="six\n")
    _ = _installed(tmp_path, "ruff", top_level="ruff\n")
    _ = (six / "entry_points.txt").write_text("[pytest11]\nsix = six.plugin\n")
    worktree = FakeWorktree(
        tmp_path,
        FrozenOrderedDict((("a.py", "import ruff\n"), ("uv.lock", LOCKED))),
    )
    plugins = _keys(worktree).session.graph.configs.environment.plugins
    assert plugins == FrozenOrderedSet(("six",))


def test_keying_refuses_an_installed_package_the_lock_doesnt_list(
    tmp_path: Path,
) -> None:
    _ = _installed(tmp_path, "ruff", top_level="ruff\n")
    _ = _installed(tmp_path, "extra", top_level="extra\n")
    worktree = FakeWorktree(
        tmp_path,
        FrozenOrderedDict((("a.py", "import ruff\n"), ("uv.lock", LOCKED))),
    )
    refused = _librarian(worktree).keys()
    assert isinstance(refused, Unlocked)
    assert str(refused) == "extra 1.0 is installed but the lock doesn't list it"


def test_keying_refuses_an_index_built_from_older_files() -> None:
    worktree = FakeWorktree(Path("/repo"), FrozenOrderedDict((("a.py", ""),)))
    built = replace(
        NO_CONTENTS,
        meta=index_meta(
            None,
            commands=FrozenList(("scip-python index",)),
            sources=FrozenOrderedDict((("a.py", b"old = 1\n"),)),
        ),
    )
    librarian = replace(
        _librarian(worktree),
        index=FakeIndex(stored=built),
        indexers=Commands(steps=built.meta.commands),
    )
    assert librarian.keys() == IndexBehind(
        paths=FrozenList((repo_path("a.py"),))
    )
    current = replace(
        built,
        meta=index_meta(
            None,
            commands=FrozenList(("scip-python index",)),
            sources=FrozenOrderedDict((("a.py", b""),)),
        ),
    )
    assert isinstance(
        replace(librarian, index=FakeIndex(stored=current)).keys(), Snapshot
    )


IGNORES: Final = """\
[tool.ruff.lint]
select = ["E"]

[tool.ruff.lint.per-file-ignores]
"tests/**" = ["S101"]
"src/**/gen_*.py" = ["E501"]
"__init__.py" = ["F401"]
"""
TESTS_EDITED: Final = IGNORES.replace('["S101"]', '["S101", "D"]')
WIDE: Final = """\
[tool.ruff.lint.per-file-ignores]
"tests/*" = ["S101"]
"!src/**" = ["D"]
"""
WIDE_EDITED: Final = WIDE.replace('["S101"]', '["S101", "D"]')
NESTED: Final = "packages/demo/pyproject.toml"
FILES: Final = FrozenList((
    "src/a.py",
    "src/x/gen_b.py",
    "src/x/__init__.py",
    "tests/test_a.py",
    "tests/a/b.py",
    "packages/demo/tests/test_b.py",
))
IGNORED_TREE: Final = file_tree(
    FrozenList(map(repo_path, (PYPROJECT, NESTED, *FILES)))
)


def _ignores_session(text: str) -> Snapshot:
    return Snapshot(
        tree=IGNORED_TREE,
        graph=Graph.of(
            import_graph(FrozenList(), tree=IGNORED_TREE),
            symbols=FrozenList(),
            edges=FrozenList(),
            configs=_configs(
                (repo_path(path), _settings(text, path))
                for path in (PYPROJECT, NESTED)
            ),
        ),
        files=FrozenOrderedDict(
            (repo_path(path), regular(text)) for path in (PYPROJECT, NESTED)
        ),
        pins=PINS,
    )


def _by_path(file: str, *, config: str = PYPROJECT) -> ByPath:
    return ByPath(
        of=Settings(
            of=Exactly(file=tracked_file(IGNORED_TREE, config)),
            under=_path("tool.ruff.lint.per-file-ignores"),
        ),
        files=Exactly(file=tracked_file(IGNORED_TREE, file)),
    )


def _entries(
    selection: Selection,
    *,
    snapshot: Snapshot,
) -> OrderedSequence[str]:
    return FrozenList(
        str(node.path)
        for node in select(selection, tree=snapshot.tree, graph=snapshot.graph)
        if isinstance(node, Setting)
    )


def _ignores_key(file: str, *, snapshot: Snapshot) -> Key:
    claim = Claim(
        holder=RUN,
        writes=FrozenList(),
        reads=FrozenList((Read(selection=_by_path(file), aspect=Aspect.BODY),)),
        intent=Stated(text="check"),
    )
    return fingerprint(claim, snapshot=snapshot)


@pytest.mark.parametrize(
    ("file", "config", "entries"),
    FrozenList((
        ("tests/test_a.py", PYPROJECT, ('"tests/**"',)),
        ("src/a.py", PYPROJECT, ()),
        ("src/x/gen_b.py", PYPROJECT, ('"src/**/gen_*.py"',)),
        ("src/x/__init__.py", PYPROJECT, ('"__init__.py"',)),
        ("packages/demo/tests/test_b.py", PYPROJECT, ()),
        ("packages/demo/tests/test_b.py", NESTED, ('"tests/**"',)),
        ("tests/test_a.py", NESTED, ()),
    )),
)
def test_path_keyed_entries_apply_to_the_files_their_globs_match(
    file: str,
    config: str,
    entries: OrderedSequence[str],
) -> None:
    found = _entries(
        _by_path(file, config=config), snapshot=_ignores_session(IGNORES)
    )
    table = "tool.ruff.lint.per-file-ignores"
    assert found == FrozenList(f"{table}.{entry}" for entry in entries)


def test_by_path_keeps_a_table_without_entries() -> None:
    empty = "[tool.ruff.lint.per-file-ignores]\n"
    found = _entries(_by_path("src/a.py"), snapshot=_ignores_session(empty))
    assert found == FrozenList(("tool.ruff.lint.per-file-ignores",))


def test_editing_a_path_entry_changes_only_keys_of_files_it_matches() -> None:
    before, after = _ignores_session(IGNORES), _ignores_session(TESTS_EDITED)
    assert _ignores_key("tests/test_a.py", snapshot=before) != _ignores_key(
        "tests/test_a.py", snapshot=after
    )
    assert _ignores_key("src/a.py", snapshot=before) == _ignores_key(
        "src/a.py", snapshot=after
    )


def test_editing_a_star_entry_changes_keys_of_files_in_nested_folders() -> None:
    before, after = _ignores_session(WIDE), _ignores_session(WIDE_EDITED)
    assert _ignores_key("tests/a/b.py", snapshot=before) != _ignores_key(
        "tests/a/b.py", snapshot=after
    )
    assert _ignores_key("src/a.py", snapshot=before) == _ignores_key(
        "src/a.py", snapshot=after
    )


@pytest.mark.parametrize("file", FILES)
def test_a_negated_entry_applies_to_every_file(file: str) -> None:
    found = _entries(_by_path(file), snapshot=_ignores_session(WIDE))
    assert 'tool.ruff.lint.per-file-ignores."!src/**"' in found


EXCEPTIONS_FILE: Final = "exceptions.toml"
EXCEPTIONS: Final = """\
[[exception]]
path = "src/a.py"
rule = "unused"
names = ["f"]
reason = "external caller"

[[exception]]
path = "tests/**"
rule = "comment"
reason = "fixtures"
"""
EXCEPTION_EDITED: Final = EXCEPTIONS.replace('"fixtures"', '"generated"')
EXCEPTION_INSERTED: Final = EXCEPTIONS.replace(
    "[[exception]]",
    '[[exception]]\npath = "src/x/**"\nrule = "unused"\n\n[[exception]]',
    1,
)
EXCEPTION_TREE: Final = file_tree(
    FrozenList(map(repo_path, (EXCEPTIONS_FILE, *FILES)))
)


def _exceptions_session(text: str) -> Snapshot:
    return Snapshot(
        tree=EXCEPTION_TREE,
        graph=Graph.of(
            import_graph(FrozenList(), tree=EXCEPTION_TREE),
            symbols=FrozenList(),
            edges=FrozenList(),
            configs=_configs((
                (repo_path(EXCEPTIONS_FILE), _settings(text, EXCEPTIONS_FILE)),
            )),
        ),
        files=FrozenOrderedDict(((repo_path(EXCEPTIONS_FILE), regular(text)),)),
        pins=PINS,
    )


def _by_field(file: str) -> ByField:
    return ByField(
        of=Settings(
            of=Exactly(file=tracked_file(EXCEPTION_TREE, EXCEPTIONS_FILE)),
            under=_path("exception"),
        ),
        field=ConfigKey("path"),
        files=Exactly(file=tracked_file(EXCEPTION_TREE, file)),
    )


def _field_paths(file: str, *, text: str) -> OrderedSequence[str | None]:
    snapshot = _exceptions_session(text)
    return FrozenList(
        part.fields.get(ConfigKey("path"))
        for node in select(
            _by_field(file), tree=snapshot.tree, graph=snapshot.graph
        )
        if isinstance(node, Setting)
        for part in node.path.parts
        if isinstance(part, Entry)
    )


def _exception_key(file: str, *, text: str) -> Key:
    claim = Claim(
        holder=RUN,
        writes=FrozenList(),
        reads=FrozenList((
            Read(selection=_by_field(file), aspect=Aspect.BODY),
        )),
        intent=Stated(text="check"),
    )
    return fingerprint(claim, snapshot=_exceptions_session(text))


@pytest.mark.parametrize(
    ("file", "paths"),
    FrozenList((
        ("src/a.py", ("src/a.py",)),
        ("tests/a/b.py", ("tests/**",)),
        ("src/x/gen_b.py", ()),
    )),
)
def test_field_keyed_entries_apply_to_the_files_their_paths_match(
    file: str,
    paths: OrderedSequence[str],
) -> None:
    assert _field_paths(file, text=EXCEPTIONS) == FrozenList(paths)


def test_editing_a_field_keyed_entry_changes_only_keys_of_files_it_matches() -> (
    None
):
    assert _exception_key("tests/test_a.py", text=EXCEPTIONS) != _exception_key(
        "tests/test_a.py", text=EXCEPTION_EDITED
    )
    assert _exception_key("src/a.py", text=EXCEPTIONS) == _exception_key(
        "src/a.py", text=EXCEPTION_EDITED
    )


def test_inserting_an_entry_keeps_the_other_entries_settings() -> None:
    before = _settings(EXCEPTIONS, EXCEPTIONS_FILE)
    after = _settings(EXCEPTION_INSERTED, EXCEPTIONS_FILE)
    assert FrozenOrderedSet(before.items()) < FrozenOrderedSet(after.items())
    assert _exception_key("src/a.py", text=EXCEPTIONS) == _exception_key(
        "src/a.py", text=EXCEPTION_INSERTED
    )
    assert _field_paths("src/x/gen_b.py", text=EXCEPTION_INSERTED) == (
        FrozenList(("src/x/**",))
    )


COLLECTED_CHECK: Final = "spec/check_a.py"
TEST_NAMES: Final = "def verify_a():\n    pass\n\n\ndef test_a():\n    pass\n"
INI_CHECKS: Final = "python_files = check_*.py\npython_functions = verify_*\n"
TOML_CHECKS: Final = (
    'python_files = ["check_*.py"]\npython_functions = ["verify_*"]\n'
)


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


def test_pytest_options_from_the_environment_refuse_keying(
    tmp_path: Path,
) -> None:
    init(tmp_path)
    instance = Librarian.at(
        tmp_path,
        environment=FrozenOrderedDict[str, str]((
            ("PYTEST_ADDOPTS", "--ignore=spec"),
        )),
    )
    assert instance is not None
    refused = instance.keys()
    assert isinstance(refused, Miscollected)
    assert "PYTEST_ADDOPTS" in refused.reason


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
    before = Keys.opened(replace(_librarian(worktree), graph=graph))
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


@pytest.mark.parametrize(
    ("file", "contents"),
    FrozenList((
        ("pytest.ini", "[section\n"),
        ("pytest.ini", "[pytest]\npythonpath = ../outside\n"),
        ("pytest.ini", "[pytest]\naddopts = -o pythonpath=vendor\n"),
        ("pytest.toml", '[pytest]\npythonpath = ["/outside"]\n'),
        (PYPROJECT, '[tool.pytest]\npythonpath = "src"\n'),
        (PYPROJECT, '[tool.pytest]\npythonpath = ["untracked"]\n'),
        ("setup.cfg", "[pytest]\n"),
        ("pytest.toml", "[pytest]\npython_files = 4\n"),
        ("pytest.toml", TOML_CHECKS),
        (
            PYPROJECT,
            '[tool.pytest]\naddopts = "-q"\n[tool.pytest.ini_options]\ntestpaths = ["tests"]\n',
        ),
        ("spec/pyproject.toml", "[tool.pytest]\naddopts = 2\n"),
    )),
)
def test_invalid_collection_sources_refuse_keying(
    file: str,
    contents: str,
) -> None:
    worktree = FakeWorktree(
        Path("/repo"), FrozenOrderedDict(((file, contents),))
    )
    assert isinstance(_librarian(worktree).keys(), Miscollected)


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
    application = replace(_librarian(worktree), graph=graph)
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
    application = replace(
        _librarian(worktree), graph=GraphStore.open(tmp_path / "graph.db")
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
    application = replace(
        _librarian(worktree), graph=GraphStore.open(tmp_path / "graph.db")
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


@pytest.mark.parametrize(
    "path",
    FrozenList((
        "../../shared",
        "/shared",
        "D:/shared",
        "../missing",
        "missing/../../shared",
        "pytest.ini/../../shared",
        "../shared/basket.py/..",
    )),
)
def test_a_package_cannot_name_an_outside_or_untracked_python_root(
    path: str,
) -> None:
    worktree = FakeWorktree(
        Path("/repo"),
        FrozenOrderedDict((
            ("part/pytest.ini", f"[pytest]\npythonpath = {path}\n"),
            ("shared/basket.py", ""),
        )),
    )
    assert isinstance(_librarian(worktree).keys(), Miscollected)

from typing import Final

import pytest
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
lazy from std.collections import OrderedSequence

from librarian.core.agents import AgentName
from librarian.core.digests import Digest
from librarian.core.holds import (
    Agent,
    Aspect,
    Claim,
    Read,
    Stated,
    fingerprint,
)
from librarian.core.keys import Snapshot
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
    key_path,
)
from librarian.core.tree import file_tree
from tests import configured_snapshot
from tests.configured_snapshot import (
    TREE,
)
from tests.settings_inputs import CONFIG, LINTER_EDITED, PYPROJECT
from tests.support import PINS, regular, repo_path, tracked_file
lazy from librarian.core.keys import Key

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


def _path(text: str) -> KeyPath:
    found = key_path(text)
    assert isinstance(found, KeyPath)
    return found


def _named(*names: str) -> KeyPath:
    return KeyPath(
        parts=FrozenList(Named(name=ConfigKey(name)) for name in names)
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
    assert configured_snapshot.settings(
        REFORMATTED
    ) == configured_snapshot.settings(CONFIG)


def test_a_json_config_digests_its_values_whatever_their_order() -> None:
    assert configured_snapshot.settings(
        '{"b": [1, 2], "a": {"c": null}}', "x.json"
    ) == (
        configured_snapshot.settings(
            '{\n  "a": {"c": null},\n  "b": [1, 2]\n}', "x.json"
        )
    )


def test_named_array_entries_are_items() -> None:
    assert FrozenList(
        configured_snapshot.settings(LOCK, "uv.lock")
    ) == FrozenList((
        _path("package[ruff].name"),
        _path("package[ruff].version"),
        _path("package[pydantic].name"),
        _path("package[pydantic].version"),
    ))


def test_entries_sharing_a_name_are_one_setting() -> None:
    assert FrozenList(
        configured_snapshot.settings(TWICE, "uv.lock")
    ) == FrozenList((
        _path("package[ruff]"),
        _path("package[pydantic].name"),
        _path("package[pydantic].version"),
    ))


def test_an_unreadable_config_is_one_setting_of_its_content() -> None:
    assert configured_snapshot.settings(
        "[tool", PYPROJECT
    ) == FrozenOrderedDict(((ROOT_KEY, Digest("whole")),))


def test_settings_select_what_lies_at_or_below_the_path() -> None:
    snapshot = configured_snapshot.snapshot(CONFIG)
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
    snapshot = configured_snapshot.snapshot(CONFIG)
    found = select(
        _under("project.name.deeper"), tree=snapshot.tree, graph=snapshot.graph
    )
    assert FrozenList(found) == FrozenList((
        Setting(file=tracked_file(TREE, PYPROJECT), path=_path("project.name")),
    ))


def test_an_edit_changes_only_keys_that_read_the_changed_setting() -> None:
    before, after = (
        configured_snapshot.snapshot(CONFIG),
        configured_snapshot.snapshot(LINTER_EDITED),
    )
    assert _key("tool.importlinter", snapshot=before) != _key(
        "tool.importlinter", snapshot=after
    )
    assert _key("tool.ruff", snapshot=before) == _key(
        "tool.ruff", snapshot=after
    )


def test_reformatting_changes_no_key() -> None:
    assert _key("tool", snapshot=configured_snapshot.snapshot(CONFIG)) == _key(
        "tool", snapshot=configured_snapshot.snapshot(REFORMATTED)
    )


def test_adding_a_setting_under_the_path_changes_the_key() -> None:
    grown = CONFIG + "\n[tool.importlinter.extra]\nkey = 1\n"
    assert _key(
        "tool.importlinter", snapshot=configured_snapshot.snapshot(CONFIG)
    ) != _key("tool.importlinter", snapshot=configured_snapshot.snapshot(grown))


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


_ITEMS: Final = FrozenList(map(repo_path, (PYPROJECT, NESTED, *FILES)))


IGNORED_TREE: Final = file_tree(_ITEMS)


def _ignores_session(text: str) -> Snapshot:
    imports = import_graph(FrozenList(), tree=IGNORED_TREE)
    return Snapshot(
        tree=IGNORED_TREE,
        graph=Graph.of(
            imports,
            symbols=FrozenList(),
            edges=FrozenList(),
            configs=configured_snapshot.configs(
                (repo_path(path), configured_snapshot.settings(text, path))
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


SECOND_ITEMS: Final = FrozenList(map(repo_path, (EXCEPTIONS_FILE, *FILES)))


EXCEPTION_TREE: Final = file_tree(SECOND_ITEMS)


def _exceptions_session(text: str) -> Snapshot:
    imports = import_graph(FrozenList(), tree=EXCEPTION_TREE)
    return Snapshot(
        tree=EXCEPTION_TREE,
        graph=Graph.of(
            imports,
            symbols=FrozenList(),
            edges=FrozenList(),
            configs=configured_snapshot.configs((
                (
                    repo_path(EXCEPTIONS_FILE),
                    configured_snapshot.settings(text, EXCEPTIONS_FILE),
                ),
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
    ("file", "path_names"),
    FrozenList((
        ("src/a.py", ("src/a.py",)),
        ("tests/a/b.py", ("tests/**",)),
        ("src/x/gen_b.py", ()),
    )),
)
def test_field_keyed_entries_apply_to_the_files_their_paths_match(
    file: str,
    path_names: OrderedSequence[str],
) -> None:
    assert _field_paths(file, text=EXCEPTIONS) == FrozenList(path_names)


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
    before = configured_snapshot.settings(EXCEPTIONS, EXCEPTIONS_FILE)
    after = configured_snapshot.settings(EXCEPTION_INSERTED, EXCEPTIONS_FILE)
    assert FrozenOrderedSet(before.items()) < FrozenOrderedSet(after.items())
    assert _exception_key("src/a.py", text=EXCEPTIONS) == _exception_key(
        "src/a.py", text=EXCEPTION_INSERTED
    )
    assert _field_paths("src/x/gen_b.py", text=EXCEPTION_INSERTED) == (
        FrozenList(("src/x/**",))
    )

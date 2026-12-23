from typing import Final
lazy from collections.abc import Iterable

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
lazy from std.collections import OrderedSequence

from librarian.core.check import Proposed, config_proposed
from librarian.core.claims import (
    Edit,
    Reading,
    Terms,
    claim_of,
    describe,
    resolve,
    target_subject,
)
from librarian.core.digests import Digest
from librarian.core.holds import (
    Agent,
    AgentName,
    Aspect,
    Claim,
    Commit,
    Hold,
    HoldId,
    Read,
    Stated,
    claim_subjects,
    conflicts,
    fingerprint,
)
from librarian.core.keys import Key, Snapshot
from librarian.core.lockfiles import Configs
from librarian.core.selection import Exactly, Graph, Settings, import_graph
from librarian.core.settings import (
    ROOT_KEY,
    KeyPath,
    Setting,
    config_settings,
    key_path,
)
from librarian.core.tree import file_tree
from librarian.shell.manifests import read_config
from tests.support import PINS, repo_path, symbol, tracked_file
lazy from librarian.core.settings import SettingDigests

PYPROJECT: Final = "pyproject.toml"
CONFIG: Final = """\
[tool.ruff]
line-length = 80

[tool.ruff.lint]
select = ["E"]

[tool.importlinter]
root_package = "demo"
"""
TREE: Final = file_tree(FrozenList((repo_path(PYPROJECT), repo_path("a.py"))))
FILE: Final = tracked_file(TREE, PYPROJECT)
INTENT: Final = Stated(text="tidy")


def _settings(text: str) -> SettingDigests:
    config = read_config(repo_path(PYPROJECT), text=text)
    return config_settings(config, content=Digest("whole"))


def _graph(text: str) -> Graph:
    imports = import_graph(FrozenList(), tree=TREE)
    configs = Configs.of(
        FrozenOrderedDict(((repo_path(PYPROJECT), _settings(text)),))
    )
    return Graph.of(
        imports,
        symbols=FrozenList(),
        edges=FrozenList(),
        configs=configs,
    )


GRAPH: Final = _graph(CONFIG)


def _path(text: str) -> KeyPath:
    found = key_path(text)
    assert isinstance(found, KeyPath)
    return found


def _setting(text: str) -> Setting:
    match resolve(FrozenList((symbol(f"{PYPROJECT}::{text}"),)), graph=GRAPH):
        case FrozenOrderedDict() as found:
            (target,) = found.values()
            assert isinstance(target, Setting)
            return target
        case refused:
            raise AssertionError(refused)


def _claim(
    agent: str,
    *,
    writes: Iterable[str] = (),
    reads: Iterable[str] = (),
) -> Claim:
    return claim_of(
        AgentName(agent),
        terms=Terms(
            edits=FrozenOrderedSet(
                Edit(target=_setting(text), aspect=Aspect.BODY)
                for text in writes
            ),
            reads=FrozenList(
                Reading(target=_setting(text), aspect=Aspect.SIGNATURE)
                for text in reads
            ),
            intent=INTENT,
        ),
        tree=TREE,
    )


def _ruff(aspect: Aspect) -> Claim:
    return Claim(
        holder=Agent(name=AgentName("a")),
        writes=FrozenList(),
        reads=FrozenList((
            Read(
                selection=Settings(
                    of=Exactly(file=FILE), under=_path("tool.ruff")
                ),
                aspect=aspect,
            ),
        )),
        intent=INTENT,
    )


def _conflicts(mine: Claim, theirs: Claim) -> FrozenList[str]:
    hold = Hold(
        id=HoldId(1), claim=theirs, fingerprint=Key("held"), base=Commit("b")
    )
    input_conflicts = conflicts(
        mine,
        subjects=claim_subjects(mine, tree=TREE, graph=GRAPH),
        holds=FrozenOrderedDict((
            (hold, claim_subjects(theirs, tree=TREE, graph=GRAPH)),
        )),
    )
    mapped_describe = map(
        describe,
        input_conflicts,
    )
    return FrozenList(mapped_describe)


def test_a_config_symbol_id_names_a_setting_by_its_key_path() -> None:
    assert target_subject(_setting("tool.ruff")) == Setting(
        file=FILE, path=_path("tool.ruff")
    )
    assert _setting("") == Setting(file=FILE, path=ROOT_KEY)


def test_two_writes_to_one_setting_conflict() -> None:
    assert _conflicts(
        _claim("b", writes=("tool.ruff",)),
        _claim("a", writes=("tool.ruff",)),
    ) == FrozenList((
        "pyproject.toml::tool.ruff: you write its value, a writes its value (intent: 'tidy')",
    ))


def test_writes_to_sibling_settings_do_not_conflict() -> None:
    assert not _conflicts(
        _claim("b", writes=("tool.ruff",)),
        _claim("a", writes=("tool.importlinter",)),
    )


def test_a_write_below_a_held_setting_conflicts_even_when_new() -> None:
    assert _conflicts(
        _claim("b", writes=("tool.ruff.lint.extend-select",)),
        _claim("a", writes=("tool.ruff",)),
    )


def test_a_write_to_a_setting_conflicts_with_a_read_above_it() -> None:
    assert _conflicts(
        _claim("b", writes=("tool.ruff.lint.select",)),
        _claim("a", reads=("tool.ruff",)),
    ) == FrozenList((
        "pyproject.toml::tool.ruff.lint.select: you change its value, which a reads (intent: 'tidy')",
    ))


def test_a_read_of_a_setting_conflicts_with_a_held_write_below_it() -> None:
    assert _conflicts(
        _claim("b", reads=("tool.ruff",)),
        _claim("a", writes=("tool.ruff.line-length",)),
    ) == FrozenList((
        "pyproject.toml::tool.ruff.line-length: a changes its value, which you read (intent: 'tidy')",
    ))


def test_reads_of_one_setting_do_not_conflict() -> None:
    assert not _conflicts(
        _claim("b", reads=("tool.ruff",)),
        _claim("a", reads=("tool.ruff",)),
    )


def _edited(before: str, after: str) -> OrderedSequence[str]:
    proposal = config_proposed(
        Proposed(changes=FrozenList(), edits=FrozenOrderedSet()),
        path=repo_path(PYPROJECT),
        before=_settings(before),
        after=_settings(after),
    )
    assert all(edit.aspect is Aspect.BODY for edit in proposal.edits)
    return FrozenList(str(edit.target) for edit in proposal.edits)


def test_a_config_edit_claims_the_settings_it_changes() -> None:
    edited = CONFIG.replace("line-length = 80", "line-length = 90\nfix = true")
    assert _edited(CONFIG, edited) == FrozenList((
        "pyproject.toml::tool.ruff.line-length",
        "pyproject.toml::tool.ruff.fix",
    ))


def test_a_config_edit_that_drops_a_table_claims_its_settings() -> None:
    dropped = CONFIG.replace('[tool.importlinter]\nroot_package = "demo"\n', "")
    assert _edited(CONFIG, dropped) == FrozenList((
        "pyproject.toml::tool.importlinter.root_package",
    ))


def test_a_reformatting_config_edit_claims_nothing() -> None:
    assert not _edited(CONFIG, CONFIG.replace(" = ", "   =   "))


def _keyed(aspect: Aspect, text: str) -> Key:
    snapshot = Snapshot(
        tree=TREE,
        graph=_graph(text),
        files=FrozenOrderedDict(),
        pins=PINS,
    )
    return fingerprint(_ruff(aspect), snapshot=snapshot)


def test_a_presence_read_of_settings_keys_which_exist_and_not_their_values() -> (
    None
):
    before = _keyed(Aspect.PRESENCE, CONFIG)
    assert _keyed(Aspect.PRESENCE, CONFIG.replace("80", "90")) == before
    assert _keyed(Aspect.PRESENCE, CONFIG.replace('["E"]', '["E", "F"]')) == (
        before
    )
    assert _keyed(Aspect.PRESENCE, CONFIG.replace("80", "80\nfix = true")) != (
        before
    )
    assert _keyed(Aspect.PRESENCE, CONFIG.replace("line-length = 80", "")) != (
        before
    )


def test_a_write_below_a_presence_read_of_settings_conflicts() -> None:
    assert _conflicts(
        _claim("b", writes=("tool.ruff.line-length",)),
        _ruff(Aspect.PRESENCE),
    ) == FrozenList((
        "pyproject.toml::tool.ruff.line-length: you change its value, which a reads (intent: 'tidy')",
    ))

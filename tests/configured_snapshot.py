from typing import Final
lazy from collections.abc import Iterable

from std.collections import FrozenList, FrozenOrderedDict

from librarian.core.digests import Digest
from librarian.core.keys import Snapshot
from librarian.core.lockfiles import Configs
from librarian.core.selection import Graph, import_graph
from librarian.core.settings import config_settings
from librarian.core.tree import RepoPath, file_tree
from librarian.shell.manifests import read_config
from tests.settings_inputs import PYPROJECT
from tests.support import PINS, regular, repo_path
lazy from librarian.core.settings import SettingDigests

TREE: Final = file_tree(FrozenList(repo_path(PYPROJECT), repo_path("a.py")))


def settings(text: str, path_text: str = PYPROJECT) -> SettingDigests:
    config = read_config(repo_path(path_text), text=text)
    return config_settings(config, content=Digest("whole"))


def configs(settings: Iterable[tuple[RepoPath, SettingDigests]]) -> Configs:
    return Configs.of(FrozenOrderedDict.of_pairs(settings))


def snapshot(text: str) -> Snapshot:
    imports = import_graph(FrozenList(), tree=TREE)
    return Snapshot(
        tree=TREE,
        graph=Graph.of(
            imports,
            symbols=FrozenList(),
            edges=FrozenList(),
            configs=configs(((repo_path(PYPROJECT), settings(text)),)),
        ),
        files=FrozenOrderedDict((repo_path(PYPROJECT), regular(text))),
        pins=PINS,
    )

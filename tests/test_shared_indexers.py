from hashlib import sha256
from pathlib import Path
from typing import Final, final

import pytest
from std.collections import FrozenList, FrozenOrderedDict
from std.record import amend, record, to

from librarian.core.indexers import (
    NO_ENVIRONMENT,
    SCIP_PYTHON,
    SCIP_PYTHON_PATCH,
    SCIP_PYTHON_TAG,
    SCIP_TYPESCRIPT,
    IndexPlan,
)
from librarian.core.scip import IndexerPin
from librarian.shell.infrastructure.index.commands import (
    ProcessIndexer,
    SharedInstalls,
    indexer_cache,
    scip_python_patch,
)
from tests.commands import Command

PATCHED: Final = f"{SCIP_PYTHON_TAG}-{SCIP_PYTHON_PATCH}"
OTHER_PATCH: Final = "0" * 64
REPATCHED: Final = f"{SCIP_PYTHON_TAG}-{OTHER_PATCH}"
BUMPED: Final = amend(SCIP_PYTHON, to(IndexerPin, version=REPATCHED))


@final
@record
class CountingInstaller:
    journal: Path

    def __call__(self, spec: IndexerPin, into: Path) -> None:
        with self.journal.open("a", encoding="utf-8") as journal:
            _ = journal.write(f"{spec}\n")
        name = Path(spec.name).name
        tool = into / "node_modules" / ".bin" / name
        tool.parent.mkdir(parents=True)
        tool.touch()

    def installs(self) -> FrozenList[str]:
        if not self.journal.exists():
            return FrozenList()
        return FrozenList(self.journal.read_text(encoding="utf-8").split())


@final
@record
class Interrupted:
    def __call__(self, spec: IndexerPin, into: Path) -> None:
        (into / "node_modules").mkdir()
        raise KeyboardInterrupt(spec)


@final
@record
class Recorder:
    journal: Path

    def __call__(self, process: Command) -> str:
        with self.journal.open("a", encoding="utf-8") as journal:
            _ = journal.write(" ".join(process.arguments) + "\n")
        *_, output = process.arguments
        _ = Path(output).write_bytes(b"")
        return ""


def _installer(tmp_path: Path) -> CountingInstaller:
    return CountingInstaller(journal=tmp_path / "installs")


def _repo_indexer(
    tmp_path: Path,
    name: str,
    installer: CountingInstaller,
) -> ProcessIndexer:
    database = tmp_path / name / ".git" / "librarian" / "graph.db"
    indexer = ProcessIndexer.beside(
        database, installs=tmp_path / "shared", venv=tmp_path / "venv"
    )
    return amend(
        indexer,
        to(
            ProcessIndexer,
            installs=amend(
                indexer.installs, to(SharedInstalls, install=installer)
            ),
            start=Recorder(journal=tmp_path / "started"),
        ),
    )


def test_two_repositories_with_the_same_pins_install_once(
    tmp_path: Path,
) -> None:
    installer = _installer(tmp_path)
    shared = tmp_path / "shared"
    first = SharedInstalls(path=shared, install=installer)
    second = SharedInstalls(path=shared, install=installer)
    assert first.tool(SCIP_PYTHON) == second.tool(SCIP_PYTHON)
    assert second.tool(SCIP_TYPESCRIPT).exists()
    assert installer.installs() == FrozenList((
        str(SCIP_PYTHON),
        str(SCIP_TYPESCRIPT),
    ))


def test_an_install_is_kept_per_indexer_and_version(tmp_path: Path) -> None:
    installs = SharedInstalls(
        path=tmp_path / "shared", install=_installer(tmp_path)
    )
    assert installs.tool(SCIP_PYTHON) == (
        tmp_path
        / "shared"
        / "scip-python"
        / PATCHED
        / "node_modules"
        / ".bin"
        / "scip-python"
    )


def test_an_interrupted_install_is_not_used_and_installs_again(
    tmp_path: Path,
) -> None:
    shared = tmp_path / "shared"
    with pytest.raises(KeyboardInterrupt):
        _ = SharedInstalls(path=shared, install=Interrupted()).tool(SCIP_PYTHON)
    assert not (shared / "scip-python" / PATCHED).exists()
    installer = _installer(tmp_path)
    assert (
        SharedInstalls(path=shared, install=installer)
        .tool(SCIP_PYTHON)
        .exists()
    )
    assert installer.installs() == FrozenList((str(SCIP_PYTHON),))


def test_a_lost_rename_uses_the_winners_install(tmp_path: Path) -> None:
    shared = tmp_path / "shared"
    winner = _installer(tmp_path)
    loser = SharedInstalls(path=shared, install=winner)
    target = shared / "scip-python" / PATCHED

    def racing(spec: IndexerPin, into: Path) -> None:
        winner(spec, into)
        winner(spec, target)

    tool = SharedInstalls(path=shared, install=racing).tool(SCIP_PYTHON)
    assert tool == loser.tool(SCIP_PYTHON)
    assert FrozenList(path.name for path in target.parent.iterdir()) == (
        FrozenList((PATCHED,))
    )


def test_bumping_one_pin_installs_only_that_one(tmp_path: Path) -> None:
    installer = _installer(tmp_path)
    installs = SharedInstalls(path=tmp_path / "shared", install=installer)
    _ = installs.tool(SCIP_PYTHON)
    _ = installs.tool(SCIP_TYPESCRIPT)
    _ = installs.tool(BUMPED)
    _ = installs.tool(SCIP_TYPESCRIPT)
    assert installer.installs() == FrozenList((
        str(SCIP_PYTHON),
        str(SCIP_TYPESCRIPT),
        str(BUMPED),
    ))
    versions = (tmp_path / "shared" / "scip-python").iterdir()
    assert sorted(path.name for path in versions) == sorted((
        PATCHED,
        REPATCHED,
    ))


def test_repositories_run_the_shared_install_and_keep_no_indexer_files(
    tmp_path: Path,
) -> None:
    installer = _installer(tmp_path)
    tool = tmp_path / "shared/scip-typescript/0.6.2/node_modules/.bin"
    for name in ("one", "two"):
        root = tmp_path / name
        (root / ".git" / "librarian").mkdir(parents=True)
        outputs = _repo_indexer(tmp_path, name, installer).index(
            root,
            prepared=NO_ENVIRONMENT,
            plan=IndexPlan(
                project="app",
                setup=FrozenList(),
                commands=FrozenList((
                    f"npx --yes {SCIP_TYPESCRIPT} index --output {{output}}",
                )),
                environment=None,
                tsconfig=None,
            ),
            output=root / ".git" / "librarian" / "index.scip",
        )
        kept = (root / ".git" / "librarian").iterdir()
        assert outputs == FrozenList((b"",))
        assert not FrozenList(kept)
    assert installer.installs() == FrozenList((str(SCIP_TYPESCRIPT),))
    started = (tmp_path / "started").read_text(encoding="utf-8").splitlines()
    heads = (line.partition(" --output") for line in started)
    assert [head for head, _, _ in heads] == [
        f"{tool}/scip-typescript index"
    ] * 2


def test_the_shared_installs_follow_the_user_cache(tmp_path: Path) -> None:
    assert indexer_cache(
        FrozenOrderedDict[str, str]((("XDG_CACHE_HOME", str(tmp_path)),))
    ) == (tmp_path / "librarian" / "indexers")
    assert indexer_cache(FrozenOrderedDict[str, str]()) == (
        Path.home() / ".cache" / "librarian" / "indexers"
    )


def test_the_python_pin_names_the_tag_and_the_patch_it_builds() -> None:
    assert sha256(scip_python_patch()).hexdigest() == SCIP_PYTHON_PATCH
    assert f"scip-python@{PATCHED}" == str(SCIP_PYTHON)

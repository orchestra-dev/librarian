import sys
from os import environ
from pathlib import Path
from shutil import copytree, which
from subprocess import run
from tempfile import TemporaryDirectory
from typing import Final, final

from pydantic import ConfigDict, TypeAdapter, with_config
from pydantic.alias_generators import to_camel
from pygit2 import Signature, init_repository
from std.collections import FrozenList, FrozenOrderedDict
from std.record import record

from librarian.core import units
from librarian.core.keys import Version
from librarian.core.packages import DuplicatePackage
from librarian.core.recordings import unrecorded_reason
from librarian.core.tree import (
    File,
    FileTree,
    InvalidPath,
    NotAFile,
    RepoPath,
    Untracked,
    parse_path,
)
from librarian.core.units import Check, Recorded, RuleTool, ToolName, Unit
from librarian.shell.application import INDEXER_ENV, Librarian
from librarian.shell.interfaces.library import Keys
from librarian.shell.interfaces.vitest import RUNS_ENV, SETUP, record_vitest
from tools.recordings import DATA

FIXTURE: Final = DATA / "vitest"
TEST_FILE: Final = "tests/calc.test.ts"
SOURCE: Final = "calc.ts"
DOUBLES: Final = "calc > doubles"
SETUP_ENV: Final = "LIBRARIAN_VITEST_SETUP"
NO_INDEXER: Final = FrozenOrderedDict({INDEXER_ENV: ""})
OK: Final = 0
FAILED: Final = 1


@final
@record
class DevDependencies:
    vitest: str


@final
@with_config(ConfigDict(alias_generator=to_camel))
@record
class Package:
    dev_dependencies: DevDependencies


PACKAGE: Final = TypeAdapter(Package)


@final
@record
class Failed:
    reason: str


def _pinned() -> str:
    package = PACKAGE.validate_json((FIXTURE / "package.json").read_bytes())
    return package.dev_dependencies.vitest


def _committed(root: Path) -> Path:
    repository = init_repository(root)
    repository.index.add_all()
    repository.index.write()
    author = Signature("proof", "proof@example.com")
    _ = repository.create_commit(
        "HEAD", author, author, "fixture", repository.index.write_tree(), []
    )
    return root


def _librarian(root: Path) -> Librarian | Failed:
    found = Librarian.at(root, environment=NO_INDEXER)
    return (
        found
        if found is not None
        else Failed(reason=f"{root} is no repository")
    )


def _run_vitest(root: Path, *, runs: Path) -> Failed | None:
    npx = which("npx")
    if npx is None:
        return Failed(reason="npx is not installed")
    ran = run(
        (npx, "--yes", f"vitest@{_pinned()}", "run"),
        cwd=root,
        env=FrozenOrderedDict({
            **environ,
            RUNS_ENV: str(runs),
            SETUP_ENV: str(SETUP),
        }),
        check=False,
    )
    return None if ran.returncode == 0 else Failed(reason="vitest failed")


def _tracked(tree: FileTree, *, path: RepoPath | InvalidPath) -> Unit | Failed:
    match path:
        case RepoPath():
            return _test_unit(tree.file(path))
        case invalid:
            return Failed(reason=f"{TEST_FILE} is no path: {invalid}")


def _test_unit(file: File | Untracked | NotAFile) -> Unit | Failed:
    match file:
        case File():
            return Unit(
                check=CHECK, subject=units.NamedTest(file=file, name=DOUBLES)
            )
        case _:
            return Failed(reason=f"{TEST_FILE} is not a tracked file")


def _unit_key(keys: Keys) -> str | Failed:
    match _tracked(keys.tree, path=parse_path(TEST_FILE)):
        case Failed() as failed:
            return failed
        case unit:
            match found := keys.unit_keys((unit,)).get(unit):
                case str():
                    return found
                case _:
                    return Failed(reason=f"no key: {found}")


def _opened_key(opened: Keys | InvalidPath | DuplicatePackage) -> str | Failed:
    match opened:
        case Keys():
            return _unit_key(opened)
        case _:
            return Failed(reason=f"no keys: {opened}")


def _key(root: Path) -> str | Failed:
    match _librarian(root):
        case Failed() as failed:
            return failed
        case librarian:
            return _opened_key(Keys.opened(librarian))


def _edit(root: Path, *, old: str, new: str) -> Path:
    path = root / SOURCE
    _ = path.write_text(
        path.read_text(encoding="utf-8").replace(old, new), encoding="utf-8"
    )
    return root


CHECK: Final = Check(
    tool=units.Tool(name=ToolName("vitest"), version=Version(_pinned())),
    rule=RuleTool(id="vitest"),
    config=FrozenList(),
    reach=Recorded(),
)


def _recorded(root: Path, *, runs: Path) -> Failed | None:
    match _run_vitest(root, runs=runs) or _librarian(root):
        case Failed() as failed:
            return failed
        case librarian:
            missed = record_vitest(librarian, runs=runs)
    if missed:
        return Failed(
            reason=(
                f"not recorded: {', '.join(map(unrecorded_reason, missed))}"
            )
        )
    return None


def _rekeyed(root: Path, *, recorded: str) -> Failed | None:
    match (
        _key(_edit(root, old="value * 3", new="value * 4")) == recorded,
        _key(_edit(root, old="value * 2", new="value + value")) == recorded,
    ):
        case False, _:
            return Failed(
                reason="an edit to triple, which the test did not run, rekeyed it"
            )
        case _, True:
            return Failed(
                reason="an edit to double, which the test ran, kept its key"
            )
        case _:
            return None


def prove(scratch: Path) -> Failed | None:
    root = _committed(copytree(FIXTURE, scratch / "repo"))
    unrecorded = _key(root)
    failed = _recorded(root, runs=scratch / "runs.jsonl")
    if failed is not None:
        return failed
    match _key(root):
        case Failed() as failed:
            return failed
        case recorded if recorded == unrecorded:
            return Failed(reason="recording did not change the key")
        case recorded:
            return _rekeyed(root, recorded=recorded)


def main() -> int:
    with TemporaryDirectory() as scratch:
        failed = prove(Path(scratch))
    if failed is not None:
        _ = sys.stderr.write(f"vitest proof failed: {failed.reason}\n")
        return FAILED
    _ = sys.stdout.write(
        f"vitest proof passed: {DOUBLES} keys from its recording\n"
    )
    return OK


if __name__ == "__main__":
    sys.exit(main())

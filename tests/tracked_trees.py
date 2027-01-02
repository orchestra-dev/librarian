from pathlib import Path
from typing import Final
lazy from collections.abc import Callable

from pygit2 import Repository
from std import blocking
from std.collections import FrozenList, FrozenOrderedDict
from std.result import raised
from std.runtime import run
lazy from std.effect import Effect

from librarian.core.hermetic import EnvironmentFailed, TreeSync
from librarian.core.resync import IndexPolicy
from librarian.shell.infrastructure.trees import TrackedTree
from tests.calls import CallLog
from tests.commands import Command, Invocation
from tests.support import init, stage, write_file

type Starter = Callable[[Command], Effect[str, OSError]]
UV_SYNC: Final = FrozenList(
    "uv", "sync", "--frozen", "--all-packages", "--all-groups", "--quiet"
)


TRACKED: Final = FrozenOrderedDict(
    (".gitignore", "ignored/\n*.log\n"),
    ("a.py", "A = 1\n"),
    ("pkg/b.py", "B = 2\n"),
    ("run.sh", "#!/bin/sh\n"),
)


def starting(log: CallLog, *, printed: str = "") -> Starter:
    @blocking.step
    def start(process: Command) -> str:
        log.add("start", Invocation.capture(process))
        return printed

    return start


@blocking.step(catching=OSError)
def failed_start(process: Command) -> str:
    raise ChildProcessError(process.arguments)


def repo(tmp_path: Path) -> Path:
    root = tmp_path / "work"
    init(root)
    for path, text in TRACKED.items():
        write_file(root, path, text)
    (root / "run.sh").chmod(0o755)
    (root / "link.py").symlink_to("a.py")
    stage(root)
    write_file(root, "untracked.py", "U = 3\n")
    write_file(root, "ignored/c.py", "C = 4\n")
    write_file(root, "build.log", "log\n")
    return root


def tree(
    root: Path,
    *,
    starts: Starter | None = None,
) -> TrackedTree:
    found = TrackedTree.of(Repository(root))
    return TrackedTree(
        repository=found.repository,
        path=found.path,
        start=starts or starting(CallLog()),
    )


def files(root: Path) -> FrozenList[str]:
    return FrozenList.of(
        sorted(
            path.relative_to(root).as_posix()
            for path in root.rglob("*")
            if not path.is_dir() or path.is_symlink()
        )
    )


def synced(tree: TrackedTree) -> TreeSync:
    synced = tree.synced()
    assert isinstance(synced, TreeSync)
    return synced


def indexed(
    tree: TrackedTree,
    policy: IndexPolicy = IndexPolicy.BUILD_IF_NEEDED,
) -> TreeSync | EnvironmentFailed:
    return raised(tree.admitted(tree.preparing(policy), policy=policy) > run)


def dirty(working: Path) -> None:
    write_file(working, "a.py", "A = 99\n")
    write_file(working, "generated.py", "G = 4\n")
    (working / "pkg/b.py").unlink()


def locked_project(root: Path, version: str) -> None:
    write_file(
        root, "pyproject.toml", '[project]\nname = "shop"\nversion = "1"\n'
    )
    write_file(
        root, "uv.lock", f'[[package]]\nname = "tool"\nversion = "{version}"\n'
    )
    stage(root, "pyproject.toml", "uv.lock")


def installed_tool(venv: Path, version: str) -> None:
    info = venv / "lib/python3.15/site-packages/tool.dist-info"
    write_file(info, "METADATA", f"Name: tool\nVersion: {version}\n")
    write_file(info, "RECORD", "tool.dist-info/METADATA,,\n")

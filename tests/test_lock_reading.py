from std.collections import FrozenList
from std.record import amend, to

from librarian.core.dependencies import (
    Dependency,
    Git,
    Installed,
    Local,
    Locked,
    Registry,
    dependencies,
    environment_digest,
)
from librarian.core.lockfiles import DistributionFile
from librarian.core.packages import PackageName
from librarian.core.tree import Role, classify
from librarian.shell.manifests import read_lock
from tests import locked_checkout
from tests.lock_edges import GRAPHED_LOCK
from tests.locked_checkout import COMMIT
from tests.support import repo_path


def test_a_lock_keeps_each_version_and_source() -> None:
    lock = read_lock(locked_checkout.lock(COMMIT).encode())
    assert lock.sources == FrozenList((
        Locked(name=PackageName("app"), version="0.1.0", source=Local()),
        Locked(
            name=PackageName("pydantic"), version="0.1.0", source=Registry()
        ),
        Locked(
            name=PackageName("std"), version="0.1.0", source=Git(commit=COMMIT)
        ),
        Locked(name=PackageName("tools"), version="0.1.0", source=Local()),
    ))


def test_a_lock_graph_keeps_each_marker_and_extra() -> None:
    lock = read_lock(b"""version = 1

[[package]]
name = "app"
version = "0.1.0"
source = { virtual = "." }
dependencies = [
    { name = "std", extra = ["shell"] },
    { name = "pywin32", marker = "python_version < '3'" },
]

[package.dev-dependencies]
dev = [{ name = "pytest" }]
""")
    assert lock.graph == GRAPHED_LOCK


def test_every_file_a_git_or_local_package_ships_is_mounted() -> None:
    locked = FrozenList((
        Locked(name=PackageName("pydantic"), version=None, source=Registry()),
        Locked(
            name=PackageName("std"), version=None, source=Git(commit=COMMIT)
        ),
        Locked(name=PackageName("tools"), version=None, source=Local()),
        Locked(name=PackageName("local_lib"), version=None, source=Local()),
    ))
    installed = FrozenList((
        Installed(
            name=PackageName("pydantic"),
            version="2.0.0",
            location="/site",
            files=FrozenList((DistributionFile("pydantic/__init__.py"),)),
            source=Registry(),
        ),
        Installed(
            name=PackageName("std"),
            version="0.1.0",
            location="/site",
            files=FrozenList((
                DistributionFile("std/a.py"),
                DistributionFile("std/py.typed"),
                DistributionFile("std/rules/long.yml"),
                DistributionFile("std-0.1.0.dist-info/RECORD"),
                DistributionFile("std/__pycache__/a.cpython-315.pyc"),
                DistributionFile("../../bin/std"),
            )),
            source=Git(commit=COMMIT),
        ),
        Installed(
            name=PackageName("tools"),
            version="0.2.0",
            location="/site",
            files=FrozenList((DistributionFile("tools.pth"),)),
            source=Local(),
        ),
        Installed(
            name=PackageName("local-lib"),
            version="1.0",
            location="/site",
            files=FrozenList((DistributionFile("local_lib/b.pyi"),)),
            source=Local(),
        ),
    ))
    environment = environment_digest(installed)
    assert dependencies(locked, installed=installed) == FrozenList((
        Dependency(
            name=PackageName("std"),
            version="0.1.0",
            pin=COMMIT,
            location="/site",
            files=FrozenList((
                DistributionFile("std/a.py"),
                DistributionFile("std/py.typed"),
                DistributionFile("std/rules/long.yml"),
            )),
            environment=environment,
        ),
        Dependency(
            name=PackageName("local_lib"),
            version="1.0",
            pin="1.0",
            location="/site",
            files=FrozenList((DistributionFile("local_lib/b.pyi"),)),
            environment=environment,
        ),
    ))
    registry, *others = installed
    renamed = amend(
        registry,
        to(
            Installed,
            files=FrozenList((DistributionFile("pydantic/renamed.py"),)),
        ),
    )
    changed = FrozenList((renamed, *others))
    assert all(
        mount.environment != environment
        for mount in dependencies(locked, installed=changed)
    )


def test_dependency_files_are_mounted_read_only() -> None:
    assert classify(repo_path("@deps/std/std/base.py")).role is Role.DEPENDENCY

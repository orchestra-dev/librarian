from pathlib import Path, PurePosixPath

import pytest
from std.collections import FrozenOrderedDict, FrozenOrderedSet
from std.record import amend, to

from librarian.shell.read_view import ReadView


@pytest.fixture
def view(tmp_path: Path) -> ReadView:
    program = tmp_path / "tool"
    _ = program.write_bytes(b"program")
    program.chmod(0o755)
    return ReadView(
        roots=FrozenOrderedDict((PurePosixPath("/project"), tmp_path)),
        programs=FrozenOrderedSet(program),
    )


def test_guest_mounts_are_absolute_disjoint_and_restricted(
    tmp_path: Path,
    view: ReadView,
) -> None:
    for guest in ("relative", "/", "/guest/../elsewhere", "/project/child"):
        extra = FrozenOrderedDict((PurePosixPath(guest), tmp_path / "src"))
        assert not amend(
            view, to(ReadView, roots=view.roots | extra)
        ).available()
    namespace = view.namespace(
        directory=PurePosixPath("/project"),
        program=PurePosixPath("/project/tool"),
        mount=PurePosixPath("/private"),
    )
    assert namespace.prefix() is not None
    assert (
        amend(
            namespace,
            to(type(namespace), request=PurePosixPath("/project/input")),
        ).prefix()
        is None
    )
    assert (
        amend(
            namespace, to(type(namespace), request=PurePosixPath("/proc/input"))
        ).prefix()
        is None
    )
    assert (
        amend(
            namespace,
            to(type(namespace), request=PurePosixPath("/request/input")),
        ).prefix()
        is not None
    )
    assert (
        amend(
            namespace, to(type(namespace), executable=PurePosixPath("/outside"))
        ).prefix()
        is None
    )


def test_aliases_cannot_shadow_mounts_or_expose_undeclared_paths(
    view: ReadView,
) -> None:
    namespace = view.namespace(
        directory=PurePosixPath("/project"),
        program=PurePosixPath("/project/tool"),
        mount=PurePosixPath("/private"),
    )
    for name, target in (
        ("/project/tool", "/project"),
        ("/project", "/project"),
        ("/tools/entry", "/host"),
        ("/proc/entry", "/project"),
        ("/../entry", "/project"),
    ):
        aliases = FrozenOrderedDict((
            PurePosixPath(name),
            PurePosixPath(target),
        ))
        assert (
            amend(namespace, to(type(namespace), aliases=aliases)).prefix()
            is None
        )

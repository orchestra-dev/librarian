from pathlib import Path

from std.collections import FrozenList

from librarian.shell.infrastructure.index.python import python_libraries


def test_a_missing_archive_and_checkout_local_search_roots_are_required(
    tmp_path: Path,
) -> None:
    venv = tmp_path / "venv"
    root = tmp_path / "project"
    python = tmp_path / "bin/python3.15"
    library = tmp_path / "lib/python3.15"
    archive = library.with_name("python315.zip")
    library.mkdir(parents=True)
    packages = venv / "lib/python3.15/site-packages"
    paths = FrozenList((
        archive,
        library,
        library / "lib-dynload",
        packages,
        root / "src",
    ))
    assert (
        python_libraries(paths, root=root, venv=venv, python=python) is not None
    )
    extra = FrozenList((*paths, tmp_path / "host"))
    assert python_libraries(extra, root=root, venv=venv, python=python) is None
    archive.touch()
    assert python_libraries(paths, root=root, venv=venv, python=python) is None

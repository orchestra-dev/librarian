from os import environ
from pathlib import Path, PurePosixPath
from shlex import split
from shutil import rmtree
from subprocess import run
from typing import Final, final, override

from pygit2 import Commit, Diff, GitError, init_repository
from pygit2.enums import ApplyLocation, ResetMode
from std.collections import FrozenList, FrozenOrderedDict

from librarian.core.indexers import SCIP_PYTHON_TAG

UPSTREAM: Final = "https://github.com/sourcegraph/scip-python.git"
UPSTREAM_COMMIT: Final = "3b50a0697bddf623f6d879b53bf66b0656309db3"
TAG_REF: Final = f"refs/tags/{SCIP_PYTHON_TAG}"
PATCHES: Final = "patches"
PATCH: Final = f"scip-python-{SCIP_PYTHON_TAG}.patch"
SOURCE: Final = "source"
DOWNLOADS: Final = ".npm"
NPM_CACHE: Final = "npm_config_cache"
WORKSPACES: Final = FrozenList((
    ".",
    "packages/pyright-internal",
    "packages/pyright-scip",
))
NPM_CI: Final = "npm ci --ignore-scripts --no-audit --no-fund --loglevel=error"
WEBPACK: Final = "npx --no-install webpack --mode production"
BUILT: Final = PurePosixPath("packages/pyright-scip")
BUNDLE: Final = FrozenList(("index.js", "dist"))
PACKAGE: Final = PurePosixPath("node_modules/scip-python")
ENTRY: Final = PurePosixPath("node_modules/.bin/scip-python")
EXECUTABLE: Final = 0o755


@final
class UpstreamError(OSError):
    @override
    def __str__(self) -> str:
        return f"librarian: scip-python {SCIP_PYTHON_TAG} is not commit {UPSTREAM_COMMIT} at {UPSTREAM}"


def patch() -> bytes:
    return Path(__file__).with_name(PATCHES).joinpath(PATCH).read_bytes()


def _checked(commit: Commit) -> Commit:
    if str(commit.id) != UPSTREAM_COMMIT:
        raise UpstreamError
    return commit


def _fetched(source: Path) -> None:
    repository = init_repository(str(source))
    try:
        _ = repository.remotes.create_anonymous(UPSTREAM).fetch(
            [f"+{TAG_REF}:{TAG_REF}"], depth=1
        )
    except GitError as error:
        raise UpstreamError from error
    commit = _checked(repository.revparse_single(TAG_REF).peel(Commit))
    repository.reset(commit.id, ResetMode.HARD)
    repository.apply(Diff.parse_diff(patch()), ApplyLocation.WORKDIR)


def _npm(command: str, *, cwd: Path, downloads: Path) -> None:
    _ = run(
        split(command),
        cwd=cwd,
        check=True,
        env=FrozenOrderedDict(environ)
        | FrozenOrderedDict(((NPM_CACHE, str(downloads)),)),
    )


def _bundled(built: Path, *, into: Path) -> None:
    package = into / PACKAGE
    package.mkdir(parents=True)
    _ = FrozenList((built / part).rename(package / part) for part in BUNDLE)
    (package / "index.js").chmod(EXECUTABLE)
    entry = into / ENTRY
    entry.parent.mkdir(parents=True)
    entry.symlink_to(Path("..", PACKAGE.name, "index.js"))


def build_scip_python(_spec: str, into: Path) -> None:
    source = into / SOURCE
    downloads = into / DOWNLOADS
    _fetched(source)
    _ = FrozenList(
        _npm(NPM_CI, cwd=source / part, downloads=downloads)
        for part in WORKSPACES
    )
    _npm(WEBPACK, cwd=source / BUILT, downloads=downloads)
    _bundled(source / BUILT, into=into)
    rmtree(source)
    rmtree(downloads, ignore_errors=True)

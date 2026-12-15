from argparse import ArgumentParser
from errno import ENOENT
from json import dumps
from os import strerror
from pathlib import Path
from shutil import which
from subprocess import check_output
from sys import stdout
from tempfile import TemporaryDirectory
from typing import final


@final
class Arguments:
    repository: str = ""
    remote: str = ""


def git(folder: Path, *arguments: str) -> bytes:
    executable = which("git")
    if executable is None:
        raise FileNotFoundError(ENOENT, strerror(ENOENT), "git")
    return check_output((executable, "-C", folder, *arguments))


def counts(folder: Path, ref: str) -> dict[str, int]:
    leaves = git(folder, "ls-tree", "-r", "--format=x", ref)
    return {
        "commits": int(git(folder, "rev-list", "--count", ref)),
        "entries": leaves.count(b"\n"),
    }


def measure(folder: Path, remote: str, *, repository: str) -> dict[str, object]:
    _ = git(folder, "init", "--bare", "--quiet")
    _ = git(
        folder,
        "-c",
        "fetch.unpackLimit=1",
        "fetch",
        "--quiet",
        "--no-tags",
        "--no-write-fetch-head",
        "--",
        remote,
        "+refs/notes/*:refs/notes/*",
    )
    refs = (
        git(folder, "for-each-ref", "--format=%(refname)", "refs/notes")
        .decode()
        .splitlines()
    )
    packs = (folder / "objects" / "pack").glob("*.pack")
    return {
        "repository": repository,
        "pack_bytes": sum(pack.stat().st_size for pack in packs),
        "refs": {ref: counts(folder, ref) for ref in refs},
    }


def main() -> None:
    parser = ArgumentParser(
        description="Measure the notes objects a fresh mirror downloads."
    )
    _ = parser.add_argument(
        "repository", help="repository name to use in measurements"
    )
    _ = parser.add_argument("remote", help="Git remote URL or absolute path")
    args = parser.parse_args(namespace=Arguments())
    with TemporaryDirectory() as folder:
        report = measure(Path(folder), args.remote, repository=args.repository)
    _ = stdout.write(dumps(report, separators=(",", ":")) + "\n")


if __name__ == "__main__":
    main()

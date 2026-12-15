from argparse import ArgumentParser
from asyncio import run, to_thread
from errno import ENOENT
from json import dumps
from os import strerror
from pathlib import Path
from shutil import which
from subprocess import check_output
from sys import stdout
from tempfile import TemporaryDirectory
from typing import NamedTuple, final


@final
class Arguments:
    repository: str = ""
    remote: str = ""


class Counts(NamedTuple):
    commits: int
    entries: int


async def git(folder: Path, *arguments: str) -> bytes:
    executable = which("git")
    if executable is None:
        raise FileNotFoundError(ENOENT, strerror(ENOENT), "git")
    return await to_thread(check_output, (executable, "-C", folder, *arguments))


async def counts(folder: Path, ref: str) -> Counts:
    leaves = await git(folder, "ls-tree", "-r", "--format=x", ref)
    return Counts(
        commits=int(await git(folder, "rev-list", "--count", ref)),
        entries=leaves.count(b"\n"),
    )


async def measure(folder: Path, *, remote: str, repository: str) -> str:
    _ = await git(folder, "init", "--bare", "--quiet")
    _ = await git(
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
        (await git(folder, "for-each-ref", "--format=%(refname)", "refs/notes"))
        .decode()
        .splitlines()
    )
    packs = (folder / "objects" / "pack").glob("*.pack")
    return dumps(
        {
            "repository": repository,
            "pack_bytes": sum(pack.stat().st_size for pack in packs),
            "refs": {
                ref: (await counts(folder, ref))._asdict() for ref in refs
            },
        },
        separators=(",", ":"),
    )


async def main() -> None:
    parser = ArgumentParser(
        description="Measure the notes objects a fresh mirror downloads."
    )
    _ = parser.add_argument(
        "repository", help="repository name to use in measurements"
    )
    _ = parser.add_argument("remote", help="Git remote URL or absolute path")
    args = Arguments()
    _ = parser.parse_args(namespace=args)
    with TemporaryDirectory() as folder:
        report = await measure(
            Path(folder), remote=args.remote, repository=args.repository
        )
    _ = stdout.write(report + "\n")


if __name__ == "__main__":
    run(main())

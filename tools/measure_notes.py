from argparse import ArgumentParser
from asyncio import run, to_thread
from bisect import bisect_left, bisect_right
from collections.abc import Iterator
from enum import StrEnum, auto
from errno import ENOENT
from json import dumps
from os import strerror
from pathlib import Path
from shutil import which
from subprocess import check_output
from sys import stdout
from tempfile import TemporaryDirectory
from typing import Final, NamedTuple, final

NAMESPACES: Final = ("refs/notes", "refs/librarian")
LEASE_SLOTS: Final = 64


@final
class Arguments:
    repository: str = ""
    remote: str = ""
    before: str | None = None
    unknown_only: bool = False


class Usage(StrEnum):
    LIVE = auto()
    UNKNOWN = auto()


def usage(ref: str) -> Usage:
    if ref in {
        "refs/notes/librarian-runs",
        "refs/notes/librarian-read-rejections",
        "refs/notes/librarian-outcomes",
        "refs/notes/librarian-outcomes-main",
        "refs/notes/librarian-outcomes-main-pending",
        "refs/librarian/legacy-outcomes-lease",
    }:
        return Usage.LIVE
    parent, _, slot = ref.rpartition("/")
    if (
        parent == "refs/notes/librarian-outcomes-pr"
        and slot.isascii()
        and slot.isdecimal()
        and not slot.startswith("0")
    ):
        return Usage.LIVE
    if parent == "refs/librarian/outcome-leases" and slot in (
        str(index) for index in range(LEASE_SLOTS)
    ):
        return Usage.LIVE
    return Usage.UNKNOWN


class Counts(NamedTuple):
    usage: Usage
    commits: int
    entries: int
    raw_bytes: int


class Churn(NamedTuple):
    objects: int
    raw_bytes: int


async def git(
    folder: Path, *arguments: str, data: bytes | None = None
) -> bytes:
    executable = which("git")
    if executable is None:
        raise FileNotFoundError(ENOENT, strerror(ENOENT), "git")
    return await to_thread(
        check_output, (executable, "-C", folder, *arguments), input=data
    )


async def counts(folder: Path, ref: str, *, kind: str) -> Counts:
    leaves = (
        await git(folder, "ls-tree", "-r", "--format=%(objectsize)", ref)
        if kind in {"commit", "tree"}
        else b""
    )
    commits = await git(folder, "rev-list", "--count", ref)
    return tip_counts(ref, commits=int(commits), leaves=leaves)


def tip_counts(ref: str, *, commits: int, leaves: bytes) -> Counts:
    return Counts(
        usage=usage(ref),
        commits=commits,
        entries=leaves.count(b"\n"),
        raw_bytes=sum(
            int(size) for size in leaves.splitlines() if size.isdigit()
        ),
    )


async def fetch(folder: Path, *, remote: str, prefix: str) -> None:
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
        *(f"+{name}/*:{prefix}{name}/*" for name in NAMESPACES),
    )


async def added(folder: Path, *, before: str) -> Churn:
    await fetch(folder, remote=before, prefix="refs/before/")
    traversal = ("rev-list", "--objects", "--no-object-names")
    previous = await git(folder, *traversal, "--glob=refs/before/*")
    current = await git(
        folder, *traversal, *(f"--glob={name}/*" for name in NAMESPACES)
    )
    sizes = await git(
        folder,
        "cat-file",
        "--batch-check=%(objectsize)",
        data=new_objects(current, previous=previous),
    )
    return churn_of(sizes)


def new_objects(current: bytes, *, previous: bytes) -> bytes:
    seen = sorted(previous.splitlines(keepends=True))
    return b"".join(
        line
        for line in current.splitlines(keepends=True)
        if bisect_left(seen, line) == bisect_right(seen, line)
    )


def churn_of(sizes: bytes) -> Churn:
    return Churn(
        objects=sizes.count(b"\n"),
        raw_bytes=sum(map(int, sizes.splitlines())),
    )


def listed_refs(data: bytes) -> Iterator[tuple[str, str]]:
    for line in data.decode().splitlines():
        value, separator, ref = line.partition("\t")
        if separator:
            yield ref, value


def unknown_refs(advertised: bytes) -> str:
    return "".join(
        f"{ref}\n"
        for ref, _ in listed_refs(advertised)
        if usage(ref) is Usage.UNKNOWN
    )


async def unrecognised(remote: str) -> str:
    advertised = await git(
        Path.cwd(),
        "ls-remote",
        "--refs",
        "--",
        remote,
        *(f"{name}/*" for name in NAMESPACES),
    )
    return unknown_refs(advertised)


async def measure(
    folder: Path, *, remote: str, repository: str, before: str | None = None
) -> str:
    _ = await git(folder, "init", "--bare", "--quiet")
    await fetch(folder, remote=remote, prefix="")
    refs = await git(
        folder,
        "for-each-ref",
        "--format=%(objecttype)%09%(refname)",
        *NAMESPACES,
    )
    packs = (folder / "objects" / "pack").glob("*.pack")
    pack_bytes = sum(pack.stat().st_size for pack in packs)
    churn = await added(folder, before=before) if before is not None else None
    return dumps(
        {
            "repository": repository,
            "pack_bytes": pack_bytes,
            "added": (
                {"objects": churn.objects, "raw_bytes": churn.raw_bytes}
                if churn is not None
                else None
            ),
            "refs": {
                ref: {
                    "usage": tip.usage,
                    "commits": tip.commits,
                    "entries": tip.entries,
                    "raw_bytes": tip.raw_bytes,
                }
                for ref, kind in listed_refs(refs)
                for tip in (await counts(folder, ref, kind=kind),)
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
    mode = parser.add_mutually_exclusive_group()
    _ = mode.add_argument(
        "--before",
        help="remote URL or local mirror from immediately before the sync",
    )
    _ = mode.add_argument(
        "--unknown-only",
        action="store_true",
        help="list unrecognised names without fetching their objects",
    )
    args = Arguments()
    _ = parser.parse_args(namespace=args)
    if args.unknown_only:
        _ = stdout.write(await unrecognised(args.remote))
        return
    with TemporaryDirectory() as folder:
        report = await measure(
            Path(folder),
            remote=args.remote,
            repository=args.repository,
            before=args.before,
        )
    _ = stdout.write(report + "\n")


if __name__ == "__main__":
    run(main())

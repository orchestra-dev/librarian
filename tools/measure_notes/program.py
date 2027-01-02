from argparse import ArgumentParser
from bisect import bisect_left, bisect_right
from collections.abc import Iterator
from enum import StrEnum, auto
from pathlib import Path
from subprocess import CalledProcessError
from sys import stdout
from tempfile import TemporaryDirectory
from typing import Final, final

from std.codec import Json, Tags
from std.collections import FrozenOrderedDict
from std.command import INHERIT, Argv, executed
from std.effect import effect
from std.record import record
from std.result import Ok, raised, value

from librarian.shell.runtime import run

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
        "refs/notes/librarian-outcomes-main",
        "refs/notes/librarian-outcomes-main-pending",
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


@final
@record
class Counts:
    usage: Usage
    commits: int
    entries: int
    raw_bytes: int


@final
@record
class Churn:
    objects: int
    raw_bytes: int


@final
@record
class Report:
    repository: str
    pack_bytes: int
    added: Churn | None
    refs: FrozenOrderedDict[str, Counts]


REPORT: Final = Json(Report, tags=Tags.OMITTED)


async def git(
    folder: Path,
    *arguments: str,
    data: bytes | None = None,
) -> bytes:
    result = raised(
        await (
            Argv.of("git", "-C", str(folder), *arguments)
            >> executed(stdin=data, stderr=INHERIT)
        )
    )
    if result.status:
        raise CalledProcessError(
            result.status, result.argv, output=result.stdout
        )
    return result.stdout


async def counts(folder: Path, ref: str, *, kind: str) -> Counts:
    leaves = (
        await git(folder, "ls-tree", "-r", "--format=%(objectsize)", ref)
        if kind in {"commit", "tree"}
        else b""
    )
    commits = await git(folder, "rev-list", "--count", ref)
    return tip_counts(ref, commits=int(commits), leaves=leaves)


def tip_counts(ref: str, *, commits: int, leaves: bytes) -> Counts:
    raw_bytes = sum(int(size) for size in leaves.splitlines() if size.isdigit())
    return Counts(
        usage=usage(ref),
        commits=commits,
        entries=leaves.count(b"\n"),
        raw_bytes=raw_bytes,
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
    raw_bytes = sum(int(size) for size in sizes.splitlines())
    return Churn(objects=sizes.count(b"\n"), raw_bytes=raw_bytes)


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
    folder: Path,
    *,
    remote: str,
    repository: str,
    before: str | None = None,
) -> Report:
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
    tips = FrozenOrderedDict.of({
        ref: await counts(folder, ref, kind=kind)
        for ref, kind in listed_refs(refs)
    })
    return Report(
        repository=repository, pack_bytes=pack_bytes, added=churn, refs=tips
    )


@effect
async def _run(args: Arguments) -> Ok[None]:
    if args.unknown_only:
        _ = stdout.write(await unrecognised(args.remote))
        return Ok(None)
    with TemporaryDirectory() as folder:
        report = await measure(
            Path(folder),
            remote=args.remote,
            repository=args.repository,
            before=args.before,
        )
    _ = stdout.write(raised(REPORT.render(report)) + "\n")
    return Ok(None)


def main() -> None:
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
    value(_run(args) > run)

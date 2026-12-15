import argparse
import json
import subprocess
import tempfile
from pathlib import Path


def git(folder: Path, *arguments: str) -> bytes:
    return subprocess.check_output(("git", "-C", folder, *arguments))


def measure(folder: Path, remote: str, repository: str) -> dict[str, object]:
    git(folder, "init", "--bare", "--quiet")
    git(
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
    notes = {}
    for ref in refs:
        leaves = git(folder, "ls-tree", "-r", "--format=x", ref)
        notes[ref] = {
            "commits": int(git(folder, "rev-list", "--count", ref)),
            "entries": leaves.count(b"\n"),
        }
    return {
        "repository": repository,
        "pack_bytes": sum(pack.stat().st_size for pack in packs),
        "refs": notes,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Measure the notes objects a fresh mirror downloads."
    )
    parser.add_argument(
        "repository", help="repository name to use in measurements"
    )
    parser.add_argument("remote", help="Git remote URL or absolute path")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        report = measure(Path(folder), args.remote, args.repository)
    print(json.dumps(report, separators=(",", ":")))


if __name__ == "__main__":
    main()

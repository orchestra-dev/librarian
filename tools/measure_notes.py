import argparse
import json
import subprocess
import tempfile
import time
from pathlib import Path


def git(folder: Path, *arguments: str) -> bytes:
    return subprocess.check_output(["git", "-C", folder, *arguments])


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
    metrics: dict[str, list[dict[str, object]]] = {}
    measured_at = str(time.time_ns())

    def gauge(name: str, value: int, **labels: str) -> None:
        attributes = {"repository": repository, **labels}
        points = metrics.setdefault(name, [])
        points.append(
            {
                "timeUnixNano": measured_at,
                "asInt": str(value),
                "attributes": [
                    {"key": k, "value": {"stringValue": v}}
                    for k, v in attributes.items()
                ],
            }
        )

    packs = (folder / "objects" / "pack").glob("*.pack")
    gauge("git.notes.pack.bytes", sum(pack.stat().st_size for pack in packs))
    for ref in refs:
        gauge(
            "git.notes.commits", int(git(folder, "rev-list", "--count", ref)), ref=ref
        )
        leaves = git(folder, "ls-tree", "-r", "--format=x", ref)
        gauge("git.notes.entries", leaves.count(b"\n"), ref=ref)
    return {
        "resourceMetrics": [
            {
                "scopeMetrics": [
                    {
                        "metrics": [
                            {"name": name, "gauge": {"dataPoints": points}}
                            for name, points in metrics.items()
                        ]
                    }
                ]
            }
        ]
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Measure the notes objects a fresh mirror downloads."
    )
    parser.add_argument("repository", help="repository name to use in measurements")
    parser.add_argument("remote", help="Git remote URL or absolute path")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        report = measure(Path(folder), args.remote, args.repository)
    print(json.dumps(report, separators=(",", ":")))


if __name__ == "__main__":
    main()

from argparse import ArgumentParser
from gzip import compress, decompress
from pathlib import Path
from subprocess import CalledProcessError
from sys import stderr
from typing import Final, final

from std.collections import FrozenList
from std.command import executed
from std.files import read, write
from std.result import raised

from librarian.shell.runtime import run

VIEWER: Final = Path("viewer")
ASSET: Final = Path("src/librarian/shell/interfaces/map/viewer.js.gz")


@final
class Options:
    check: bool = False


def bundle() -> bytes:
    compiled = raised(
        executed(FrozenList(("npm", "run", "--silent", "bundle")), cwd=VIEWER)
        > run
    )
    if compiled.stderr:
        _ = stderr.buffer.write(compiled.stderr)
    if compiled.status:
        raise CalledProcessError(
            compiled.status,
            compiled.argv,
            output=compiled.stdout,
            stderr=compiled.stderr,
        )
    return compiled.stdout


def main() -> int:
    parser = ArgumentParser()
    _ = parser.add_argument("--check", action="store_true")
    options = Options()
    _ = parser.parse_args(namespace=options)
    compiled = bundle()
    if options.check:
        if decompress(raised(ASSET >> read(bytes) > run)) != compiled:
            parser.error(
                "stale map viewer. Run uv run --frozen python -m tools.build_viewer"
            )
    else:
        raised(
            compress(compiled, mtime=0) >> write(bytes, mode="replace") >> ASSET
            > run
        )
    return 0

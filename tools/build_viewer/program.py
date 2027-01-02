from argparse import ArgumentParser
from gzip import compress, decompress
from pathlib import Path
from subprocess import CalledProcessError
from sys import stderr
from typing import Final, final

from std.command import Argv, executed
from std.files import File, read
from std.result import raised

from librarian.shell.runtime import run

VIEWER: Final = Path("viewer")
ASSET: Final = Path("src/librarian/shell/interfaces/map/viewer.js.gz")


@final
class Options:
    check: bool = False


def bundle() -> bytes:
    compiled = raised(
        Argv("npm", "run", "--silent", "bundle") >> executed(cwd=VIEWER)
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
        if decompress(raised(ASSET >> read > run)) != compiled:
            parser.error(
                "stale map viewer. Run uv run --frozen python -m tools.build_viewer"
            )
    else:
        raised(
            compress(compiled, mtime=0) >> File(ASSET)
            > run
        )
    return 0

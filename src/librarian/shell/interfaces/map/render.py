from dataclasses import asdict
from gzip import decompress
from html import escape
from importlib.resources import as_file, files
from json import dumps
from string import Template

from std.files import read
from std.result import raised

from librarian.core.codemap import CodeMap, MapData, map_data, title
from librarian.shell.runtime import run


def embedded(data: MapData) -> str:
    return dumps(asdict(data), separators=(",", ":"), default=dict).replace(
        "<", "\\u003c"
    )


def _asset(name: str) -> bytes:
    with as_file(files().joinpath(name)) as path:
        return raised(run(path >> read(bytes)))


def page(codemap: CodeMap) -> str:
    return Template(_asset("page.html").decode()).substitute(
        title=escape(title(codemap.base)),
        style=_asset("page.css").decode(),
        data=embedded(map_data(codemap)),
        viewer=decompress(_asset("viewer.js.gz")).decode(),
    )

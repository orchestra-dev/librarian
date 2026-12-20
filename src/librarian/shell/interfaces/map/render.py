from dataclasses import asdict
from gzip import decompress
from html import escape
from importlib.resources import files
from json import dumps
from string import Template

from std.effect import threaded
from std.result import value

from librarian.core.codemap import CodeMap, MapData, map_data, title
from librarian.shell.runtime import run


def embedded(data: MapData) -> str:
    return dumps(asdict(data), separators=(",", ":"), default=dict).replace(
        "<", "\\u003c"
    )


def _asset(name: str) -> bytes:
    resource = files().joinpath(name)
    return value(run(threaded(resource.read_bytes)))


def page(codemap: CodeMap) -> str:
    return Template(_asset("page.html").decode()).substitute(
        title=escape(title(codemap.base)),
        style=_asset("page.css").decode(),
        data=embedded(map_data(codemap)),
        viewer=decompress(_asset("viewer.js.gz")).decode(),
    )

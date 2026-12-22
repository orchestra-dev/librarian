from gzip import decompress
from html import escape
from importlib.resources import as_file, files
from string import Template
from typing import Final

from std.codec import Json
from std.files import read
from std.result import raised

from librarian.core.codemap import CodeMap, MapData, map_data, title
from librarian.shell.runtime import run

MAP: Final = Json(MapData, preserve_type=False)


def embedded(data: MapData) -> str:
    return raised(MAP.render(data)).replace("<", "\\u003c")


def _asset(name: str) -> bytes:
    with as_file(files().joinpath(name)) as path:
        return raised(path >> read(bytes) > run)


def page(codemap: CodeMap) -> str:
    return Template(_asset("page.html").decode()).substitute(
        title=escape(title(codemap.base)),
        style=_asset("page.css").decode(),
        data=embedded(map_data(codemap)),
        viewer=decompress(_asset("viewer.js.gz")).decode(),
    )

from dataclasses import asdict
from gzip import decompress
from html import escape
from importlib.resources import files
from json import dumps
from string import Template

from std.collections import FrozenList, FrozenOrderedDict
from std.effect import threaded
from std.result import value

from librarian.core.codemap import CodeMap, MapData, map_data, title
from librarian.shell.runtime import run


def embedded(data: MapData) -> str:
    edges = FrozenList(
        FrozenOrderedDict((
            ("src", edge.src),
            ("dst", edge.dst),
            ("kind", edge.kind),
            ("exact", edge.exact),
        ))
        for edge in data.edges
    )
    document = FrozenOrderedDict.of(asdict(data)) | FrozenOrderedDict((
        ("edges", edges),
    ))
    return dumps(document, separators=(",", ":"), default=dict).replace(
        "<", "\\u003c"
    )


def _asset(name: str) -> bytes:
    resource = files().joinpath(name)
    return value(run(threaded(resource.read_bytes)))


def page(codemap: CodeMap) -> str:
    return Template(_asset("page.html").decode()).substitute(
        title=escape(title(codemap.base)),
        style=_asset("page.css").decode(),
        graph=_asset("graph.css").decode(),
        data=embedded(map_data(codemap)),
        viewer=decompress(_asset("viewer.js.gz")).decode(),
    )

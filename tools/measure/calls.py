from typing import Final, final

from std.codec import Json, Tags
from std.record import record

OPTION: Final = "--measure-into"
PLUGIN: Final = "tools.measure.plugin"
LINES: Final = "lines"
CALLS: Final = "calls-"


@final
@record
class Call:
    context: str
    callee: str
    callee_line: int
    caller: str
    caller_line: int


CALL: Final = Json(Call, tags=Tags.OMITTED)

from typing import final

from std.record import record
lazy from std.collections import FrozenOrderedDict


@final
@record
class PythonCleanEvidence:
    snapshot: str
    content: str
    role: str
    imports: FrozenOrderedDict[str, str]

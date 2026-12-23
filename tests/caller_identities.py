from typing import Final

from librarian.core.agents import SessionId, Subagent, ToolUseId

LANE: Final = Subagent(session=SessionId("s"), agent="x")


TOOL_USE: Final = ToolUseId("toolu_1")

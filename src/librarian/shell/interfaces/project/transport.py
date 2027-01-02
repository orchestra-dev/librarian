from asyncio import TaskGroup
from typing import final, override

from anyio import create_memory_object_stream
from mcp.server.mcpserver import MCPServer
from mcp.shared.message import SessionMessage
from mcp.types import jsonrpc_message_adapter
from std.result import catching, raised, value
lazy from mcp.server import lowlevel
lazy from std.network import Connection


@catching(ValueError)
def _message(line: str) -> SessionMessage:
    return SessionMessage(
        jsonrpc_message_adapter.validate_json(line, by_name=False)
    )


async def _served[T](protocol: lowlevel.Server[T], there: Connection) -> None:
    asked, requests = create_memory_object_stream[SessionMessage | Exception]()
    replies, answers = create_memory_object_stream[SessionMessage]()

    async def listen() -> None:
        async with asked, there.lines.subscribed() as lines:
            async for line in lines:
                text = raised(line)
                message = _message(text).merged()
                await asked.send(value(message))

    async def answer() -> None:
        async with answers:
            async for reply in answers:
                text = reply.message.model_dump_json(
                    by_alias=True, exclude_unset=True
                )
                _ = raised(await (f"{text}\n" >> there.wire))

    async with TaskGroup() as group:
        _ = group.create_task(listen())
        _ = group.create_task(answer())
        await protocol.run(
            requests, replies, protocol.create_initialization_options()
        )
        group.cancel()


@final
class Server(MCPServer):
    @override
    async def run_stdio_async(self, there: Connection | None = None) -> None:
        if there is None:
            await super().run_stdio_async()
        else:
            await _served(self._lowlevel_server, there)
